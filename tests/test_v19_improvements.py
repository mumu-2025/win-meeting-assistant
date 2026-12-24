from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import DEFAULT_PROVIDER_META
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState


def test_qwen_v19_output_audio_format_pcm16():
    """v2.1: 默认型号已升级为 qwen3.8-omni-flash-realtime (Tina/pcm)，同时兼容旧版 2025-09-15 (Cherry/pcm16/pcm24)。"""
    meta = DEFAULT_PROVIDER_META["qwen"]
    assert meta["model"] == "qwen3.8-omni-flash-realtime"
    assert meta["voice"] == "Tina"

    st = AppState(allow_speak=True)
    p = QwenRealtimeProvider("sk-qwen", meta, st)
    upd = p._build_init_session_update("你是阿明")
    sess = upd["session"]
    assert sess["input_audio_format"] == "pcm"
    assert sess["output_audio_format"] == "pcm"
    assert sess["voice"] == "Tina"
    assert sess["input_audio_transcription"] == {"model": "qwen3-asr-flash-realtime"}
    assert sess["turn_detection"]["type"] == "server_vad"

    legacy_cfg = dict(meta)
    legacy_cfg["model"] = "qwen3-omni-flash-realtime-2025-09-15"
    legacy_cfg["voice"] = "Cherry"
    pl = QwenRealtimeProvider("sk-qwen", legacy_cfg, st)
    ls = pl._build_init_session_update("你是阿明")["session"]
    assert ls["input_audio_format"] == "pcm16"
    assert ls["output_audio_format"] == "pcm24"
    assert ls["voice"] == "Cherry"
    assert ls["input_audio_transcription"] == {"model": "qwen3-asr-flash-realtime"}


if __name__ == "__main__":
    test_qwen_v19_output_audio_format_pcm16()
    print("test_v19 PASS")
