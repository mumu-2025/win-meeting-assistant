from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class MeetingStatus(str, Enum):
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


Listener = Callable[[dict[str, Any]], None]


@dataclass
class AppState:
    """进程内共享状态：发言闸门、会议状态、当前会话路径。"""

    allow_speak: bool = False
    meeting_status: MeetingStatus = MeetingStatus.IDLE
    session_dir: str | None = None
    transcript_path: str | None = None
    last_error: str | None = None
    started_at: float | None = None
    assistant_name: str = "阿明"
    live_model: str = "gemini-live-1"
    provider: str = "gemini"
    provider_label: str = "Google Gemini Live"
    api_base: str = "http://127.0.0.1:8765"
    human_count: int | None = None
    remote_speakers: int | None = None
    local_spoke: bool | None = None
    people_note: str = ""
    summary_docx: str | None = None
    hard_muted: bool = False
    auto_mute_after_reply: bool = True
    connected: bool = False
    connection_detail: str = ""
    last_wake_event: str = ""
    audio_route_note: str = ""
    mic_level: float = 0.0
    loop_level: float = 0.0
    vad_active: bool = False
    vad_voiced: bool | None = None
    vad_threshold_mic: float = 0.0
    vad_threshold_loop: float = 0.0
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _listeners: list[Listener] = field(default_factory=list, repr=False)
    _speak_event: asyncio.Event | None = field(default=None, repr=False)
    _interrupt_event: asyncio.Event | None = field(default=None, repr=False)
    _nudge_pending: bool = field(default=False, repr=False)
    last_wake_source: str = ""

    def attach_async_events(self) -> None:
        """在 asyncio 事件循环线程中调用一次。"""
        self._speak_event = asyncio.Event()
        self._interrupt_event = asyncio.Event()
        if self.allow_speak:
            self._speak_event.set()

    def add_listener(self, fn: Listener) -> None:
        with self._lock:
            self._listeners.append(fn)

    def _notify(self) -> None:
        snapshot = self.snapshot()
        for fn in list(self._listeners):
            try:
                fn(snapshot)
            except Exception:
                pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "allow_speak": self.allow_speak,
                "meeting_status": self.meeting_status.value,
                "session_dir": self.session_dir,
                "transcript_path": self.transcript_path,
                "last_error": self.last_error,
                "started_at": self.started_at,
                "assistant_name": self.assistant_name,
                "live_model": self.live_model,
                "provider": self.provider,
                "provider_label": self.provider_label,
                "api_base": self.api_base,
                "uptime_sec": (time.time() - self.started_at) if self.started_at else 0,
                "human_count": self.human_count,
                "remote_speakers": self.remote_speakers,
                "local_spoke": self.local_spoke,
                "people_note": self.people_note,
                "summary_docx": self.summary_docx,
                "hard_muted": self.hard_muted,
                "auto_mute_after_reply": self.auto_mute_after_reply,
                "connected": self.connected,
                "connection_detail": self.connection_detail,
                "last_wake_event": self.last_wake_event,
                "audio_route_note": self.audio_route_note,
                "mic_level": self.mic_level,
                "loop_level": self.loop_level,
                "vad_active": self.vad_active,
            }

    def set_connection_info(self, connected: bool, detail: str = "") -> None:
        with self._lock:
            self.connected = bool(connected)
            self.connection_detail = str(detail or "")
        self._notify()

    def set_audio_route_note(self, note: str) -> None:
        with self._lock:
            self.audio_route_note = str(note or "")
        self._notify()

    def set_hard_muted(self, muted: bool) -> dict[str, Any]:
        """选中「阿明禁言」时强制禁言（喊唤醒词也不醒）；取消选中则进入待唤醒旁听态。"""
        with self._lock:
            self.hard_muted = bool(muted)
            if muted:
                self._nudge_pending = False
                self.last_wake_event = "已开启阿明禁言（只听不说）"
            else:
                self.last_wake_event = "已解除禁言，喊「阿明阿明」可唤醒"
        return self.set_allow_speak(False)

    def set_auto_mute_after_reply(self, enabled: bool) -> dict[str, Any]:
        """设置是否在完成本轮回答后自动恢复静默记录。"""
        with self._lock:
            self.auto_mute_after_reply = bool(enabled)
        self._notify()
        return self.snapshot()

    def wake_assistant(self, reason: str = "听到「阿明阿明」，已唤醒", *, source: str = "voice") -> dict[str, Any]:
        """语音唤醒：若处于「阿明禁言」状态则忽略。"""
        with self._lock:
            if self.hard_muted:
                snap = self.snapshot()
                snap["woken"] = False
                return snap
            self._nudge_pending = True
            self.last_wake_source = source
            self.last_wake_event = reason
        snap = self.set_allow_speak(True)
        snap["woken"] = True
        return snap

    def pause_assistant(self, reason: str = "收到暂停口令，已恢复静默旁听") -> dict[str, Any]:
        """语音暂停：恢复只听不说（不强制勾选禁言，之后仍可喊唤醒词再唤醒）。"""
        with self._lock:
            self._nudge_pending = False
            self.last_wake_event = reason
        return self.set_allow_speak(False)

    def set_audio_levels(
        self,
        *,
        mic_level: float,
        loop_level: float,
        vad_active: bool,
        vad_voiced: bool,
        mic_threshold: float = 0.0,
        loop_threshold: float = 0.0,
    ) -> None:
        """轻量更新音量与 VAD 状态，不触发全量 listener 广播。"""
        with self._lock:
            self.mic_level = float(mic_level)
            self.loop_level = float(loop_level)
            self.vad_active = bool(vad_active)
            self.vad_voiced = bool(vad_voiced)
            self.vad_threshold_mic = float(mic_threshold)
            self.vad_threshold_loop = float(loop_threshold)

    def request_speak_now(self) -> dict[str, Any]:
        """打开允许发言开关，并请求阿明立刻接话一次。"""
        with self._lock:
            self._nudge_pending = True
            self.last_wake_source = "manual"
        return self.set_allow_speak(True)

    def consume_nudge(self) -> bool:
        nudged, _src = self.consume_nudge_with_source()
        return nudged

    def consume_nudge_with_source(self) -> tuple[bool, str]:
        with self._lock:
            if self._nudge_pending:
                self._nudge_pending = False
                src = self.last_wake_source or "manual"
                self.last_wake_source = ""
                return True, src
            return False, ""

    def set_allow_speak(self, allow: bool) -> dict[str, Any]:
        with self._lock:
            changed = self.allow_speak != allow
            self.allow_speak = allow
        if self._speak_event is not None:
            if allow:
                self._speak_event.set()
            else:
                self._speak_event.clear()
                if self._interrupt_event is not None:
                    self._interrupt_event.set()
        self._notify()
        snap = self.snapshot()
        snap["changed"] = changed
        return snap

    def toggle_allow_speak(self) -> dict[str, Any]:
        with self._lock:
            return self.set_allow_speak(not self.allow_speak)

    def set_meeting_status(self, status: MeetingStatus, *, error: str | None = None) -> None:
        with self._lock:
            self.meeting_status = status
            if error is not None:
                self.last_error = error
            if status == MeetingStatus.RUNNING and self.started_at is None:
                self.started_at = time.time()
            if status == MeetingStatus.IDLE:
                self.started_at = None
        self._notify()

    def set_session_paths(self, session_dir: str | None, transcript_path: str | None) -> None:
        with self._lock:
            self.session_dir = session_dir
            self.transcript_path = transcript_path
        self._notify()

    def consume_interrupt(self) -> bool:
        if self._interrupt_event is None:
            return False
        if self._interrupt_event.is_set():
            self._interrupt_event.clear()
            return True
        return False

    def set_people(self, human_count: int, remote_speakers: int, local_spoke: bool, note: str = "") -> None:
        with self._lock:
            self.human_count = human_count
            self.remote_speakers = remote_speakers
            self.local_spoke = local_spoke
            self.people_note = note
        self._notify()

    def reset_for_next_meeting(self) -> None:
        """开启下一场会议前重置单场状态，确保与上一场完全隔离。"""
        with self._lock:
            self.allow_speak = False
            self._nudge_pending = False
            self.session_dir = None
            self.transcript_path = None
            self.summary_docx = None
            self.last_error = None
            self.started_at = None
            self.human_count = None
            self.remote_speakers = None
            self.local_spoke = None
            self.people_note = ""
            self.connected = False
            self.connection_detail = ""
            self.last_wake_event = ""
            self.mic_level = 0.0
            self.loop_level = 0.0
            self.vad_active = False
            self.vad_voiced = None
        if self._speak_event is not None:
            self._speak_event.clear()
        self._notify()
