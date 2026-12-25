from __future__ import annotations

"""会后（或会中定期）分析：自动估计真人发言人数，并给每条记录标上说话人。"""

import threading
from pathlib import Path

from app.session_recorder import SessionRecorder
from app.speaker_count import (
    SpeakerAnalysis,
    analyze_session,
    assign_local_label,
    assign_remote_label,
    save_analysis,
)

AI_LABEL = "阿明"


def label_entries(recorder: SessionRecorder, analysis: SpeakerAnalysis, ai_name: str = AI_LABEL) -> None:
    base = recorder.started_unix
    lag = 1.0  # 转写通常比说话稍晚到达
    for e in recorder.entries:
        if e.role == "system":
            e.speaker_label = "系统"
            continue
        if e.role == "ai":
            e.speaker_label = ai_name
            continue
        s = max(0.0, (e.start_ts or e.ts) - base)
        t_end = max(s, (e.ts or e.start_ts) - base)
        if e.role == "local_user":
            label, idx = assign_local_label(analysis, s - lag, t_end + 0.3)
            if idx > 0:
                e.raw_speaker_label = label
                e.speaker_label = recorder.resolve_speaker_label(label)
                e.speaker_id = "speaker_%02d" % idx
            elif not e.speaker_label:
                e.raw_speaker_label = e.raw_speaker_label or "说话人1"
                e.speaker_label = recorder.resolve_speaker_label(e.raw_speaker_label)
            continue
        label, idx = assign_remote_label(analysis, s - lag, t_end + 0.3)
        if idx > 0:
            e.raw_speaker_label = label
            e.speaker_label = recorder.resolve_speaker_label(label)
            e.speaker_id = "speaker_%02d" % idx
        elif not e.speaker_label:
            e.raw_speaker_label = e.raw_speaker_label or label
            e.speaker_label = recorder.resolve_speaker_label(e.raw_speaker_label)
            e.speaker_id = "remote_unknown"


def analyze_recorder(
    recorder: SessionRecorder,
    *,
    capture_mode: str = "wasapi_mix",
    ai_name: str = AI_LABEL,
) -> SpeakerAnalysis | None:
    if recorder.session_dir is None:
        return None
    if recorder.active:
        recorder.flush_tracks()
    analysis = analyze_session(recorder.session_dir, capture_mode=capture_mode)
    label_entries(recorder, analysis, ai_name=ai_name)
    save_analysis(recorder.session_dir, analysis)
    recorder.rewrite_files()
    return analysis


def people_text(analysis: SpeakerAnalysis | None, capture_mode: str = "wasapi_mix") -> str:
    if analysis is None:
        return "识别到的真人：分析中"
    n = analysis.human_count
    parts = []
    if analysis.local_spoke:
        parts.append("本机 1")
    parts.append("对方约 %d" % analysis.remote_speakers)
    extra = ""
    if capture_mode == "mic_only":
        extra = "（只用麦克风时，房间里其他人也会进麦克风，无法分开）"
    return "识别到发言的真人：%d 位（%s，阿明不算）%s" % (n, " + ".join(parts), extra)


class PeriodicAnalyzer:
    """会中每隔一段时间分析已保存的音频，更新人数与说话人标签。"""

    def __init__(self, get_recorder, state, capture_mode: str, ai_name: str, interval_sec: float = 20.0):
        self.get_recorder = get_recorder
        self.state = state
        self.capture_mode = capture_mode
        self.ai_name = ai_name
        self.interval = interval_sec
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="speaker-analyzer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=6.0)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            rec = self.get_recorder()
            if rec is None or not rec.active or rec.session_dir is None:
                continue
            try:
                a = analyze_recorder(rec, capture_mode=self.capture_mode, ai_name=self.ai_name)
                if a is not None and hasattr(self.state, "set_people"):
                    local_n = int(getattr(a, "local_speakers_count", 1 if a.local_spoke else 0))
                    if self.capture_mode == "mic_only":
                        note = f"现场约 {local_n} 位，{self.ai_name}不算"
                    else:
                        note = f"现场约 {local_n} + 线上约 {a.remote_speakers}，{self.ai_name}不算"
                    self.state.set_people(a.human_count, a.remote_speakers, a.local_spoke, note=note)
            except Exception as exc:
                print("[说话人] 会中分析失败：%s" % exc)
