from __future__ import annotations

import asyncio
import json
import sys
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_guide import PROVIDER_TIPS, tip_for_provider
from app.config import DEFAULT_PROVIDER_META, PROVIDER_CHOICES, load_config
from app.meeting import MeetingController
from app.providers import DoubaoSeedRealtimeProvider, create_realtime_provider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState
import app.ui.window as win


def test_qwen_v14_handshake_format_and_no_mid_session_vad_change():
    assert DEFAULT_PROVIDER_META["qwen"]["model"] == "qwen3.8-omni-flash-realtime"
    assert DEFAULT_PROVIDER_META["qwen"]["voice"] == "Tina"

    st = AppState(allow_speak=True)
    p = QwenRealtimeProvider("sk-qwen", DEFAULT_PROVIDER_META["qwen"], st)
    upd = p._build_init_session_update("你是阿明")
    sess = upd["session"]
    assert upd.get("event_id")
    assert sess["input_audio_format"] == "pcm"
    assert sess["output_audio_format"] == "pcm"
    assert sess["voice"] == "Tina"
    assert sess["input_audio_transcription"] == {"model": "qwen3-asr-flash-realtime"}
    assert sess["turn_detection"]["type"] == "server_vad"

    class FakeWs:
        def __init__(self):
            self.sent: list[dict] = []

        async def send(self, data: str):
            self.sent.append(json.loads(data))

    async def run():
        ws = FakeWs()
        p._system_prompt = "当前硬性状态：允许发言=是。说话。"
        await p._apply_speak_gate(ws, False)
        assert ws.sent[0]["type"] == "session.update"
        # v1.6/v2.1: always keep modalities/voice/server_vad intact mid-session
        assert ws.sent[0]["session"]["modalities"] == ["text", "audio"]
        assert ws.sent[0]["session"]["voice"] == "Tina"
        assert ws.sent[0]["session"]["turn_detection"]["type"] == "server_vad"
        assert any(m["type"] == "response.cancel" for m in ws.sent)
        assert any(m["type"] == "input_audio_buffer.clear" for m in ws.sent)

        # Silence tail emitted after speech when VAD returns None
        st.set_allow_speak(True)
        ws2 = FakeWs()
        p._response_active = False
        p._last_ai_audio_ts = 0.0
        idx = {"i": 0}
        pcm = b"\x01\x00" * 1600

        async def get_audio():
            i = idx["i"]
            idx["i"] += 1
            return pcm if i == 0 else None

        await p._send(ws2, get_audio, lambda: idx["i"] >= 4)
        appends = [m for m in ws2.sent if m["type"] == "input_audio_buffer.append"]
        assert len(appends) >= 3, f"expected trailing silence tail frames, got {len(appends)}"

    asyncio.run(run())


def test_doubao_seedrealtime_driver():
    assert DEFAULT_PROVIDER_META["doubao"]["ws_url"] == "wss://openspeech.bytedance.com/api/v3/realtime"

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "doubao"
    cfg.volc_api_key = "volc-test-key"
    st = AppState(allow_speak=True)
    p = create_realtime_provider(cfg, st)
    assert isinstance(p, DoubaoSeedRealtimeProvider)
    hdrs = p.build_headers()
    assert hdrs["X-Api-Key"] == "volc-test-key"
    assert "X-Api-Connect-Id" in hdrs and len(hdrs["X-Api-Connect-Id"]) >= 32
    assert "Authorization" not in hdrs
    assert "X-Api-Resource-Id" not in hdrs  # only added for legacy /realtime/dialogue

    # Mocked /api/v3/realtime WS session using standard JSON "type" events
    class _FakeDoubaoWs:
        def __init__(self):
            self.sent: list[dict] = []
            self._msgs = [
                json.dumps({"type": "session.created"}),
                json.dumps({"type": "conversation.item.input_audio_transcription.completed", "transcript": "你好豆包"}),
                b"\x01\x02" * 40,
                json.dumps({"type": "response.output_audio_transcript.delta", "delta": "你好！"}),
                json.dumps({"type": "response.done"}),
            ]
            self._i = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, data: str):
            self.sent.append(json.loads(data))

        async def recv(self):
            return await self.__anext__()

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._i >= len(self._msgs):
                raise StopAsyncIteration
            v = self._msgs[self._i]
            self._i += 1
            return v

    fws = _FakeDoubaoWs()
    in_tx: list[str] = []
    out_tx: list[str] = []
    out_pcm: list[bytes] = []
    stop_flag = {"v": False}

    async def get_chunk():
        await asyncio.sleep(0.01)
        if len(out_tx) >= 1:
            stop_flag["v"] = True
        return None

    async def on_audio(b: bytes):
        out_pcm.append(b)

    async def run():
        with patch("app.providers.doubao_realtime.websockets.connect", return_value=fws) as mock_conn:
            await p.run_session(
                system_prompt="你是阿明",
                get_audio_chunk=get_chunk,
                on_audio_output=on_audio,
                on_input_transcript=lambda t, d: in_tx.append(t) if d else None,
                on_output_transcript=lambda t, d, _s: out_tx.append(t) if d else None,
                should_stop=lambda: stop_flag["v"],
            )
            called_url = mock_conn.call_args[0][0]
            assert called_url == "wss://openspeech.bytedance.com/api/v3/realtime"
            assert "?model=" not in called_url

    asyncio.run(run())
    assert in_tx == ["你好豆包"], in_tx
    assert out_tx == ["你好！"], out_tx
    assert len(out_pcm) == 1
    assert fws.sent[0]["type"] == "session.create"
    assert "event_type" not in fws.sent[0]
    assert any(m.get("type") == "session.close" for m in fws.sent)


def test_ui_dynamic_tips_and_readme_official_guide():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "3 大模型平台官方接入指南" in readme
    for kw in (
        "gemini-live-1",
        "qwen3.8-omni-flash-realtime",
        "wss://openspeech.bytedance.com/api/v3/realtime",
    ):
        assert kw in readme, f"README missing official info: {kw}"

    assert set(PROVIDER_TIPS.keys()) == {"gemini", "qwen", "doubao"}
    for prov_key, _lbl in PROVIDER_CHOICES:
        assert prov_key in PROVIDER_TIPS and tip_for_provider(prov_key)

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    res: dict[str, object] = {}

    def inspect_and_close(self):
        self.update_idletasks()
        self.update()
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        prov_combo = None
        btn_stats: dict[str, tuple[int, int, int]] = {}
        root_w = self.winfo_width()
        for w in walk(self):
            if w.winfo_class() == "TCombobox":
                vals = w.cget("values")
                if isinstance(vals, (list, tuple)) and len(vals) == 3 and any("Gemini" in str(v) for v in vals):
                    prov_combo = w
            elif w.winfo_class() == "TButton" and w.winfo_ismapped():
                txt = str(w.cget("text"))
                if txt:
                    aw = w.winfo_width()
                    rw = w.winfo_reqwidth()
                    right = (w.winfo_rootx() - self.winfo_rootx()) + aw
                    btn_stats[txt] = (aw, rw, right)

        assert prov_combo is not None
        p2l = {v: l for v, l in PROVIDER_CHOICES}

        def all_lbls():
            out = []
            for w in walk(self):
                if w.winfo_class() == "Label":
                    tv = str(w.cget("textvariable"))
                    if tv:
                        out.append(str(self.getvar(tv)))
            return out

        prov_combo.set(p2l["doubao"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["doubao_tip_ok"] = any("X-Api-Key" in t for t in all_lbls())

        prov_combo.set(p2l["qwen"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["qwen_tip_ok"] = any("DASHSCOPE_API_KEY" in t for t in all_lbls())

        res["btn_stats"] = btn_stats
        res["root_w"] = root_w
        self.destroy()

    tk.Tk.mainloop = inspect_and_close
    try:
        win.run_ui(
            state,
            ctrl,
            on_start=lambda: None,
            on_stop=lambda: None,
            on_summary=lambda: {},
            on_saved=lambda *a, **k: None,
            on_next=lambda: {},
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    assert res["doubao_tip_ok"] is True
    assert res["qwen_tip_ok"] is True
    root_w = int(res["root_w"])
    for label, (aw, rw, right) in dict(res["btn_stats"]).items():
        if label in ("联网测试并保存", "仅保存", "历史会议", "会议背景/术语", "三方互听说明", "▶ 开始会议", "■ 结束会议并总结"):
            assert aw >= rw - 2, f"truncated {label}: {aw} < {rw}"
            assert right <= root_w + 2, f"overflow {label}: {right} > {root_w}"


if __name__ == "__main__":
    test_qwen_v14_handshake_format_and_no_mid_session_vad_change()
    test_doubao_seedrealtime_driver()
    test_ui_dynamic_tips_and_readme_official_guide()
    print("test_v14_improvements: PASS")
