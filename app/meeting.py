from __future__ import annotations

import asyncio
import json
import re
import threading
from collections import deque
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np

from app.audio.engine import AudioEngine, auto_resolve_scene_audio, create_audio_engine
from app.audio.vad import AdaptiveVad, pcm16_rms
from app.config import AppConfig, build_system_prompt
from app.diarization import DiarizationConfig, PartyModel, assign_speakers, capability_blurb
from app.history import (
    list_meeting_sessions,
    load_recorder_from_session_dir,
    load_session_transcript_text,
)
from app.providers import create_realtime_provider
from app.session_recorder import SessionRecorder
from app.speaker_count import OnlineSpeakerTracker
from app.state import AppState, MeetingStatus
from app.summary import ask_transcript_question, generate_summary
from app.docx_report import build_summary_docx_filename, extract_meeting_topic, write_summary_docx
from app.post_analysis import PeriodicAnalyzer, analyze_recorder
import time


_CMD_STRIP_RE = re.compile(r"[\s，,。\.！!？?、；;：:\"'“”‘’（）()\[\]【】]+")


def detect_voice_command(
    text: str,
    assistant_name: str = "阿明",
) -> Literal["wake", "pause"] | None:
    """识别唤醒口令（“阿明阿明”）与暂停口令（“阿明你暂停发言”）。暂停优先于唤醒。"""
    norm = _CMD_STRIP_RE.sub("", text or "")
    if not norm:
        return None
    names = [assistant_name.strip()] if assistant_name.strip() else ["阿明"]
    if names[0] == "阿明":
        names.extend(["啊明", "阿铭", "啊铭"])

    pause_tails = (
        "暂停回答",
        "你暂停回答",
        "停止回答",
        "别回答了",
        "先别回答",
        "别回答",
        "暂停一下",
        "先停一下",
        "你暂停发言",
        "暂停发言",
        "停止发言",
        "先别说",
        "先暂停",
        "闭嘴",
        "别说了",
        "不要说了",
    )
    for n in names:
        for tail in pause_tails:
            if (n + tail) in norm:
                return "pause"

    wake_phrases: list[str] = []
    for n1 in names:
        for n2 in names:
            wake_phrases.append(n1 + n2)
        wake_phrases.extend([
            f"{n1}回答",
            f"{n1}你回答",
            f"请{n1}回答",
            f"让{n1}回答",
            f"{n1}发言",
            f"{n1}你发言",
            f"请{n1}发言",
            f"让{n1}发言",
        ])
    for phrase in wake_phrases:
        if phrase in norm:
            return "wake"
    return None


def _append_runtime_log(text: str) -> None:
    try:
        log_path = Path(__file__).resolve().parent.parent / "运行日志.txt"
        with log_path.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except Exception:
        pass


def _rms(pcm16: bytes) -> float:
    if not pcm16:
        return 0.0
    audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio))))


class MeetingController:
    def __init__(self, cfg: AppConfig, state: AppState):
        self.cfg = cfg
        self.state = state
        self.recorder: Optional[SessionRecorder] = None
        self.audio: Optional[AudioEngine] = None
        self.diarization = DiarizationConfig.from_dict(cfg.diarization)
        self.party_model = PartyModel(expected_human_count=self.diarization.expected_human_count)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._running_lock = threading.Lock()
        self._audio_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._analysis_lock = threading.Lock()
        self._mic_energy = 0.0
        self._loop_energy = 0.0
        self._live = None
        self._prev_allow = bool(state.allow_speak)
        self._pending_memory_cue = ''
        self._memory_cue_sent = False
        self._in_start: float | None = None
        self._out_start: float | None = None
        self._analyzer: PeriodicAnalyzer | None = None
        self.last_analysis = None
        self.last_docx: Path | None = None
        self._speech_start: float | None = None
        self._last_voice: float = 0.0
        # 自适应底噪本地 VAD：只减少向付费 API 推送的静音；录音分轨始终完整写入。
        self._vad = AdaptiveVad(
            mode=str(cfg.audio.get("vad_mode", "auto")),
            min_threshold=float(cfg.audio.get("vad_min_threshold", 120.0)),
            hangover_sec=float(cfg.audio.get("vad_hangover_sec", 1.0)),
            preroll_frames=4,
        )
        # 实时说话人追踪与近 15 秒音频滚动缓冲
        self._speaker_tracker = OnlineSpeakerTracker()
        self._mic_ring: deque[tuple[float, bytes]] = deque(maxlen=160)
        self._loop_ring: deque[tuple[float, bytes]] = deque(maxlen=160)
        # 语音口令检测缓冲与防抖冷却
        self._wake_buf: str = ""
        self._last_cmd_ts: float = 0.0
        # 多人连续提问按序排队（杜绝两个 AI 语音同时回答两个问题）
        self._pending_questions: deque[tuple[str, str]] = deque(maxlen=8)
        self._last_ai_busy_ts: float = 0.0
        # 人类发言绝对优先与严格按指令发言状态（v2.3.1）
        self._last_human_speech_ts: float = 0.0
        self._human_voiced_streak: int = 0
        self._barge_in_cancel_pending: bool = False
        self._current_answering_question: tuple[str, str] | None = None
        self._ai_spoke_in_turn: bool = False
        self._recent_unanswered_questions: deque[tuple[str, str]] = deque(maxlen=6)
        self._pending_web_cues: deque[str] = deque(maxlen=4)

    def session_root_dir(self) -> Path:
        session_root = Path(self.cfg.session.get('root_dir', 'sessions'))
        if not session_root.is_absolute():
            session_root = Path(__file__).resolve().parent.parent / session_root
        return session_root

    def start_meeting(self) -> dict[str, Any]:
        with self._running_lock:
            if self.state.meeting_status in (MeetingStatus.RUNNING, MeetingStatus.STARTING):
                return self.state.snapshot()
            try:
                self.cfg.require_key_for_provider()
            except RuntimeError as exc:
                raise RuntimeError('还没有填写当前模型的 API Key，请在窗口的「模型与密钥」里填写并保存。') from exc

            self._stop.clear()
            self._pending_memory_cue = ''
            self._memory_cue_sent = False
            self._speaker_tracker.reset()
            self._mic_ring.clear()
            self._loop_ring.clear()
            self._wake_buf = ''
            self._last_cmd_ts = 0.0
            self._pending_questions.clear()
            self._last_ai_busy_ts = 0.0
            self._last_human_speech_ts = 0.0
            self._human_voiced_streak = 0
            self._barge_in_cancel_pending = False
            self._current_answering_question = None
            self._ai_spoke_in_turn = False
            self._recent_unanswered_questions.clear()
            self._pending_web_cues.clear()
            self.last_analysis = None
            self.last_docx = None
            self._in_start = None
            self._out_start = None
            self._speech_start = None
            self._last_voice = 0.0
            self.state.summary_docx = None
            self.state.set_connection_info(False, '正在连接实时语音服务…')
            self.state.set_meeting_status(MeetingStatus.STARTING)
            session_root = self.session_root_dir()
            self.recorder = SessionRecorder(
                root_dir=session_root,
                assistant_name=self.cfg.assistant_name,
                save_audio_tracks=bool(self.cfg.session.get('save_audio_tracks', True)),
                input_sample_rate=16000,
                output_sample_rate=24000,
                party_blurb=capability_blurb(self.diarization),
            )
            session_dir = self.recorder.start()
            self.state.set_session_paths(str(session_dir), str(self.recorder.transcript_path))

            raw_audio = dict(self.cfg.audio or {})
            if str(raw_audio.get('capture_mode', '')).lower() == 'mock':
                effective_audio = raw_audio
                route_note = '模拟音频模式（仅用于自测）'
            else:
                scene = str(raw_audio.get('scene') or ('offline' if raw_audio.get('capture_mode') == 'mic_only' else 'online'))
                plan = auto_resolve_scene_audio(scene, raw_audio)
                effective_audio = dict(raw_audio)
                effective_audio.update({
                    'scene': plan.scene,
                    'capture_mode': plan.capture_mode,
                    'output_device_keyword': plan.output_device_keyword,
                    'meeting_output_device_keyword': plan.meeting_output_device_keyword,
                    'speakerphone_echo_guard': plan.speakerphone_echo_guard,
                    'ai_output_gain': plan.ai_output_gain,
                })
                route_note = plan.route_note
            self.state.set_audio_route_note(route_note)
            try:
                self.audio = create_audio_engine(effective_audio)
                self.audio.start()
            except Exception as exc:
                self._close_audio()
                if self.recorder is not None:
                    try:
                        self.recorder.stop()
                    except Exception:
                        pass
                self.state.set_meeting_status(MeetingStatus.IDLE, error=str(exc))
                raise

            self._thread = threading.Thread(target=self._thread_main, name='meeting-loop', daemon=True)
            self._thread.start()
            mode = str(getattr(self.audio, 'capture_mode', '') or effective_audio.get('capture_mode', 'wasapi_mix'))
            self._capture_mode = mode
            self._analyzer = PeriodicAnalyzer(
                lambda: self.recorder, self.state, mode, self.cfg.assistant_name,
                interval_sec=float(self.cfg.session.get('speaker_analysis_interval_sec', 10)),
            )
            self._analyzer.start()
            return self.state.snapshot()

    def capture_mode(self) -> str:
        return getattr(self, '_capture_mode', str(self.cfg.audio.get('capture_mode', 'wasapi_mix')))

    def rename_speaker(self, old_label: str, new_name: str) -> int:
        if self.recorder is None:
            return 0
        return self.recorder.rename_speaker(old_label, new_name)

    def add_bookmark(self, note: str = '') -> dict[str, Any]:
        if self.recorder is None:
            raise RuntimeError('请先点击「开始会议」，再标记重点。')
        bm = self.recorder.add_bookmark(note)
        return bm.to_dict()

    def _close_audio(self) -> None:
        with self._audio_lock:
            eng = self.audio
            self.audio = None
        if eng is not None:
            try:
                eng.close()
            except Exception as exc:
                print(f'[音频] 关闭异常：{exc}')

    def stop_meeting(self) -> dict[str, Any]:
        with self._stop_lock:
            if self._analyzer is not None:
                self._analyzer.stop()
                self._analyzer = None
            self._stop.set()
            self.state.set_meeting_status(MeetingStatus.STOPPING)
            if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
                self._thread.join(timeout=8.0)
            self._close_audio()
            if self.recorder is not None and self.recorder.active:
                self.recorder.stop()
            self._analyze_after_stop()
            self.state.set_meeting_status(MeetingStatus.IDLE)
            return self.state.snapshot()

    def _analyze_after_stop(self) -> None:
        with self._analysis_lock:
            if self.recorder is None or self.recorder.session_dir is None:
                return
            try:
                a = analyze_recorder(self.recorder, capture_mode=self.capture_mode(), ai_name=self.cfg.assistant_name)
                self.last_analysis = a
                if a is not None:
                    local_n = int(getattr(a, 'local_speakers_count', 1 if a.local_spoke else 0))
                    if self.capture_mode() == 'mic_only':
                        note = f'现场约 {local_n} 位，{self.cfg.assistant_name}不算'
                    else:
                        note = f'现场约 {local_n} + 线上约 {a.remote_speakers}，{self.cfg.assistant_name}不算'
                    self.state.set_people(a.human_count, a.remote_speakers, a.local_spoke, note=note)
                    print('[说话人] 识别到发言的真人约 %d 位（%s）' % (a.human_count, note))
            except Exception as exc:
                print('[说话人] 会后分析失败：%s' % exc)

    def get_transcript(self) -> dict[str, Any]:
        if self.recorder is None:
            return {
                'entries': [],
                'session_dir': self.state.session_dir,
                'party_model': self.party_model.describe(),
                'diarization': capability_blurb(self.diarization),
                'provider': self.cfg.provider,
            }
        return {
            'session_dir': str(self.recorder.session_dir) if self.recorder.session_dir else None,
            'transcript_path': str(self.recorder.transcript_path) if self.recorder.transcript_path else None,
            'entries': [e.to_dict() for e in self.recorder.entries],
            'party_model': self.party_model.describe(),
            'diarization': capability_blurb(self.diarization),
            'provider': self.cfg.provider,
        }

    def start_next_meeting(self, save_prev_summary: bool = True) -> dict[str, Any]:
        """结束并归档上一场会议后，立即在全新独立本地文件夹中开启下一场会议。"""
        # 先提前校验 API Key，避免停掉旧场后因缺 Key 无法开新场
        try:
            self.cfg.require_key_for_provider()
        except RuntimeError as exc:
            raise RuntimeError('还没有填写当前模型的 API Key，请在窗口的「模型与密钥」里填写并保存。') from exc

        prev_rec = self.recorder
        prev_had_docx = self.last_docx is not None
        prev_dir = str(prev_rec.session_dir) if (prev_rec is not None and prev_rec.session_dir is not None) else None
        prev_docx: str | None = str(self.last_docx) if self.last_docx is not None else None

        if self.state.meeting_status in (MeetingStatus.RUNNING, MeetingStatus.STARTING) or (
            prev_rec is not None and prev_rec.active
        ):
            self.stop_meeting()

        if prev_rec is not None and prev_rec.session_dir is not None:
            has_content = any(e.role != 'system' and e.text.strip() for e in prev_rec.entries) or bool(
                getattr(prev_rec, 'bookmarks', None)
            )
            if save_prev_summary and not prev_had_docx and has_content:
                try:
                    res = self.make_summary(save=True)
                    prev_docx = res.get('docx_path')
                except Exception as exc:
                    _append_runtime_log(f'[开启下一场] 归档上一场总结异常: {exc}')

        self.recorder = None
        self.last_analysis = None
        self.last_docx = None
        self._in_start = None
        self._out_start = None
        self._speech_start = None
        self._last_voice = 0.0
        self._pending_questions.clear()
        self._last_ai_busy_ts = 0.0
        self._last_human_speech_ts = 0.0
        self._human_voiced_streak = 0
        self._barge_in_cancel_pending = False
        self._current_answering_question = None
        self._ai_spoke_in_turn = False
        self._recent_unanswered_questions.clear()
        self._pending_web_cues.clear()
        self.state.reset_for_next_meeting()

        snap = self.start_meeting()
        snap['previous_session_dir'] = prev_dir
        snap['previous_summary_docx'] = prev_docx
        return snap

    def regenerate_session_summary(
        self,
        session_dir: str | Path,
        template_key: str | None = None,
    ) -> dict[str, Any]:
        """按指定纪要模板为当前或任意历史会议文件夹重新生成 summary.md 与 会后总结.docx。"""
        target_dir = Path(session_dir)
        if (
            self.recorder is not None
            and self.recorder.session_dir is not None
            and target_dir.resolve() == self.recorder.session_dir.resolve()
        ):
            return self.make_summary(save=True, template_key=template_key)

        rec, analysis = load_recorder_from_session_dir(
            target_dir, assistant_name=self.cfg.assistant_name
        )
        cap_mode = analysis.capture_mode if analysis is not None else self.capture_mode()
        if analysis is None and (
            (target_dir / "track_local_user.wav").exists()
            or (target_dir / "track_remote_or_room.wav").exists()
        ):
            try:
                analysis = analyze_recorder(
                    rec, capture_mode=cap_mode, ai_name=self.cfg.assistant_name
                )
            except Exception:
                analysis = None

        note = ''
        try:
            result = generate_summary(
                cfg=self.cfg,
                transcript_text=rec.export_for_summary(),
                out_path=target_dir / 'summary.md',
                template_key=template_key,
            )
        except Exception as exc:
            note = '总结没有生成成功：%s' % exc
            from app.summary import get_summary_template
            t_key, t_label, _ = get_summary_template(
                template_key or str((self.cfg.context or {}).get('summary_template') or 'general')
            )
            result = {
                'summary': '（本场总结未能生成，下面保留按说话人分开的发言记录。）',
                'provider': self.cfg.provider,
                'template_key': t_key,
                'template_label': t_label,
            }

        summary_text = str(result.get('summary') or '')
        fb_topic = str((self.cfg.context or {}).get('topic') or '')
        topic = extract_meeting_topic(summary_text, fallback_topic=fb_topic)
        docx_name = build_summary_docx_filename(rec, summary_text, fallback_topic=fb_topic)
        docx_path = write_summary_docx(
            rec,
            summary_text,
            target_dir / docx_name,
            analysis=analysis,
            ai_name=self.cfg.assistant_name,
            summary_note=note,
            capture_mode=cap_mode,
            template_label=str(result.get('template_label') or ''),
            meeting_topic=topic,
        )
        return {
            **result,
            'meeting_topic': topic,
            'summary_error': note,
            'saved_to': str(docx_path),
            'docx_path': str(docx_path),
        }

    def list_history(self, query: str = '') -> list[dict[str, Any]]:
        return list_meeting_sessions(self.session_root_dir(), query=query)

    def ask_question(self, question: str, session_id: str | None = None) -> dict[str, Any]:
        sid = (session_id or '').strip()
        transcript_text = ''
        target_id = sid
        if not sid or (self.recorder is not None and self.recorder.session_id == sid):
            if self.recorder is not None:
                transcript_text = self.recorder.export_for_summary()
                target_id = self.recorder.session_id
            elif self.state.session_dir:
                transcript_text = load_session_transcript_text(self.state.session_dir)
                target_id = Path(self.state.session_dir).name
        else:
            candidate = self.session_root_dir() / sid
            transcript_text = load_session_transcript_text(candidate)
        res = ask_transcript_question(cfg=self.cfg, transcript_text=transcript_text, question=question)
        res['session_id'] = target_id
        return res

    def make_summary(self, save: bool = True, template_key: str | None = None) -> dict[str, Any]:
        if self.recorder is None or self.recorder.session_dir is None:
            raise RuntimeError('还没有会议记录，无法总结。')
        if self.state.meeting_status in (MeetingStatus.RUNNING, MeetingStatus.STARTING):
            self.stop_meeting()
        elif self.last_analysis is None:
            self._analyze_after_stop()
        note = ''
        try:
            result = generate_summary(
                cfg=self.cfg,
                transcript_text=self.recorder.export_for_summary(),
                out_path=(self.recorder.session_dir / 'summary.md') if save else None,
                template_key=template_key,
            )
        except Exception as exc:
            note = '总结没有生成成功：%s' % exc
            result = {'summary': '（本场总结未能生成，下面保留按说话人分开的发言记录。）', 'provider': self.cfg.provider}
        summary_text = str(result.get('summary') or '')
        fb_topic = str((self.cfg.context or {}).get('topic') or '')
        topic = extract_meeting_topic(summary_text, fallback_topic=fb_topic)
        docx_path = None
        if save:
            docx_name = build_summary_docx_filename(self.recorder, summary_text, fallback_topic=fb_topic)
            docx_path = write_summary_docx(
                self.recorder,
                summary_text,
                self.recorder.session_dir / docx_name,
                analysis=self.last_analysis,
                ai_name=self.cfg.assistant_name,
                summary_note=note,
                capture_mode=self.capture_mode(),
                template_label=str(result.get('template_label') or ''),
                meeting_topic=topic,
            )
            self.last_docx = docx_path
            self.state.summary_docx = str(docx_path)
        return {
            **result,
            'meeting_topic': topic,
            'summary_error': note,
            'saved_to': str(docx_path) if docx_path else None,
            'docx_path': str(docx_path) if docx_path else None,
        }

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._async_main())
        except Exception as exc:
            self.state.set_meeting_status(MeetingStatus.ERROR, error=str(exc))
            print(f'[会议] 异常退出: {exc}')

    async def _async_main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.state.attach_async_events()
        self.state.set_meeting_status(MeetingStatus.RUNNING)
        self._prev_allow = self.state.allow_speak

        delay = float(self.cfg.reconnect.get('initial_delay_sec', 1.5))
        max_delay = float(self.cfg.reconnect.get('max_delay_sec', 15.0))
        reconnect = bool(self.cfg.reconnect.get('enabled', True))
        attempt = 0

        while not self._stop.is_set():
            is_reconnect = attempt > 0
            notes = self.recorder.recent_speaker_notes() if self.recorder else ''
            empty = '（尚无可用发言摘录）'
            if is_reconnect and notes and notes != empty:
                nlines = notes.count(chr(10)) + 1
                print(f'[记忆恢复] 断线重连：静默注入近期 {nlines} 条分角色发言上下文')
            prompt = build_system_prompt(
                self.cfg,
                allow_speak=self.state.allow_speak,
                speaker_notes=notes,
            )
            if is_reconnect:
                prompt += (
                    chr(10) + chr(10) +
                    '【断线恢复】以上摘录是断线前的会议记忆，仅供接上上下文。'
                    '不要复读；不要因看到记忆就主动发言；仍遵守当前允许发言状态。'
                )
            live = create_realtime_provider(self.cfg, self.state)
            prov_label = getattr(live, 'display_name', None) or self.cfg.provider_label
            # 挂载音频播放状态查询与瞬时停播回调，供单响应锁与防回声使用
            live._audio_is_playing = lambda: bool(self.audio and getattr(self.audio, 'is_playing', False))  # type: ignore[attr-defined]
            live._stop_playback = lambda: self.audio.stop_playback() if self.audio is not None else None  # type: ignore[attr-defined]
            self._live = live
            self._pending_memory_cue = notes if is_reconnect else ''
            self._memory_cue_sent = False
            try:
                await live.run_session(
                    system_prompt=prompt,
                    get_audio_chunk=self._get_audio,
                    on_audio_output=self._on_audio_out,
                    on_input_transcript=self._on_input_transcript,
                    on_output_transcript=self._on_output_transcript,
                    should_stop=lambda: self._stop.is_set(),
                    on_tick=self._on_tick,
                )
                delay = float(self.cfg.reconnect.get('initial_delay_sec', 1.5))
            except Exception as exc:
                from app.api_errors import explain, is_permanent
                msg = explain(exc, prov_label)
                _append_runtime_log(f'[实时连接异常] {type(exc).__name__}: {exc} | {msg.replace(chr(10), " ")}')
                if self._stop.is_set() or not reconnect or is_permanent(exc):
                    print('[连接失败] ' + msg.replace(chr(10), ' '))
                    self.state.set_connection_info(False, msg.splitlines()[0])
                    if not self._stop.is_set():
                        self.state.set_meeting_status(MeetingStatus.ERROR, error=msg)
                        self._stop.set()
                    break
                self.state.last_error = msg
                attempt += 1
                first_line = msg.splitlines()[0] if msg else str(exc)
                self.state.set_connection_info(False, f'第 {attempt} 次重连中（{delay:.1f}s）：{first_line}')
                print(f'[重连] 第 {attempt} 次，{delay:.1f}s 后重试：{exc}')
                # 可中断分片休眠：点击「结束会议并总结」时无需苦等 8~15s
                deadline = time.monotonic() + delay
                while not self._stop.is_set() and time.monotonic() < deadline:
                    await asyncio.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
                delay = min(delay * 2, max_delay)
            finally:
                self._live = None

        if self.recorder and self.recorder.active:
            self.recorder.stop()
        self._close_audio()
        if self.state.meeting_status != MeetingStatus.ERROR:
            self.state.set_meeting_status(MeetingStatus.IDLE)

    def _is_ai_busy(self) -> bool:
        live_busy = bool(getattr(self._live, 'is_response_active', False))
        audio_busy = bool(self.audio is not None and getattr(self.audio, 'is_playing', False))
        if live_busy or audio_busy:
            self._last_ai_busy_ts = time.monotonic()
            return True
        return False

    def _is_human_speaking_or_recent(self, grace_sec: float = 1.5) -> bool:
        if bool(getattr(self.state, 'vad_voiced', False)):
            return True
        if bool(getattr(self._live, '_user_speaking', False)):
            return True
        if self._last_human_speech_ts > 0.0 and (time.monotonic() - self._last_human_speech_ts) < grace_sec:
            return True
        return False

    async def _cancel_active_response(self, session) -> None:
        if self.audio is not None:
            try:
                self.audio.stop_playback()
            except Exception:
                pass
        try:
            if hasattr(session, 'cancel_active'):
                await session.cancel_active()
            elif self._live is not None and hasattr(self._live, 'cancel_active'):
                self._live.cancel_active()
        except Exception:
            pass
        if self._live is not None:
            for attr, val in (
                ('_response_active', False),
                ('_response_started_ts', 0.0),
                ('_last_ai_audio_ts', 0.0),
            ):
                if hasattr(self._live, attr):
                    try:
                        setattr(self._live, attr, val)
                    except Exception:
                        pass

    async def _prepare_web_context(self, query: str) -> str:
        from app.web_search import (
            get_cached_web_search,
            is_web_search_enabled,
            search_web_for_meeting,
            should_search_web,
        )

        if not is_web_search_enabled(self.cfg) or not should_search_web(query):
            return ''
        # Gemini Live 会话内自带原生 GoogleSearch 工具：仅复用静默预取缓存（零延迟），否则直接交由原生工具实时检索
        if self.cfg.provider.lower().strip() == 'gemini':
            cached = get_cached_web_search(query, self.cfg)
            if cached is not None and cached.ok and cached.summary:
                return f'【实时联网检索参考（来源：{cached.source}）】{cached.summary}'
            return ''
        try:
            res = await asyncio.to_thread(search_web_for_meeting, query, self.cfg, timeout_sec=15.0)
        except Exception:
            return ''
        if res.ok and res.summary:
            return f'【实时联网检索结果（来源：{res.source}）】{res.summary}'
        return ''

    def _has_external_web_key(self) -> bool:
        return bool(self.cfg.dashscope_api_key or self.cfg.gemini_api_key)

    def _prefetch_web_search_silent(self, query: str) -> None:
        """静默记录期在后台预热联网搜索缓存，不触发任何 AI 回复，提升后续点名回答速度。"""
        from app.web_search import is_web_search_enabled, search_web_for_meeting, should_search_web

        if not is_web_search_enabled(self.cfg) or not should_search_web(query):
            return
        if not self._has_external_web_key():
            return

        def _worker() -> None:
            try:
                search_web_for_meeting(query, self.cfg, timeout_sec=15.0)
            except Exception:
                pass

        threading.Thread(target=_worker, name='web-search-prefetch', daemon=True).start()

    def _schedule_bg_web_search(self, query: str) -> None:
        from app.web_search import is_web_search_enabled, search_web_for_meeting, should_search_web

        if self.cfg.provider.lower().strip() == 'gemini':
            return
        if not is_web_search_enabled(self.cfg) or not should_search_web(query):
            return
        if not self._has_external_web_key():
            return

        def _worker() -> None:
            try:
                res = search_web_for_meeting(query, self.cfg, timeout_sec=15.0)
                if res.ok and res.summary:
                    cue = (
                        f'【实时联网检索结果（静默补充，供回答刚才问题参考，来源：{res.source}）】\n'
                        f'问题：{query}\n'
                        f'摘要：{res.summary}'
                    )
                    self._pending_web_cues.append(cue)
            except Exception:
                pass

        threading.Thread(target=_worker, name='web-search-bg', daemon=True).start()

    async def _on_tick(self, session) -> None:
        if self._barge_in_cancel_pending:
            self._barge_in_cancel_pending = False
            await self._cancel_active_response(session)

        if self._pending_memory_cue and not self._memory_cue_sent:
            cue = (
                '【系统·断线记忆·静默】下面是断线前各方发言摘录，只供理解，不要开口复述：'
                + chr(10)
                + self._pending_memory_cue
            )
            await self._send_text_cue(session, cue, request_response=False)
            self._memory_cue_sent = True
            self._pending_memory_cue = ''

        while self._pending_web_cues:
            web_cue = self._pending_web_cues.popleft()
            await self._send_text_cue(session, web_cue, request_response=False)

        allow = self.state.allow_speak
        nudged, wake_source = self.state.consume_nudge_with_source()
        just_allowed = allow and not self._prev_allow
        busy = self._is_ai_busy()

        if allow and (just_allowed or nudged):
            self._ai_spoke_in_turn = False
            notes = self.recorder.recent_speaker_notes() if self.recorder is not None else '（尚无可用发言摘录）'
            if nudged and wake_source == 'voice':
                # 语音唤醒时用户的提问本身已在服务端触发回复，绝不再补发 request_response=True 导致双语音重叠；
                # 对真实 Gemini Live 会话（无 send_text_cue 且仅有 send_client_content），不再插入未闭合 turn_complete=False 文本块干扰语音流与 GoogleSearch 触发。
                is_raw_gemini_live = (
                    (not hasattr(session, 'send_text_cue'))
                    and hasattr(session, 'send_client_content')
                )
                if not is_raw_gemini_live:
                    cue = (
                        '【系统】用户已明确允许你发言回答。请结合会前材料与实时联网信息自然作答；'
                        '材料外的问题也请正面回答，严禁以“先推进正事”拒答。'
                        '若有多位不同说话人提问，请按顺序逐一挨个作答，不要抢答或同时回答两个问题。'
                        + ('' if notes == '（尚无可用发言摘录）' else (chr(10) + notes))
                    )
                    await self._send_text_cue(session, cue, request_response=False)
            elif nudged and wake_source == 'manual' and self._recent_unanswered_questions:
                # 将静默期间累积的最多 3 条最近问题移入顺序队列，等待人类说完后挨个作答
                recent_qs = list(self._recent_unanswered_questions)[-3:]
                self._recent_unanswered_questions.clear()
                for spk, qt in recent_qs:
                    if not self._pending_questions or self._pending_questions[-1] != (spk, qt):
                        self._pending_questions.append((spk, qt))
            elif not busy:
                if notes == '（尚无可用发言摘录）':
                    cue = (
                        '【系统】现在允许你发言，用户希望你立刻回应一下。'
                        '目前还没有听到之前的发言内容，请用一句简短自然的话表示你在听，并邀请大家继续。'
                    )
                else:
                    cue = (
                        '【系统】现在允许你发言，请立刻接话。用即时口语参与，'
                        '场上真人数不固定，你是额外一方。'
                        '请结合会前材料与实时联网信息，根据下列各方发言做补全、纠偏与优化；'
                        '材料外问题也请正面解答，严禁以“先推进正事”拒答。'
                        '若有多位不同说话人提问，请逐一挨个作答。'
                        + chr(10)
                        + notes
                    )
                await self._send_text_cue(session, cue, request_response=True)

        if allow and self._pending_questions and not busy:
            # 人类发言绝对优先：人类仍在说话或停止未满 1.5 秒，暂缓作答；满足条件后逐个出队
            human_busy = self._is_human_speaking_or_recent(1.5)
            ai_gap_ok = (not self._last_ai_busy_ts) or (time.monotonic() - self._last_ai_busy_ts) >= 0.8
            if (not human_busy) and ai_gap_ok:
                q_speaker, q_text = self._pending_questions.popleft()
                self._current_answering_question = (q_speaker, q_text)
                web_ctx = await self._prepare_web_context(q_text)
                prov_name = self.cfg.provider.lower().strip()
                if prov_name == 'gemini' and not web_ctx:
                    from app.web_search import is_web_search_enabled
                    if is_web_search_enabled(self.cfg):
                        cue = (
                            f'【系统·按序逐个作答】现在轮到单独回答「{q_speaker}」的问题：{q_text}\n'
                            '请结合【会前背景资料与术语】作答；如涉及材料之外的问题或最新/实时信息，'
                            '请直接调用你的 Google Search 实时联网搜索工具查询最新内容并正面回答，'
                            '严禁以“先推进正事 / 回归会议主题”推脱或拒答。回答完这一位再处理下一位。'
                        )
                    else:
                        cue = (
                            f'【系统·按序逐个作答】现在轮到单独回答「{q_speaker}」的问题：{q_text}\n'
                            '请结合【会前背景资料与术语】与自身知识正面回答，严禁以“先推进正事”推脱或拒答。'
                            '回答完这一位再处理下一位。'
                        )
                else:
                    cue = (
                        f'【系统·按序逐个作答】现在轮到单独回答「{q_speaker}」的问题：{q_text}\n'
                        '请结合【会前背景资料与术语】以及下方联网检索结果（如有）正面回答，'
                        '材料之外的问题也请直接解答，严禁以“先推进正事”推脱或拒答。'
                        '回答完这一位再处理下一位，不要跳题或同时回答多个问题。'
                    )
                    if web_ctx:
                        cue += '\n' + web_ctx
                speak_text = ''
                if prov_name == 'doubao':
                    speak_text = await asyncio.to_thread(
                        self._compose_doubao_speak_text, q_speaker, q_text, web_ctx
                    )
                await self._send_text_cue(session, cue, request_response=True, speak_text=speak_text)
        elif (
            allow
            and getattr(self.state, 'auto_mute_after_reply', True)
            and self._ai_spoke_in_turn
            and not busy
            and not self._pending_questions
            and not self._is_human_speaking_or_recent(1.2)
            and self._last_ai_busy_ts > 0.0
            and (time.monotonic() - self._last_ai_busy_ts) >= 1.5
        ):
            self._ai_spoke_in_turn = False
            self.state.pause_assistant(f'{self.cfg.assistant_name}已完成本轮回答，自动恢复静默记录')

        if (not allow) and self._prev_allow:
            self._pending_questions.clear()
            self._current_answering_question = None
            self._ai_spoke_in_turn = False
            self._barge_in_cancel_pending = False
            if self.audio is not None:
                try:
                    self.audio.stop_playback()
                except Exception:
                    pass
            await self._send_text_cue(
                session,
                '【系统】现在禁止发言。立即保持静默，不要再生成口头回复。',
                request_response=False,
            )
        self._prev_allow = allow

    def _compose_doubao_speak_text(self, q_speaker: str, q_text: str, web_ctx: str) -> str:
        """为豆包 Seed-Realtime 排队单题播报生成真实口语回答（优先综合材料+记录+联网结果，失败则安全回退）。"""
        has_text_llm_key = bool(
            self.cfg.dashscope_api_key or self.cfg.gemini_api_key or self.cfg.volc_api_key
        )
        if has_text_llm_key:
            try:
                from app.config import format_context_block
                from app.summary import _call_provider_text_llm

                ctx_block = format_context_block(self.cfg, max_bg_chars=3000)
                notes = self.recorder.recent_speaker_notes() if self.recorder is not None else ''
                prompt = (
                    f'你是名叫「{self.cfg.assistant_name}」的参会助手，请直接用口语正面回答「{q_speaker}」的问题：'
                    f'{q_text}\n'
                    '要求：\n'
                    '1. 简洁自然，80~200 字，适合直接语音播报，不要用 Markdown 符号；\n'
                    '2. 问到会议材料内容时结合材料回答，问到材料外或实时信息时直接正面回答并结合下方联网结果；\n'
                    '3. 严禁以“先推进正事/回到会议主题”推脱或拒答。\n'
                    + ((ctx_block + '\n') if ctx_block else '')
                    + ((web_ctx + '\n') if web_ctx else '')
                    + ((f'近期会议发言：\n{notes}\n') if notes and notes != '（尚无可用发言摘录）' else '')
                )
                ans, _meta = _call_provider_text_llm(self.cfg, prompt, empty_placeholder='')
                clean = re.sub(r'[#*`]+', '', (ans or '')).strip()
                clean = re.sub(r'\s+', ' ', clean)
                if clean:
                    if len(clean) > 260:
                        clean = clean[:260] + '…'
                    return clean
            except Exception:
                pass
        if web_ctx:
            body = re.sub(r'^【[^】]+】', '', web_ctx).strip()
            if len(body) > 220:
                body = body[:220] + '…'
            return f'回答{q_speaker}的问题，结合最新联网信息：{body}'
        return f'关于{q_speaker}提到的“{q_text[:30]}”，我收到啦，大家请继续补充细节或让我展开分析。'

    async def _get_audio(self) -> Optional[bytes]:
        eng = self.audio
        if eng is None:
            await asyncio.sleep(0.05)
            return None
        try:
            chunk = await asyncio.to_thread(eng.read_chunk, 0.2)
        except Exception:
            await asyncio.sleep(0.05)
            return None
        if chunk is None:
            return None
        now = time.time()
        res = self._vad.process(chunk.mic_pcm16, chunk.loopback_pcm16, chunk.mixed_pcm16, now)
        self._mic_energy = 0.85 * self._mic_energy + 0.15 * res.mic_rms
        self._loop_energy = 0.85 * self._loop_energy + 0.15 * res.loop_rms
        self.state.set_audio_levels(
            mic_level=res.mic_level,
            loop_level=res.loop_level,
            vad_active=res.active,
            vad_voiced=res.voiced,
            mic_threshold=res.mic_threshold,
            loop_threshold=res.loop_threshold,
        )
        if res.voiced:
            if self._speech_start is None or (self._last_voice and now - self._last_voice > 1.2):
                self._speech_start = now
            self._last_voice = now
            self._last_human_speech_ts = time.monotonic()
            # 人类发言绝对优先：允许发言且 AI 正在说话时，连续 2 帧人声立即停播让路并重排被打断的问题
            if self.state.allow_speak and self._is_ai_busy():
                self._human_voiced_streak += 1
                if self._human_voiced_streak >= 2:
                    if self.audio is not None:
                        try:
                            self.audio.stop_playback()
                        except Exception:
                            pass
                    if self._live is not None:
                        for attr, val in (
                            ('_response_active', False),
                            ('_response_started_ts', 0.0),
                            ('_last_ai_audio_ts', 0.0),
                        ):
                            if hasattr(self._live, attr):
                                try:
                                    setattr(self._live, attr, val)
                                except Exception:
                                    pass
                    self._barge_in_cancel_pending = True
                    if self._current_answering_question is not None:
                        interrupted_q = self._current_answering_question
                        self._current_answering_question = None
                        if not self._pending_questions or self._pending_questions[0] != interrupted_q:
                            self._pending_questions.appendleft(interrupted_q)
                    self._human_voiced_streak = 0
                    self.state.last_wake_event = (
                        f'检测到人类发言，{self.cfg.assistant_name}已暂缓回答，等待说完后依次作答'
                    )
            else:
                self._human_voiced_streak = 0
        else:
            self._human_voiced_streak = 0
        # 录音始终完整保存（含静音），不因本地 VAD 丢文件。
        self._mic_ring.append((now, chunk.mic_pcm16))
        self._loop_ring.append((now, chunk.loopback_pcm16))
        if self.recorder is not None:
            self.recorder.write_audio('local_user', chunk.mic_pcm16)
            self.recorder.write_audio('remote_or_room', chunk.loopback_pcm16)
        return res.audio_to_send

    def _slice_audio_for_utterance(self, start_ts: float, end_ts: float, channel: str) -> bytes:
        ring = self._mic_ring if channel == 'local' else self._loop_ring
        s = start_ts - 0.35
        e = end_ts + 0.15
        parts = [pcm for ts, pcm in list(ring) if s <= ts <= e and pcm]
        if not parts:
            # 回退：取最近 1.5 秒
            parts = [pcm for ts, pcm in list(ring)[-15:] if pcm]
        return b"".join(parts)

    def _check_voice_command(self, text: str) -> None:
        if not text:
            return
        self._wake_buf = (self._wake_buf + text)[-40:]
        cmd = detect_voice_command(self._wake_buf, self.cfg.assistant_name)
        if cmd is None:
            return
        now = time.time()
        # 暂停口令放宽防抖至 0.8s，确保刚唤醒发声 1 秒内喊「阿明暂停回答」也能立刻静默
        cooldown = 0.8 if cmd == "pause" else 3.0
        if now - self._last_cmd_ts < cooldown:
            return
        self._last_cmd_ts = now
        self._wake_buf = ""
        name = self.cfg.assistant_name
        if cmd == "pause":
            was_active = bool(self.state.allow_speak) or self._is_ai_busy()
            if self.audio is not None:
                try:
                    self.audio.stop_playback()
                except Exception:
                    pass
            self._pending_questions.clear()
            self._current_answering_question = None
            self._ai_spoke_in_turn = False
            if self._live is not None:
                for attr, val in (
                    ('_response_active', False),
                    ('_response_started_ts', 0.0),
                    ('_last_ai_audio_ts', 0.0),
                ):
                    if hasattr(self._live, attr):
                        try:
                            setattr(self._live, attr, val)
                        except Exception:
                            pass
                if hasattr(self._live, 'cancel_active'):
                    try:
                        self._live.cancel_active()
                    except Exception:
                        pass
            self._barge_in_cancel_pending = True
            if was_active:
                self.state.pause_assistant(f"听到「{name}暂停回答」，已马上静默")
                print(f"[口令] 听到暂停口令，{name}已马上静默")
        elif cmd == "wake":
            res = self.state.wake_assistant(f"听到「{name}{name}」，已唤醒回答")
            if res.get("woken"):
                print(f"[口令] 听到「{name}{name}」，已唤醒{name}回答")
            else:
                print(f"[口令] 听到「{name}{name}」，但当前已勾选【{name}禁言】，忽略唤醒")

    async def _on_audio_out(self, pcm: bytes) -> None:
        eng = self.audio
        if not self.state.allow_speak:
            if eng is not None:
                try:
                    eng.stop_playback()
                except Exception:
                    pass
            return
        self._last_ai_busy_ts = time.monotonic()
        if self.recorder is not None:
            self.recorder.write_audio('ai', pcm)
        if eng is not None:
            try:
                # WindowsAudioEngine.play_pcm24k 现为非阻塞入队，避免阻塞 WebSocket 读循环造成卡顿/断连
                eng.play_pcm24k(pcm)
            except Exception:
                pass

    def _on_input_transcript(self, text: str, is_done: bool) -> None:
        if text:
            self._last_human_speech_ts = time.monotonic()
        if text and self._in_start is None:
            self._in_start = time.time()
        if text:
            self._check_voice_command(text)
        if not is_done:
            if text:
                print(text, end='', flush=True)
            return
        print()
        if self.recorder is None or not text.strip():
            self._in_start = None
            return
        start_ts = self._in_start or self._speech_start or time.time()
        now_ts = time.time()
        attr = assign_speakers(
            cfg=self.diarization,
            mic_energy=self._mic_energy,
            loop_energy=self._loop_energy,
        )
        channel = 'local' if (self.capture_mode() == 'mic_only' or attr.role == 'local_user') else 'remote'
        role = 'local_user' if channel == 'local' else 'remote_or_room'
        utter_pcm = self._slice_audio_for_utterance(start_ts, now_ts, channel)
        speaker_label, speaker_idx = self._speaker_tracker.identify(
            utter_pcm, sample_rate=16000, channel_hint=channel
        )
        clean_txt = text.strip()
        self.recorder.add_entry(
            role,  # type: ignore[arg-type]
            clean_txt,
            source='realtime_input_transcription_mixed',
            speaker_id=f'speaker_{speaker_idx:02d}' if speaker_idx > 0 else attr.speaker_id,
            attribution_note=attr.note,
            start_ts=start_ts,
            speaker_label=speaker_label,
        )
        is_pure_cmd = detect_voice_command(clean_txt, self.cfg.assistant_name) is not None and len(clean_txt) <= 10
        if (not is_pure_cmd) and len(clean_txt) >= 3:
            if self.state.allow_speak:
                if self._is_ai_busy() or self._pending_questions or self._barge_in_cancel_pending:
                    if not self._pending_questions or self._pending_questions[-1] != (speaker_label, clean_txt):
                        self._pending_questions.append((speaker_label, clean_txt))
                else:
                    self._schedule_bg_web_search(clean_txt)
            elif len(clean_txt) >= 4:
                if not self._recent_unanswered_questions or self._recent_unanswered_questions[-1] != (speaker_label, clean_txt):
                    self._recent_unanswered_questions.append((speaker_label, clean_txt))
                # 静默记录期预先后台缓存联网摘要（不触发任何回复）
                self._prefetch_web_search_silent(clean_txt)
        self._speech_start = None
        self._in_start = None

    def _on_output_transcript(self, text: str, is_done: bool, suppressed: bool) -> None:
        # 静默记录模式下彻底不记录任何「未播出」的 AI 回复
        if suppressed or not self.state.allow_speak:
            self._out_start = None
            return
        if text and self._out_start is None:
            self._out_start = time.time()
        if not is_done or not text.strip():
            return
        self._ai_spoke_in_turn = True
        self._current_answering_question = None
        if self.recorder is not None:
            self.recorder.add_entry(
                'ai',
                text.strip(),
                source='realtime_output_transcription',
                suppressed=False,
                speaker_id='ai',
                attribution_note='AI为额外一方',
                start_ts=self._out_start,
            )
        self._out_start = None

    async def _send_text_cue(
        self,
        session,
        text: str,
        request_response: bool | None = None,
        *,
        speak_text: str = '',
    ) -> None:
        if request_response is None:
            request_response = bool(self.state.allow_speak)
        try:
            if hasattr(session, 'send_text_cue'):
                if speak_text:
                    await session.send_text_cue(
                        text,
                        request_response=bool(request_response),
                        speak_text=speak_text,
                    )
                else:
                    await session.send_text_cue(text, request_response=bool(request_response))
                return
            if hasattr(session, 'send_client_content'):
                from google.genai import types

                content = types.Content(role='user', parts=[types.Part.from_text(text=text)])
                await session.send_client_content(turns=content, turn_complete=bool(request_response))
                return
            if hasattr(session, 'send_realtime_input'):
                await session.send_realtime_input(text=text)
                return
            if request_response and getattr(self._live, 'is_response_active', False):
                return
            await session.send(
                json.dumps(
                    {
                        'type': 'conversation.item.create',
                        'item': {
                            'type': 'message',
                            'role': 'user',
                            'content': [{'type': 'input_text', 'text': text}],
                        },
                    },
                    ensure_ascii=False,
                )
            )
            if request_response:
                await session.send(json.dumps({'type': 'response.create'}))
        except Exception:
            pass
