from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from google import genai
from google.genai import types

from app.providers.base import (
    BaseRealtimeProvider,
    GetAudio,
    OnAudio,
    OnInputTranscript,
    OnOutputTranscript,
    OnTick,
)
from app.state import AppState


class GeminiLiveProvider(BaseRealtimeProvider):
    """Google Gemini Live（默认优先实现）。依据：https://ai.google.dev/gemini-api/docs/live

    v0.3：
    - 开启 context_window_compression（LiveConnectConfig / BidiGenerateContent 路径），
      降低长会上下文滚雪球导致的断连风险；不替代已有的断线记忆重连。
    - Gemini Live 没有与 OpenAI create_response=false 对等的官方参数；禁言仍靠
      系统提示 + activity 打断 + 丢弃播出。本地 VAD 减少静音推流（见 meeting）。
    - 输入保持 16 kHz。
    """

    name = "gemini"
    display_name = "Google Gemini Live"

    def __init__(self, api_key: str, cfg: dict[str, Any], state: AppState):
        if not api_key:
            raise ValueError("未配置 GEMINI_API_KEY")
        self.client = genai.Client(api_key=api_key)
        self.model = str(cfg.get("model") or cfg.get("live_model") or "gemini-live-1")
        self.voice = str(cfg.get("voice", "Kore"))
        self.language_code = str(cfg.get("language_code", "zh-Hans"))
        self.state = state
        self._input_buf: list[str] = []
        self._output_buf: list[str] = []
        self._sent_audio_in_turn = False

    def _live_config(self, system_prompt: str) -> types.LiveConnectConfig:
        compression = types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow(),
        )
        speech_kwargs: dict[str, Any] = {
            "voice_config": types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice)
            ),
        }
        # 部分 Gemini Live 模型不接受 "zh-Hans" 这类语言码；默认留空由提示词引导中文。
        if self.language_code and self.language_code.strip().lower() not in ("zh-hans", "zh", "auto"):
            speech_kwargs["language_code"] = self.language_code.strip()
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=types.Content(parts=[types.Part.from_text(text=system_prompt)]),
            speech_config=types.SpeechConfig(**speech_kwargs),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=compression,
        )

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
        config = self._live_config(system_prompt)
        async with self.client.aio.live.connect(model=self.model, config=config) as session:
            print(f"[引擎] Gemini Live 已连接 model={self.model} voice={self.voice}")
            self.state.set_connection_info(True, f"已连麦（{self.model}）")
            self._sent_audio_in_turn = False
            send_task = asyncio.create_task(self._send(session, get_audio_chunk, should_stop))
            recv_task = asyncio.create_task(
                self._recv(session, on_audio_output, on_input_transcript, on_output_transcript, should_stop)
            )
            gate_task = asyncio.create_task(self._gate(session, should_stop, on_tick))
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

    async def _send(self, session, get_audio_chunk, should_stop):
        import time

        zero_blob = types.Blob(data=b"\x00" * 3200, mime_type="audio/pcm;rate=16000")
        last_send_ts = time.monotonic()
        while not should_stop():
            pcm = await get_audio_chunk()
            now = time.monotonic()
            if pcm:
                await session.send_realtime_input(
                    audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                )
                last_send_ts = now
                self._sent_audio_in_turn = True
            else:
                if self._sent_audio_in_turn:
                    self._sent_audio_in_turn = False
                    try:
                        await session.send_realtime_input(audio_stream_end=True)
                    except Exception:
                        pass
                elif (now - last_send_ts) >= 12.0:
                    # 静音保活帧，降低长静默触发 1008 空闲超时断连的风险
                    try:
                        await session.send_realtime_input(audio=zero_blob)
                    except Exception:
                        pass
                    last_send_ts = now
                await asyncio.sleep(0.02)

    async def _gate(self, session, should_stop, on_tick):
        while not should_stop():
            # 禁言时不向自动 VAD 会话发 activity_start/end（会导致服务端 1007 断连），只丢弃播出。
            if self.state.consume_interrupt() and not self.state.allow_speak:
                self._output_buf.clear()
            if on_tick is not None:
                try:
                    await on_tick(session)
                except Exception:
                    pass
            await asyncio.sleep(0.05)

    async def _recv(self, session, on_audio_output, on_input_transcript, on_output_transcript, should_stop):
        while not should_stop():
            try:
                async for response in session.receive():
                    if should_stop():
                        return
                    sc = getattr(response, "server_content", None)
                    if sc is not None:
                        if getattr(sc, "interrupted", False):
                            self._output_buf.clear()
                            continue
                        inp = getattr(sc, "input_transcription", None)
                        if inp is not None:
                            text = getattr(inp, "text", None) or ""
                            finished = bool(getattr(inp, "finished", False))
                            if text:
                                self._input_buf.append(text)
                                on_input_transcript(text, False)
                            if finished:
                                full = "".join(self._input_buf).strip()
                                self._input_buf.clear()
                                if full:
                                    on_input_transcript(full, True)
                        out = getattr(sc, "output_transcription", None)
                        if out is not None:
                            text = getattr(out, "text", None) or ""
                            finished = bool(getattr(out, "finished", False))
                            allow = self.state.allow_speak
                            if text:
                                self._output_buf.append(text)
                                on_output_transcript(text, False, not allow)
                            if finished:
                                full = "".join(self._output_buf).strip()
                                self._output_buf.clear()
                                if full:
                                    on_output_transcript(full, True, not allow)
                        # 一轮结束时把缓冲里未标记 finished 的输入/输出转写全部落盘。
                        if getattr(sc, "turn_complete", False):
                            if self._input_buf:
                                full_in = "".join(self._input_buf).strip()
                                self._input_buf.clear()
                                if full_in:
                                    on_input_transcript(full_in, True)
                            if self._output_buf:
                                full_out = "".join(self._output_buf).strip()
                                self._output_buf.clear()
                                if full_out:
                                    on_output_transcript(full_out, True, not self.state.allow_speak)
                    data = getattr(response, "data", None)
                    if data:
                        if self.state.allow_speak:
                            await on_audio_output(data)
            except Exception:
                if should_stop():
                    return
                raise
