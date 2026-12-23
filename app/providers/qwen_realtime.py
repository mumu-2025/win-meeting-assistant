from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any, Callable, Optional

import numpy as np
import websockets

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


def _rms(pcm16: bytes) -> float:
    if not pcm16:
        return 0.0
    audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio))))


class QwenRealtimeProvider(BaseRealtimeProvider):
    """
    阿里云百炼 Qwen-Omni-Realtime。
    代码已接上；本环境未做真实 Key 通话验证。

    v0.3：
    - 输入保持 16 kHz（官方默认 / 推荐）。
    - 禁言时 turn_detection=null，关闭服务端自动回复；本地检测到一句话结束后
      只 commit 音频以尽量保留转写，不发 response.create。
    - 开闸后恢复 server_vad 自动回复。response.cancel 仍作兜底。
    """

    name = "qwen"
    display_name = "阿里云百炼 Qwen Realtime"

    def __init__(self, api_key: str, cfg: dict[str, Any], state: AppState):
        if not api_key:
            raise ValueError("未配置 DASHSCOPE_API_KEY")
        self.api_key = api_key
        self.model = str(cfg.get("model", "qwen3-omni-flash-realtime"))
        self.voice = str(cfg.get("voice", "Ethan"))
        base_url = str(cfg.get("ws_url", "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"))
        self.ws_url = f"{base_url}?model={self.model}"
        self.bypass_proxy = bool(cfg.get("bypass_proxy", True))
        self.vad_threshold = float(cfg.get("vad_threshold", 0.5))
        self.vad_silence_ms = int(cfg.get("vad_silence_ms", 800))
        self.state = state
        self._out_buf: list[str] = []
        self._session_ok = False
        self._last_allow: bool | None = None
        self._speech_seen = False
        self._last_voice_ts: float = 0.0
        self._system_prompt = ""

    def _server_vad(self) -> dict[str, Any]:
        return {
            "type": "server_vad",
            "threshold": self.vad_threshold,
            "silence_duration_ms": self.vad_silence_ms,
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
        headers = {"Authorization": f"Bearer {self.api_key}"}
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
        turn_detection: Any = self._server_vad() if allow else None

        async with websockets.connect(self.ws_url, **connect_kwargs) as ws:
            session_update = {
                "type": "session.update",
                "session": {
                    "modalities": ["text", "audio"],
                    "voice": self.voice,
                    "input_audio_format": "pcm16",
                    "output_audio_format": "pcm16",
                    "instructions": system_prompt,
                    "input_audio_transcription": {"model": "gummy-realtime-v1"},
                    "turn_detection": turn_detection,
                },
            }
            await ws.send(json.dumps(session_update, ensure_ascii=False))
            print(f"[引擎] Qwen Realtime 已连接 model={self.model} voice={self.voice}")
            self.state.set_connection_info(True, f"已连麦（{self.model}）")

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
                self.state.set_connection_info(False, "")
                for t in (send_task, recv_task, gate_task):
                    t.cancel()
                await asyncio.gather(send_task, recv_task, gate_task, return_exceptions=True)

    async def _cancel(self, ws) -> None:
        try:
            await ws.send(json.dumps({"type": "response.cancel"}))
        except Exception:
            pass

    def _commit_silence_sec(self) -> float:
        return max(0.4, (self.vad_silence_ms / 2.0) / 1000.0)

    async def _maybe_commit_muted(self, ws, now: float) -> None:
        if not self._speech_seen or self._last_voice_ts <= 0.0:
            return
        if (now - self._last_voice_ts) >= self._commit_silence_sec():
            try:
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            except Exception:
                pass
            self._speech_seen = False
            self._last_voice_ts = 0.0

    async def _apply_speak_gate(self, ws, allow: bool) -> None:
        if allow and self._speech_seen:
            try:
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            except Exception:
                pass
            self._speech_seen = False
            self._last_voice_ts = 0.0
        session: dict[str, Any] = {
            "turn_detection": self._server_vad() if allow else None,
        }
        if self._system_prompt:
            session["instructions"] = update_prompt_gate(self._system_prompt, allow)
        try:
            await ws.send(json.dumps({"type": "session.update", "session": session}, ensure_ascii=False))
        except Exception:
            pass
        if not allow:
            await self._cancel(ws)
            self._speech_seen = False
            self._last_voice_ts = 0.0

    async def _send(self, ws, get_audio_chunk, should_stop):
        while not should_stop():
            pcm = await get_audio_chunk()
            now = time.monotonic()
            if pcm:
                await ws.send(
                    json.dumps(
                        {
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(pcm).decode("utf-8"),
                        }
                    )
                )
                # 禁言且关闭了 server_vad 时，记录人声并在静默后 commit，保留转写但不触发回复。
                if not self.state.allow_speak:
                    vad_voiced = self.state.vad_voiced
                    if vad_voiced is None:
                        is_voiced = _rms(pcm) > 150.0
                    else:
                        is_voiced = bool(vad_voiced)
                    if is_voiced:
                        self._speech_seen = True
                        self._last_voice_ts = now
                    else:
                        await self._maybe_commit_muted(ws, now)
                else:
                    self._speech_seen = False
                    self._last_voice_ts = 0.0
            else:
                # 关键修复：本地 VAD 截断静音返回 None 时，仍要按墙钟时间触发 commit，
                # 避免旁听时最后一句话迟迟不提交转写。
                if not self.state.allow_speak:
                    await self._maybe_commit_muted(ws, now)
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
            if etype == "response.audio.delta":
                delta = event.get("delta", "")
                if not delta:
                    continue
                pcm = base64.b64decode(delta)
                if self.state.allow_speak:
                    await on_audio_output(pcm)
                else:
                    await self._cancel(ws)
            elif etype == "response.audio_transcript.delta":
                text = event.get("delta", "")
                if text:
                    self._out_buf.append(text)
                    on_output_transcript(text, False, not self.state.allow_speak)
            elif etype == "response.audio_transcript.done":
                full = "".join(self._out_buf).strip()
                self._out_buf.clear()
                if full:
                    on_output_transcript(full, True, not self.state.allow_speak)
            elif etype in (
                "conversation.item.input_audio_transcription.completed",
                "input_audio_transcription.completed",
            ):
                text = (event.get("transcript") or event.get("text") or "").strip()
                if text:
                    on_input_transcript(text, True)
            elif etype == "error":
                print(f"[Qwen 报错] {json.dumps(event, ensure_ascii=False)}")
                from app.api_errors import error_event_to_exception
                perr = error_event_to_exception(event)
                if perr.cause != "unknown" or not self._session_ok:
                    raise perr
