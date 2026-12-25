from __future__ import annotations

"""本地历史会议库：多场会议独立文件夹浏览、全文关键词检索与记录读取。"""

import json
from pathlib import Path
from typing import Any

from app.session_recorder import ROLE_LABELS, Bookmark, SessionRecorder, TranscriptEntry, fmt_rel
from app.speaker_count import SpeakerAnalysis


def find_session_docx(session_dir: Path) -> Path | None:
    """兼容新版「日期_时间_主题的会后总结.docx」与旧版「会后总结.docx」。"""
    if not session_dir.exists() or not session_dir.is_dir():
        return None
    matches = [
        p for p in session_dir.glob("*会后总结.docx")
        if p.is_file() and not p.name.startswith("~$")
    ]
    if matches:
        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return matches[0]
    legacy = session_dir / "会后总结.docx"
    return legacy if legacy.exists() else None


def _safe_read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    rows.append(obj)
            except Exception:
                continue
    except Exception:
        pass
    return rows


def load_session_transcript_text(session_dir: str | Path) -> str:
    """从指定会议文件夹加载用于预览或 AI 提问的结构化发言文本。"""
    d = Path(session_dir)
    if not d.exists() or not d.is_dir():
        return ""
    meta = _safe_read_json(d / "meta.json") or {}
    started_unix = float(meta.get("started_unix") or 0.0)
    aliases = _safe_read_json(d / "speaker_aliases.json")
    if not isinstance(aliases, dict):
        aliases = {}

    rows = _read_jsonl(d / "transcript.jsonl")
    lines: list[str] = []
    for r in rows:
        role = str(r.get("role") or "")
        if role == "system":
            continue
        text = str(r.get("text") or "").strip()
        if not text:
            continue
        raw_lb = str(r.get("speaker_label") or "").strip()
        if not raw_lb:
            raw_lb = ROLE_LABELS.get(role, role or "发言人")
        lb = str(aliases.get(raw_lb, raw_lb))
        ts = float(r.get("start_ts") or r.get("ts") or 0.0)
        base = started_unix or ts
        stamp = fmt_rel(max(0.0, ts - base)) if ts else "00:00"
        sup = "（未播出）" if r.get("suppressed") else ""
        lines.append(f"[{stamp}] {lb}{sup}: {text}")

    bms = _safe_read_json(d / "bookmarks.json")
    if isinstance(bms, list) and bms:
        lines.append("")
        lines.append("【★ 会中重点标记】")
        for b in bms:
            if not isinstance(b, dict):
                continue
            bts = float(b.get("ts") or 0.0)
            base = started_unix or bts
            stamp = fmt_rel(max(0.0, bts - base)) if bts else "00:00"
            note = str(b.get("note") or "重点标记").strip()
            spk = str(b.get("speaker_label") or "").strip()
            spk = str(aliases.get(spk, spk)) if spk else ""
            ex = str(b.get("context_excerpt") or "").strip()
            ctx = f"（关联 {spk}：{ex}）" if ex else ""
            lines.append(f"[{stamp}] ★ {note}{ctx}")

    if lines:
        return "\n".join(lines)

    md_path = d / "transcript.md"
    if md_path.exists():
        try:
            return md_path.read_text(encoding="utf-8").strip()
        except Exception:
            return ""
    return ""


def list_meeting_sessions(root_dir: str | Path, query: str = "") -> list[dict[str, Any]]:
    """列出 sessions/ 下所有独立会议文件夹（按时间倒序），支持跨场全文关键词搜索。"""
    root = Path(root_dir)
    if not root.exists() or not root.is_dir():
        return []

    q = (query or "").strip().lower()
    results: list[dict[str, Any]] = []

    subdirs = [p for p in root.iterdir() if p.is_dir()]
    subdirs.sort(key=lambda p: p.name, reverse=True)

    for d in subdirs:
        meta = _safe_read_json(d / "meta.json")
        has_transcript = (d / "transcript.jsonl").exists() or (d / "transcript.md").exists()
        if meta is None and not has_transcript:
            continue
        meta = meta if isinstance(meta, dict) else {}

        aliases = _safe_read_json(d / "speaker_aliases.json")
        if not isinstance(aliases, dict):
            aliases = {}

        rows = _read_jsonl(d / "transcript.jsonl")
        utterances = [r for r in rows if str(r.get("role") or "") != "system" and str(r.get("text") or "").strip()]
        speakers: list[str] = []
        snippets: list[str] = []
        for r in utterances:
            role = str(r.get("role") or "")
            lb = str(r.get("speaker_label") or ROLE_LABELS.get(role, role)).strip()
            lb = str(aliases.get(lb, lb))
            if lb and lb not in speakers:
                speakers.append(lb)
            txt = str(r.get("text") or "").strip()
            if txt:
                snippets.append(f"{lb}: {txt}")

        bms = _safe_read_json(d / "bookmarks.json")
        bm_list = bms if isinstance(bms, list) else []
        bm_notes = [str(b.get("note") or "") for b in bm_list if isinstance(b, dict)]

        summary_md_path = d / "summary.md"
        summary_text = ""
        if summary_md_path.exists():
            try:
                summary_text = summary_md_path.read_text(encoding="utf-8").strip()
            except Exception:
                summary_text = ""

        docx_path = find_session_docx(d)
        has_docx = docx_path is not None

        started_at = str(meta.get("started_at") or "").replace("T", " ")
        if not started_at:
            started_at = d.name

        if q:
            haystack = "\n".join(
                [
                    d.name,
                    started_at,
                    " ".join(speakers),
                    "\n".join(snippets),
                    "\n".join(bm_notes),
                    summary_text,
                ]
            ).lower()
            if q not in haystack:
                continue

        preview = ""
        if q:
            for line in snippets + bm_notes + summary_text.splitlines():
                if q in line.lower():
                    preview = line.strip()[:90]
                    break
        if not preview and snippets:
            preview = snippets[0][:90]
        elif not preview and summary_text:
            preview = summary_text.splitlines()[0][:90]

        results.append(
            {
                "session_id": d.name,
                "session_dir": str(d),
                "started_at": started_at,
                "entry_count": len(utterances),
                "bookmark_count": len(bm_list),
                "speakers": speakers,
                "has_docx": has_docx,
                "docx_path": str(docx_path) if has_docx else None,
                "has_summary": bool(summary_text),
                "summary_excerpt": summary_text[:300] if summary_text else "",
                "preview": preview or "（暂无发言内容）",
            }
        )

    return results


def load_recorder_from_session_dir(
    session_dir: str | Path,
    assistant_name: str = "阿明",
) -> tuple[SessionRecorder, SpeakerAnalysis | None]:
    """从已有历史会议文件夹重建 SessionRecorder（只读归档态）及说话人分析结果，用于重生成 Word 纪要。"""
    d = Path(session_dir)
    if not d.exists() or not d.is_dir():
        raise FileNotFoundError(f"未找到会议文件夹：{d}")

    meta = _safe_read_json(d / "meta.json")
    meta = meta if isinstance(meta, dict) else {}
    rec = SessionRecorder(
        root_dir=d.parent,
        assistant_name=str(meta.get("assistant_name") or assistant_name),
        save_audio_tracks=False,
    )
    rec.session_id = d.name
    rec.session_dir = d
    rec.transcript_path = d / "transcript.jsonl"
    rec.started_unix = float(meta.get("started_unix") or 0.0)

    aliases = _safe_read_json(d / "speaker_aliases.json")
    if isinstance(aliases, dict):
        rec.speaker_aliases = {str(k): str(v) for k, v in aliases.items()}

    rows = _read_jsonl(d / "transcript.jsonl")
    for r in rows:
        role = str(r.get("role") or "remote_or_room")
        if role not in ("local_user", "remote_or_room", "ai", "system"):
            role = "remote_or_room"
        text = str(r.get("text") or "").strip()
        if not text:
            continue
        raw_lb = str(r.get("raw_speaker_label") or r.get("speaker_label") or "").strip()
        ts = float(r.get("ts") or 0.0)
        start_ts = float(r.get("start_ts") or ts)
        rec.entries.append(
            TranscriptEntry(
                ts=ts,
                role=role,  # type: ignore[arg-type]
                text=text,
                source=str(r.get("source") or ""),
                suppressed=bool(r.get("suppressed")),
                speaker_id=str(r.get("speaker_id") or ""),
                attribution_note=str(r.get("attribution_note") or ""),
                start_ts=start_ts,
                speaker_label=str(r.get("speaker_label") or raw_lb),
                raw_speaker_label=raw_lb,
            )
        )

    bms = _safe_read_json(d / "bookmarks.json")
    if isinstance(bms, list):
        for b in bms:
            if not isinstance(b, dict):
                continue
            raw_spk = str(b.get("raw_speaker_label") or b.get("speaker_label") or "").strip()
            rec.bookmarks.append(
                Bookmark(
                    ts=float(b.get("ts") or 0.0),
                    note=str(b.get("note") or "重点标记").strip(),
                    speaker_label=str(b.get("speaker_label") or raw_spk),
                    context_excerpt=str(b.get("context_excerpt") or "").strip(),
                    raw_speaker_label=raw_spk,
                )
            )
    # 按不可变 raw_speaker_label 统一还原最新显示名与同名自动编号（A1/A2）
    if rec.speaker_aliases:
        raw_to_disp, _rows = rec.compute_speaker_display_map()
        for e in rec.entries:
            if e.role in ("system", "ai"):
                continue
            raw_k = (e.raw_speaker_label or e.speaker_label).strip()
            if raw_k in raw_to_disp:
                e.speaker_label = raw_to_disp[raw_k]
        for bm in rec.bookmarks:
            raw_k = (bm.raw_speaker_label or bm.speaker_label).strip()
            if raw_k in raw_to_disp:
                bm.speaker_label = raw_to_disp[raw_k]

    analysis: SpeakerAnalysis | None = None
    sp_data = _safe_read_json(d / "speakers.json")
    if isinstance(sp_data, dict):
        analysis = SpeakerAnalysis(
            local_spoke=bool(sp_data.get("local_spoke")),
            local_speakers_count=int(
                sp_data.get("local_speakers_estimated")
                or (1 if sp_data.get("local_spoke") else 0)
            ),
            remote_speakers=int(sp_data.get("remote_speakers_estimated") or 0),
            human_count=int(sp_data.get("human_count_estimated") or 0),
            capture_mode=str(sp_data.get("capture_mode") or "wasapi_mix"),
            remote_segments=list(sp_data.get("remote_segments") or []),
            local_segments=list(sp_data.get("local_segments") or []),
            ai_segments=list(sp_data.get("ai_segments") or []),
            details=dict(sp_data.get("details") or {}),
        )

    return rec, analysis
