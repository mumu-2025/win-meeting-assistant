from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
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


def _log_runtime(msg: str) -> None:
    try:
        from datetime import datetime
        from pathlib import Path
        log_path = Path(__file__).resolve().parent.parent.parent / "运行日志.txt"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"{stamp} {msg}\n")
    except Exception:
        pass


def _new_event_id() -> str:
    return f"evt_{uuid.uuid4().hex[:12]}"


def resolve_qwen_audio_profile(model: str, voice: str = "") -> tuple[str, str, str]:
    """根据 Qwen-Omni-Realtime 型号自动匹配合法默认音色与音频格式。

    - 旧版 qwen3-omni-flash-realtime-2025-09-15：默认音色 Cherry，格式 pcm16 / pcm24。
    - 新版 qwen3.8 / qwen3.5-omni-flash-realtime：默认音色 Tina（传 Cherry 会报 1007 断连），
      格式 pcm / pcm。
    """
    m = (model or "").strip().lower()
    v = (voice or "").strip()
    is_legacy_qwen3 = ("qwen3-omni" in m) and ("3.5" not in m) and ("3.8" not in m)
    if is_legacy_qwen3:
        eff_voice = "Cherry" if (not v or v.lower() == "tina") else v
        return eff_voice, "pcm16", "pcm24"
    eff_voice = "Tina" if (not v or v.lower() == "cherry") else v
    return eff_voice, "pcm", "pcm"


class _QwenCueSession:
    """DashScope 专用提示代理：严禁发送不兼容的 conversation.item.create，始终发送完整 session.update。"""

    def __init__(self, provider: "QwenRealtimeProvider", ws):
        self._provider = provider
        self._ws = ws

    async def send_text_cue(self, text: str, *, request_response: bool = False) -> None:
        base_prompt = (
            update_prompt_gate(self._provider._system_prompt, bool(self._provider.state.allow_speak))
            if self._provider._system_prompt
            else ""
        )
        merged = f"{base_prompt}\n\n{text}".strip() if base_prompt else text
        try:
            payload = self._provider._build_session_payload(merged, include_audio_format=False)
            await self._ws.send(
                json.dumps(
                    {
                        "event_id": _new_event_id(),
                        "type": "session.update",
                        "session": payload,
                    },
                    ensure_ascii=False,
                )
            )
        except Exception:
            pass
        if (
            request_response
            and not self._provider.is_response_active
            and not self._provider._user_speaking
            and not self._provider._audio_is_playing()
        ):
            try:
                await self._ws.send(
                    json.dumps({"event_id": _new_event_id(), "type": "response.create"})
                )
            except Exception:
                pass

    async def cancel_active(self) -> None:
        self._provider._out_buf.clear()
        self._provider._last_ai_audio_ts = 0.0
        await self._provider._cancel(self._ws, force=True)


class QwenRealtimeProvider(BaseRealtimeProvider):
    """
    阿里云百炼 Qwen-Omni-Realtime（v2.1 默认适配官方主推 qwen3.8-omni-flash-realtime）。

    v2.1 基于官方文档与真机 Key 联调修复：
    - 默认模型升级为 qwen3.8-omni-flash-realtime + 官方默认音色 Tina + 格式 pcm
      （旧版 2025-09-15 在 server_vad 模式下因 gummy-realtime-v1 下线导致 0 转写 0 回复；
      旧版 qwen3-omni 仍通过 resolve_qwen_audio_profile 兼容 Cherry + pcm16/pcm24）。
    - 严格遵守 DashScope 握手生命周期：等待 session.created -> 发送 session.update -> 等待 session.updated -> 开始推音频。
    - 全部出站事件附带 event_id；会中 session.update 不再重复修改 audio_format（官方要求音频开始后不改格式）。
    - 完整解析 qwen3.8/3.5 的累计式输入转写字段 `text + stash`，监听 speech_started/stopped 与 transcription.failed。
    - 保持 server_vad 稳定，补发 1.5s 静音尾帧，AI 播音期与 response.done 后防回声。
    """

    name = "qwen"
    display_name = "阿里云百炼 Qwen Realtime"

    def __init__(self, api_key: str, cfg: dict[str, Any], state: AppState):
        if not api_key:
            raise ValueError("未配置 DASHSCOPE_API_KEY")
        self.api_key = api_key
        self.model = str(cfg.get("model") or "qwen3.8-omni-flash-realtime")
        raw_voice = str(cfg.get("voice") or "")
        self.voice, self.input_audio_format, self.output_audio_format = resolve_qwen_audio_profile(
            self.model, raw_voice
        )
        base_url = str(cfg.get("ws_url") or "wss://dashscope.aliyuncs.com/api-ws/v1/realtime").rstrip("/")
        self.ws_url = f"{base_url}?model={self.model}"
        self.bypass_proxy = bool(cfg.get("bypass_proxy", True))
        self.vad_threshold = float(cfg.get("vad_threshold", 0.2))
        self.vad_silence_ms = int(cfg.get("vad_silence_ms", 800))
        self.state = state
        self._out_buf: list[str] = []
        self._in_buf: list[str] = []
        self._in_last_preview: str = ""
        self._user_speaking: bool = False
        self._transcription_enabled: bool = True
        self._session_ok = False
        self._last_allow: bool | None = None
        self._speech_seen = False
        self._last_voice_ts: float = 0.0
        self._system_prompt = ""
        self._response_active = False
        self._response_started_ts: float = 0.0
        self._active_response_id: str | None = None
        self._last_cancel_ts: float = 0.0
        self._last_ai_audio_ts: float = 0.0
        self._silence_tail_chunks: int = 0
        self._server_vad_active: bool = False
        self._audio_is_playing: Callable[[], bool] = lambda: False
        self._stop_playback: Callable[[], None] = lambda: None

    @property
    def is_response_active(self) -> bool:
        return bool(self._response_active)

    def _server_vad(self) -> dict[str, Any]:
        return {
            "type": "server_vad",
            "threshold": self.vad_threshold,
            "prefix_padding_ms": 300,
            "silence_duration_ms": self.vad_silence_ms,
        }

    def _build_session_payload(
        self,
        system_prompt: str,
        *,
        include_transcription: bool = True,
        include_audio_format: bool = True,
    ) -> dict[str, Any]:
        sess: dict[str, Any] = {
            "modalities": ["text", "audio"],
            "voice": self.voice,
            "instructions": system_prompt,
            "turn_detection": self._server_vad(),
        }
        if include_audio_format:
            sess["input_audio_format"] = self.input_audio_format
            sess["output_audio_format"] = self.output_audio_format
        if include_transcription and self._transcription_enabled:
            # gummy-realtime-v1 已于 2026-10-10 下线（阿里云公告 aliyun.com/notice/118331），
            # 所有型号统一使用当前在线转写模型 qwen3-asr-flash-realtime。
            sess["input_audio_transcription"] = {"model": "qwen3-asr-flash-realtime"}
        return sess

    def _build_init_session_update(self, system_prompt: str, *, include_transcription: bool = True) -> dict[str, Any]:
        return {
            "event_id": _new_event_id(),
            "type": "session.update",
            "session": self._build_session_payload(
                system_prompt,
                include_transcription=include_transcription,
                include_audio_format=True,
            ),
        }

    async def _wait_for_event(self, ws, target_types: set[str], timeout_sec: float = 8.0) -> str | None:
        from app.api_errors import error_event_to_exception

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            rem = max(0.1, deadline - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
            except asyncio.TimeoutError:
                return None
            event = json.loads(raw)
            etype = str(event.get("type") or "")
            if etype == "error":
                print(f"[Qwen 报错] {json.dumps(event, ensure_ascii=False)}")
                raise error_event_to_exception(event)
            if etype in target_types:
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
        self._session_ok = False
        self._transcription_enabled = True
        self._in_buf.clear()
        self._out_buf.clear()
        self._in_last_preview = ""
        self._user_speaking = False
        self._response_active = False
        self._response_started_ts = 0.0
        self._active_response_id = None
        self._last_cancel_ts = 0.0
        self._last_ai_audio_ts = 0.0
        self._silence_tail_chunks = 0

        async with websockets.connect(self.ws_url, **connect_kwargs) as ws:
            # 1. 严格等待 session.created 后再发送完整 session.update
            await self._wait_for_event(ws, {"session.created"}, timeout_sec=8.0)
            session_update = self._build_init_session_update(system_prompt, include_transcription=True)
            await ws.send(json.dumps(session_update, ensure_ascii=False))
            # 2. 等待 session.updated 确认；若仅 input_audio_transcription 参数被拒，则自动降级重试一次
            try:
                upd_evt = await self._wait_for_event(ws, {"session.updated"}, timeout_sec=8.0)
            except Exception as exc:
                low_err = str(exc).lower()
                if any(k in low_err for k in ("input_audio_transcription", "gummy", "asr")):
                    _log_runtime(f"[Qwen 握手降级] 关闭 input_audio_transcription 重试：{exc}")
                    self._transcription_enabled = False
                    fallback_update = self._build_init_session_update(system_prompt, include_transcription=False)
                    await ws.send(json.dumps(fallback_update, ensure_ascii=False))
                    upd_evt = await self._wait_for_event(ws, {"session.updated"}, timeout_sec=8.0)
                else:
                    raise
            if upd_evt == "session.updated":
                self._session_ok = True
            self._server_vad_active = True
            print(
                f"[引擎] Qwen Realtime 已连接 model={self.model} voice={self.voice} "
                f"in_fmt={self.input_audio_format} out_fmt={self.output_audio_format}"
            )
            self.state.set_connection_info(True, f"已连麦（{self.model}）")

            cue_session = _QwenCueSession(self, ws)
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
                self._server_vad_active = False
                self.state.set_connection_info(False, "")
                for t in (send_task, recv_task, gate_task):
                    t.cancel()
                await asyncio.gather(send_task, recv_task, gate_task, return_exceptions=True)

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
            await ws.send(json.dumps({"event_id": _new_event_id(), "type": "response.cancel"}))
        except Exception:
            pass

    async def _clear_input_buffer(self, ws) -> None:
        try:
            await ws.send(json.dumps({"event_id": _new_event_id(), "type": "input_audio_buffer.clear"}))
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
        if allow and self._speech_seen and not self._server_vad_active:
            try:
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            except Exception:
                pass
            self._speech_seen = False
            self._last_voice_ts = 0.0
        # 关键修复：始终发送完整 session.update（保持 modalities/voice/audio_format/server_vad），
        # 避免 DashScope 中途省略字段导致丢失音频输出模态而不发声。
        if self._system_prompt:
            updated_prompt = update_prompt_gate(self._system_prompt, allow)
            session = self._build_session_payload(updated_prompt, include_audio_format=False)
            try:
                await ws.send(
                    json.dumps(
                        {
                            "event_id": _new_event_id(),
                            "type": "session.update",
                            "session": session,
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception:
                pass
        if not allow:
            await self._cancel(ws)
            await self._clear_input_buffer(ws)
            self._speech_seen = False
            self._last_voice_ts = 0.0

    async def _send(self, ws, get_audio_chunk, should_stop):
        zero_chunk = b"\x00" * 3200  # 100ms 16kHz 16-bit mono silence
        last_send_ts = time.monotonic()
        while not should_stop():
            pcm = await get_audio_chunk()
            now = time.monotonic()

            if self._response_active and self._response_started_ts and (now - max(self._response_started_ts, self._last_ai_audio_ts)) >= 12.0:
                # 防止漏发 response.done 导致 _response_active 卡死并永久屏蔽麦克风上行
                self._response_active = False
                self._response_started_ts = 0.0
                self._active_response_id = None

            # 仅在允许发言且 AI 播音期间屏蔽上行回声，避免自问自答和双语音重叠；
            # 阿明禁言期间持续推送音频，确保记录全部参会人发言！
            if self.state.allow_speak and (
                self._response_active
                or self._audio_is_playing()
                or (self._last_ai_audio_ts and (now - self._last_ai_audio_ts) < 0.6)
            ):
                await asyncio.sleep(0.02)
                continue

            if pcm:
                await ws.send(
                    json.dumps(
                        {
                            "event_id": _new_event_id(),
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(pcm).decode("utf-8"),
                        }
                    )
                )
                last_send_ts = now
                self._silence_tail_chunks = 15
                if not self.state.allow_speak and not self._server_vad_active:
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
                if not self.state.allow_speak and not self._server_vad_active:
                    await self._maybe_commit_muted(ws, now)
                elif self._silence_tail_chunks > 0:
                    # 补发静音尾帧，使服务端 server_vad 稳定检测到停顿并结束当前句
                    await ws.send(
                        json.dumps(
                            {
                                "event_id": _new_event_id(),
                                "type": "input_audio_buffer.append",
                                "audio": base64.b64encode(zero_chunk).decode("utf-8"),
                            }
                        )
                    )
                    last_send_ts = now
                    self._silence_tail_chunks -= 1
                    await asyncio.sleep(0.1)
                    continue
                elif self._server_vad_active and (now - last_send_ts) >= 8.0:
                    # 静音超过 8s 时补发 100ms 静音保活帧，避免触发 1008 Session closed due to client inactivity
                    await ws.send(
                        json.dumps(
                            {
                                "event_id": _new_event_id(),
                                "type": "input_audio_buffer.append",
                                "audio": base64.b64encode(zero_chunk).decode("utf-8"),
                            }
                        )
                    )
                    last_send_ts = now
                await asyncio.sleep(0.02)

    async def _gate(self, ws, cue_session, should_stop, on_tick):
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

    async def _recv(self, ws, on_audio_output, on_input_transcript, on_output_transcript, should_stop):
        async for message in ws:
            if should_stop():
                return
            event = json.loads(message)
            etype = str(event.get("type") or "")
            if etype in ("session.created", "session.updated"):
                self._session_ok = True
            elif etype == "input_audio_buffer.speech_started":
                self._user_speaking = True
            elif etype in ("input_audio_buffer.speech_stopped", "input_audio_buffer.committed"):
                self._user_speaking = False
            elif etype == "response.created":
                rid = str(event.get("response_id") or (event.get("response") or {}).get("id") or "")
                if not self.state.allow_speak:
                    await self._cancel(ws)
                    continue
                if self._response_active and self._active_response_id and rid and rid != self._active_response_id:
                    await self._cancel(ws, force=True)
                self._response_active = True
                self._response_started_ts = time.monotonic()
                if rid:
                    self._active_response_id = rid
            elif etype in ("response.done", "response.cancelled", "response.canceled"):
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
                # 仅在 response.done 且近期确有播音时清空输入缓冲，避免 response.cancelled 误清用户刚说的话
                if etype == "response.done" and self._last_ai_audio_ts > 0 and (time.monotonic() - self._last_ai_audio_ts) < 2.5:
                    await self._clear_input_buffer(ws)
            elif etype in ("response.audio.delta", "response.output_audio.delta"):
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
                delta = event.get("delta", "")
                if not delta:
                    continue
                pcm = base64.b64decode(delta)
                self._last_ai_audio_ts = time.monotonic()
                await on_audio_output(pcm)
            elif etype in (
                "response.audio_transcript.delta",
                "response.output_audio_transcript.delta",
                "response.text.delta",
                "response.output_text.delta",
            ):
                if not self.state.allow_speak:
                    self._out_buf.clear()
                    await self._cancel(ws)
                    continue
                self._response_started_ts = time.monotonic()
                text = event.get("delta", "")
                if text:
                    self._out_buf.append(text)
                    on_output_transcript(text, False, False)
            elif etype in (
                "response.audio_transcript.done",
                "response.output_audio_transcript.done",
                "response.text.done",
                "response.output_text.done",
            ):
                if not self.state.allow_speak:
                    self._out_buf.clear()
                    continue
                full = "".join(self._out_buf).strip() or str(event.get("transcript") or event.get("text") or "").strip()
                self._out_buf.clear()
                if full:
                    on_output_transcript(full, True, False)
            elif etype in (
                "conversation.item.input_audio_transcription.delta",
                "input_audio_transcription.delta",
            ):
                if "delta" in event and event.get("delta"):
                    delta_in = str(event.get("delta") or "")
                    self._in_buf.append(delta_in)
                    on_input_transcript(delta_in, False)
                elif "stash" in event or "text" in event:
                    # qwen3.8 / qwen3.5 官方累计预览格式：text + stash
                    cur = (str(event.get("text") or "") + str(event.get("stash") or "")).strip()
                    if cur:
                        diff = (
                            cur[len(self._in_last_preview) :]
                            if cur.startswith(self._in_last_preview)
                            else cur
                        )
                        self._in_last_preview = cur
                        if diff:
                            on_input_transcript(diff, False)
            elif etype in (
                "conversation.item.input_audio_transcription.completed",
                "input_audio_transcription.completed",
            ):
                text = (
                    str(event.get("transcript") or event.get("text") or "").strip()
                    or self._in_last_preview.strip()
                    or "".join(self._in_buf).strip()
                )
                self._in_last_preview = ""
                self._in_buf.clear()
                if text:
                    on_input_transcript(text, True)
            elif etype in (
                "conversation.item.input_audio_transcription.failed",
                "input_audio_transcription.failed",
            ):
                self._in_last_preview = ""
                self._in_buf.clear()
                raw_fail = json.dumps(event, ensure_ascii=False)
                print(f"[Qwen 转写异常] {raw_fail}")
                _log_runtime(f"[Qwen 转写异常] {raw_fail}")
            elif etype == "error":
                self._response_active = False
                self._response_started_ts = 0.0
                raw_err = json.dumps(event, ensure_ascii=False)
                print(f"[Qwen 报错] {raw_err}")
                _log_runtime(f"[Qwen 报错] {raw_err}")
                from app.api_errors import error_event_to_exception
                perr = error_event_to_exception(event)
                if perr.cause != "unknown" or not self._session_ok:
                    raise perr
