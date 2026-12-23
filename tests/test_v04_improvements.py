from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.engine import (
    MockAudioEngine,
    TARGET_IN_RATE,
    TARGET_OUT_RATE,
    float_to_pcm16,
    list_windows_input_devices,
    list_windows_output_devices,
)
from app.audio.vad import AdaptiveVad, rms_to_meter
from app.config import build_system_prompt, load_config, update_prompt_gate
from app.meeting import MeetingController
from app.providers.openai_realtime import OpenAICompatibleRealtimeProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState


def _pcm_const(amp: float, samples: int = 1600) -> bytes:
    return float_to_pcm16(np.full(samples, amp, dtype=np.float32))


def test_adaptive_vad_quiet_and_fan_noise():
    vad = AdaptiveVad(mode="auto", min_threshold=120.0, hangover_sec=1.0, preroll_frames=4)
    silence = _pcm_const(0.001)  # rms ~32
    quiet_speech = _pcm_const(0.006)  # rms ~196

    # Quiet room: quiet speech should pass (previously missed by fixed 350.0!)
    assert vad.process(silence, silence, silence, 1.0).audio_to_send is None
    r_sp = vad.process(quiet_speech, silence, quiet_speech, 1.1)
    assert r_sp.voiced is True
    assert r_sp.audio_to_send is not None and len(r_sp.audio_to_send) >= len(quiet_speech)

    # Hangover holds for 1.0s
    assert vad.process(silence, silence, silence, 1.6).audio_to_send is not None
    assert vad.process(silence, silence, silence, 2.2).audio_to_send is None

    # Steady loud fan noise (~260 RMS) should adapt floor upward so fan stops triggering
    vad_fan = AdaptiveVad(mode="auto", min_threshold=120.0, hangover_sec=1.0)
    fan = _pcm_const(0.008)  # rms ~262
    for i in range(80):
        vad_fan.process(fan, silence, fan, 10.0 + i * 0.1)
    assert vad_fan.mic.threshold > 300.0, f"expected adapted threshold > 300, got {vad_fan.mic.threshold}"

    # Real speech well above fan should still trigger
    loud_speech = _pcm_const(0.05)  # rms ~1638
    r_loud = vad_fan.process(loud_speech, silence, loud_speech, 20.0)
    assert r_loud.voiced is True

    # Meter mapping monotonic in [0, 1]
    assert rms_to_meter(0.0) == 0.0
    assert 0.0 < rms_to_meter(500.0) < rms_to_meter(5000.0) <= 1.0


def test_qwen_muted_commit_when_vad_returns_none():
    class FakeWs:
        def __init__(self):
            self.sent: list[dict] = []

        async def send(self, data: str) -> None:
            self.sent.append(json.loads(data))

    async def run():
        st = AppState(allow_speak=False)
        p = QwenRealtimeProvider("sk-test", {"vad_silence_ms": 800}, st)
        p._system_prompt = "当前硬性状态：允许发言=否。你必须完全静默。"
        ws = FakeWs()

        # Sequence: 1 voiced chunk -> then VAD returns None while wall clock passes > 0.4s
        speech = _pcm_const(0.05)
        seq = [speech, None]
        idx = {"i": 0}
        stop_flag = {"v": False}

        async def get_audio():
            i = idx["i"]
            idx["i"] += 1
            if i == 0:
                st.set_audio_levels(
                    mic_level=0.5, loop_level=0.0, vad_active=True, vad_voiced=True
                )
                return seq[0]
            if i == 1:
                st.set_audio_levels(
                    mic_level=0.0, loop_level=0.0, vad_active=False, vad_voiced=False
                )
                # Backdate _last_voice_ts so we don't wait 0.4s in test
                p._last_voice_ts = time.monotonic() - 0.5
                return None
            stop_flag["v"] = True
            return None

        await p._send(ws, get_audio, lambda: stop_flag["v"])
        types = [m.get("type") for m in ws.sent]
        assert "input_audio_buffer.append" in types, types
        assert "input_audio_buffer.commit" in types, types

        # Opening gate when speech was buffered should commit first and update instructions
        ws2 = FakeWs()
        p._speech_seen = True
        p._last_voice_ts = time.monotonic()
        await p._apply_speak_gate(ws2, True)
        assert ws2.sent[0]["type"] == "input_audio_buffer.commit"
        upd = ws2.sent[1]
        assert upd["type"] == "session.update"
        assert "允许发言=是" in upd["session"]["instructions"]

    asyncio.run(run())


def test_openai_apply_speak_gate_updates_instructions():
    class FakeWs:
        def __init__(self):
            self.sent: list[dict] = []

        async def send(self, data: str) -> None:
            self.sent.append(json.loads(data))

    async def run():
        st = AppState(allow_speak=False)
        p = OpenAICompatibleRealtimeProvider("sk-test", "wss://api.openai.com/v1/realtime", {}, st)
        p._system_prompt = "说明\n\n当前硬性状态：允许发言=否。你必须完全静默。"
        ws = FakeWs()
        await p._apply_speak_gate(ws, True)
        assert len(ws.sent) == 1
        sess = ws.sent[0]["session"]
        assert sess["audio"]["input"]["turn_detection"]["create_response"] is True
        assert "允许发言=是" in sess["instructions"]

        ws2 = FakeWs()
        await p._apply_speak_gate(ws2, False)
        assert ws2.sent[0]["session"]["audio"]["input"]["turn_detection"]["create_response"] is False
        assert "允许发言=否" in ws2.sent[0]["session"]["instructions"]
        assert ws2.sent[1]["type"] == "response.cancel"

    asyncio.run(run())


def test_gemini_send_text_cue_and_nudge():
    class FakeGeminiSession:
        def __init__(self):
            self.calls: list[tuple[str, bool]] = []

        async def send_client_content(self, *, turns=None, turn_complete=True):
            txt = turns.parts[0].text
            self.calls.append((txt, turn_complete))

    async def run():
        cfg = load_config(ROOT / "config.example.yaml")
        st = AppState(allow_speak=False)
        ctrl = MeetingController(cfg, st)
        sess = FakeGeminiSession()

        # request_speak_now sets allow_speak and marks nudge pending
        st.request_speak_now()
        assert st.allow_speak is True
        await ctrl._on_tick(sess)
        assert len(sess.calls) == 1
        assert sess.calls[0][1] is True
        assert "立刻" in sess.calls[0][0]

        # Calling nudge again while already allowed still triggers immediately
        st.request_speak_now()
        await ctrl._on_tick(sess)
        assert len(sess.calls) == 2
        assert sess.calls[1][1] is True

        # Forbid sends turn_complete=False
        st.set_allow_speak(False)
        await ctrl._on_tick(sess)
        assert len(sess.calls) == 3
        assert sess.calls[2][1] is False

    asyncio.run(run())


def test_speakerphone_echo_guard_on_mock():
    samples = TARGET_IN_RATE // 10
    tone_24k = float_to_pcm16(np.full(TARGET_OUT_RATE // 10, 0.25, dtype=np.float32))
    echo_mic = np.full(samples, 0.05, dtype=np.float32)  # quiet speaker bleed
    barge_mic = np.full(samples, 0.45, dtype=np.float32)  # loud near-end user
    zero = np.zeros(samples, dtype=np.float32)

    # Guard OFF: quiet mic passes through even while playing
    eng_off = MockAudioEngine(speakerphone_echo_guard=False)
    eng_off.play_pcm24k(tone_24k)
    c_off = eng_off._build_chunk(echo_mic, zero)
    assert int(np.max(np.abs(np.frombuffer(c_off.mic_pcm16, dtype=np.int16)))) > 0

    # Guard ON: quiet echo suppressed, loud barge-in passes
    eng_on = MockAudioEngine(speakerphone_echo_guard=True)
    eng_on.play_pcm24k(tone_24k)
    c_echo = eng_on._build_chunk(echo_mic, zero)
    assert int(np.max(np.abs(np.frombuffer(c_echo.mic_pcm16, dtype=np.int16)))) == 0
    c_barge = eng_on._build_chunk(barge_mic, zero)
    assert int(np.max(np.abs(np.frombuffer(c_barge.mic_pcm16, dtype=np.int16)))) > 1000


def test_update_prompt_gate():
    cfg = load_config(ROOT / "config.example.yaml")
    p_off = build_system_prompt(cfg, allow_speak=False)
    assert "允许发言=否" in p_off
    p_on = update_prompt_gate(p_off, True)
    assert "允许发言=是" in p_on and "允许发言=否" not in p_on
    p_off2 = update_prompt_gate(p_on, False)
    assert "允许发言=否" in p_off2 and "允许发言=是" not in p_off2


def test_windows_device_enumeration_unique():
    if sys.platform != "win32":
        return
    mics = list_windows_input_devices()
    outs = list_windows_output_devices()
    assert len(mics) == len(set(mics)), mics
    assert len(outs) == len(set(outs)), outs
    assert len(mics) >= 1
    assert len(outs) >= 1


if __name__ == "__main__":
    test_adaptive_vad_quiet_and_fan_noise()
    test_qwen_muted_commit_when_vad_returns_none()
    test_openai_apply_speak_gate_updates_instructions()
    test_gemini_send_text_cue_and_nudge()
    test_speakerphone_echo_guard_on_mock()
    test_update_prompt_gate()
    test_windows_device_enumeration_unique()
    print("test_v04_improvements: PASS")
