from __future__ import annotations

import asyncio
import base64
import json
import sys
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_errors import classify, is_permanent
from app.api_tester import _test_doubao
from app.config import AppConfig, DEFAULT_PROVIDER_META
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.qwen_realtime import QwenRealtimeProvider, resolve_qwen_audio_profile
from app.state import AppState
from app.summary import _call_provider_text_llm


class _FakeWs:
    def __init__(self, msgs: list | None = None):
        self.sent: list[dict] = []
        self._msgs = list(msgs or [])
        self._i = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, data: str):
        self.sent.append(json.loads(data))

    async def recv(self):
        if self._i >= len(self._msgs):
            await asyncio.sleep(0.2)
            raise asyncio.TimeoutError
        v = self._msgs[self._i]
        self._i += 1
        return v

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._i >= len(self._msgs):
            raise StopAsyncIteration
        v = self._msgs[self._i]
        self._i += 1
        return v


def test_doubao_v21_forbids_unknown_events_and_handles_cue():
    """v2.1: 豆包 1.3.0.0 全路径严禁发送 input_audio_buffer.clear 和 response.create。"""
    st = AppState(allow_speak=True)
    p = DoubaoSeedRealtimeProvider("k", DEFAULT_PROVIDER_META["doubao"], st)
    p._system_prompt = "你是阿明。当前硬性状态：允许发言=是。"
    ws = _FakeWs()

    async def run():
        # 1. 静默手动唤醒 -> session.update + speech_text_buffer.commit（不含 response.create / 单数 item）
        p._response_active = False
        p._user_speaking = False
        p._last_asr_ts = 0.0
        await p._send_cue_frame(ws, "请接话", request_response=True)
        types1 = [m["type"] for m in ws.sent]
        assert "response.create" not in types1, types1
        assert "conversation.item.create" not in types1, types1
        assert "input_audio_buffer.clear" not in types1, types1
        assert "session.update" in types1 and "speech_text_buffer.commit" in types1, types1

        # 2. 用户刚说话或正在说话时手动唤醒 -> 不发打招呼 speech_text_buffer.commit
        ws.sent.clear()
        p._user_speaking = True
        await p._send_cue_frame(ws, "请接话", request_response=True)
        assert [m["type"] for m in ws.sent] == ["session.update"]

        # 3. 切禁言 -> 只发 session.update + response.cancel（绝不发 input_audio_buffer.clear）
        ws.sent.clear()
        await p._apply_speak_gate(ws, False)
        types3 = [m["type"] for m in ws.sent]
        assert "input_audio_buffer.clear" not in types3, types3
        assert "response.cancel" in types3, types3

    asyncio.run(run())


def test_doubao_v21_recv_events_and_canceled_spelling():
    """v2.1: 正确解析 response.canceled(单 l)、response.output_text.* 与累计式 ASR delta/completed。"""
    st = AppState(allow_speak=True)
    p = DoubaoSeedRealtimeProvider("k", DEFAULT_PROVIDER_META["doubao"], st)
    msgs = [
        json.dumps({"type": "conversation.item.input_audio_transcription.started"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.delta", "delta": "阿明"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.delta", "delta": "阿明阿明你好"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.completed", "text": "阿明阿明你好。"}),
        json.dumps({"type": "response.created"}),
        json.dumps({"type": "response.output_text.delta", "delta": "你好"}),
        json.dumps({"type": "response.output_text.delta", "delta": "，我在。"}),
        json.dumps({"type": "response.output_text.done", "text": "你好，我在。"}),
        json.dumps({"type": "response.canceled"}),
        json.dumps({"type": "response.done"}),
    ]
    ws = _FakeWs(msgs)
    in_deltas: list[str] = []
    in_done: list[str] = []
    out_done: list[str] = []

    async def run():
        await p._recv(
            ws,
            lambda _b: asyncio.sleep(0),
            lambda t, d: in_done.append(t) if d else in_deltas.append(t),
            lambda t, d, _s: out_done.append(t) if d else None,
            lambda: False,
        )

    asyncio.run(run())
    assert in_deltas == ["阿明", "阿明你好"], in_deltas
    assert in_done == ["阿明阿明你好。"], in_done
    assert out_done == ["你好，我在。"], out_done
    assert p.is_response_active is False
    # response.done / response.canceled 后绝不发送 input_audio_buffer.clear
    assert not any(m.get("type") == "input_audio_buffer.clear" for m in ws.sent), ws.sent


def test_doubao_v21_20ms_chunking_and_tester_close():
    """v2.1: 100ms(3200B) 切为 5 个 20ms(640B) 包；_test_doubao 无 modalities、带 voice、结束前 session.close。"""
    st = AppState(allow_speak=True)
    p = DoubaoSeedRealtimeProvider("k", DEFAULT_PROVIDER_META["doubao"], st)
    ws = _FakeWs()
    idx = {"i": 0}
    pcm_100ms = b"\x01\x00" * 1600  # 3200 bytes

    async def get_audio():
        i = idx["i"]
        idx["i"] += 1
        return pcm_100ms if i == 0 else None

    async def run_send():
        await p._send(ws, get_audio, lambda: idx["i"] >= 2)

    asyncio.run(run_send())
    appends = [m for m in ws.sent if m["type"] == "input_audio_buffer.append"]
    assert len(appends) >= 5, len(appends)
    assert all(len(base64.b64decode(m["audio"])) == 640 for m in appends[:5])
    assert all(m.get("event_id") for m in appends)

    # _test_doubao
    tws = _FakeWs([
        json.dumps({"type": "session.created"}),
        json.dumps({"type": "session.closed"}),
    ])

    async def run_test():
        with patch("websockets.connect", return_value=tws):
            ok, msg = await _test_doubao(
                "wss://openspeech.bytedance.com/api/v3/realtime",
                "1.3.0.0",
                "k",
                voice="zh_male_yunzhou_jupiter_bigtts",
            )
            assert ok and "1.3.0.0" in msg

    asyncio.run(run_test())
    create_msg = tws.sent[0]
    assert create_msg["type"] == "session.create"
    assert "modalities" not in create_msg["session"]
    assert create_msg["session"]["audio"]["output"]["voice"] == "zh_male_yunzhou_jupiter_bigtts"
    assert tws.sent[-1]["type"] == "session.close"


def test_qwen_v21_profile_resolution_and_stash_transcript():
    """v2.1: qwen3.8/3.5 自动把遗留 Cherry 纠正为 Tina 并用 pcm；解析 text+stash 累计转写与 failed。"""
    assert resolve_qwen_audio_profile("qwen3.8-omni-flash-realtime", "Cherry") == ("Tina", "pcm", "pcm")
    assert resolve_qwen_audio_profile("qwen3.5-omni-flash-realtime", "") == ("Tina", "pcm", "pcm")
    assert resolve_qwen_audio_profile("qwen3-omni-flash-realtime-2025-09-15", "Tina") == ("Cherry", "pcm16", "pcm24")
    assert resolve_qwen_audio_profile("qwen3.8-omni-flash-realtime", "Katerina") == ("Katerina", "pcm", "pcm")

    st = AppState(allow_speak=True)
    p = QwenRealtimeProvider("sk-qwen", {"model": "qwen3.8-omni-flash-realtime", "voice": "Cherry"}, st)
    assert p.voice == "Tina"
    assert (p.input_audio_format, p.output_audio_format) == ("pcm", "pcm")

    msgs = [
        json.dumps({"type": "input_audio_buffer.speech_started"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.delta", "text": "", "stash": "阿明"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.delta", "text": "", "stash": "阿明阿明你好"}),
        json.dumps({"type": "input_audio_buffer.speech_stopped"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.completed", "transcript": "阿明阿明你好。"}),
        json.dumps({"type": "conversation.item.input_audio_transcription.failed", "error": {"message": "tmp"}}),
    ]
    ws = _FakeWs(msgs)
    in_deltas: list[str] = []
    in_done: list[str] = []

    async def run():
        await p._recv(
            ws,
            lambda _b: asyncio.sleep(0),
            lambda t, d: in_done.append(t) if d else in_deltas.append(t),
            lambda _t, _d, _s: None,
            lambda: False,
        )

    asyncio.run(run())
    assert in_deltas == ["阿明", "阿明你好"], in_deltas
    assert in_done == ["阿明阿明你好。"], in_done
    assert p._user_speaking is False


def test_error_classification_v21():
    c1, _, _ = classify(RuntimeError('{"type": "Bad Request", "code": "45000000", "message": "unknown event name:input_audio_buffer.clear"}'))
    assert c1 == "bad_request" and is_permanent(RuntimeError("unknown event name:input_audio_buffer.clear"))
    c2, _, _ = classify(RuntimeError("<400> InternalError.Algo.InvalidParameter: Voice 'Cherry' is not supported."))
    assert c2 == "bad_request"
    # 确保 region 不被误伤
    c3, _, _ = classify(RuntimeError("User location is not supported for the API use."))
    assert c3 == "region"


def test_doubao_summary_ark_401_fallback_and_message():
    http401 = urllib.error.HTTPError("https://ark.cn-beijing.volces.com/api/v3/chat/completions", 401, "Unauthorized", None, None)  # type: ignore[arg-type]

    # 1. 无备选 Key 时抛出明确中文提示
    cfg_only = AppConfig(provider="doubao", volc_api_key="volc-key")
    with patch("app.summary._openai_chat", side_effect=http401):
        try:
            _call_provider_text_llm(cfg_only, "总结一下")
            raise AssertionError("expected ValueError explaining Ark 401")
        except ValueError as exc:
            assert "密钥相互独立" in str(exc)

    # 2. 有 Qwen Key 时自动回退
    cfg_qw = AppConfig(provider="doubao", volc_api_key="volc-key", dashscope_api_key="sk-qw")
    with patch("app.summary._openai_chat", side_effect=http401), patch("app.summary._dashscope_text", return_value="回退总结OK"):
        text, meta = _call_provider_text_llm(cfg_qw, "总结一下")
        assert text == "回退总结OK"
        assert meta["fallback"] == "auto_fallback_qwen_ark_401"

    # 3. 有 Gemini Key 时优先回退 Gemini
    fake_resp = MagicMock()
    fake_resp.text = "Gemini总结OK"
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = fake_resp
    cfg_gm = AppConfig(provider="doubao", volc_api_key="volc-key", gemini_api_key="gm-key", dashscope_api_key="sk-qw")
    with patch("app.summary._openai_chat", side_effect=http401), patch("google.genai.Client", return_value=fake_client):
        text, meta = _call_provider_text_llm(cfg_gm, "总结一下")
        assert text == "Gemini总结OK"
        assert meta["fallback"] == "auto_fallback_gemini_ark_401"


if __name__ == "__main__":
    test_doubao_v21_forbids_unknown_events_and_handles_cue()
    test_doubao_v21_recv_events_and_canceled_spelling()
    test_doubao_v21_20ms_chunking_and_tester_close()
    test_qwen_v21_profile_resolution_and_stash_transcript()
    test_error_classification_v21()
    test_doubao_summary_ark_401_fallback_and_message()
    print("test_v21_improvements: PASS")
