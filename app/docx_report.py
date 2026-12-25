from __future__ import annotations

"""会后总结 Word 文档：总结 + 按说话人区分、带时间标记的发言记录。全文微软雅黑。"""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from app.session_recorder import SessionRecorder, TranscriptEntry, fmt_rel
from app.speaker_count import SpeakerAnalysis, UNKNOWN_REMOTE

FONT = "微软雅黑"


def _set_run_font(run, size: float | None = None, bold: bool | None = None, color: str | None = None) -> None:
    run.font.name = FONT
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), FONT)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color:
        run.font.color.rgb = RGBColor.from_string(color)


def _set_style_font(style, size: float | None = None) -> None:
    style.font.name = FONT
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), FONT)
    if size is not None:
        style.font.size = Pt(size)


def _add_formatted_runs(
    paragraph,
    text: str,
    *,
    size: float = 11,
    default_bold: bool = False,
    color: str | None = None,
) -> None:
    """将行内 **加粗** 语法解析为真正的微软雅黑加粗 Run，避免原文出现星号或丢失强调。"""
    parts = re.split(r"(\*\*[^*]+\*\*)", text or "")
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            r = paragraph.add_run(part[2:-2])
            _set_run_font(r, size=size, bold=True, color=color)
        else:
            r = paragraph.add_run(part)
            _set_run_font(r, size=size, bold=default_bold, color=color)


def _para(doc, text: str, *, size: float = 11, bold: bool = False, color: str | None = None):
    p = doc.add_paragraph()
    _add_formatted_runs(p, text, size=size, default_bold=bold, color=color)
    return p


def _heading(doc, text: str, level: int = 1):
    p = doc.add_heading(level=level)
    r = p.add_run(text)
    _set_run_font(r, size=16 if level == 1 else 13, bold=True, color="1F3864")
    return p


def _label(e: TranscriptEntry, ai_name: str) -> str:
    if e.speaker_label:
        return e.speaker_label
    if e.role == "local_user":
        return "本机用户"
    if e.role == "ai":
        return ai_name
    if e.role == "system":
        return "系统"
    return UNKNOWN_REMOTE


def _append_word_field(paragraph, field_name: str, *, size: float = 9, color: str = "666666") -> None:
    """向 Word 段落插入原生动态域（如 PAGE / NUMPAGES）。"""
    r_begin = paragraph.add_run()
    _set_run_font(r_begin, size=size, color=color)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    r_begin._r.append(fld_begin)

    r_instr = paragraph.add_run()
    _set_run_font(r_instr, size=size, color=color)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_name} "
    r_instr._r.append(instr)

    r_sep = paragraph.add_run()
    _set_run_font(r_sep, size=size, color=color)
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    r_sep._r.append(fld_sep)

    r_val = paragraph.add_run("1")
    _set_run_font(r_val, size=size, color=color)

    r_end = paragraph.add_run()
    _set_run_font(r_end, size=size, color=color)
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_end._r.append(fld_end)


def _add_header_and_page_footer(doc: Document, date_text: str = "") -> None:
    """为每一页（含首页）添加页眉及居中的【当前页/总页数】页码。"""
    settings = doc.settings.element
    if settings.find(qn("w:updateFields")) is None:
        upd = OxmlElement("w:updateFields")
        upd.set(qn("w:val"), "true")
        settings.append(upd)

    for section in doc.sections:
        section.different_first_page_header_footer = False

        header = section.header
        hp = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hp.clear()
        hdr_label = f"会议会后总结 · {date_text}" if date_text else "会议会后总结"
        hr = hp.add_run(hdr_label)
        _set_run_font(hr, size=8.5, color="888888")

        footer = section.footer
        fp = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fp.clear()
        _append_word_field(fp, "PAGE", size=9, color="666666")
        r_mid = fp.add_run(" / ")
        _set_run_font(r_mid, size=9, color="666666")
        _append_word_field(fp, "NUMPAGES", size=9, color="666666")


def _cn_num(n: int) -> str:
    return {
        1: "一",
        2: "二",
        3: "三",
        4: "四",
        5: "五",
        6: "六",
        7: "七",
        8: "八",
    }.get(n, str(n))


_INVALID_FS_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_PLACEHOLDER_TOPICS = {"", "未明确", "无", "暂无", "未知", "待定", "未提及"}


def sanitize_filename_part(text: str, max_len: int = 20) -> str:
    clean = _INVALID_FS_RE.sub("", (text or "").strip())
    clean = re.sub(r"\s+", "", clean)
    clean = clean.strip(".。，,；;：:、!！?？\"'“”‘’()（）[]【】")
    if len(clean) > max_len:
        clean = clean[:max_len]
    return clean.strip(". ")


def extract_meeting_topic(summary_text: str, fallback_topic: str = "") -> str:
    """从 AI 总结正文第 1 项「讨论主题」提取简洁会议主题，失败时回退会前填写的会议主题。"""
    raw = (summary_text or "").strip()
    if raw and ("本场总结未能生成" not in raw) and ("没有生成总结" not in raw) and ("没有可用的发言记录" not in raw):
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines):
            m = re.match(
                r"^(?:#{1,4}\s*)?(?:\d+[\.、．]\s*)?\*{0,2}(?:讨论主题|会议主题|核心主题|主题)\*{0,2}\s*[：:]\s*(.*)$",
                ln,
            )
            if m:
                cand = m.group(1).strip()
                if not cand and idx + 1 < len(lines):
                    cand = lines[idx + 1].strip()
                cand = re.sub(r"^[-*•◦]\s*", "", cand)
                cand = cand.replace("**", "").strip().strip("《》“”\"'‘’。，；：")
                cand = re.split(r"[。；;\n]", cand, maxsplit=1)[0].strip()
                cand = sanitize_filename_part(cand, max_len=20)
                if cand and cand not in _PLACEHOLDER_TOPICS and not cand.startswith("（"):
                    return cand
    fb = sanitize_filename_part(fallback_topic, max_len=20)
    if fb and fb not in _PLACEHOLDER_TOPICS:
        return fb
    return ""


def _session_start_dt(recorder: SessionRecorder) -> datetime:
    if recorder.started_unix and recorder.started_unix > 0:
        return datetime.fromtimestamp(recorder.started_unix)
    m = re.match(r"^(\d{8})_(\d{4,6})", str(recorder.session_id or ""))
    if m:
        d_part, t_part = m.group(1), m.group(2)[:4]
        try:
            return datetime.strptime(f"{d_part}{t_part}", "%Y%m%d%H%M")
        except Exception:
            pass
    return datetime.now()


def build_summary_docx_filename(
    recorder: SessionRecorder,
    summary_text: str = "",
    fallback_topic: str = "",
) -> str:
    """生成 Word 文件名：YYYYMMDD_HHMM_会议主题的会后总结.docx。"""
    stamp = _session_start_dt(recorder).strftime("%Y%m%d_%H%M")
    topic = extract_meeting_topic(summary_text, fallback_topic=fallback_topic)
    if not topic:
        return f"{stamp}_会后总结.docx"
    # 避免重复「会后总结」或重复「的」
    topic = re.sub(r"(?:的)?会后总结$", "", topic).strip()
    if not topic:
        return f"{stamp}_会后总结.docx"
    if topic.endswith("的"):
        return f"{stamp}_{topic}会后总结.docx"
    return f"{stamp}_{topic}的会后总结.docx"


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _set_cell_width(cell, width_cm: float) -> None:
    cell.width = Cm(width_cm)
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.append(tc_w)
    tc_w.set(qn("w:w"), str(int(round(width_cm * 567))))  # 1 cm ≈ 567 twips
    tc_w.set(qn("w:type"), "dxa")


def _set_row_flag(row, tag: str) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    if tr_pr.find(qn(tag)) is None:
        tr_pr.append(OxmlElement(tag))


def _write_speaker_alias_table(doc: Document, alias_rows: list[dict[str, Any]]) -> None:
    headers = ["改名前（原始标识）", "改名后填写", "正文显示名称", "说明"]
    col_widths_cm = (2.9, 2.9, 2.9, 7.3)  # 18% / 18% / 18% / 46%（总宽 16.0 cm）
    tbl = doc.add_table(rows=1, cols=4)
    tbl.style = "Table Grid"
    tbl.autofit = False
    tbl_pr = tbl._tbl.tblPr
    tbl_layout = tbl_pr.find(qn("w:tblLayout"))
    if tbl_layout is None:
        tbl_layout = OxmlElement("w:tblLayout")
        tbl_pr.append(tbl_layout)
    tbl_layout.set(qn("w:type"), "fixed")

    for i, w_cm in enumerate(col_widths_cm):
        tbl.columns[i].width = Cm(w_cm)

    hdr_row = tbl.rows[0]
    _set_row_flag(hdr_row, "w:tblHeader")
    _set_row_flag(hdr_row, "w:cantSplit")
    hdr_cells = hdr_row.cells
    for i, text in enumerate(headers):
        _set_cell_width(hdr_cells[i], col_widths_cm[i])
        _set_cell_shading(hdr_cells[i], "EEF2F7")
        p = hdr_cells[i].paragraphs[0]
        p.clear()
        r = p.add_run(text)
        _set_run_font(r, size=10, bold=True, color="1F3864")
    for row in alias_rows:
        trow = tbl.add_row()
        _set_row_flag(trow, "w:cantSplit")
        cells = trow.cells
        vals = [
            str(row.get("raw") or ""),
            str(row.get("entered") or ""),
            str(row.get("display") or ""),
            str(row.get("note") or ""),
        ]
        for i, val in enumerate(vals):
            _set_cell_width(cells[i], col_widths_cm[i])
            p = cells[i].paragraphs[0]
            p.clear()
            r = p.add_run(val)
            _set_run_font(
                r,
                size=10,
                bold=(i == 2 and bool(row.get("renamed"))),
                color="1F3864" if (i == 2 and bool(row.get("renamed"))) else None,
            )


def _speaker_order(labels: list[str], ai_name: str) -> list[str]:
    def key(lb: str):
        if lb.startswith("说话人") and lb[3:].isdigit():
            return (0, int(lb[3:]))
        if lb == "本机用户":
            return (1, 0)
        if lb.startswith("对方") and lb[2:].isdigit():
            return (2, int(lb[2:]))
        if lb == UNKNOWN_REMOTE or lb == "说话人（未区分）":
            return (3, 0)
        if lb == ai_name:
            return (4, 0)
        return (5, 0)
    return sorted(set(labels), key=key)


def write_summary_docx(
    recorder: SessionRecorder,
    summary_text: str,
    out_path: Path,
    *,
    analysis: SpeakerAnalysis | None = None,
    ai_name: str = "阿明",
    summary_note: str = "",
    capture_mode: str = "wasapi_mix",
    template_label: str = "",
    meeting_topic: str = "",
) -> Path:
    doc = Document()
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3", "List Bullet"):
        try:
            _set_style_font(doc.styles[name])
        except KeyError:
            pass
    _set_style_font(doc.styles["Normal"], 11)
    # 文档默认字体也设为微软雅黑
    defaults = doc.styles.element.find(qn("w:docDefaults"))
    if defaults is not None:
        rpd = defaults.find(qn("w:rPrDefault"))
        if rpd is not None:
            rpr = rpd.find(qn("w:rPr"))
            if rpr is None:
                rpr = rpd.makeelement(qn("w:rPr"), {})
                rpd.append(rpr)
            rfonts = rpr.find(qn("w:rFonts"))
            if rfonts is None:
                rfonts = rpr.makeelement(qn("w:rFonts"), {})
                rpr.insert(0, rfonts)
            for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                if rfonts.get(qn(attr)) is not None:
                    del rfonts.attrib[qn(attr)]
            for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
                rfonts.set(qn(attr), FONT)

    title = doc.add_paragraph()
    title_text = f"{meeting_topic} · 会议会后总结" if meeting_topic else "会议会后总结"
    r = title.add_run(title_text)
    _set_run_font(r, size=20, bold=True, color="1F3864")

    started = recorder.started_unix
    stopped = recorder.stopped_unix
    when = datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M") if started else ""
    date_only = datetime.fromtimestamp(started).strftime("%Y-%m-%d") if started else ""
    if started and stopped and stopped > started:
        end_hm = datetime.fromtimestamp(stopped).strftime("%H:%M")
        dur = fmt_rel(stopped - started)
        time_desc = f"会议时间：{when} ～ {end_hm}（时长 {dur}）"
    else:
        time_desc = f"会议开始时间：{when}"
    hdr_text = f"{date_only} · {meeting_topic}" if (date_only and meeting_topic) else (date_only or meeting_topic)
    _add_header_and_page_footer(doc, hdr_text)
    meta_line = f"{time_desc}    记录编号：{recorder.session_id}"
    if template_label:
        meta_line += f"    纪要模板：{template_label}"
    _para(doc, meta_line, size=10, color="666666")

    # 人数
    _heading(doc, "一、参会人识别", 1)
    if analysis is not None:
        humans = analysis.human_count
        local_n = int(getattr(analysis, "local_speakers_count", 1 if analysis.local_spoke else 0))
        detail = []
        if local_n > 0:
            detail.append("现场（麦克风）约 %d 位" % local_n)
        if capture_mode != "mic_only":
            detail.append("线上（系统声音）约 %d 位" % analysis.remote_speakers)
        if not detail:
            detail.append("未检测到明显人声")
        _para(doc, "识别到发言的真人：%d 位（%s）。%s 是 AI，不计入真人数。" % (humans, "，".join(detail), ai_name))
        _para(
            doc,
            "说明：人数由程序根据保存的录音自动估计，不需要事先录声音、也不需要手动填写人数。"
            "麦克风与系统内录均使用本地声纹模型按声音相似度聚类区分。"
            "声音相近、多人同时说话、网络音质差或外放串音时，人数和归属可能不准。"
            "无法可靠判断是哪一位时，记录标为「%s」。" % UNKNOWN_REMOTE,
            size=9,
            color="666666",
        )
    else:
        _para(doc, "本场没有完成人数识别。")

    # 说话人改名对照（独立章节：保留原始标识，支持同名多段声纹自动编号 A1/A2 溯源）
    sec_num = 2
    _raw_to_disp, alias_rows = recorder.compute_speaker_display_map()
    if alias_rows:
        _heading(doc, f"{_cn_num(sec_num)}、说话人改名对照", 1)
        sec_num += 1
        has_merged = any(bool(r.get("merged_group")) for r in alias_rows)
        intro = "下表记录本场说话人的原始标识与最终显示名称，便于核对与溯源。"
        if has_merged:
            intro += " 若多位原始说话人被改为同一名字（如 A），系统自动编号为 A1、A2（代表同一个人被识别成多段声纹），正文与按说话人分节中均保留编号。"
        _para(doc, intro, size=9, color="666666")
        _write_speaker_alias_table(doc, alias_rows)

    # 重点标记（如有）
    bms = list(getattr(recorder, "bookmarks", []) or [])
    if bms:
        _heading(doc, f"{_cn_num(sec_num)}、会中标记的重点", 1)
        sec_num += 1
        base = recorder.started_unix or bms[0].ts
        for bm in bms:
            st = fmt_rel(max(0.0, bm.ts - base))
            p = doc.add_paragraph()
            r1 = p.add_run(f"★ [{st}] ")
            _set_run_font(r1, size=11, bold=True, color="B45309")
            r2 = p.add_run(bm.note)
            _set_run_font(r2, size=11, bold=True)
            if bm.context_excerpt:
                r3 = p.add_run(f"（关联 {bm.speaker_label}：{bm.context_excerpt}）")
                _set_run_font(r3, size=10, color="666666")

    # 总结
    _heading(doc, f"{_cn_num(sec_num)}、会后总结", 1)
    sec_num += 1
    if summary_note:
        _para(doc, summary_note, size=9, color="666666")
    for line in (summary_text or "（没有生成总结）").splitlines():
        s = line.rstrip()
        if not s:
            continue
        stripped = s.lstrip()
        indent_spaces = len(s) - len(stripped)
        if stripped.startswith("#"):
            clean = stripped.lstrip("#").strip()
            _para(doc, clean, bold=True, size=12, color="1F3864")
        elif stripped.startswith(("- ", "* ")):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Pt(30 if indent_spaces >= 2 else 18)
            r_bul = p.add_run("◦ " if indent_spaces >= 2 else "• ")
            _set_run_font(r_bul, size=11)
            _add_formatted_runs(p, stripped[2:], size=11)
        elif stripped.startswith("**") and stripped.endswith("**") and stripped.count("**") == 2:
            _para(doc, stripped[2:-2], bold=True, size=12)
        else:
            _para(doc, stripped, bold=False, size=11)

    entries = [e for e in recorder.entries if e.role != "system" and e.text.strip()]

    def stamp(e: TranscriptEntry) -> str:
        return recorder.rel_stamp(e)

    # 时间顺序
    _heading(doc, f"{_cn_num(sec_num)}、发言记录（按时间顺序）", 1)
    sec_num += 1
    _para(doc, "时间从会议开始算起，格式为 分:秒，例如 03:25。", size=9, color="666666")
    if not entries:
        _para(doc, "（本场没有发言记录）")
    for e in entries:
        lb = _label(e, ai_name)
        p = doc.add_paragraph()
        r1 = p.add_run("[%s] " % stamp(e))
        _set_run_font(r1, size=11, color="666666")
        r2 = p.add_run("%s：" % lb)
        _set_run_font(r2, size=11, bold=True, color="1F3864" if lb != ai_name else "C0504D")
        flag = "（未播出）" if e.suppressed else ""
        r3 = p.add_run(flag + e.text.strip())
        _set_run_font(r3, size=11)

    # 按说话人
    _heading(doc, f"{_cn_num(sec_num)}、按说话人分开的记录", 1)
    groups: dict[str, list[TranscriptEntry]] = {}
    for e in entries:
        groups.setdefault(_label(e, ai_name), []).append(e)
    if not groups:
        _para(doc, "（本场没有发言记录）")
    for lb in _speaker_order(list(groups), ai_name):
        suffix = "（AI）" if lb == ai_name else ""
        _heading(doc, lb + suffix, 2)
        for e in groups[lb]:
            p = doc.add_paragraph()
            r1 = p.add_run("[%s] " % stamp(e))
            _set_run_font(r1, size=11, color="666666")
            flag = "（未播出）" if e.suppressed else ""
            r2 = p.add_run(flag + e.text.strip())
            _set_run_font(r2, size=11)

    out_path = Path(out_path)
    doc.save(str(out_path))
    return out_path
