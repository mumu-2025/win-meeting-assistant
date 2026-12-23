from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.engine import (
    LOOPBACK_GATE_TAIL_SEC,
    MockAudioEngine,
    TARGET_IN_RATE,
    TARGET_OUT_RATE,
    float_to_pcm16,
    resample_mono,
)
from app.providers.openai_realtime import OpenAICompatibleRealtimeProvider, _pcm16_resample_bytes
from app.state import AppState


def test_resample_down_length_and_energy():
    # 48k sine @ 1kHz -> 16k
    src_rate = 48000
    dst_rate = 16000
    t = np.arange(src_rate) / src_rate
    sine = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    out = resample_mono(sine, src_rate, dst_rate)
    assert abs(len(out) - dst_rate) <= 2
    # Energy should remain meaningful (not collapsed)
    assert float(np.sqrt(np.mean(out**2))) > 0.1


def test_resample_up_openai_bytes():
    samples = TARGET_IN_RATE // 10  # 100ms
    pcm16 = float_to_pcm16(np.zeros(samples, dtype=np.float32))
    out = _pcm16_resample_bytes(pcm16, TARGET_IN_RATE, TARGET_OUT_RATE)
    expected = int(round(samples * TARGET_OUT_RATE / TARGET_IN_RATE))
    assert len(out) // 2 == expected


def test_loopback_gate_on_mock_play():
    eng = MockAudioEngine(frame_ms=50)
    eng.start()
    try:
        # Before play, loopback is silence in mock anyway; after play, gate engages.
        tone = float_to_pcm16(0.2 * np.ones(TARGET_OUT_RATE // 20, dtype=np.float32))  # 50ms
        before = time.monotonic()
        eng.play_pcm24k(tone)
        assert eng._loop_gate_until >= before + LOOPBACK_GATE_TAIL_SEC * 0.5
        # Gate should keep loopback zeroed while active.
        chunk = eng.read_chunk(timeout_sec=1.0)
        assert chunk is not None
        loop = np.frombuffer(chunk.loopback_pcm16, dtype=np.int16)
        assert int(np.max(np.abs(loop))) == 0
    finally:
        eng.close()


def test_openai_turn_detection_create_response_flag():
    st = AppState(allow_speak=False)
    p = OpenAICompatibleRealtimeProvider("sk-test", "wss://api.openai.com/v1/realtime", {}, st)
    td_off = p._turn_detection(False)
    td_on = p._turn_detection(True)
    assert td_off["create_response"] is False
    assert td_on["create_response"] is True
    assert p.ga is True


def test_local_vad_skips_silence_keeps_recording_path():
    # Lightweight stand-in for MeetingController._get_audio VAD math
    from collections import deque

    threshold = 350.0
    hangover = 0.45
    preroll: deque[bytes] = deque(maxlen=4)
    active = False
    hang_until = 0.0
    recorded = []

    def decide(pcm: bytes, voice: float, now: float):
        nonlocal active, hang_until
        recorded.append(pcm)  # recording always
        if voice > threshold:
            parts = []
            if not active and preroll:
                parts.extend(preroll)
                preroll.clear()
            active = True
            hang_until = now + hangover
            parts.append(pcm)
            return b"".join(parts)
        if active and now <= hang_until:
            return pcm
        active = False
        preroll.append(pcm)
        return None

    silence = b"\x00\x00" * 1600
    speech = b"\x10\x00" * 1600
    assert decide(silence, 10.0, 1.0) is None
    assert len(recorded) == 1
    out = decide(speech, 2000.0, 2.0)
    assert out is not None and len(out) >= len(speech)
    assert decide(silence, 10.0, 2.1) is not None  # hangover
    assert decide(silence, 10.0, 3.0) is None  # after hangover


if __name__ == "__main__":
    test_resample_down_length_and_energy()
    test_resample_up_openai_bytes()
    test_loopback_gate_on_mock_play()
    test_openai_turn_detection_create_response_flag()
    test_local_vad_skips_silence_keeps_recording_path()
    print("test_audio_v03: PASS")
