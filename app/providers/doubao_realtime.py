from __future__ import annotations

"""字节跳动 豆包 Realtime / 火山引擎 SeedRealtime 专用实时语音驱动（v2.1 官方协议对齐）。

基于火山引擎《端到端实时音视频通话（Seed-Realtime）》官方文档与实机联调验证：
- 默认地址：wss://openspeech.bytedance.com/api/v3/realtime（不拼 OpenAI 风格 ?model=）
- 鉴权请求头：X-Api-Key + X-Api-Connect-Id（随机 UUID）；
  若手动填写旧版 /realtime/dialogue 地址，则自动补充 X-Api-Resource-Id: volc.speech.dialog。
- 顶层事件严格限定为官方事件集：session.create / session.update / session.close /
  input_audio_buffer.append / input_audio_mute.commit / input_audio_unmute.commit /
  speech_text_buffer.commit / response.cancel。
- 严禁发送非官方事件 input_audio_buffer.clear 与 response.create（服务端会报 45000000
  unknown event name 并强断开）。
- 音频分片按 20ms（16kHz / 16-bit 单声道 = 640 字节）实时节奏推送，静音期发
  input_audio_mute.commit，恢复前发 input_audio_unmute.commit。
- 完整监听 response.canceled（美式单 l）、response.output_text.delta/done 及
  conversation.item.input_audio_transcription.delta（累计全文差量）/ completed。
"""

import asyncio
import base64
import json
import time
import uuid
from typing import Any, Callable, Optional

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


class _DoubaoCueSession:
    """兼容 MeetingController._send_text_cue 的轻量代理对象。"""

    def __init__(self, provider: "DoubaoSeedRealtimeProvider", ws):
        self._provider = provider
        self._ws = ws

    async def send_text_cue(
        self,
        text: str,
        *,
        request_response: bool = False,
        speak_text: str = "",
    ) -> None:
        await self._provider._send_cue_frame(
            self._ws,
            text,
            request_response=request_response,
            speak_text=speak_text,
        )

    async def cancel_active(self) -> None:
        self._provider._out_buf.clear()
        self._provider._last_ai_audio_ts = 0.0
        await self._provider._cancel(self._ws, force=True)


class DoubaoSeedRealtimeProvider(BaseRealtimeProvider):
    """火山引擎豆包 Realtime / SeedRealtime 端到端全双工实时语音引擎。"""

    name = "doubao"
    display_name = "字节跳动 豆包 Realtime"

    def __init__(self, api_key: str, cfg: dict[str, Any], state: AppState):
        if not api_key:
            raise ValueError("未配置 VOLC_API_KEY")
        self.api_key = api_key
        self.model = str(cfg.get("model") or "1.3.0.0")
        self.voice = str(cfg.get("voice") or "zh_male_yunzhou_jupiter_bigtts")
        self.ws_url = str(cfg.get("ws_url") or "wss://openspeech.bytedance.com/api/v3/realtime").strip()
        self.bypass_proxy = bool(cfg.get("bypass_proxy", True))
        self.state = state
        self._system_prompt = ""
        self._session_id = ""
        self._connect_id = ""
        self._out_buf: list[str] = []
        self._session_ok = False
        self._last_allow: bool | None = None
        self._response_active = False
        self._response_started_ts: float = 0.0
        self._active_response_id: str | None = None
        self._last_cancel_ts: float = 0.0
        self._last_ai_audio_ts: float = 0.0
        self._silence_tail_chunks: int = 0
        self._muted: bool = False
        self._user_speaking: bool = False
        self._last_asr_ts: float = 0.0
        self._in_last_delta: str = ""
        self._audio_is_playing: Callable[[], bool] = lambda: False
        self._stop_playback: Callable[[], None] = lambda: None

    @property
    def is_response_active(self) -> bool:
        return bool(self._response_active)

    def build_headers(self) -> dict[str, str]:
        self._connect_id = str(uuid.uuid4())
        headers = {
            "X-Api-Key": self.api_key,
            "X-Api-Connect-Id": self._connect_id,
        }
        if "/realtime/dialogue" in self.ws_url:
            headers["X-Api-Resource-Id"] = "volc.speech.dialog"
        return headers

    def _build_session_create_event(self, system_prompt: str) -> dict[str, Any]:
        # 注意：Seed-Realtime 官方 schema 不含 OpenAI 风格的 modalities/temperature/turn_detection，
        # 不要加这些字段，否则网关可能按「协议格式不被接受」拒绝（45000000 段）。
        return {
            "type": "session.create",
            "event_id": str(uuid.uuid4()),
            "session": {
                "model": self.model,
                "instructions": system_prompt,
                "audio": {
                    "input": {
                        "format": {"type": "pcm", "rate": TARGET_IN_RATE},
                    },
                    "output": {
                        "format": {"type": "pcm_s16le", "rate": 24000},
                        "voice": self.voice,
                    },
                },
            },
        }

    async def _send_cue_frame(
        self,
        ws,
        text: str,
        *,
        request_response: bool,
        speak_text: str = "",
    ) -> None:
        # 豆包 Seed-Realtime 官方协议无 response.create，conversation.item.create 仅用于
        # 成对 QA 历史上下文或 FC 回传（不触发播报），故这里统一用 session.update 更新提示词，
        # 并在允许且静默时用 speech_text_buffer.commit 播报对应内容（若未指定则用简短回应）。
        base_prompt = (
            update_prompt_gate(self._system_prompt, bool(self.state.allow_speak))
            if self._system_prompt
            else ""
        )
        snippet = (text or "").strip()
        if len(snippet) > 1600:
            snippet = snippet[:1600] + "…"
        merged = f"{base_prompt}\n\n{snippet}".strip() if base_prompt and snippet else (base_prompt or snippet)
        if merged:
            try:
                await ws.send(
                    json.dumps(
                        {
                            "type": "session.update",
                            "event_id": str(uuid.uuid4()),
                            "session": {"instructions": merged},
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception:
                pass
        if (
            request_response
            and not self._response_active
            and not self._user_speaking
            and not self._audio_is_playing()
            and (bool(speak_text.strip()) or (time.monotonic() - self._last_asr_ts) > 2.5)
        ):
            tts_text = speak_text.strip() or "我在听，大家请继续，或者直接问我问题。"
            if len(tts_text) > 500:
                tts_text = tts_text[:500] + "…"
            try:
                await ws.send(
                    json.dumps(
                        {
                            "type": "speech_text_buffer.commit",
                            "event_id": str(uuid.uuid4()),
                            "text": tts_text,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception:
                pass

    async def _apply_speak_gate(self, ws, allow: bool) -> None:
        instructions = update_prompt_gate(self._system_prompt, allow) if self._system_prompt else ""
        if instructions:
            try:
                await ws.send(
                    json.dumps(
                        {
                            "type": "session.update",
                            "event_id": str(uuid.uuid4()),
                            "session": {"instructions": instructions},
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception:
                pass
        if not allow:
            await self._cancel(ws)

    async def _cancel(self, ws, *, force: bool = False) -> None:
        now = time.monotonic()
        try:
            self._stop_playback()
        except Exception:
            pass
        self._response_active = False
        self._response_started_ts = 0.0
        self._active_response_id = None
        if not force and self._last_cancel_ts and (now - self._last_cancel_ts) < 0.5:
            return
        self._last_cancel_ts = now
        try:
            await ws.send(json.dumps({"type": "response.cancel", "event_id": str(uuid.uuid4())}))
        except Exception:
            pass

    async def _wait_for_session_created(self, ws, timeout_sec: float = 6.0) -> str | None:
        from app.api_errors import error_event_to_exception

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            rem = max(0.1, deadline - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
            except asyncio.TimeoutError:
                return None
            if isinstance(raw, (bytes, bytearray)):
                continue
            evt = json.loads(raw)
            etype = str(evt.get("type") or evt.get("event_type") or "")
            low = etype.lower()
            if low in ("error", "bad request", "connectionfailed", "sessionfailed") or (
                str(evt.get("code") or "") not in ("", "0", "200", "20000000")
            ):
                print(f"[豆包 Realtime 报错] {json.dumps(evt, ensure_ascii=False)}")
                raise error_event_to_exception(evt)
            if low in ("session.created", "session.updated", "sessionstarted", "connectionstarted"):
                self._session_ok = True
                return etype
        return None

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
        headers = self.build_headers()
        connect_kwargs: dict[str, Any] = {
            "additional_headers": headers,
            "ping_interval": 15,
            "ping_timeout": 30,
            "close_timeout": 5,
        }
        if self.bypass_proxy:
            connect_kwargs["proxy"] = None

        self._system_prompt = system_prompt
        self._session_id = str(uuid.uuid4())
        self._last_allow = bool(self.state.allow_speak)
        self._session_ok = False
        self._response_active = False
        self._response_started_ts = 0.0
        self._active_response_id = None
        self._last_cancel_ts = 0.0
        self._last_ai_audio_ts = 0.0
        self._silence_tail_chunks = 0
        self._muted = False
        self._user_speaking = False
        self._last_asr_ts = 0.0
        self._in_last_delta = ""

        async with websockets.connect(self.ws_url, **connect_kwargs) as ws:
            await ws.send(json.dumps(self._build_session_create_event(system_prompt), ensure_ascii=False))
            await self._wait_for_session_created(ws, timeout_sec=6.0)
            print(f"[引擎] 豆包 Realtime 已连接 url={self.ws_url} model={self.model}")
            self.state.set_connection_info(True, f"已连麦（{self.model}）")

            cue_session = _DoubaoCueSession(self, ws)
            send_task = asyncio.create_task(self._send(ws, get_audio_chunk, should_stop))
            recv_task = asyncio.create_task(
                self._recv(ws, on_audio_output, on_input_transcript, on_output_transcript, should_stop)
            )
            gate_task = asyncio.create_task(self._gate(ws, cue_session, should_stop, on_tick))
            try:
                done, _ = await asyncio.wait(
                    {send_task, recv_task, gate_task}, return_when=asyncio.FIRST_EXCEPTION
                )
                for t in done:
                    if t.exception() is not None:
                        raise t.exception()
            finally:
                self._response_active = False
                try:
                    await ws.send(json.dumps({"type": "session.close", "event_id": str(uuid.uuid4())}))
                    # 等 session.closed 确认，确保服务端立即释放会话并发配额（官方并发上限 5），
                    # 否则断线重连不断新建会话、旧会话仍占配额，最终触发「第 5 次重连」被拒。
                    await self._wait_for_close(ws, timeout_sec=2.0)
                except Exception:
                    pass
                self.state.set_connection_info(False, "")
                for t in (send_task, recv_task, gate_task):
                    t.cancel()
                await asyncio.gather(send_task, recv_task, gate_task, return_exceptions=True)

    async def _wait_for_close(self, ws, timeout_sec: float = 2.0) -> None:
        """阻塞读取直到收到 session.closed / connection.closed 或超时。"""
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
            except asyncio.TimeoutError:
                return
            if isinstance(raw, (bytes, bytearray)):
                continue
            try:
                evt = json.loads(raw)
            except Exception:
                continue
            etype = str(evt.get("type") or "").lower()
            if etype in ("session.closed", "sessionclosed", "connection.closed", "connectionclosed"):
                return

    async def _send(self, ws, get_audio_chunk, should_stop) -> None:
        frame_bytes = 640  # 20ms @ 16kHz 16-bit mono（官方推荐分片大小）
        zero_chunk = b"\x00" * frame_bytes
        while not should_stop():
            pcm = await get_audio_chunk()
            now = time.monotonic()

            if self._response_active and self._response_started_ts and (now - max(self._response_started_ts, self._last_ai_audio_ts)) >= 12.0:
                # 防止服务端漏发 response.done 导致 _response_active 卡死并永久屏蔽麦克风
                self._response_active = False
                self._response_started_ts = 0.0
                self._active_response_id = None

            # 仅在允许发言且 AI 正在回复/播音时屏蔽上行回声；
            # 阿明禁言期间持续推送所有参会人音频，确保发言 100% 被转写记录！
            if self.state.allow_speak and (
                self._response_active
                or self._audio_is_playing()
                or (self._last_ai_audio_ts and (now - self._last_ai_audio_ts) < 0.6)
            ):
                if not self._muted:
                    try:
                        await ws.send(json.dumps({"type": "input_audio_mute.commit", "event_id": str(uuid.uuid4())}))
                        self._muted = True
                    except Exception:
                        pass
                await asyncio.sleep(0.02)
                continue

            if pcm:
                if self._muted:
                    # 恢复上麦：先 unmute 再推音频（官方要求，静音期间服务端按「无音频」处理）
                    await ws.send(json.dumps({"type": "input_audio_unmute.commit", "event_id": str(uuid.uuid4())}))
                    self._muted = False
                # 按 20ms (640B) 切片并维持实时发送节奏，避免过快/过大包触发服务端报错
                slices = [pcm[i : i + frame_bytes] for i in range(0, len(pcm), frame_bytes)]
                for idx, part in enumerate(slices):
                    await ws.send(
                        json.dumps(
                            {
                                "type": "input_audio_buffer.append",
                                "event_id": str(uuid.uuid4()),
                                "audio": base64.b64encode(part).decode("utf-8"),
                            }
                        )
                    )
                    if idx + 1 < len(slices):
                        await asyncio.sleep(0.018)
                self._silence_tail_chunks = 50  # 50 * 20ms = 1.0s 静音尾帧
            elif self._silence_tail_chunks > 0:
                # 说话结束补发 1s 静音尾帧（20ms/帧实时节奏），供服务端稳定检测停顿并触发回复
                await ws.send(
                    json.dumps(
                        {
                            "type": "input_audio_buffer.append",
                            "event_id": str(uuid.uuid4()),
                            "audio": base64.b64encode(zero_chunk).decode("utf-8"),
                        }
                    )
                )
                self._silence_tail_chunks -= 1
                await asyncio.sleep(0.02)
            elif not self._muted:
                # 静音期改用官方 input_audio_mute.commit 告知服务端本端暂停上送音频，避免空闲超时断连。
                try:
                    await ws.send(json.dumps({"type": "input_audio_mute.commit", "event_id": str(uuid.uuid4())}))
                except Exception:
                    pass
                self._muted = True
                await asyncio.sleep(0.02)
            else:
                await asyncio.sleep(0.02)

    async def _gate(self, ws, cue_session, should_stop, on_tick) -> None:
        while not should_stop():
            allow = bool(self.state.allow_speak)
            if self._last_allow is None or allow != self._last_allow:
                self._last_allow = allow
                await self._apply_speak_gate(ws, allow)
            if self.state.consume_interrupt() and not allow:
                await self._cancel(ws)
            if on_tick is not None:
                try:
                    await on_tick(cue_session)
                except Exception:
                    pass
            await asyncio.sleep(0.05)

    async def _recv(self, ws, on_audio_output, on_input_transcript, on_output_transcript, should_stop) -> None:
        async for message in ws:
            if should_stop():
                return
            if isinstance(message, (bytes, bytearray)):
                self._response_active = True
                self._response_started_ts = time.monotonic()
                if self.state.allow_speak:
                    self._last_ai_audio_ts = time.monotonic()
                    await on_audio_output(bytes(message))
                else:
                    await self._cancel(ws)
                continue

            event = json.loads(message)
            etype = str(event.get("type") or event.get("event_type") or "")
            low = etype.lower()
            if low in ("session.created", "session.updated", "connectionstarted", "sessionstarted"):
                self._session_ok = True
                continue
            if low in ("error", "bad request", "connectionfailed", "sessionfailed") or (
                str(event.get("code") or "") not in ("", "0", "200", "20000000")
            ):
                self._response_active = False
                print(f"[豆包 Realtime 报错] {json.dumps(event, ensure_ascii=False)}")
                from app.api_errors import error_event_to_exception
                raise error_event_to_exception(event)
            if low in ("response.created", "response.output_audio.started"):
                rid = str(event.get("response_id") or (event.get("response") or {}).get("id") or "")
                if not self.state.allow_speak:
                    await self._cancel(ws)
                    continue
                if self._response_active and self._active_response_id and rid and rid != self._active_response_id:
                    # 防止两个 AI 响应同时播报：先掐断旧回复再切换到新回复
                    await self._cancel(ws, force=True)
                self._response_active = True
                self._response_started_ts = time.monotonic()
                if rid:
                    self._active_response_id = rid
                continue

            # 下行音频（校验 response_id 丢弃过期回复的迟到音频包）
            audio_b64 = ""
            if low in ("response.output_audio.delta", "response.audio.delta", "audio.stream", "ttsresponse"):
                audio_b64 = str(event.get("delta") or event.get("audio") or (event.get("data") or {}).get("audio") or "")
            if audio_b64:
                rid = str(event.get("response_id") or (event.get("response") or {}).get("id") or "")
                if not self.state.allow_speak:
                    await self._cancel(ws)
                    continue
                if self._active_response_id and rid and rid != self._active_response_id:
                    continue
                self._response_active = True
                self._response_started_ts = time.monotonic()
                if rid and not self._active_response_id:
                    self._active_response_id = rid
                pcm = base64.b64decode(audio_b64)
                self._last_ai_audio_ts = time.monotonic()
                await on_audio_output(pcm)
                continue

            # 用户输入转写：开始 / 流式增量（累计全文算差量）/ 完成 / 失败
            if low in ("conversation.item.input_audio_transcription.started", "input_audio_transcription.started"):
                self._user_speaking = True
                self._last_asr_ts = time.monotonic()
                self._in_last_delta = ""
                continue

            if low in ("conversation.item.input_audio_transcription.delta", "input_audio_transcription.delta"):
                self._last_asr_ts = time.monotonic()
                cur = str(event.get("delta") or event.get("text") or "").strip()
                if cur:
                    diff = cur[len(self._in_last_delta) :] if cur.startswith(self._in_last_delta) else cur
                    self._in_last_delta = cur
                    if diff:
                        on_input_transcript(diff, False)
                continue

            if low in (
                "conversation.item.input_audio_transcription.completed",
                "input_audio_transcription.completed",
                "asrinfo",
                "asrresponse",
            ):
                self._user_speaking = False
                self._last_asr_ts = time.monotonic()
                txt = str(
                    event.get("transcript")
                    or event.get("text")
                    or (event.get("payload_msg") or {}).get("text")
                    or self._in_last_delta
                    or ""
                ).strip()
                self._in_last_delta = ""
                if txt:
                    on_input_transcript(txt, True)
                continue

            if low in ("conversation.item.input_audio_transcription.failed", "input_audio_transcription.failed"):
                self._user_speaking = False
                self._in_last_delta = ""
                print(f"[豆包 ASR 异常] {json.dumps(event, ensure_ascii=False)}")
                continue

            # AI 文本输出（Seed-Realtime 1.3.0.0 实际下发 response.output_text.*）
            # 静默记录模式下严禁记录或回调未播出回复，并立即取消服务端生成
            if low in (
                "response.output_text.delta",
                "response.output_audio_transcript.delta",
                "response.audio_transcript.delta",
                "response.text.delta",
                "chatresponse",
            ):
                if not self.state.allow_speak:
                    self._out_buf.clear()
                    await self._cancel(ws)
                    continue
                delta = str(event.get("delta") or event.get("content") or event.get("text") or "")
                if delta:
                    self._out_buf.append(delta)
                    on_output_transcript(delta, False, False)
                continue

            if low in (
                "response.output_text.done",
                "response.output_audio_transcript.done",
                "response.audio_transcript.done",
                "response.text.done",
                "chatended",
                "ttsended",
            ):
                if not self.state.allow_speak:
                    self._out_buf.clear()
                    continue
                full = "".join(self._out_buf).strip() or str(event.get("transcript") or event.get("text") or "").strip()
                self._out_buf.clear()
                if full:
                    on_output_transcript(full, True, False)
                continue

            if low in ("response.done", "response.canceled", "response.cancelled"):
                rid = str(event.get("response_id") or (event.get("response") or {}).get("id") or "")
                if rid and self._active_response_id and rid != self._active_response_id:
                    continue
                self._response_active = False
                self._response_started_ts = 0.0
                self._active_response_id = None
                if not self.state.allow_speak:
                    self._out_buf.clear()
                    continue
                if self._out_buf:
                    full = "".join(self._out_buf).strip()
                    self._out_buf.clear()
                    if full:
                        on_output_transcript(full, True, False)
