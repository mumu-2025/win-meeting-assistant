from __future__ import annotations

import asyncio
import base64
import json
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.engine import MockAudioEngine, WindowsAudioEngine
from app.config import DEFAULT_PROVIDER_META, load_config
from app.context_parser import (
    append_file_to_background,
    format_file_block,
    remove_file_from_background,
)
from app.meeting import MeetingController
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.gemini_live import GeminiLiveProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState
import app.ui.window as win


class _FakeWs:
    def __init__(self, msgs: list | None = None):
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


def test_nonblocking_audio_queue_and_stop_playback():
    # MockAudioEngine stop_playback clears playing state
    mock_eng = MockAudioEngine()
    mock_eng.play_pcm24k(b"\x01\x00" * 24000)  # 1s
    assert mock_eng.is_playing is True
    mock_eng.stop_playback()
    assert mock_eng.is_playing is False

    # WindowsAudioEngine non-blocking enqueue + generation-based instant discard
    class _SlowOut:
        def __init__(self):
            self.writes: list[bytes] = []

        def write(self, data: bytes):
            self.writes.append(data)

    eng = WindowsAudioEngine.__new__(WindowsAudioEngine)
    eng._play_q = queue.Queue(maxsize=100)
    eng._bridge_ai_q = queue.Queue(maxsize=20)
    eng._play_gen = 0
    eng._writing_audio = False
    eng._play_lock = threading.Lock()
    eng._stop = threading.Event()
    eng._closed = False
    eng._out_stream = _SlowOut()
    eng._meeting_out_stream = None
    eng._out_rate = 24000
    eng._out_channels = 1
    eng.ai_output_gain = 1.0
    eng.frame_ms = 100
    eng._play_rms = 0.0
    eng._loop_gate_until = 0.0

    eng.play_pcm24k(b"\x02\x00" * 2400)
    assert eng.is_playing is True
    assert not eng._play_q.empty()
    eng.stop_playback()
    assert eng._play_q.empty()
    assert eng.is_playing is False
    assert eng._play_gen == 1


def test_doubao_and_qwen_single_response_lock_and_muted_recording():
    pcm_a = base64.b64encode(b"\x01\x00" * 160).decode("ascii")
    pcm_b = base64.b64encode(b"\x02\x00" * 160).decode("ascii")
    pcm_stale = base64.b64encode(b"\x09\x00" * 160).decode("ascii")

    for cls, key_name, meta_key in (
        (DoubaoSeedRealtimeProvider, "volc", "doubao"),
        (QwenRealtimeProvider, "qwen", "qwen"),
    ):
        st = AppState(allow_speak=True)
        prov = cls(key_name, DEFAULT_PROVIDER_META[meta_key], st)
        stopped = {"n": 0}
        prov._stop_playback = lambda: stopped.__setitem__("n", stopped["n"] + 1)

        # 1. Single-response lock: r2 supersedes r1, stale audio from r1 is dropped
        msgs = [
            json.dumps({"type": "response.created", "response_id": "r1"}),
            json.dumps({"type": "response.output_audio.delta", "response_id": "r1", "delta": pcm_a}),
            json.dumps({"type": "response.created", "response_id": "r2"}),
            json.dumps({"type": "response.output_audio.delta", "response_id": "r1", "delta": pcm_stale}),
            json.dumps({"type": "response.output_audio.delta", "response_id": "r2", "delta": pcm_b}),
            json.dumps({"type": "response.done", "response_id": "r1"}),  # stale done must NOT clear r2!
        ]
        ws = _FakeWs(msgs)
        played: list[bytes] = []

        async def run_lock():
            await prov._recv(
                ws,
                lambda b: (played.append(b), asyncio.sleep(0))[1],
                lambda _t, _d: None,
                lambda _t, _d, _s: None,
                lambda: False,
            )

        asyncio.run(run_lock())
        assert played == [base64.b64decode(pcm_a), base64.b64decode(pcm_b)], f"{meta_key}: {len(played)}"
        assert stopped["n"] >= 1, f"{meta_key}: expected stop_playback when r2 superseded r1"
        assert prov.is_response_active is True, f"{meta_key}: stale r1 done must not clear active r2"

        # 2. When allow_speak=False, _send MUST keep forwarding audio even if _response_active=True
        st.set_allow_speak(False)
        prov._response_active = True
        prov._response_started_ts = time.monotonic()
        prov._last_ai_audio_ts = time.monotonic()
        ws2 = _FakeWs()
        idx = {"i": 0}

        async def get_pcm():
            idx["i"] += 1
            return b"\x03\x00" * 1600

        asyncio.run(prov._send(ws2, get_pcm, lambda: idx["i"] >= 2))
        assert any(m.get("type") == "input_audio_buffer.append" for m in ws2.sent), (
            f"{meta_key}: muted mode MUST still send audio for transcript recording!"
        )

    # 3. Gemini: interrupted=True MUST NOT drop input_transcription in the same frame!
    st_g = AppState(allow_speak=False)
    gm = GeminiLiveProvider.__new__(GeminiLiveProvider)
    gm.state = st_g
    gm._input_buf = []
    gm._output_buf = ["old partial"]
    gm._response_active = True
    gm._response_started_ts = time.monotonic()
    gm._last_ai_audio_ts = time.monotonic()
    gm._audio_is_playing = lambda: False
    stopped_g = {"n": 0}
    gm._stop_playback = lambda: stopped_g.__setitem__("n", stopped_g["n"] + 1)

    class _FakeGemSess:
        async def receive(self):
            yield SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=True,
                    input_transcription=SimpleNamespace(text="王总说下周评审", finished=True),
                    output_transcription=None,
                    turn_complete=False,
                ),
                data=b"\x01\x00" * 100,
            )

    in_records: list[str] = []

    async def run_gem():
        calls = {"n": 0}

        def stop_fn():
            calls["n"] += 1
            return calls["n"] > 2

        await gm._recv(
            _FakeGemSess(),
            lambda _b: asyncio.sleep(0),
            lambda t, d: in_records.append(t) if d else None,
            lambda _t, _d, _s: None,
            stop_fn,
        )

    asyncio.run(run_gem())
    assert in_records == ["王总说下周评审"], in_records
    assert stopped_g["n"] >= 1
    assert gm._response_active is False


def test_voice_wake_no_double_reply_and_sequential_question_queue():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    cues: list[tuple[str, bool]] = []

    class _FakeCueSess:
        async def send_text_cue(self, text: str, *, request_response: bool = False):
            cues.append((text, request_response))

    class _FakeLive:
        is_response_active = False

    ctrl._live = _FakeLive()
    sess = _FakeCueSess()

    # 1. Voice wake ("阿明阿明") MUST send request_response=False (no double AI voice!)
    st.wake_assistant("听到「阿明阿明」", source="voice")
    asyncio.run(ctrl._on_tick(sess))
    assert len(cues) == 1 and cues[0][1] is False, cues

    # 2. While AI is busy answering speaker1, speaker2's question is queued and sent ONLY after AI finishes
    cues.clear()
    ctrl._live.is_response_active = True
    ctrl._pending_questions.append(("说话人2", "那成本预算怎么控制？"))
    asyncio.run(ctrl._on_tick(sess))
    assert not cues, "must NOT send second question while AI is still busy"

    # Now AI finishes and has been idle >= 0.8s
    ctrl._live.is_response_active = False
    ctrl._last_ai_busy_ts = time.monotonic() - 1.0
    asyncio.run(ctrl._on_tick(sess))
    assert len(cues) == 1 and cues[0][1] is True, cues
    assert "说话人2" in cues[0][0] and "那成本预算怎么控制？" in cues[0][0]


def test_file_block_append_and_remove():
    a = "甲" * 4800
    b = "乙" * 4600
    bg = append_file_to_background("", "文件A.pdf", a)
    bg = append_file_to_background(bg, "文件B.pptx", b)
    assert len(bg) > 9000
    assert "文件A.pdf" in bg and "文件B.pptx" in bg

    # Delete 文件A.pdf -> 文件B.pptx stays completely intact and char count drops cleanly
    bg_after = remove_file_from_background(bg, "文件A.pdf")
    assert "甲甲甲" not in bg_after
    assert "文件A.pdf" not in bg_after
    assert b in bg_after and "文件B.pptx" in bg_after
    assert len(bg_after) < 5000


def test_context_dialog_large_dynamic_wrap_and_per_file_delete():
    cfg = load_config(ROOT / "config.example.yaml")
    txt_a = "内容A_" * 100
    txt_b = "内容B_" * 100
    bg_init = format_file_block("报告A.pdf", txt_a) + "\n\n" + format_file_block("演示B.pptx", txt_b)
    cfg.context = {
        "topic": "测试多文件",
        "glossary": "KPI",
        "background": bg_init,
        "files": [
            {"name": "报告A.pdf", "format": ".pdf", "chars": len(txt_a), "meta": "gemini", "text": txt_a},
            {"name": "演示B.pptx", "format": ".pptx", "chars": len(txt_b), "meta": "qwen", "text": txt_b},
        ],
    }
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    res: dict[str, object] = {}

    def inspect_and_close(self):
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        ctx_btn = next(
            w for w in walk(self)
            if w.winfo_class() == "TButton" and "会议背景/术语" in str(w.cget("text"))
        )
        ctx_btn.invoke()
        self.update_idletasks()
        self.update()

        dlg = next(w for w in self.winfo_children() if isinstance(w, tk.Toplevel))
        res["init_w"] = dlg.winfo_width()
        res["init_h"] = dlg.winfo_height()

        def get_wraps():
            out = {}
            for w in walk(dlg):
                if w.winfo_class() == "Label":
                    t = str(w.cget("text"))
                    if t.startswith("支持："):
                        out["support"] = int(w.cget("wraplength"))
                    elif t.startswith("旧格式声明："):
                        out["legacy"] = int(w.cget("wraplength"))
            return out

        w1 = get_wraps()
        # Test dynamic wrapping by shrinking to 780x600 then growing to 1240x820
        dlg.geometry("780x600")
        self.update_idletasks()
        self.update()
        dlg.event_generate("<Configure>")
        self.update()
        w_small = get_wraps()
        dlg.geometry("1240x820")
        self.update_idletasks()
        self.update()
        dlg.event_generate("<Configure>")
        self.update()
        w_large = get_wraps()
        res["wraps_init"] = w1
        res["wraps_small"] = w_small
        res["wraps_large"] = w_large

        # Find Delete buttons for the two imported files and click the first one ("报告A.pdf")
        del_btns = [w for w in walk(dlg) if w.winfo_class() == "TButton" and str(w.cget("text")) == "删除"]
        res["del_count_before"] = len(del_btns)
        del_btns[0].invoke()
        self.update_idletasks()
        self.update()

        del_btns_after = [w for w in walk(dlg) if w.winfo_class() == "TButton" and str(w.cget("text")) == "删除"]
        bg_widget = next(w for w in walk(dlg) if w.winfo_class() == "Text")
        res["del_count_after"] = len(del_btns_after)
        res["bg_after_delete"] = bg_widget.get("1.0", "end-1c")

        dlg.destroy()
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
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    assert int(res["init_w"]) >= 880 and int(res["init_h"]) >= 680, (res["init_w"], res["init_h"])
    ws, wl = dict(res["wraps_small"]), dict(res["wraps_large"])
    assert wl.get("support", 0) > ws.get("support", 0), (ws, wl)
    assert wl.get("legacy", 0) > ws.get("legacy", 0), (ws, wl)
    assert res["del_count_before"] == 2 and res["del_count_after"] == 1
    assert "内容A_" not in str(res["bg_after_delete"]) and "报告A.pdf" not in str(res["bg_after_delete"])
    assert "内容B_" in str(res["bg_after_delete"]) and "演示B.pptx" in str(res["bg_after_delete"])


if __name__ == "__main__":
    test_nonblocking_audio_queue_and_stop_playback()
    test_doubao_and_qwen_single_response_lock_and_muted_recording()
    test_voice_wake_no_double_reply_and_sequential_question_queue()
    test_file_block_append_and_remove()
    test_context_dialog_large_dynamic_wrap_and_per_file_delete()
    print("test_v23_v221_improvements: PASS")
