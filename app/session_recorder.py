from __future__ import annotations

import json
import struct
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np

from app.diarization import capability_blurb

SpeakerRole = Literal["local_user", "remote_or_room", "ai", "system"]

ROLE_LABELS = {
    "local_user": "本机用户",
    "remote_or_room": "对方（内录）",
    "ai": "AI参会者",
    "system": "系统",
}


@dataclass
class TranscriptEntry:
    ts: float
    role: SpeakerRole
    text: str
    source: str = ""
    suppressed: bool = False
    speaker_id: str = ""
    attribution_note: str = ""
    # 该句开始时间（首次收到这句转写的时刻）；ts 为该句转写完成的时刻
    start_ts: float = 0.0
    # 会后分析或改名后的显示用说话人标签，如 说话人1 / 王总 / A1 / 阿明
    speaker_label: str = ""
    # 不可变原始说话人标识（如 说话人1），用于可逆改名及同名多段声纹自动编号溯源
    raw_speaker_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["role_label"] = ROLE_LABELS.get(self.role, self.role)
        d["iso_time"] = datetime.fromtimestamp(self.ts).strftime("%Y-%m-%d %H:%M:%S")
        return d


class PcmWavWriter:
    def __init__(self, path: Path, sample_rate: int, channels: int = 1):
        self.path = path
        self.sample_rate = sample_rate
        self.channels = channels
        self._frames = 0
        self._fh = path.open("wb")
        self._write_header(0)

    def _write_header(self, data_size: int) -> None:
        byte_rate = self.sample_rate * self.channels * 2
        block_align = self.channels * 2
        self._fh.seek(0)
        self._fh.write(b"RIFF")
        self._fh.write(struct.pack("<I", 36 + data_size))
        self._fh.write(b"WAVEfmt ")
        self._fh.write(
            struct.pack(
                "<IHHIIHH",
                16,
                1,
                self.channels,
                self.sample_rate,
                byte_rate,
                block_align,
                16,
            )
        )
        self._fh.write(b"data")
        self._fh.write(struct.pack("<I", data_size))

    def write(self, pcm16: bytes) -> None:
        if not pcm16:
            return
        self._fh.write(pcm16)
        self._frames += len(pcm16) // 2

    def close(self) -> None:
        self._write_header(self._frames * 2)
        self._fh.flush()
        self._fh.close()


@dataclass
class Bookmark:
    ts: float
    note: str = ""
    speaker_label: str = ""
    context_excerpt: str = ""
    raw_speaker_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["iso_time"] = datetime.fromtimestamp(self.ts).strftime("%Y-%m-%d %H:%M:%S")
        return d


@dataclass
class SessionRecorder:
    """记录支撑 AI 拟人即时发言与会后回顾；真人数 N 可变，AI 另算一方。"""

    root_dir: Path
    assistant_name: str = "阿明"
    save_audio_tracks: bool = True
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    party_blurb: str = ""

    session_id: str = field(default="")
    session_dir: Path | None = field(default=None, init=False)
    transcript_path: Path | None = field(default=None, init=False)
    entries: list[TranscriptEntry] = field(default_factory=list, init=False)
    bookmarks: list[Bookmark] = field(default_factory=list, init=False)
    speaker_aliases: dict[str, str] = field(default_factory=dict, init=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    _writers: dict[str, PcmWavWriter] = field(default_factory=dict, init=False)
    _active: bool = field(default=False, init=False)
    started_unix: float = field(default=0.0, init=False)
    stopped_unix: float = field(default=0.0, init=False)

    def start(self) -> Path:
        with self._lock:
            self.root_dir.mkdir(parents=True, exist_ok=True)
            base_id = datetime.now().strftime("%Y%m%d_%H%M%S")
            candidate = base_id
            seq = 2
            while (self.root_dir / candidate).exists():
                candidate = f"{base_id}_{seq:02d}"
                seq += 1
            self.session_id = candidate
            self.session_dir = self.root_dir / self.session_id
            self.session_dir.mkdir(parents=True, exist_ok=False)
            self.transcript_path = self.session_dir / "transcript.jsonl"
            blurb = self.party_blurb or capability_blurb()
            meta = {
                "session_id": self.session_id,
                "assistant_name": self.assistant_name,
                "product_focus": "会中Gemini-Live式即时拟人对话；记录为支撑；会后才总结",
                "party_model": {
                    "humans": "N variable (not hard-coded to 3)",
                    "ai": "extra party",
                    "paths": {
                        "local_user": "microphone",
                        "remote_humans": "WASAPI loopback mix -> future remote_01..remote_K",
                        "ai": "assistant output track",
                    },
                },
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "roles": ROLE_LABELS,
                "speaker_id_scheme": {
                    "local": "本机用户",
                    "remote_mix": "对方内录混合（1..K 人未拆分时）",
                    "remote_01_to_K": "后续 diarization 写入，K 可变",
                    "ai": "AI 参会者（额外一方）",
                },
                "diarization": blurb,
                "tracks": {
                    "track_local_user.wav": "本机麦克风",
                    "track_remote_or_room.wav": "系统内录（对方多人混合；本版未拆 remote_01..K）",
                    "track_ai.wav": "AI实际播出（禁言丢弃的不写入）",
                },
            }
            (self.session_dir / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            if self.save_audio_tracks:
                self._writers = {
                    "local_user": PcmWavWriter(
                        self.session_dir / "track_local_user.wav", self.input_sample_rate
                    ),
                    "remote_or_room": PcmWavWriter(
                        self.session_dir / "track_remote_or_room.wav", self.input_sample_rate
                    ),
                    "ai": PcmWavWriter(
                        self.session_dir / "track_ai.wav", self.output_sample_rate
                    ),
                }
            self.entries.clear()
            self.bookmarks.clear()
            self.speaker_aliases.clear()
            self._active = True
            self.started_unix = time.time()
            meta["started_unix"] = self.started_unix
            (self.session_dir / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.add_system("会议开始：即时对话+边记；真人数N可变，AI为额外一方")
            return self.session_dir

    @property
    def active(self) -> bool:
        return self._active

    def add_system(self, text: str) -> None:
        self.add_entry("system", text, source="app")

    def add_entry(
        self,
        role: SpeakerRole,
        text: str,
        *,
        source: str = "",
        suppressed: bool = False,
        speaker_id: str = "",
        attribution_note: str = "",
        ts: float | None = None,
        start_ts: float | None = None,
        speaker_label: str = "",
    ) -> TranscriptEntry | None:
        text = (text or "").strip()
        if not text:
            return None
        with self._lock:
            raw_lb = (speaker_label or "").strip()
            resolved_label = self.resolve_speaker_label(raw_lb) if raw_lb else ""
            entry = TranscriptEntry(
                ts=ts or time.time(),
                role=role,
                text=text,
                source=source,
                suppressed=suppressed,
                speaker_id=speaker_id,
                attribution_note=attribution_note,
                start_ts=start_ts or (ts or time.time()),
                speaker_label=resolved_label,
                raw_speaker_label=raw_lb,
            )
            if not self._active or self.transcript_path is None:
                return entry
            self.entries.append(entry)
            with self.transcript_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
            self._rewrite_markdown()
        return entry

    def _raw_label_of_entry(self, e: TranscriptEntry) -> str:
        return (e.raw_speaker_label or e.speaker_label or self._display_label(e)).strip()

    def _ordered_human_raw_labels(self, extra_raw: str = "") -> list[str]:
        seen: list[str] = []
        for e in self.entries:
            if e.role in ("system", "ai"):
                continue
            raw = self._raw_label_of_entry(e)
            if raw and raw not in seen:
                seen.append(raw)
        for k in self.speaker_aliases:
            ks = str(k).strip()
            if ks and ks not in seen:
                seen.append(ks)
        ex = (extra_raw or "").strip()
        if ex and ex not in seen:
            seen.append(ex)
        return seen

    def compute_speaker_display_map(
        self,
        *,
        extra_raw: str = "",
        alias_overrides: dict[str, str] | None = None,
    ) -> tuple[dict[str, str], list[dict[str, Any]]]:
        """计算不可变原始说话人 -> 最终显示名映射与对照表行。

        若多位原始说话人被改成同名（如 说话人1 -> A 与 说话人2 -> A），
        自动按出现顺序编号为 A1、A2，同时保留溯源关系。
        """
        with self._lock:
            aliases = dict(self.speaker_aliases)
            if alias_overrides is not None:
                aliases.update({k: v for k, v in alias_overrides.items()})
            raw_list = self._ordered_human_raw_labels(extra_raw=extra_raw)
            entered_map: dict[str, str] = {}
            counts: dict[str, int] = {}
            for raw in raw_list:
                entered = str(aliases.get(raw) or "").strip() or raw
                entered_map[raw] = entered
                counts[entered] = counts.get(entered, 0) + 1

            seq_seen: dict[str, int] = {}
            raw_to_display: dict[str, str] = {}
            rows: list[dict[str, Any]] = []
            for raw in raw_list:
                entered = entered_map[raw]
                if counts[entered] > 1:
                    seq_seen[entered] = seq_seen.get(entered, 0) + 1
                    display = f"{entered}{seq_seen[entered]}"
                    merged_group = entered
                    note = f"同名多段声纹，自动编号保留溯源（归属同一人：{entered}）"
                else:
                    display = entered
                    merged_group = ""
                    note = "已改名" if entered != raw else "未改名（保留原始标识）"
                raw_to_display[raw] = display
                rows.append({
                    "raw": raw,
                    "entered": entered,
                    "display": display,
                    "renamed": (entered != raw) or (display != raw),
                    "merged_group": merged_group,
                    "note": note,
                })
            return raw_to_display, rows

    def resolve_speaker_label(self, raw_label: str) -> str:
        lb = (raw_label or "").strip()
        if not lb:
            return ""
        with self._lock:
            raw_to_display, _rows = self.compute_speaker_display_map(extra_raw=lb)
            return raw_to_display.get(lb, self.speaker_aliases.get(lb, lb))

    def known_speaker_labels(self) -> list[str]:
        with self._lock:
            seen: list[str] = []
            for e in self.entries:
                if e.role in ("system", "ai"):
                    continue
                lb = (e.speaker_label or self._display_label(e)).strip()
                if lb and lb not in seen:
                    seen.append(lb)
            return seen

    def speaker_preview_rows(self) -> list[dict[str, Any]]:
        """返回供「说话人一键改名」弹窗使用的列表（含发言条数与代表性原话预览）。"""
        with self._lock:
            raw_to_display, rows = self.compute_speaker_display_map()
            by_raw: dict[str, list[str]] = {}
            counts: dict[str, int] = {}
            for e in self.entries:
                if e.role in ("system", "ai") or not e.text.strip():
                    continue
                raw = self._raw_label_of_entry(e)
                counts[raw] = counts.get(raw, 0) + 1
                txt = e.text.strip().replace("\n", " ")
                if len(txt) > 36:
                    txt = txt[:36] + "…"
                bucket = by_raw.setdefault(raw, [])
                if len(bucket) < 2 and txt not in bucket:
                    bucket.append(txt)
            out: list[dict[str, Any]] = []
            for r in rows:
                raw = r["raw"]
                if counts.get(raw, 0) == 0:
                    continue
                out.append({
                    **r,
                    "display": raw_to_display.get(raw, r["display"]),
                    "count": counts.get(raw, 0),
                    "samples": by_raw.get(raw, []),
                })
            return out

    def apply_speaker_renames(self, raw_to_entered: dict[str, str]) -> int:
        """按不可变原始说话人标识批量更新改名映射，并同步重写所有历史记录与书签。"""
        with self._lock:
            new_aliases = dict(self.speaker_aliases)
            for raw, val in (raw_to_entered or {}).items():
                r_key = (raw or "").strip()
                if not r_key:
                    continue
                v_clean = (val or "").strip()
                if not v_clean or v_clean == r_key:
                    new_aliases.pop(r_key, None)
                else:
                    new_aliases[r_key] = v_clean
            self.speaker_aliases = new_aliases
            raw_to_display, _rows = self.compute_speaker_display_map()

            changed = 0
            for e in self.entries:
                if e.role in ("system", "ai"):
                    continue
                raw = self._raw_label_of_entry(e)
                if not e.raw_speaker_label:
                    e.raw_speaker_label = raw
                new_disp = raw_to_display.get(raw, raw)
                if e.speaker_label != new_disp:
                    e.speaker_label = new_disp
                    changed += 1
            for bm in self.bookmarks:
                raw_bm = (bm.raw_speaker_label or bm.speaker_label or "").strip()
                if not raw_bm:
                    continue
                if not bm.raw_speaker_label:
                    bm.raw_speaker_label = raw_bm
                bm.speaker_label = raw_to_display.get(raw_bm, bm.speaker_label)

            if self.session_dir is not None:
                try:
                    (self.session_dir / "speaker_aliases.json").write_text(
                        json.dumps(self.speaker_aliases, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    if self.bookmarks:
                        self._save_bookmarks()
                except Exception:
                    pass
            self.rewrite_files()
        return changed

    def rename_speaker(self, old_label: str, new_name: str) -> int:
        old_lb = (old_label or "").strip()
        new_lb = (new_name or "").strip()
        if not old_lb or not new_lb or old_lb == new_lb:
            return 0
        with self._lock:
            raw_to_display, _rows = self.compute_speaker_display_map()
            target_raw = old_lb
            if old_lb not in raw_to_display:
                for raw, disp in raw_to_display.items():
                    if disp == old_lb:
                        target_raw = raw
                        break
            return self.apply_speaker_renames({target_raw: new_lb})

    def _save_bookmarks(self) -> None:
        if self.session_dir is None:
            return
        (self.session_dir / "bookmarks.json").write_text(
            json.dumps([b.to_dict() for b in self.bookmarks], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def add_bookmark(self, note: str = "", *, ts: float | None = None) -> Bookmark:
        now_ts = ts or time.time()
        with self._lock:
            last_entry = None
            for e in reversed(self.entries):
                if e.role != "system" and e.text.strip():
                    last_entry = e
                    break
            spk = ""
            raw_spk = ""
            excerpt = ""
            if last_entry is not None:
                spk = last_entry.speaker_label or self._display_label(last_entry)
                raw_spk = self._raw_label_of_entry(last_entry)
                t = last_entry.text.strip()
                excerpt = t[:80] + ("…" if len(t) > 80 else "")
            bm = Bookmark(
                ts=now_ts,
                note=(note or "").strip() or "重点标记",
                speaker_label=spk,
                context_excerpt=excerpt,
                raw_speaker_label=raw_spk,
            )
            self.bookmarks.append(bm)
            if self.session_dir is not None:
                try:
                    self._save_bookmarks()
                except Exception:
                    pass
            self._rewrite_markdown()
            return bm

    def write_audio(self, track: Literal["local_user", "remote_or_room", "ai"], pcm16: bytes) -> None:
        if not pcm16:
            return
        with self._lock:
            writer = self._writers.get(track)
            if writer is not None:
                writer.write(pcm16)

    def _display_label(self, e: TranscriptEntry) -> str:
        base = ROLE_LABELS.get(e.role, e.role)
        if e.speaker_id and e.speaker_id not in ("", "local", "ai"):
            if e.speaker_id == "remote_mix":
                return f"{base}/混合"
            return f"{base}/{e.speaker_id}"
        return base

    def _rewrite_markdown(self) -> None:
        if self.session_dir is None:
            return
        blurb = self.party_blurb or capability_blurb()
        lines = [
            f"# 会议记录 {self.session_id}",
            "",
            f"- AI参会者：{self.assistant_name}（额外一方）",
            "- 用途：支撑会中即时拟人发言与会后回顾（总结不替代会中对话）",
            f"- 参会方：{blurb}",
            "",
        ]
        for e in self.entries:
            label = e.speaker_label or self._display_label(e)
            stamp = self.rel_stamp(e)
            flag = "（已抑制未播出）" if e.suppressed else ""
            lines.append(f"- [{stamp}] **{label}**{flag}: {e.text}")
        if self.bookmarks:
            lines.extend(["", "## ★ 会中重点标记", ""])
            base = self.started_unix or self.bookmarks[0].ts
            for bm in self.bookmarks:
                st = fmt_rel(max(0.0, bm.ts - base))
                ctx = f"（关联 {bm.speaker_label}：{bm.context_excerpt}）" if bm.context_excerpt else ""
                lines.append(f"- [{st}] ★ {bm.note}{ctx}")
        (self.session_dir / "transcript.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def rel_stamp(self, e: TranscriptEntry) -> str:
        """相对会议开始的 分:秒，例如 03:25；有可靠结束时间且相差 >=1 秒时写成 03:25–03:41。"""
        base = self.started_unix or e.start_ts or e.ts
        s = max(0.0, (e.start_ts or e.ts) - base)
        out = fmt_rel(s)
        if e.ts and e.start_ts and e.ts - e.start_ts >= 1.0:
            out += "–" + fmt_rel(max(0.0, e.ts - base))
        return out

    def rewrite_files(self) -> None:
        """会后分析更新说话人标签后，重写 jsonl 与 markdown。"""
        with self._lock:
            if self.transcript_path is None:
                return
            with self.transcript_path.open("w", encoding="utf-8") as f:
                for e in self.entries:
                    f.write(json.dumps(e.to_dict(), ensure_ascii=False) + chr(10))
            self._rewrite_markdown()

    def recent_speaker_notes(self, limit: int = 40) -> str:
        with self._lock:
            items = self.entries[-limit:]
        lines: list[str] = []
        for e in items:
            if e.role == "system" or e.suppressed:
                continue
            lines.append(f"{e.speaker_label or self._display_label(e)}: {e.text}")
        return "\n".join(lines) if lines else "（尚无可用发言摘录）"

    def export_for_summary(self) -> str:
        with self._lock:
            items = list(self.entries)
            bms = list(self.bookmarks)
            _map, alias_rows = self.compute_speaker_display_map()
        lines: list[str] = []
        renamed_rows = [r for r in alias_rows if r.get("renamed")]
        if renamed_rows:
            lines.append("【说话人名称对照（归纳立场与待办责任人时请参照；同名自动编号如 A1/A2 同属同一参会人 A 的声纹分段）】")
            for r in renamed_rows:
                lines.append(f"- 改名前：{r['raw']} → 改名后填写：{r['entered']} → 正文显示：{r['display']}（{r['note']}）")
            lines.append("")
        for e in items:
            if e.role == "system":
                continue
            stamp = self.rel_stamp(e)
            extra = "（抑制未播出）" if e.suppressed else ""
            lines.append(f"[{stamp}] {e.speaker_label or self._display_label(e)}{extra}: {e.text}")
        if bms:
            lines.append("")
            lines.append("【★ 会中重点标记】")
            base = self.started_unix or bms[0].ts
            for bm in bms:
                st = fmt_rel(max(0.0, bm.ts - base))
                ctx = f"（关联 {bm.speaker_label}：{bm.context_excerpt}）" if bm.context_excerpt else ""
                lines.append(f"[{st}] ★ {bm.note}{ctx}")
        return "\n".join(lines)

    def flush_tracks(self) -> None:
        """会中把已写入的音频刷盘并更新 WAV 头，便于边开会边分析说话人。"""
        with self._lock:
            for w in self._writers.values():
                try:
                    pos = w._fh.tell()
                    w._write_header(w._frames * 2)
                    w._fh.flush()
                    w._fh.seek(pos)
                except Exception:
                    pass

    def stop(self) -> Path | None:
        with self._lock:
            if not self._active:
                return self.session_dir
            self.add_system("会议记录结束")
            for w in self._writers.values():
                try:
                    w.close()
                except Exception:
                    pass
            self._writers.clear()
            self._active = False
            self.stopped_unix = time.time()
            self._rewrite_markdown()
            return self.session_dir


def fmt_rel(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def float_to_pcm16(audio: np.ndarray) -> bytes:
    audio = np.clip(audio, -1.0, 1.0)
    return (audio * 32767.0).astype(np.int16).tobytes()
