from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api.server import create_app, start_api_server
from app.api_errors import classify, is_permanent
from app.config import DEFAULT_PROVIDER_META, load_config
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.qwen_realtime import QwenRealtimeProvider, _QwenCueSession
from app.state import AppState


def test_pythonw_api_server_no_stderr_crash():
    """模拟 pythonw.exe 无控制台（sys.stdout/stderr=None）下 uvicorn 日志配置与 start_api_server 不报错。"""
    st = AppState()
    app = create_app(
        st,
        start_meeting=lambda: {},
        stop_meeting=lambda: {},
        get_transcript=lambda: {},
        make_summary=lambda _s: {},
    )
    captured: dict = {}

    def _fake_config(*args, **kwargs):
        captured["kwargs"] = dict(kwargs)
        import uvicorn
        return _orig_config(*args, **kwargs)

    import uvicorn
    _orig_config = uvicorn.Config

    old_out, old_err = sys.stdout, sys.stderr
    try:
        sys.stdout = None  # type: ignore[assignment]
        sys.stderr = None  # type: ignore[assignment]
        with patch("app.api.server.uvicorn.Config", side_effect=_fake_config), patch(
            "app.api.server.uvicorn.Server.run", return_value=None
        ):
            server, thread = start_api_server(app, host="127.0.0.1", port=8765)
            thread.join(timeout=2.0)
        assert captured["kwargs"].get("log_config") is None, captured
        server.config.configure_logging()
    finally:
        sys.stdout, sys.stderr = old_out, old_err


def test_error_classification_v15():
    # 1007 Receive batching backend response failed! -> transient server error (should auto-reconnect)
    c1, _s1, _r1 = classify(RuntimeError("received 1007 (invalid frame payload data) Receive batching backend response failed!"))
    assert c1 == "server", c1
    assert not is_permanent(RuntimeError("Receive batching backend response failed!"))

    # 1008 client inactivity -> transient server error (should auto-reconnect)
    c2, _s2, _r2 = classify(RuntimeError("1008 None. Session closed due to client inactivity."))
    assert c2 == "server", c2

    # Doubao 45000000 event_type is empty -> bad_request
    c3, _s3, _r3 = classify(RuntimeError('{"type": "Bad Request", "code": "45000000", "message": "event_type is empty"}'))
    assert c3 == "bad_request", c3


def test_doubao_v15_type_protocol_and_bad_request():
    assert DEFAULT_PROVIDER_META["doubao"]["ws_url"] == "wss://openspeech.bytedance.com/api/v3/realtime"
    st = AppState(allow_speak=False)
    p = DoubaoSeedRealtimeProvider("volc-key", DEFAULT_PROVIDER_META["doubao"], st)
    ev = p._build_session_create_event("你是阿明")
    assert ev["type"] == "session.create"
    assert "event_type" not in ev

    class BadReqWs:
        def __init__(self):
            self.sent = []
            self._msgs = [
                json.dumps({"type": "Bad Request", "code": "45000000", "message": "event_type is empty"})
            ]
            self._i = 0

        async def recv(self):
            v = self._msgs[self._i]
            self._i += 1
            return v

    async def run():
        try:
            await p._wait_for_session_created(BadReqWs(), timeout_sec=2.0)
            raise AssertionError("expected ProviderError on Bad Request")
        except Exception as exc:
            assert "event_type is empty" in str(exc)

    asyncio.run(run())


def test_qwen_v15_no_commit_in_server_vad_and_cue_session_and_keepalive():
    st = AppState(allow_speak=False)
    p = QwenRealtimeProvider("sk-qwen", DEFAULT_PROVIDER_META["qwen"], st)
    p._system_prompt = "当前硬性状态：允许发言=否。静默。"
    p._server_vad_active = True

    class FakeWs:
        def __init__(self):
            self.sent: list[dict] = []

        async def send(self, data: str):
            self.sent.append(json.loads(data))

    async def run():
        # 1. Muted speech under server_vad MUST NOT emit input_audio_buffer.commit
        ws = FakeWs()
        pcm = b"\x05\x00" * 1600
        idx = {"i": 0}

        async def get_audio():
            i = idx["i"]
            idx["i"] += 1
            if i == 0:
                st.set_audio_levels(mic_level=0.6, loop_level=0.0, vad_active=True, vad_voiced=True)
                return pcm
            return None

        await p._send(ws, get_audio, lambda: idx["i"] >= 4)
        types = [m["type"] for m in ws.sent]
        assert "input_audio_buffer.commit" not in types, types
        assert types.count("input_audio_buffer.append") >= 3, types  # speech + silence tail frames

        # 2. _QwenCueSession MUST NOT emit conversation.item.create
        ws2 = FakeWs()
        cue = _QwenCueSession(p, ws2)
        st.set_allow_speak(True)
        await cue.send_text_cue("请接话", request_response=True)
        t2 = [m["type"] for m in ws2.sent]
        assert "conversation.item.create" not in t2, t2
        assert "session.update" in t2 and "response.create" in t2, t2

        # 3. Silent keepalive frame sent after >= 8.0s of silence
        ws3 = FakeWs()
        p._silence_tail_chunks = 0
        p._response_active = False
        idx3 = {"i": 0}
        base_t = 100.0

        class _FakeTime:
            @staticmethod
            def monotonic():
                return base_t + (0.0 if idx3["i"] == 0 else 9.0)

        async def get_none():
            idx3["i"] += 1
            return None

        with patch("app.providers.qwen_realtime.time", _FakeTime):
            await p._send(ws3, get_none, lambda: idx3["i"] >= 2)
        assert any(m["type"] == "input_audio_buffer.append" for m in ws3.sent), ws3.sent

    asyncio.run(run())


if __name__ == "__main__":
    test_pythonw_api_server_no_stderr_crash()
    test_error_classification_v15()
    test_doubao_v15_type_protocol_and_bad_request()
    test_qwen_v15_no_commit_in_server_vad_and_cue_session_and_keepalive()
    print("test_v15_improvements: PASS")
