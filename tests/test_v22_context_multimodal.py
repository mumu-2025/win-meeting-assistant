from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import tkinter as tk
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document
import openpyxl
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches
import pymupdf

from app.config import (
    CONTEXT_MAX_CHARS,
    CONTEXT_REALTIME_OPTIMAL_CHARS,
    AppConfig,
    build_system_prompt,
    load_config,
)
from app.context_parser import (
    LegacyOfficeFormatError,
    parse_context_file,
)
from app.meeting import MeetingController
from app.state import AppState
from app.summary import ask_transcript_question, build_summary_prompt
import app.ui.window as win


def _make_sample_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (240, 140), text: str = "KPI 120%") -> bytes:
    img = Image.new("RGB", size, (240, 245, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, size[0] - 10, size[1] - 10], outline=(37, 99, 235), width=3)
    draw.line([20, size[1] - 30, size[0] - 20, 40], fill=(220, 38, 38), width=4)
    draw.text((28, 22), text, fill=(15, 23, 42))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_txt_md_csv_and_legacy_errors():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        txt = d / "a.txt"
        txt.write_text("项目代号：北极星", encoding="utf-8")
        r_txt = parse_context_file(txt, use_llm=False)
        assert "北极星" in r_txt.text and r_txt.source_format == ".txt"

        md = d / "b.md"
        md.write_text("# 议程\n- Q1 预算", encoding="utf-8")
        r_md = parse_context_file(md, use_llm=False)
        assert "Q1 预算" in r_md.text and r_md.source_format == ".md"

        csv_p = d / "c.csv"
        csv_p.write_text("部门,预算\n研发,120\n市场,80\n", encoding="utf-8")
        r_csv = parse_context_file(csv_p, use_llm=False)
        assert "| 部门 | 预算 |" in r_csv.text and "120" in r_csv.text

        for old_ext, new_ext in ((".doc", ".docx"), (".ppt", ".pptx"), (".xls", ".xlsx")):
            old_p = d / f"legacy{old_ext}"
            old_p.write_bytes(b"fake legacy")
            try:
                parse_context_file(old_p, use_llm=False)
                raise AssertionError(f"expected LegacyOfficeFormatError for {old_ext}")
            except LegacyOfficeFormatError as exc:
                assert new_ext in str(exc) and "另存为" in str(exc), str(exc)


def test_xlsx_formula_parsing_and_safe_eval():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "budget.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "预算表"
        ws["A1"] = "项目"
        ws["B1"] = "收入"
        ws["C1"] = "成本"
        ws["D1"] = "利润"
        ws["E1"] = "评级"
        ws["A2"] = "A产品"
        ws["B2"] = 100
        ws["C2"] = 60
        ws["D2"] = "=B2-C2"
        ws["E2"] = '=IF(D2>=30,"达标","偏低")'
        ws["A3"] = "B产品"
        ws["B3"] = 200
        ws["C3"] = 140
        ws["D3"] = "=B3-C3"
        ws["E3"] = '=IF(D3>=80,"达标","偏低")'
        ws["A4"] = "合计"
        ws["B4"] = "=SUM(B2:B3)"
        ws["C4"] = "=AVERAGE(C2:C3)"
        ws["D4"] = "=ROUND(SUM(D2:D3)/B4*100,1)"
        ws2 = wb.create_sheet("汇总")
        ws2["A1"] = "总收入引用"
        ws2["B1"] = "='预算表'!B4"
        wb.save(str(p))

        res = parse_context_file(p, use_llm=False)
        assert res.formulas_found == 8, res.formulas_found
        assert "【关键公式清单】" in res.text
        assert "40(自动计算) [公式: =B2-C2]" in res.text, res.text
        assert "达标(自动计算)" in res.text, res.text
        assert "偏低(自动计算)" in res.text, res.text
        assert "300(自动计算) [公式: =SUM(B2:B3)]" in res.text, res.text
        assert "100(自动计算) [公式: =AVERAGE(C2:C3)]" in res.text, res.text
        assert "33.3(自动计算)" in res.text, res.text
        assert "='预算表'!B4 => 300" in res.text, res.text


def test_docx_pptx_pdf_and_image_extraction():
    img_png = _make_sample_image_bytes("PNG", (260, 150), "Chart 2026")
    # Use a slightly larger colorful image so normalized JPEG stays > MIN_IMAGE_BYTES
    rich_img = Image.new("RGB", (320, 200), (255, 255, 255))
    d = ImageDraw.Draw(rich_img)
    for x in range(0, 320, 20):
        d.line([(x, 0), (x, 200)], fill=(200, 220, 240), width=1)
    d.rectangle([30, 50, 100, 170], fill=(37, 99, 235))
    d.rectangle([130, 30, 200, 170], fill=(16, 185, 129))
    d.rectangle([230, 80, 290, 170], fill=(245, 158, 11))
    d.text((30, 15), "Q4 REVENUE", fill=(15, 23, 42))
    buf = io.BytesIO()
    rich_img.save(buf, format="PNG")
    rich_png = buf.getvalue()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        img_file = root / "chart.png"
        img_file.write_bytes(rich_png)

        # 1. Word (.docx) with paragraph, table, and embedded image
        docx_p = root / "spec.docx"
        doc = Document()
        doc.add_paragraph("星辰平台技术方案")
        tbl = doc.add_table(rows=2, cols=2)
        tbl.cell(0, 0).text = "模块"
        tbl.cell(0, 1).text = "负责人"
        tbl.cell(1, 0).text = "语音引擎"
        tbl.cell(1, 1).text = "张工"
        doc.add_picture(str(img_file), width=Inches(2.5))
        doc.save(str(docx_p))

        # 2. PowerPoint (.pptx) with text, table, notes, and embedded image
        pptx_p = root / "deck.pptx"
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "2027 产品路线图"
        slide.shapes.add_picture(str(img_file), Inches(1), Inches(2), width=Inches(3))
        table_shape = slide.shapes.add_table(2, 2, Inches(4.5), Inches(2), Inches(3), Inches(1.2))
        table_shape.table.cell(0, 0).text = "阶段"
        table_shape.table.cell(0, 1).text = "目标"
        table_shape.table.cell(1, 0).text = "Q1"
        table_shape.table.cell(1, 1).text = "上线 V2"
        slide.notes_slide.notes_text_frame.text = "重点强调成本控制"
        prs.save(str(pptx_p))

        # 3. PDF (.pdf): page 1 text+embedded image, page 2 low-text scanned page
        pdf_p = root / "report.pdf"
        pdf = pymupdf.open()
        p1 = pdf.new_page()
        p1.insert_text((72, 72), "Annual Revenue Summary with detailed commentary text exceeding forty characters easily.")
        p1.insert_image(pymupdf.Rect(72, 120, 320, 280), stream=rich_png)
        p2 = pdf.new_page()
        p2.insert_image(pymupdf.Rect(40, 40, 520, 360), stream=rich_png)
        pdf.save(str(pdf_p))
        pdf.close()

        # Verify extraction + mocked vision & text LLM
        cfg = AppConfig(provider="gemini", gemini_api_key="fake-g")
        with patch("app.context_parser._call_vision_llm", return_value=("图表中显示 Q4 营收增长 35%", "gemini", [])) as mv, \
             patch("app.context_parser._refine_with_text_llm", return_value=("提炼背景：营收增长35%", "星辰平台, Q4营收", "gemini")):
            rd = parse_context_file(docx_p, cfg=cfg, use_llm=True)
            assert rd.images_found == 1 and rd.images_parsed == 1
            assert rd.llm_used is True and rd.suggested_glossary == "星辰平台, Q4营收"
            assert mv.called

            rp = parse_context_file(pptx_p, cfg=cfg, use_llm=True)
            assert rp.images_found == 1 and rp.images_parsed == 1

            rf = parse_context_file(pdf_p, cfg=cfg, use_llm=True)
            assert rf.images_found >= 1 and rf.images_parsed == rf.images_found

        # Verify raw local text extraction contains table & notes without LLM
        rp_raw = parse_context_file(pptx_p, use_llm=False)
        assert "2027 产品路线图" in rp_raw.text and "重点强调成本控制" in rp_raw.text and "上线 V2" in rp_raw.text
        rd_raw = parse_context_file(docx_p, use_llm=False)
        assert "星辰平台技术方案" in rd_raw.text and "张工" in rd_raw.text

        # Verify all 4 image formats normalize cleanly (.png, .jpg, .webp, .bmp)
        for ext, fmt in ((".png", "PNG"), (".jpg", "JPEG"), (".webp", "WEBP"), (".bmp", "BMP")):
            ip = root / f"test{ext}"
            ip.write_bytes(_make_sample_image_bytes(fmt))
            with patch("app.context_parser._call_vision_llm", return_value=("识别成功", "gemini", [])), \
                 patch("app.context_parser._refine_with_text_llm", return_value=("整理后图片要点", "KPI", "gemini")):
                ri = parse_context_file(ip, cfg=cfg, use_llm=True)
                assert ri.images_found == 1 and ri.images_parsed == 1 and "整理后图片要点" in ri.text


def test_three_provider_vision_dispatch_and_doubao_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        img_p = Path(tmp) / "pic.png"
        img_p.write_bytes(_make_sample_image_bytes("PNG"))

        # 1. Gemini vision via Part.from_bytes
        fake_resp = MagicMock()
        fake_resp.text = "Gemini 视觉识别结果"
        fake_client = MagicMock()
        fake_client.models.generate_content.return_value = fake_resp
        cfg_g = AppConfig(provider="gemini", gemini_api_key="gm-key")
        with patch("google.genai.Client", return_value=fake_client), \
             patch("app.summary._call_provider_text_llm", return_value=("Gemini整理\n【建议术语】Alpha, Beta", {"provider": "gemini"})):
            rg = parse_context_file(img_p, cfg=cfg_g, use_llm=True)
            assert rg.images_parsed == 1 and rg.suggested_glossary == "Alpha, Beta"

        # 2. Qwen vision via DashScope compatible-mode qwen3-vl-plus (and auto-upgrades legacy qwen-vl-plus)
        cfg_q = AppConfig(provider="qwen", dashscope_api_key="qw-key", providers={"qwen": {"vision_model": "qwen-vl-plus"}})
        with patch("app.context_parser._call_openai_compat_vision", return_value="Qwen VL 识别结果") as mq, \
             patch("app.summary._call_provider_text_llm", return_value=("Qwen整理", {"provider": "qwen"})):
            rq = parse_context_file(img_p, cfg=cfg_q, use_llm=True)
            assert rq.images_parsed == 1
            assert mq.call_args[0][2] == "qwen3-vl-plus"

        # 3. Doubao Ark 401 -> auto fallback to Gemini / Qwen, or clear Chinese error if no backup key
        http401 = urllib.error.HTTPError("https://ark.cn-beijing.volces.com/api/v3/chat/completions", 401, "Unauthorized", None, None)  # type: ignore[arg-type]

        cfg_d_only = AppConfig(provider="doubao", volc_api_key="volc-key")
        with patch("app.context_parser._call_openai_compat_vision", side_effect=http401):
            try:
                parse_context_file(img_p, cfg=cfg_d_only, use_llm=True)
                raise AssertionError("expected ValueError explaining independent Ark vision key")
            except ValueError as exc:
                assert "相互独立" in str(exc)

        cfg_d_qw = AppConfig(provider="doubao", volc_api_key="volc-key", dashscope_api_key="qw-key")
        with patch("app.context_parser._call_openai_compat_vision", side_effect=[http401, "回退QwenVL成功"]), \
             patch("app.summary._call_provider_text_llm", return_value=("整理后回退结果", {"provider": "qwen"})):
            rdq = parse_context_file(img_p, cfg=cfg_d_qw, use_llm=True)
            assert rdq.images_parsed == 1 and any("qwen3-vl-plus" in w for w in rdq.warnings)

        # Document with no key degrades gracefully to local extraction + warning
        txt_p = Path(tmp) / "note.txt"
        txt_p.write_text("本地会议纪要正文", encoding="utf-8")
        rt = parse_context_file(txt_p, cfg=AppConfig(provider="gemini", gemini_api_key=""), use_llm=True)
        assert rt.text == "本地会议纪要正文" and rt.warnings


def test_context_char_limits_and_no_silent_truncation():
    assert CONTEXT_MAX_CHARS == 8000
    assert CONTEXT_REALTIME_OPTIMAL_CHARS == 5000

    with tempfile.TemporaryDirectory() as tmp:
        big = Path(tmp) / "big.txt"
        big.write_text("中" * 9200, encoding="utf-8")
        res = parse_context_file(big, use_llm=False, max_chars=CONTEXT_MAX_CHARS)
        # Never silently truncate!
        assert res.char_count == 9200 and res.over_limit is True and len(res.text) == 9200

    bg_7500 = "甲" * 7500
    cfg = AppConfig(provider="gemini", gemini_api_key="k", context={"background": bg_7500})
    # Realtime system prompt caps at 5000 chars
    rt_prompt = build_system_prompt(cfg, allow_speak=True)
    assert ("甲" * 5000) in rt_prompt and ("甲" * 5500) not in rt_prompt

    # Summary prompt & Q&A inject full 7500 chars (<= 8000)
    sum_prompt, _, _ = build_summary_prompt(cfg, "[00:01] A: hi")
    assert bg_7500 in sum_prompt

    with patch("app.summary._call_provider_text_llm", return_value=("ok", {"provider": "gemini"})) as mllm:
        ask_transcript_question(cfg=cfg, transcript_text="[00:01] A: hi", question="预算多少？")
        assert bg_7500 in mllm.call_args[0][1]


def test_installer_manifest_and_bootstrap_table():
    manifest = json.loads((ROOT / "installer" / "packages.json").read_text(encoding="utf-8"))
    dists = {t["dist"] for t in manifest["tops"]}
    for required in ("openpyxl", "python-pptx", "pymupdf", "pillow"):
        assert required in dists, f"missing installer top package: {required}"
    for t in manifest["tops"]:
        assert t["dist"] in manifest["packages"]
        for dep in t["closure"]:
            assert dep in manifest["packages"], f"missing dep {dep} for {t['dist']}"
            files = manifest["packages"][dep]["files"]
            assert files, (dep, "empty files")
            if t["dist"] in ("openpyxl", "python-pptx", "pymupdf", "pillow"):
                for pv in ("3.10", "3.11", "3.12", "3.13", "3.14"):
                    assert pv in files, (dep, pv)

    # Non-interactive preview of bootstrap.ps1 (input N at first prompt)
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / "bootstrap.ps1"), "-ForceCheck"],
        input="N\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    out = proc.stdout + proc.stderr
    assert "openpyxl" in out and "python-pptx" in out and "pymupdf" in out and "pillow" in out.lower(), out[-800:]


def test_context_dialog_ui_elements():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.context = {"topic": "测试", "glossary": "KPI", "background": "背景" * 10}
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    captured: dict[str, object] = {}

    def inspect_and_close(self):
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        ctx_btn = next(
            w for w in walk(self)
            if w.winfo_class() == "TButton" and "会议背景/术语" in str(w.cget("text"))
        )
        ctx_btn.invoke()
        self.update_idletasks()
        self.update()

        dlgs = [w for w in self.winfo_children() if isinstance(w, tk.Toplevel)]
        assert dlgs, "context dialog did not open"
        dlg = dlgs[0]
        labels = []
        buttons = []
        for w in walk(dlg):
            if w.winfo_class() == "Label":
                tv = str(w.cget("textvariable"))
                labels.append(str(self.getvar(tv)) if tv else str(w.cget("text")))
            elif w.winfo_class() == "TButton":
                buttons.append(str(w.cget("text")))
        captured["labels"] = labels
        captured["buttons"] = buttons
        dlg.destroy()
        self.destroy()

    tk.Tk.mainloop = inspect_and_close
    try:
        win.run_ui(
            state,
            ctrl,
            on_start=lambda: None,
            on_stop=lambda: None,
            on_summary=lambda: {},
            on_saved=lambda *a, **k: None,
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    labels = list(captured["labels"])
    buttons = list(captured["buttons"])
    assert any("另存为" in t and ".doc" in t for t in labels), labels
    assert any("/ 8000 字" in t and "最佳理解区间" in t for t in labels), labels
    assert "导入文件（大模型解析）…" in buttons, buttons


if __name__ == "__main__":
    test_txt_md_csv_and_legacy_errors()
    test_xlsx_formula_parsing_and_safe_eval()
    test_docx_pptx_pdf_and_image_extraction()
    test_three_provider_vision_dispatch_and_doubao_fallback()
    test_context_char_limits_and_no_silent_truncation()
    test_installer_manifest_and_bootstrap_table()
    test_context_dialog_ui_elements()
    print("test_v22_context_multimodal: PASS")
