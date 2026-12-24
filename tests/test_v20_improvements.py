from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_errors import PERMANENT
from app.config import DEFAULT_PROVIDER_META
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState


class _FakeWs:
    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, data):
        self.sent.append(json.loads(data))


def test_doubao_session_create_drops_modalities():
    """v2.0: 豆包 session.create 不携带 OpenAI 风格的 modalities（官方 schema 不含，携带会被网关判为协议格式非法）。"""
    meta = DEFAULT_PROVIDER_META["doubao"]
    st = AppState(allow_speak=True)
    p = DoubaoSeedRealtimeProvider("k", meta, st)
    ev = p._build_session_create_event("你是阿明")
    assert ev["type"] == "session.create"
    assert ev["event_id"]
    assert "modalities" not in ev["session"]
    assert "temperature" not in ev["session"]
    assert "turn_detection" not in ev["session"]
    assert ev["session"]["audio"]["input"]["format"] == {"type": "pcm", "rate": 16000}
    assert ev["session"]["audio"]["output"]["format"]["type"] == "pcm_s16le"


def test_doubao_append_has_event_id_and_mute_after_silence():
    """v2.0: 上行音频帧必须带 event_id；静音期用 input_audio_mute.commit 而不是 8s 稀疏静音保活。"""
    meta = DEFAULT_PROVIDER_META["doubao"]
    st = AppState(allow_speak=True)
    p = DoubaoSeedRealtimeProvider("k", meta, st)
    p._silence_tail_chunks = 0
    p._muted = False
    fws = _FakeWs()
    idx = {"i": 0}

    def should_stop():
        idx["i"] += 1
        return idx["i"] >= 2

    async def get_none():
        return None

    import asyncio

    asyncio.run(p._send(fws, get_none, should_stop))
    mutes = [m for m in fws.sent if m.get("type") == "input_audio_mute.commit"]
    assert mutes, fws.sent
    assert all(m.get("event_id") for m in mutes)


def test_qwen_server_vad_threshold_and_prefix_padding():
    """v2.0: Qwen server_vad 阈值下调到 0.2（会议远场更敏感）并补 prefix_padding_ms=300。"""
    meta = DEFAULT_PROVIDER_META["qwen"]
    assert meta["vad_threshold"] == 0.2
    st = AppState(allow_speak=True)
    p = QwenRealtimeProvider("sk-qwen", meta, st)
    vad = p._server_vad()
    assert vad["type"] == "server_vad"
    assert vad["threshold"] == 0.2
    assert vad["prefix_padding_ms"] == 300
    assert vad["silence_duration_ms"] == 800


def test_bad_request_is_permanent():
    """v2.0: 豆包 45000000「请求参数或协议格式不被服务方接受」是永久性错误，不应无限重连。"""
    assert "bad_request" in PERMANENT


if __name__ == "__main__":
    test_doubao_session_create_drops_modalities()
    test_doubao_append_has_event_id_and_mute_after_silence()
    test_qwen_server_vad_threshold_and_prefix_padding()
    test_bad_request_is_permanent()
    print("test_v20 PASS")
