from __future__ import annotations

"""DeepSeek 官方组合式语音对话引擎：
- 语音输入：POST https://api.deepseek.com/v1/tools/asr (multipart/form-data WAV)
- 对话推理：POST https://api.deepseek.com/v1/chat/completions (stream=True)
- 语音播报：WSS  wss://api.deepseek.com/v1/tools/tts?voice_id=tide&format=pcm&filter_markdown=true
只需一个 DEEPSEEK_API_KEY 即可实现“听懂多人 → 即时口语回应 → 会后总结”。
"""

import asyncio
import json
import struct
from typing import Any, Callable, Optional
from urllib.parse import urlencode

import httpx
import websockets

from app.audio.engine import TARGET_IN_RATE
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


def pcm16_to_wav_bytes(pcm16: bytes, sample_rate: int = TARGET_IN_RATE, channels: int = 1) -> bytes:
    """将 16-bit PCM 裸字节封装为标准 WAV 字节，供 DeepSeek ASR 上传。"""
    data_size = len(pcm16)
    byte_rate = sample_rate * channels * 2
    block_align = channels * 2
    header = (
        b"RIFF"
        + struct.pack("<I", 36 + data_size)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, block_align, 16)
        + b"data"
        + struct.pack("<I", data_size)
    )
    return header + pcm16


class _CueSession:
    """兼容 MeetingController._send_text_cue 的轻量代理对象。"""

    def __init__(self, provider: "DeepSeekVoiceProvider"):
        self._provider = provider

    async def send_realtime_input(self, *, text: str) -> None:
        cue = (text or "").strip()
        if not cue:
            return
        silent = (
            cue.startswith("【系统·断线记忆·静默】")
            or cue.startswith("【系统】现在禁止发言")
        )
        await self._provider._handle_cue(cue, speak=not silent)


class DeepSeekVoiceProvider(BaseRealtimeProvider):
    """基于 DeepSeek 官方 ASR + Chat Completions + WebSocket TTS 的组合式语音对话引擎。"""

    name = "deepseek"
    display_name = "DeepSeek 语音助手"

    def __init__(self, api_key: str, cfg: dict[str, Any], state: AppState):
        if not api_key:
            raise ValueError("未配置 DEEPSEEK_API_KEY")
        self.api_key = api_key
        self.model = str(cfg.get("model") or "deepseek-chat")
        self.voice = str(cfg.get("voice") or "tide")
        self.chat_base_url = str(cfg.get("chat_base_url") or "https://api.deepseek.com/v1").rstrip("/")
        self.asr_url = str(cfg.get("asr_url") or f"{self.chat_base_url}/tools/asr")
        self.tts_ws_url = str(cfg.get("ws_url") or "wss://api.deepseek.com/v1/tools/tts")
        self.bypass_proxy = bool(cfg.get("bypass_proxy", True))
        self.min_utter_bytes = int(TARGET_IN_RATE * 2 * 0.45)  # 0.45s
        self.max_utter_bytes = int(TARGET_IN_RATE * 2 * 12.0)  # 12s 自动分段提交
        self.state = state
        self._system_prompt = ""
        self._history: list[dict[str, str]] = []
        self._pending_reply_cue: str | None = None
        self._last_allow: bool | None = None

    def _build_tts_url(self) -> str:
        qs = urlencode(
            {
                "voice_id": self.voice,
                "format": "pcm",
                "filter_markdown": "true",
            }
        )
        sep = "&" if "?" in self.tts_ws_url else "?"
        return f"{self.tts_ws_url}{sep}{qs}"

    async def _handle_cue(self, cue: str, *, speak: bool) -> None:
        self._history.append({"role": "user", "content": cue})
        self._trim_history()
        if speak and self.state.allow_speak:
            self._pending_reply_cue = cue

    def _trim_history(self, max_items: int = 24) -> None:
        if len(self._history) > max_items:
            self._history = self._history[-max_items:]

    async def _transcribe_pcm(self, client: httpx.AsyncClient, pcm16: bytes) -> str:
        wav_bytes = pcm16_to_wav_bytes(pcm16, sample_rate=TARGET_IN_RATE, channels=1)
        resp = await client.post(
            self.asr_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            files={"file": ("utterance.wav", wav_bytes, "audio/wav")},
            timeout=30.0,
        )
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {resp.status_code}: {resp.text[:300]}",
                request=resp.request,
                response=resp,
            )
        data = resp.json()
        return str(data.get("text") or "").strip()

    async def _generate_and_speak(
        self,
        client: httpx.AsyncClient,
        on_audio_output: OnAudio,
        on_output_transcript: OnOutputTranscript,
        should_stop: Callable[[], bool],
    ) -> None:
        if not self.state.allow_speak or should_stop():
            return
        sys_prompt = update_prompt_gate(self._system_prompt, True) if self._system_prompt else ""
        messages = ([{"role": "system", "content": sys_prompt}] if sys_prompt else []) + list(self._history)
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": True,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        connect_kwargs: dict[str, Any] = {
            "additional_headers": {"Authorization": f"Bearer {self.api_key}"},
            "ping_interval": 20,
            "ping_timeout": 20,
        }
        if self.bypass_proxy:
            connect_kwargs["proxy"] = None

        full_text_parts: list[str] = []
        suppressed = False

        async with websockets.connect(self._build_tts_url(), **connect_kwargs) as ws:
            async def _recv_audio() -> None:
                nonlocal suppressed
                async for msg in ws:
                    if should_stop():
                        return
                    if isinstance(msg, (bytes, bytearray)):
                        if self.state.allow_speak:
                            await on_audio_output(bytes(msg))
                        else:
                            suppressed = True
                            return
                    else:
                        try:
                            evt = json.loads(msg)
                        except Exception:
                            continue
                        etype = str(evt.get("event") or evt.get("type") or "")
                        if etype in ("finish", "finished", "done", "error"):
                            return

            recv_task = asyncio.create_task(_recv_audio())
            try:
                async with client.stream(
                    "POST",
                    f"{self.chat_base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=60.0,
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", "replace")[:300]
                        raise RuntimeError(f"HTTP {resp.status_code}: {body}")
                    async for line in resp.aiter_lines():
                        if should_stop() or not self.state.allow_speak:
                            suppressed = not self.state.allow_speak
                            break
                        s = line.strip()
                        if not s.startswith("data:"):
                            continue
                        data_str = s[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            obj = json.loads(data_str)
                        except Exception:
                            continue
                        delta = (
                            obj.get("choices", [{}])[0]
                            .get("delta", {})
                            .get("content", "")
                        )
                        if delta:
                            full_text_parts.append(delta)
                            on_output_transcript(delta, False, False)
                            await ws.send(json.dumps({"event": "text", "text": delta}, ensure_ascii=False))
                await ws.send(json.dumps({"event": "finish_text"}))
                try:
                    await asyncio.wait_for(recv_task, timeout=20.0)
                except asyncio.TimeoutError:
                    recv_task.cancel()
            finally:
                if not recv_task.done():
                    recv_task.cancel()
                await asyncio.gather(recv_task, return_exceptions=True)

        full_text = "".join(full_text_parts).strip()
        if full_text:
            self._history.append({"role": "assistant", "content": full_text})
            self._trim_history()
            on_output_transcript(full_text, True, suppressed)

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
        self._system_prompt = system_prompt
        self._history.clear()
        self._pending_reply_cue = None
        self._last_allow = bool(self.state.allow_speak)
        cue_session = _CueSession(self)

        # 启动时验证一次 Key（GET /models），避免等到开口才发现 Key 失效
        async with httpx.AsyncClient(trust_env=not self.bypass_proxy, timeout=15.0) as client:
            check = await client.get(
                f"{self.chat_base_url}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            if check.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"HTTP {check.status_code}: {check.text[:300]}",
                    request=check.request,
                    response=check,
                )

            print(f"[引擎] DeepSeek 语音助手已连接 model={self.model} voice={self.voice}（ASR+Chat+TTS）")
            self.state.set_connection_info(True, f"已连麦（DeepSeek {self.model}）")
            buf = bytearray()
            silent_ticks = 0

            try:
                while not should_stop():
                    if on_tick is not None:
                        try:
                            await on_tick(cue_session)
                        except Exception:
                            pass

                    allow = bool(self.state.allow_speak)
                    if allow != self._last_allow:
                        self._last_allow = allow
                        if not allow:
                            self._pending_reply_cue = None

                    if self._pending_reply_cue is not None and allow:
                        self._pending_reply_cue = None
                        await self._generate_and_speak(
                            client, on_audio_output, on_output_transcript, should_stop
                        )
                        continue

                    pcm = await get_audio_chunk()
                    if pcm:
                        buf.extend(pcm)
                        silent_ticks = 0
                        if len(buf) < self.max_utter_bytes:
                            continue
                    else:
                        if not buf:
                            await asyncio.sleep(0.03)
                            continue
                        silent_ticks += 1
                        if silent_ticks < 2:
                            await asyncio.sleep(0.05)
                            continue

                    if len(buf) >= self.min_utter_bytes:
                        utter = bytes(buf)
                        buf.clear()
                        silent_ticks = 0
                        text = await self._transcribe_pcm(client, utter)
                        if text:
                            on_input_transcript(text, True)
                            self._history.append({"role": "user", "content": text})
                            self._trim_history()
                            if self.state.allow_speak:
                                await self._generate_and_speak(
                                    client, on_audio_output, on_output_transcript, should_stop
                                )
                    else:
                        buf.clear()
                        silent_ticks = 0
            finally:
                self.state.set_connection_info(False, "")
