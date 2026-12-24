from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.speaker_count as sc
import app.ui.window as win
from app.api_errors import classify, is_permanent
from app.api_tester import _test_doubao
from app.audio.engine import WindowsAudioEngine
from app.config import DEFAULT_PROVIDER_META, PROVIDER_CHOICES, load_config
from app.meeting import MeetingController
from app.post_analysis import PeriodicAnalyzer
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.qwen_realtime import QwenRealtimeProvider, _QwenCueSession
from app.state import AppState, MeetingStatus


def test_windows_audio_engine_safe_close_and_idempotency():
    class _FakeStream:
        def __init__(self):
            self.stopped = 0
            self.closed = 0
            self.writes = 0

        def stop_stream(self):
            self.stopped += 1

        def close(self):
            self.closed += 1

        def write(self, _data):
            self.writes += 1

    class _FakePA:
        def __init__(self):
            self.terminated = 0

        def terminate(self):
            self.terminated += 1

    # 1. When a reader thread is still alive, close() MUST NOT close input stream or call pa.terminate()
    eng = WindowsAudioEngine.__new__(WindowsAudioEngine)
    eng._stop = threading.Event()
    eng._play_lock = threading.Lock()
    eng._close_lock = threading.Lock()
    eng._closed = False
    eng._play_rms = 0.0
    eng._loop_gate_until = 0.0
    eng._out_rate = 24000
    eng._out_channels = 1
    eng.ai_output_gain = 1.0
    eng.frame_ms = 100
    eng._out_stream = _FakeStream()
    eng._meeting_out_stream = None
    mic_s = _FakeStream()
    loop_s = _FakeStream()
    pa = _FakePA()
    eng._mic_stream = mic_s
    eng._loop_stream = loop_s
    eng._pa = pa

    release = threading.Event()

    def _stuck_reader():
        release.wait(timeout=10.0)

    t_stuck = threading.Thread(target=_stuck_reader, daemon=True)
    t_stuck.start()
    eng._threads = [t_stuck]

    out_ref = eng._out_stream
    # Speed up test by patching join timeout via monkeypatch? No, just verify with short thread lifetime or check after 3s
    orig_join = threading.Thread.join
    def _fast_join(self, timeout=None):
        return orig_join(self, timeout=0.05)

    with patch.object(threading.Thread, "join", _fast_join):
        eng.close()
        eng.close()  # idempotent second call

    assert out_ref.closed == 1
    assert mic_s.stopped == 1
    assert mic_s.closed == 0, "must NOT close input stream while reader thread is still alive"
    assert loop_s.closed == 0, "must NOT close loopback stream while reader thread is still alive"
    assert pa.terminated == 0, "must NOT call pa.terminate() while reader thread is still alive"

    # Calling play_pcm24k after close must be a safe no-op
    eng.play_pcm24k(b"\x01\x00" * 480)
    assert out_ref.writes == 0

    release.set()
    t_stuck.join(timeout=2.0)

    # 2. When threads exit cleanly, close() MUST close input streams and call pa.terminate() exactly once
    eng2 = WindowsAudioEngine.__new__(WindowsAudioEngine)
    eng2._stop = threading.Event()
    eng2._play_lock = threading.Lock()
    eng2._close_lock = threading.Lock()
    eng2._closed = False
    eng2._out_stream = _FakeStream()
    eng2._meeting_out_stream = None
    mic2 = _FakeStream()
    loop2 = _FakeStream()
    pa2 = _FakePA()
    eng2._mic_stream = mic2
    eng2._loop_stream = loop2
    eng2._pa = pa2

    t_ok = threading.Thread(target=lambda: eng2._stop.wait(timeout=2.0), daemon=True)
    t_ok.start()
    eng2._threads = [t_ok]

    eng2.close()
    eng2.close()
    assert mic2.closed == 1 and loop2.closed == 1 and pa2.terminated == 1


def test_speaker_lock_periodic_analyzer_join_and_controller_close():
    assert hasattr(sc, "_EXTRACTOR_LOCK")

    done = threading.Event()
    pa = PeriodicAnalyzer(lambda: None, AppState(), "wasapi_mix", "阿明", interval_sec=60.0)
    pa.start()
    assert pa._thread is not None and pa._thread.is_alive()
    t_ref = pa._thread
    pa.stop()
    assert not t_ref.is_alive(), "PeriodicAnalyzer.stop() must join its worker thread"

    # MeetingController._close_audio() must be idempotent
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState()
    ctrl = MeetingController(cfg, st)

    class _FakeEng:
        def __init__(self):
            self.n = 0

        def close(self):
            self.n += 1

    fe = _FakeEng()
    ctrl.audio = fe  # type: ignore[assignment]
    ctrl._close_audio()
    ctrl._close_audio()
    assert fe.n == 1 and ctrl.audio is None
    assert hasattr(ctrl, "_stop_lock") and hasattr(ctrl, "_analysis_lock")

    # Interruptible reconnect sleep exits promptly when stop_meeting is called
    cfg.gemini_api_key = "fake"
    cfg.audio["capture_mode"] = "mock"
    cfg.reconnect["enabled"] = True
    cfg.reconnect["initial_delay_sec"] = 10.0
    cfg.reconnect["max_delay_sec"] = 15.0

    class _FailOnce:
        name = "gemini"
        display_name = "Google Gemini Live"

        async def run_session(self, **_k):
            raise RuntimeError("transient server timeout")

    with patch("app.meeting.create_realtime_provider", return_value=_FailOnce()):
        ctrl.start_meeting()
        time.sleep(0.25)
        t0 = time.monotonic()
        ctrl.stop_meeting()
        elapsed = time.monotonic() - t0
    assert elapsed < 2.0, f"stop_meeting blocked on reconnect sleep: {elapsed:.2f}s"
    done.set()


def test_ui_v16_no_next_btn_locked_settings_and_sticky_api():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "gemini"
    cfg.gemini_api_key = "saved-gemini-key"
    cfg.volc_api_key = "saved-doubao-key"
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    saved_calls: list[tuple] = []
    started_with: list[str] = []

    orig_mainloop = tk.Tk.mainloop
    results: dict = {}

    def inspect_and_close(self):
        self.update_idletasks()
        self.update()
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        buttons = {str(w.cget("text")): w for w in walk(self) if w.winfo_class() == "TButton" and str(w.cget("text"))}
        results["has_next_btn"] = "＋ 开启下一场会议" in buttons

        # 1. Expand settings while idle, peek at doubao WITHOUT clicking Save, then click ▶ 开始会议 -> sticky gemini!
        buttons["展开设置"].invoke()
        self.update_idletasks()
        prov_combo = next(
            w for w in walk(self)
            if w.winfo_class() == "TCombobox"
            and len(w.cget("values")) == 3
            and any("Gemini" in str(v) for v in w.cget("values"))
        )
        p2l = {v: l for v, l in PROVIDER_CHOICES}
        prov_combo.set(p2l["doubao"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        buttons["▶ 开始会议"].invoke()
        time.sleep(0.12)
        self.update()
        results["prov_after_start"] = cfg.provider
        results["saved_calls_count"] = len(saved_calls)

        # 2. Switch meeting_status to RUNNING and verify lock notice + disabled controls in card 1
        state.set_meeting_status(MeetingStatus.RUNNING)
        # Allow refresh() timer to run
        for _ in range(4):
            time.sleep(0.06)
            self.update()

        lbl_texts = []
        for w in walk(self):
            if w.winfo_class() == "Label":
                tv = str(w.cget("textvariable"))
                txt = str(self.getvar(tv)) if tv else str(w.cget("text"))
                if txt:
                    lbl_texts.append((txt, w.winfo_ismapped()))
        results["lock_notice_visible"] = any("已锁定模型、API Key" in t and mapped for t, mapped in lbl_texts)
        results["prov_combo_state_running"] = str(prov_combo.cget("state"))
        results["api_test_state_running"] = str(buttons["联网测试并保存"].cget("state"))
        results["key_confirm_state_running"] = str(buttons["仅保存"].cget("state"))
        results["test_both_state_running"] = str(buttons["一键测试麦克风和扬声器"].cget("state"))

        # Back to idle -> unlocked
        state.set_meeting_status(MeetingStatus.IDLE)
        for _ in range(4):
            time.sleep(0.06)
            self.update()
        results["prov_combo_state_idle"] = str(prov_combo.cget("state"))
        results["api_test_state_idle"] = str(buttons["联网测试并保存"].cget("state"))

        self.destroy()

    tk.Tk.mainloop = inspect_and_close
    try:
        with patch("app.ui.window.list_windows_input_devices", return_value=[]), patch(
            "app.ui.window.list_windows_output_devices", return_value=[]
        ):
            win.run_ui(
                state,
                ctrl,
                on_start=lambda: started_with.append(cfg.provider),
                on_stop=lambda: None,
                on_summary=lambda: {},
                on_saved=lambda *a, **k: saved_calls.append((a, k)),
                auto_start=False,
            )
    finally:
        tk.Tk.mainloop = orig_mainloop

    assert results["has_next_btn"] is False, "＋ 开启下一场会议 button must be removed"
    assert results["saved_calls_count"] == 0, "peeking at dropdown without Save must NOT overwrite saved API"
    assert started_with == ["gemini"] and results["prov_after_start"] == "gemini", started_with
    assert results["lock_notice_visible"] is True
    assert results["prov_combo_state_running"] == "disabled"
    assert results["api_test_state_running"] == "disabled"
    assert results["key_confirm_state_running"] == "disabled"
    assert results["test_both_state_running"] == "disabled"
    assert results["prov_combo_state_idle"] == "readonly"
    assert results["api_test_state_idle"] == "normal"


def test_doubao_v16_model_format_error_and_delayed_tester():
    assert DEFAULT_PROVIDER_META["doubao"]["model"] == "1.3.0.0"

    st = AppState(allow_speak=False)
    p = DoubaoSeedRealtimeProvider("volc-key", DEFAULT_PROVIDER_META["doubao"], st)
    ev = p._build_session_create_event("你是阿明")
    assert ev["session"]["model"] == "1.3.0.0"
    assert ev["session"]["audio"]["input"]["format"] == {"type": "pcm", "rate": 16000}
    assert ev["session"]["audio"]["output"]["format"] == {"type": "pcm_s16le", "rate": 24000}
    assert ev["session"]["audio"]["output"]["voice"] == "zh_male_yunzhou_jupiter_bigtts"

    # IllegalModel must be classified as permanent model_not_found
    err = RuntimeError(
        '{"type": "Internal Server Error", "code": "55000000", '
        '"message": "NeedUpstreamToReconnect [VS2TDuplex] stream err is:omni error: codes=40000000, desc=ClientError:IllegalModel:"}'
    )
    cause, _status, _raw = classify(err)
    assert cause == "model_not_found" and is_permanent(err), cause

    # _test_doubao must catch an asynchronous IllegalModel error arriving right after session.created
    class _DelayedErrWs:
        def __init__(self):
            self._msgs = [
                json.dumps({"type": "session.created"}),
                json.dumps({
                    "type": "Internal Server Error",
                    "code": "55000000",
                    "message": "ClientError:IllegalModel:",
                }),
            ]
            self._i = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, _data):
            pass

        async def recv(self):
            if self._i >= len(self._msgs):
                await asyncio.sleep(2.0)
            v = self._msgs[self._i]
            self._i += 1
            return v

    async def run():
        with patch("websockets.connect", return_value=_DelayedErrWs()):
            try:
                await _test_doubao("wss://openspeech.bytedance.com/api/v3/realtime", "bad-model", "k")
                raise AssertionError("expected IllegalModel to be caught after session.created")
            except Exception as exc:
                assert "IllegalModel" in str(exc)

    asyncio.run(run())


def test_qwen_v16_transcription_full_update_delta_and_watchdog():
    st = AppState(allow_speak=True)
    p = QwenRealtimeProvider("sk-qwen", DEFAULT_PROVIDER_META["qwen"], st)
    upd = p._build_init_session_update("你是阿明")
    assert upd["session"]["input_audio_transcription"] == {"model": "qwen3-asr-flash-realtime"}

    # 所有型号统一使用当前在线转写模型 qwen3-asr-flash-realtime（gummy 已下线）
    cfg38 = dict(DEFAULT_PROVIDER_META["qwen"])
    cfg38["model"] = "qwen3.8-omni-flash-realtime"
    p38 = QwenRealtimeProvider("sk-qwen", cfg38, st)
    assert p38._build_init_session_update("你是阿明")["session"]["input_audio_transcription"] == {
        "model": "qwen3-asr-flash-realtime"
    }

    class FakeWs:
        def __init__(self):
            self.sent: list[dict] = []

        async def send(self, data: str):
            self.sent.append(json.loads(data))

    class RecvWs(FakeWs):
        def __aiter__(self):
            self._msgs = [
                json.dumps({"type": "conversation.item.input_audio_transcription.delta", "delta": "阿明"}),
                json.dumps({"type": "conversation.item.input_audio_transcription.delta", "delta": "阿明你好"}),
                json.dumps({"type": "conversation.item.input_audio_transcription.completed"}),
                json.dumps({"type": "response.output_text.delta", "delta": "在的！"}),
                json.dumps({"type": "response.output_text.done"}),
                json.dumps({"type": "response.done"}),
            ]
            self._i = 0
            return self

        async def __anext__(self):
            if self._i >= len(self._msgs):
                raise StopAsyncIteration
            v = self._msgs[self._i]
            self._i += 1
            return v

    async def run():
        in_done: list[str] = []
        out_done: list[str] = []
        rws = RecvWs()
        await p._recv(
            rws,
            lambda _b: asyncio.sleep(0),
            lambda t, d: in_done.append(t) if d else None,
            lambda t, d, _s: out_done.append(t) if d else None,
            lambda: False,
        )
        assert in_done == ["阿明阿明你好"], in_done
        assert out_done == ["在的！"], out_done

        # _QwenCueSession sends FULL session.update + clean response.create
        ws_cue = FakeWs()
        p._system_prompt = "你是阿明。当前硬性状态：允许发言=是。"
        p._response_active = False
        cue = _QwenCueSession(p, ws_cue)
        await cue.send_text_cue("请立刻接话", request_response=True)
        assert ws_cue.sent[0]["type"] == "session.update"
        assert ws_cue.sent[0]["session"]["modalities"] == ["text", "audio"]
        assert "请立刻接话" in ws_cue.sent[0]["session"]["instructions"]
        assert ws_cue.sent[1]["type"] == "response.create"
        assert ws_cue.sent[1].get("event_id")

        # 12s watchdog resets stuck _response_active so mic audio resumes flowing
        ws_wd = FakeWs()
        p._response_active = True
        p._response_started_ts = 100.0
        p._last_ai_audio_ts = 0.0
        idx = {"i": 0}

        class _FakeTime:
            @staticmethod
            def monotonic():
                return 115.0

        async def get_pcm():
            idx["i"] += 1
            return b"\x02\x00" * 1600

        with patch("app.providers.qwen_realtime.time", _FakeTime):
            await p._send(ws_wd, get_pcm, lambda: idx["i"] >= 2)
        assert p.is_response_active is False
        assert any(m["type"] == "input_audio_buffer.append" for m in ws_wd.sent)

    asyncio.run(run())


if __name__ == "__main__":
    test_windows_audio_engine_safe_close_and_idempotency()
    test_speaker_lock_periodic_analyzer_join_and_controller_close()
    test_ui_v16_no_next_btn_locked_settings_and_sticky_api()
    test_doubao_v16_model_format_error_and_delayed_tester()
    test_qwen_v16_transcription_full_update_delta_and_watchdog()
    print("test_v16_improvements: PASS")
