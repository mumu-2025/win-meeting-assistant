from __future__ import annotations

import asyncio
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_tester import test_provider_connection
from app.config import load_config
from app.meeting import MeetingController, detect_voice_command
from app.providers.gemini_live import GeminiLiveProvider
from app.speaker_count import OnlineSpeakerTracker
from app.state import AppState
import app.ui.window as win


def test_gemini_recv_async_generator_regression():
    """Regression test: session.receive() in google-genai is an async generator, NOT a coroutine."""
    class FakeSession:
        def __init__(self):
            self._emitted = False

        async def receive(self):
            if self._emitted:
                await asyncio.sleep(0.05)
                return
            self._emitted = True
            # First yield: input transcription chunk + model audio + output transcription
            yield SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=SimpleNamespace(text="阿明阿明，你听得到吗？", finished=True),
                    output_transcription=SimpleNamespace(text="我听到了，请继续说。", finished=False),
                    turn_complete=False,
                ),
                data=b"\x01\x00" * 100,
            )
            yield SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=None,
                    turn_complete=True,
                ),
                data=None,
            )

        async def send_realtime_input(self, **kwargs):
            raise AssertionError(f"Should not send activity_start/end during mute: {kwargs}")

    async def run():
        st = AppState(allow_speak=True)
        # Bypass real genai.Client creation
        p = GeminiLiveProvider.__new__(GeminiLiveProvider)
        p.state = st
        p._input_buf = []
        p._output_buf = []

        audio_out: list[bytes] = []
        in_tx: list[tuple[str, bool]] = []
        out_tx: list[tuple[str, bool, bool]] = []
        stop_flag = {"v": False}

        async def on_audio(data: bytes):
            audio_out.append(data)

        def on_in(text: str, done: bool):
            in_tx.append((text, done))

        def on_out(text: str, done: bool, sup: bool):
            out_tx.append((text, done, sup))
            if done:
                stop_flag["v"] = True

        await p._recv(FakeSession(), on_audio, on_in, on_out, lambda: stop_flag["v"])
        assert len(audio_out) == 1 and len(audio_out[0]) == 200
        assert any(done and "阿明阿明" in t for t, done in in_tx), in_tx
        assert any(done and "我听到了" in t and not sup for t, done, sup in out_tx), out_tx

        # Muted mode (v2.4.1): audio dropped, NO output transcript emitted, input transcription still recorded
        st.set_allow_speak(False)
        audio_out.clear()
        in_tx.clear()
        out_tx.clear()
        stop_flag["v"] = False

        def on_in_muted(text: str, done: bool):
            in_tx.append((text, done))
            if done:
                stop_flag["v"] = True

        await p._recv(FakeSession(), on_audio, on_in_muted, on_out, lambda: stop_flag["v"])
        assert audio_out == [], "audio should be dropped when muted"
        assert out_tx == [], f"v2.4.1 muted mode must not emit output transcript: {out_tx}"
        assert any(done and "阿明阿明" in t for t, done in in_tx), in_tx

    asyncio.run(run())


def test_voice_commands_and_hard_mute():
    assert detect_voice_command("阿明阿明，帮我总结下") == "wake"
    assert detect_voice_command("啊明，啊明") == "wake"
    assert detect_voice_command("阿明你暂停发言。") == "pause"
    assert detect_voice_command("阿明暂停发言") == "pause"
    assert detect_voice_command("阿明阿明你暂停发言") == "pause"  # pause takes priority
    assert detect_voice_command("今天天气不错") is None

    st = AppState(allow_speak=False)
    st.set_hard_muted(True)
    res_blocked = st.wake_assistant()
    assert res_blocked["woken"] is False
    assert st.allow_speak is False

    st.set_hard_muted(False)
    assert st.allow_speak is False
    res_ok = st.wake_assistant("听到「阿明阿明」，已唤醒")
    assert res_ok["woken"] is True
    assert st.allow_speak is True
    assert st.consume_nudge() is True

    st.pause_assistant("收到「阿明你暂停发言」")
    assert st.allow_speak is False
    assert st.hard_muted is False


def test_format_transcript_line():
    assert win.format_transcript_line("00:12", "说话人1", "大家好") == "【00:12】，说话人1：大家好"
    assert win.format_transcript_line("00:18", "说话人2", "我同意") == "【00:18】，说话人2：我同意"
    assert win.format_transcript_line("00:25", "阿明", "我补充一点") == "【00:25】，阿明：我补充一点"


def test_online_speaker_tracker_basic():
    tracker = OnlineSpeakerTracker()
    short = np.zeros(1600, dtype=np.int16).tobytes()
    lb1, i1 = tracker.identify(short, 16000, "local")
    lb2, i2 = tracker.identify(short, 16000, "remote")
    assert lb1 == "说话人1" and i1 == 1
    assert lb2 == "说话人2" and i2 == 2
    tracker.reset()
    lb3, i3 = tracker.identify(short, 16000, "local")
    assert lb3 == "说话人1" and i3 == 1


def test_api_tester_empty_key():
    cfg = load_config(ROOT / "config.example.yaml")
    ok, msg = test_provider_connection(cfg, "gemini", "")
    assert ok is False and "API Key" in msg


def test_ui_v06_order_and_widgets():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    positions: dict[str, int] = {}
    widgets: set[str] = set()

    def inspect_and_close(self):
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for w in walk(self):
            cls = w.winfo_class()
            if cls in ("Label", "TLabel", "Button", "TButton", "Checkbutton", "TCheckbutton"):
                try:
                    txt = str(w.cget("text"))
                except Exception:
                    continue
                if txt:
                    widgets.add(txt)
                    if txt in ("1. 模型与密钥", "2. 会议控制", "3. 阿明发言控制", "4. 最近发言"):
                        positions[txt] = w.winfo_rooty() - self.winfo_rooty()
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

    for section in ("1. 模型与密钥", "2. 会议控制", "3. 阿明发言控制", "4. 最近发言"):
        assert section in positions, f"missing section: {section}"
    assert (
        positions["1. 模型与密钥"]
        < positions["2. 会议控制"]
        < positions["3. 阿明发言控制"]
        < positions["4. 最近发言"]
    ), positions
    for needed in ("联网测试并保存", "仅保存", "▶ 开始会议", "■ 结束会议并总结", "阿明禁言", "一键测试麦克风和扬声器"):
        assert needed in widgets, f"missing widget: {needed}"


if __name__ == "__main__":
    test_gemini_recv_async_generator_regression()
    test_voice_commands_and_hard_mute()
    test_format_transcript_line()
    test_online_speaker_tracker_basic()
    test_api_tester_empty_key()
    test_ui_v06_order_and_widgets()
    print("test_v06_improvements: PASS")
