from __future__ import annotations

import asyncio
import json
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import APP_VERSION, DEFAULT_PROVIDER_META, build_system_prompt, load_config, update_prompt_gate
from app.meeting import MeetingController
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.gemini_live import GeminiLiveProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.session_recorder import SessionRecorder
from app.state import AppState
import app.ui.window as win


class _FakeWs:
    def __init__(self, msgs: list[str] | None = None):
        self.sent: list[dict] = []
        self._msgs = list(msgs or [])
        self._i = 0

    async def send(self, data: str):
        self.sent.append(json.loads(data))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._i >= len(self._msgs):
            raise StopAsyncIteration
        v = self._msgs[self._i]
        self._i += 1
        return v


def test_silent_mode_blocks_all_provider_output_transcripts_and_records():
    # 0. Prompt explicitly states pure listen/record mode when allow_speak=False
    cfg = load_config(ROOT / "config.example.yaml")
    p_off = build_system_prompt(cfg, allow_speak=False)
    assert "纯记录监听模式" in p_off and "严禁生成任何语音或文字回复" in p_off
    p_upd = update_prompt_gate(build_system_prompt(cfg, allow_speak=True), False)
    assert "纯记录监听模式" in p_upd

    # 1. Doubao & Qwen: while allow_speak=False, AI text delta/done/response.done MUST NOT fire on_output_transcript
    for cls, key_name, meta_key in (
        (DoubaoSeedRealtimeProvider, "volc", "doubao"),
        (QwenRealtimeProvider, "qwen", "qwen"),
    ):
        st = AppState(allow_speak=False)
        prov = cls(key_name, DEFAULT_PROVIDER_META[meta_key], st)
        out_events: list[tuple[str, bool, bool]] = []
        msgs = [
            json.dumps({"type": "response.output_text.delta", "delta": "我不该说话"}),
            json.dumps({"type": "response.output_text.done", "text": "我不该说话"}),
            json.dumps({"type": "response.audio_transcript.delta", "delta": "也不该记录"}),
            json.dumps({"type": "response.audio_transcript.done", "transcript": "也不该记录"}),
            json.dumps({"type": "response.done"}),
        ]
        ws = _FakeWs(msgs)

        async def _run():
            await prov._recv(
                ws,
                lambda _b: asyncio.sleep(0),
                lambda _t, _d: None,
                lambda t, d, s: out_events.append((t, d, s)),
                lambda: False,
            )

        asyncio.run(_run())
        assert out_events == [], f"{meta_key} emitted output transcript while muted: {out_events}"
        assert any(m.get("type") == "response.cancel" for m in ws.sent), f"{meta_key} did not cancel muted reply"

    # 2. Gemini: while allow_speak=False, output_transcription & turn_complete MUST NOT fire on_output_transcript
    st_g = AppState(allow_speak=False)
    gm = GeminiLiveProvider.__new__(GeminiLiveProvider)
    gm.state = st_g
    gm._input_buf = []
    gm._output_buf = ["stale"]
    gm._response_active = False
    gm._response_started_ts = 0.0
    gm._last_ai_audio_ts = 0.0
    gm._stop_playback = lambda: None
    gem_out: list[tuple[str, bool, bool]] = []

    class _FakeGemSess:
        async def receive(self):
            yield SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=SimpleNamespace(text="真人正常发言", finished=True),
                    output_transcription=SimpleNamespace(text="AI偷说的话", finished=True),
                    turn_complete=True,
                ),
                data=None,
            )

    gem_in: list[str] = []

    async def _run_g():
        calls = {"n": 0}

        def stop_fn():
            calls["n"] += 1
            return calls["n"] > 2

        await gm._recv(
            _FakeGemSess(),
            lambda _b: asyncio.sleep(0),
            lambda t, d: gem_in.append(t) if d else None,
            lambda t, d, s: gem_out.append((t, d, s)),
            stop_fn,
        )

    asyncio.run(_run_g())
    assert gem_in == ["真人正常发言"], gem_in
    assert gem_out == [], f"gemini emitted output transcript while muted: {gem_out}"

    # 3. MeetingController._on_output_transcript double guard rejects suppressed/muted writes
    st_m = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st_m)
    rec = SessionRecorder(root_dir=ROOT / "scratch" / "test_v241_rec", save_audio_tracks=False)
    rec.start()
    ctrl.recorder = rec
    ctrl._on_output_transcript("未播出的回复", True, True)
    ctrl._on_output_transcript("静默期偷跑的回复", True, False)
    ai_entries = [e for e in rec.entries if e.role == "ai"]
    assert ai_entries == [], ai_entries
    rec.stop()


def test_v241_compact_layout_version_title_and_rename_dialog():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    rec = SessionRecorder(root_dir=ROOT / "scratch" / "test_v241_ui_rec", save_audio_tracks=False)
    rec.start()
    rec.add_entry("local_user", "大家好", speaker_label="说话人1")
    rec.add_entry("remote_or_room", "你好", speaker_label="说话人2")
    ctrl.recorder = rec

    orig_mainloop = tk.Tk.mainloop
    info: dict[str, object] = {}

    def walk(w):
        yield w
        for ch in w.winfo_children():
            yield from walk(ch)

    def inspect_ui(self):
        self.update_idletasks()
        self.update()

        info["title"] = self.title()
        info["root_w"] = self.winfo_width()

        all_labels: list[tuple[str, object]] = []
        all_widgets: list[tuple[str, object]] = []
        for w in walk(self):
            try:
                t = str(w.cget("text"))
            except Exception:
                t = ""
            if t:
                all_widgets.append((t, w))
                if w.winfo_class() in ("Label", "TLabel"):
                    all_labels.append((t, w))

        info["has_header_title_label"] = any(t == "阿明 · 多人会议语音助手" for t, _ in all_labels)

        # Find key row widgets to confirm single-row merges
        def find_w(prefix: str):
            for t, w in all_widgets:
                if t.startswith(prefix):
                    return w
            return None

        w_scene = find_w("使用场景：")
        w_tpl = find_w("纪要模板：")
        w_route = find_w("已自动") or find_w("选中") or find_w("线上会议")
        w_folder = find_w("独立保存：") or find_w("当前文件夹：")
        w_mute = find_w("阿明禁言")
        w_auto_mute = find_w("回答完自动静默")
        w_c3_title = find_w("3. 阿明发言控制")
        w_web_chk = find_w("实时联网搜索（结合材料")
        w_stealth = find_w("共享屏幕隐身")
        w_topmost = find_w("窗口置顶")

        # Locate route_bar by matching its pack parent with folder_badge
        route_pair = None
        if w_folder is not None:
            parent = w_folder.master
            for ch in parent.winfo_children():
                if ch is not w_folder and ch.winfo_class() == "Label":
                    route_pair = (ch, w_folder)
                    break

        def _cy(w) -> float:
            return w.winfo_rooty() + w.winfo_height() / 2.0

        info["scene_tpl_dy"] = abs(_cy(w_scene) - _cy(w_tpl)) if (w_scene and w_tpl) else 999
        info["route_folder_dy"] = abs(_cy(route_pair[0]) - _cy(route_pair[1])) if route_pair else 999
        info["c3_bar_dy1"] = abs(_cy(w_c3_title) - _cy(w_mute)) if (w_c3_title and w_mute) else 999
        info["c3_bar_dy2"] = abs(_cy(w_c3_title) - _cy(w_auto_mute)) if (w_c3_title and w_auto_mute) else 999
        info["has_web_chk"] = w_web_chk is not None
        info["top_right_ok"] = bool(
            w_stealth is not None
            and w_topmost is not None
            and (w_topmost.winfo_rootx() + w_topmost.winfo_width()) <= (self.winfo_rootx() + self.winfo_width() + 4)
        )

        # Open speaker rename dialog and verify enlarged size + centered position
        rename_btn = next(w for t, w in all_widgets if w.winfo_class() == "TButton" and t == "说话人改名")
        rename_btn.invoke()
        self.update_idletasks()
        self.update()
        dlg = next(c for c in self.winfo_children() if isinstance(c, tk.Toplevel))
        scr_w = dlg.winfo_screenwidth()
        scr_h = dlg.winfo_screenheight()
        dw = dlg.winfo_width()
        dh = dlg.winfo_height()
        dx = dlg.winfo_rootx()
        dy = dlg.winfo_rooty()
        info["rename_w"] = dw
        info["rename_h"] = dh
        info["rename_cx_diff"] = abs((dx + dw / 2) - (scr_w / 2))
        info["rename_cy_diff"] = abs((dy + dh / 2) - (scr_h / 2))
        dlg.destroy()
        self.destroy()

    tk.Tk.mainloop = inspect_ui
    try:
        win.run_ui(
            st,
            ctrl,
            on_start=lambda: None,
            on_stop=lambda: None,
            on_summary=lambda: {},
            on_saved=lambda *a, **k: None,
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop
        rec.stop()

    assert info["title"] == f"阿明 · 多人会议语音助手 v{APP_VERSION}", info["title"]
    assert info["has_header_title_label"] is False, "old header title row should be removed"
    assert info["top_right_ok"] is True, info
    assert int(info["scene_tpl_dy"]) <= 12, f"scene and template not on same row: {info['scene_tpl_dy']}"
    assert int(info["route_folder_dy"]) <= 12, f"route note and folder badge not on same row: {info['route_folder_dy']}"
    assert int(info["c3_bar_dy1"]) <= 12 and int(info["c3_bar_dy2"]) <= 12, info
    assert info["has_web_chk"] is False, "web search checkbox should be removed (always on by default)"
    assert int(info["rename_w"]) >= 540 and int(info["rename_h"]) >= 400, info
    assert float(info["rename_cx_diff"]) <= 80 and float(info["rename_cy_diff"]) <= 80, info


if __name__ == "__main__":
    test_silent_mode_blocks_all_provider_output_transcripts_and_records()
    print("[PASS] test_silent_mode_blocks_all_provider_output_transcripts_and_records")
    test_v241_compact_layout_version_title_and_rename_dialog()
    print("[PASS] test_v241_compact_layout_version_title_and_rename_dialog")
    print("ALL v2.4.1 TESTS PASSED!")
