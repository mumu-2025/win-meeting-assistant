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
from app.docx_report import write_summary_docx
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

    pause_tails = ("你暂停发言", "暂停发言", "停止发言", "先别说", "先暂停", "闭嘴", "别说了", "不要说了")
    for n in names:
        for tail in pause_tails:
            if (n + tail) in norm:
                return "pause"

    for n1 in names:
        for n2 in names:
            if (n1 + n2) in norm:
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

        docx_path = write_summary_docx(
            rec,
            str(result.get('summary') or ''),
            target_dir / '会后总结.docx',
            analysis=analysis,
            ai_name=self.cfg.assistant_name,
            summary_note=note,
            capture_mode=cap_mode,
            template_label=str(result.get('template_label') or ''),
        )
        return {
            **result,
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
        docx_path = None
        if save:
            docx_path = write_summary_docx(
                self.recorder,
                str(result.get('summary') or ''),
                self.recorder.session_dir / '会后总结.docx',
                analysis=self.last_analysis,
                ai_name=self.cfg.assistant_name,
                summary_note=note,
                capture_mode=self.capture_mode(),
                template_label=str(result.get('template_label') or ''),
            )
            self.last_docx = docx_path
            self.state.summary_docx = str(docx_path)
        return {
            **result,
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

    async def _on_tick(self, session) -> None:
        if self._pending_memory_cue and not self._memory_cue_sent:
            cue = (
                '【系统·断线记忆·静默】下面是断线前各方发言摘录，只供理解，不要开口复述：'
                + chr(10)
                + self._pending_memory_cue
            )
            await self._send_text_cue(session, cue, request_response=False)
            self._memory_cue_sent = True
            self._pending_memory_cue = ''
        allow = self.state.allow_speak
        nudged = self.state.consume_nudge()
        just_allowed = allow and not self._prev_allow
        if allow and (just_allowed or nudged):
            notes = self.recorder.recent_speaker_notes() if self.recorder is not None else '（尚无可用发言摘录）'
            if notes == '（尚无可用发言摘录）':
                cue = (
                    '【系统】现在允许你发言，用户希望你立刻回应一下。'
                    '目前还没有听到之前的发言内容，请用一句简短自然的话表示你在听，并邀请大家继续。'
                )
            else:
                cue = (
                    '【系统】现在允许你发言，请立刻接话。用即时口语参与，'
                    '场上真人数不固定，你是额外一方。'
                    '请根据下列各方发言做补全、纠偏与优化；不要只复述纪要。'
                    '若对方仍是混合标签，请从内容上区分不同观点。'
                    + chr(10)
                    + notes
                )
            await self._send_text_cue(session, cue, request_response=True)
        if (not allow) and self._prev_allow:
            await self._send_text_cue(
                session,
                '【系统】现在禁止发言。立即保持静默，不要再生成口头回复。',
                request_response=False,
            )
        self._prev_allow = allow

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
        if now - self._last_cmd_ts < 3.0:
            return
        self._last_cmd_ts = now
        self._wake_buf = ""
        name = self.cfg.assistant_name
        if cmd == "pause":
            if self.state.allow_speak:
                self.state.pause_assistant(f"收到「{name}你暂停发言」，已恢复禁言旁听")
                print(f"[口令] 收到暂停口令，{name}恢复静默旁听")
        elif cmd == "wake":
            res = self.state.wake_assistant(f"听到「{name}{name}」，已唤醒回答")
            if res.get("woken"):
                print(f"[口令] 听到「{name}{name}」，已唤醒{name}回答")
            else:
                print(f"[口令] 听到「{name}{name}」，但当前已勾选【{name}禁言】，忽略唤醒")

    async def _on_audio_out(self, pcm: bytes) -> None:
        if not self.state.allow_speak:
            return
        if self.recorder is not None:
            self.recorder.write_audio('ai', pcm)
        eng = self.audio
        if eng is not None:
            try:
                await asyncio.to_thread(eng.play_pcm24k, pcm)
            except Exception:
                pass

    def _on_input_transcript(self, text: str, is_done: bool) -> None:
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
        self.recorder.add_entry(
            role,  # type: ignore[arg-type]
            text.strip(),
            source='realtime_input_transcription_mixed',
            speaker_id=f'speaker_{speaker_idx:02d}' if speaker_idx > 0 else attr.speaker_id,
            attribution_note=attr.note,
            start_ts=start_ts,
            speaker_label=speaker_label,
        )
        self._speech_start = None
        self._in_start = None

    def _on_output_transcript(self, text: str, is_done: bool, suppressed: bool) -> None:
        if text and self._out_start is None:
            self._out_start = time.time()
        if not is_done or not text.strip():
            return
        if self.recorder is not None:
            self.recorder.add_entry(
                'ai',
                text.strip(),
                source='realtime_output_transcription',
                suppressed=suppressed,
                speaker_id='ai',
                attribution_note='AI为额外一方；suppressed=true表示禁言未播出',
                start_ts=self._out_start,
            )
        self._out_start = None

    async def _send_text_cue(self, session, text: str, request_response: bool | None = None) -> None:
        if request_response is None:
            request_response = bool(self.state.allow_speak)
        try:
            if hasattr(session, 'send_text_cue'):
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
