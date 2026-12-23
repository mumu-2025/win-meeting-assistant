from __future__ import annotations

import asyncio
import base64
import json
from typing import Any, Callable, Optional

import numpy as np
import websockets

from app.audio.engine import TARGET_IN_RATE, TARGET_OUT_RATE, float_to_pcm16, resample_mono
from app.config import update_prompt_gate
from app.providers.base import (
    BaseRealtimeProvider,
    GetAudio,
    OnAudio,
    OnInputTranscript,
    OnOutputTranscript,
    OnTick,
)
from app.state import AppState


def _pcm16_resample_bytes(pcm16: bytes, src_rate: int, dst_rate: int) -> bytes:
    if not pcm16 or src_rate == dst_rate:
        return pcm16
    audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
    out = resample_mono(audio, src_rate, dst_rate)
    return float_to_pcm16(out)


class OpenAICompatibleRealtimeProvider(BaseRealtimeProvider):
    """
    OpenAI Realtime 及兼容协议（含部分中转 / 智谱等，视对方实现而定）。
    代码已接上；本环境未做真实 Key 通话验证。

    v0.3：
    - 引擎侧 16 kHz PCM 在发送前重采样为 24 kHz（官方 pcm 输入为 24 kHz）。
    - 禁言时 turn_detection.create_response=false，避免旁听仍触发计费的音频回复；
      开闸后再打开自动回复。response.cancel 仍作兜底。
    """

    name = "openai_compatible"
    display_name = "OpenAI / 兼容 Realtime"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        cfg: dict[str, Any],
        state: AppState,
        *,
        provider_name: str = "openai_compatible",
        display_name: str = "OpenAI / 兼容 Realtime",
    ):
        if not api_key:
            raise ValueError(f"未配置 {provider_name.upper()} 的 API Key")
        self.name = provider_name
        self.display_name = display_name
        self.api_key = api_key
        self.model = str(cfg.get("model", "gpt-realtime-2.1"))
        self.voice = str(cfg.get("voice", "alloy"))
        base = (cfg.get("ws_url") or base_url or "wss://api.openai.com/v1/realtime").rstrip("/")
        self.base = base
        self.ws_url = f"{base}?model={self.model}"
        self.bypass_proxy = bool(cfg.get("bypass_proxy", False))
        self.input_sample_rate = int(cfg.get("input_sample_rate", TARGET_OUT_RATE))
        self.use_beta_header = bool(cfg.get("use_beta_header", True))
        self.enable_input_transcription = bool(cfg.get("enable_input_transcription", True))
        self.vad_threshold = float(cfg.get("vad_threshold", 0.5))
        self.vad_silence_ms = int(cfg.get("vad_silence_ms", 800))
        self.state = state
        self._out_buf: list[str] = []
        self._session_ok = False
        self._last_allow: bool | None = None
        self._system_prompt = ""
        self.ga = "api.openai.com" in base

    def _turn_detection(self, allow_speak: bool) -> dict[str, Any]:
        return {
            "type": "server_vad",
            "threshold": self.vad_threshold,
            "silence_duration_ms": self.vad_silence_ms,
            "create_response": bool(allow_speak),
        }

    async def run_session(
        self,
        *,
        system_prompt: str,
        get_audio_chunk: GetAudio,
        on_audio_output: OnAudio,
        on_input_transcript: OnInputTranscript,
        on_output_transcript: OnOutputTranscript,
        should_stop: Callable[[], bool],
        on_tick: Optional[OnTick] = None,
    ) -> None:
        # OpenAI 已在 2026-05-12 关闭 Realtime 测试版接口（OpenAI-Beta: realtime=v1）。
        # 连接 OpenAI 官方地址时使用正式版（GA）接口，不带测试版请求头；
        # 第三方兼容地址仍沿用原来的测试版写法。
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if not self.ga and self.use_beta_header:
            headers["OpenAI-Beta"] = "realtime=v1"
        connect_kwargs: dict[str, Any] = {
            "additional_headers": headers,
            "ping_interval": 20,
            "ping_timeout": 20,
        }
        if self.bypass_proxy:
            connect_kwargs["proxy"] = None

        allow = bool(self.state.allow_speak)
        self._last_allow = allow
        self._system_prompt = system_prompt

        async with websockets.connect(self.ws_url, **connect_kwargs) as ws:
            if self.ga:
                session_update = {
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "output_modalities": ["audio"],
                        "instructions": system_prompt,
                        "audio": {
                            "input": {
                                "format": {"type": "audio/pcm", "rate": 24000},
                                "transcription": {"model": "whisper-1"},
                                "turn_detection": self._turn_detection(allow),
                            },
                            "output": {
                                "format": {"type": "audio/pcm", "rate": 24000},
                                "voice": self.voice,
                            },
                        },
                    },
                }
            else:
                sess_body: dict[str, Any] = {
                    "modalities": ["text", "audio"],
                    "voice": self.voice,
                    "input_audio_format": "pcm16",
                    "output_audio_format": "pcm16",
                    "instructions": system_prompt,
                    "turn_detection": self._turn_detection(allow),
                }
                if self.enable_input_transcription and self.name == "openai_compatible":
                    sess_body["input_audio_transcription"] = {"model": "whisper-1"}
                session_update = {
                    "type": "session.update",
                    "session": sess_body,
                }
            await ws.send(json.dumps(session_update, ensure_ascii=False))
            print(f"[引擎] OpenAI Realtime 已连接 model={self.model} voice={self.voice} ga={self.ga}")
            self.state.set_connection_info(True, f"已连麦（{self.model}）")
            try:
                await self._run_tasks(
                    ws, get_audio_chunk, on_audio_output, on_input_transcript, on_output_transcript, should_stop, on_tick
                )
            finally:
                self.state.set_connection_info(False, "")

    async def _run_tasks(self, ws, get_audio_chunk, on_audio_output, on_input_transcript, on_output_transcript, should_stop, on_tick) -> None:
        send_task = asyncio.create_task(self._send(ws, get_audio_chunk, should_stop))
        recv_task = asyncio.create_task(
            self._recv(ws, on_audio_output, on_input_transcript, on_output_transcript, should_stop)
        )
        gate_task = asyncio.create_task(self._gate(ws, should_stop, on_tick))
        try:
            done, _ = await asyncio.wait(
                {send_task, recv_task, gate_task}, return_when=asyncio.FIRST_EXCEPTION
            )
            for t in done:
                if t.exception() is not None:
                    raise t.exception()
        finally:
            for t in (send_task, recv_task, gate_task):
                t.cancel()
            await asyncio.gather(send_task, recv_task, gate_task, return_exceptions=True)

    async def _cancel(self, ws) -> None:
        try:
            await ws.send(json.dumps({"type": "response.cancel"}))
        except Exception:
            pass

    async def _apply_speak_gate(self, ws, allow: bool) -> None:
        instructions = update_prompt_gate(self._system_prompt, allow) if self._system_prompt else ""
        if self.ga:
            session: dict[str, Any] = {
                "type": "realtime",
                "audio": {
                    "input": {
                        "turn_detection": self._turn_detection(allow),
                    }
                },
            }
        else:
            session = {"turn_detection": self._turn_detection(allow)}
        if instructions:
            session["instructions"] = instructions
        try:
            await ws.send(json.dumps({"type": "session.update", "session": session}, ensure_ascii=False))
        except Exception:
            pass
        if not allow:
            await self._cancel(ws)

    async def _send(self, ws, get_audio_chunk, should_stop):
        while not should_stop():
            pcm = await get_audio_chunk()
            if pcm:
                payload_pcm = _pcm16_resample_bytes(pcm, TARGET_IN_RATE, self.input_sample_rate)
                await ws.send(
                    json.dumps(
                        {
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(payload_pcm).decode("utf-8"),
                        }
                    )
                )
            else:
                await asyncio.sleep(0.02)

    async def _gate(self, ws, should_stop, on_tick):
        while not should_stop():
            allow = bool(self.state.allow_speak)
            if self._last_allow is None or allow != self._last_allow:
                self._last_allow = allow
                await self._apply_speak_gate(ws, allow)
            if self.state.consume_interrupt() and not allow:
                await self._cancel(ws)
            if on_tick is not None:
                try:
                    await on_tick(ws)
                except Exception:
                    pass
            await asyncio.sleep(0.05)

    async def _recv(self, ws, on_audio_output, on_input_transcript, on_output_transcript, should_stop):
        async for message in ws:
            if should_stop():
                return
            event = json.loads(message)
            etype = event.get("type", "")
            if etype in ("session.created", "session.updated"):
                self._session_ok = True
            if etype in ("response.audio.delta", "response.output_audio.delta"):
                delta = event.get("delta", "")
                if not delta:
                    continue
                pcm = base64.b64decode(delta)
                if self.state.allow_speak:
                    await on_audio_output(pcm)
                else:
                    await self._cancel(ws)
            elif etype in ("response.audio_transcript.delta", "response.output_audio_transcript.delta"):
                text = event.get("delta", "")
                if text:
                    self._out_buf.append(text)
                    on_output_transcript(text, False, not self.state.allow_speak)
            elif etype in ("response.audio_transcript.done", "response.output_audio_transcript.done"):
                full = "".join(self._out_buf).strip()
                self._out_buf.clear()
                if full:
                    on_output_transcript(full, True, not self.state.allow_speak)
            elif etype == "conversation.item.input_audio_transcription.completed":
                text = (event.get("transcript") or "").strip()
                if text:
                    on_input_transcript(text, True)
            elif etype == "error":
                print(f"[OpenAI 兼容报错] {json.dumps(event, ensure_ascii=False)}")
                from app.api_errors import error_event_to_exception
                perr = error_event_to_exception(event)
                if perr.cause != "unknown" or not self._session_ok:
                    raise perr
