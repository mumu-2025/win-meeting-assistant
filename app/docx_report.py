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
from docx.shared import Pt, RGBColor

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
    return {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六"}.get(n, str(n))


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
    r = title.add_run("会议会后总结")
    _set_run_font(r, size=20, bold=True, color="1F3864")

    started = recorder.started_unix
    when = datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M") if started else ""
    date_only = datetime.fromtimestamp(started).strftime("%Y-%m-%d") if started else ""
    _add_header_and_page_footer(doc, date_only)
    meta_line = "会议开始时间：%s    记录编号：%s" % (when, recorder.session_id)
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

    # 重点标记（如有）
    sec_num = 2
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
