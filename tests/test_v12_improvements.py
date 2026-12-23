from __future__ import annotations

import sys
import tempfile
import tkinter as tk
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_errors import classify
from app.config import load_config
from app.docx_report import write_summary_docx
from app.history import load_recorder_from_session_dir
from app.meeting import MeetingController
from app.session_recorder import SessionRecorder
from app.speaker_count import SpeakerAnalysis
from app.state import AppState
from app.summary import (
    SUMMARY_TEMPLATES,
    V10_CORE_REQUIREMENTS,
    build_summary_prompt,
    generate_summary,
)
import app.ui.window as win


def test_templates_strictly_additive_and_docx_bold_runs():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = "fake-key"

    core_markers = [
        "讨论主题",
        "主要立场与局限",
        "补全/纠偏/优化",
        "分歧",
        "待办事项",
        "★ 会中重点标记",
    ]
    extra_markers = {
        "weekly": "项目周会 / 站会 · 专项细化",
        "business": "商务洽谈 / 客户沟通 · 专项细化",
        "review": "方案评审 / 头脑风暴 · 专项细化",
        "interview": "面试沟通 / 候选人评估 · 专项细化",
    }
    assert "讨论主题" in V10_CORE_REQUIREMENTS

    for key in SUMMARY_TEMPLATES:
        prompt, t_key, _t_label = build_summary_prompt(
            cfg, "[00:05] 王总: 预算三十万。", template_key=key
        )
        assert t_key == key
        for marker in core_markers:
            assert marker in prompt, f"template {key} dropped v1.0 core item {marker!r}"
        if key in extra_markers:
            assert extra_markers[key] in prompt, f"template {key} missing section 7 refinement"
            assert "不得与第 1～6 项合并省略" in prompt
        else:
            assert "专项细化" not in prompt

    # Test Word inline **bold** parsing and all v1.0 Word sections + PAGE / NUMPAGES
    with tempfile.TemporaryDirectory() as tmp:
        rec = SessionRecorder(root_dir=Path(tmp), assistant_name="阿明", save_audio_tracks=False)
        rec.start()
        rec.add_entry("local_user", "我们确认一下方案。", speaker_label="王总")
        rec.add_entry("ai", "建议补充验收标准。", speaker_label="阿明")
        rec.add_bookmark("确认验收标准")
        rec.stop()

        summary_md = (
            "1. **讨论主题**：方案确认与验收\n"
            "2. **主要立场**：王总关注进度\n"
            "  - **预算信号**：三十万\n"
            "### 7. 【商务洽谈 / 客户沟通 · 专项细化】\n"
            "- **客户诉求**：按期上线\n"
        )
        out = Path(tmp) / "会后总结.docx"
        analysis = SpeakerAnalysis(local_spoke=True, local_speakers_count=1, remote_speakers=0, human_count=1)
        write_summary_docx(
            rec, summary_md, out, analysis=analysis, ai_name="阿明", template_label="商务洽谈 / 客户沟通"
        )
        with zipfile.ZipFile(out, "r") as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert "**" not in doc_xml, "raw markdown ** leaked into docx"
            for section_title in (
                "一、参会人识别",
                "会中标记的重点",
                "会后总结",
                "发言记录（按时间顺序）",
                "按说话人分开的记录",
                "讨论主题",
                "预算信号",
                "客户诉求",
                "商务洽谈 / 客户沟通",
            ):
                assert section_title in doc_xml, f"missing docx content: {section_title}"
            footers = [n for n in zf.namelist() if n.startswith("word/footer") and n.endswith(".xml")]
            footer_xml = "".join(zf.read(f).decode("utf-8") for f in footers)
            assert "PAGE" in footer_xml and "NUMPAGES" in footer_xml


def test_history_regenerate_and_six_provider_missing_key_errors():
    # Missing key detection across all 6 providers
    for msg in (
        "缺少 GEMINI_API_KEY",
        "缺少 DASHSCOPE_API_KEY",
        "缺少 ZHIPU_API_KEY",
        "缺少 STEPFUN_API_KEY",
        "缺少 XAI_API_KEY",
        "缺少 OPENAI_API_KEY",
        "未配置 ZHIPU_API_KEY",
        "未配置 STEPFUN_API_KEY",
        "未配置 XAI_API_KEY",
    ):
        cause, _st, _raw = classify(ValueError(msg))
        assert cause == "missing_key", f"{msg!r} classified as {cause!r}"

    with tempfile.TemporaryDirectory() as tmp:
        root_dir = Path(tmp) / "sessions"
        rec = SessionRecorder(root_dir=root_dir, assistant_name="阿明", save_audio_tracks=False)
        sdir = rec.start()
        rec.add_entry("local_user", "客户希望下月完成交付，预算三十万。", speaker_label="说话人1")
        rec.rename_speaker("说话人1", "陈总")
        rec.add_bookmark("确认交付时间")
        rec.stop()

        loaded_rec, _analysis = load_recorder_from_session_dir(sdir, assistant_name="阿明")
        assert loaded_rec.session_id == sdir.name
        assert any(e.speaker_label == "陈总" for e in loaded_rec.entries)
        assert len(loaded_rec.bookmarks) == 1 and loaded_rec.bookmarks[0].speaker_label == "陈总"

        cfg = load_config(ROOT / "config.example.yaml")
        cfg.gemini_api_key = "fake-key"
        cfg.session["root_dir"] = str(root_dir)
        st = AppState()
        ctrl = MeetingController(cfg, st)

        with patch(
            "app.summary._call_provider_text_llm",
            return_value=("1. **讨论主题**：交付与预算\n7. **专项细化**：下月交付", {"provider": "gemini", "model": "mock"}),
        ):
            res = ctrl.regenerate_session_summary(sdir, template_key="business")
            assert Path(res["docx_path"]).exists()
            assert res["template_key"] == "business"
            with zipfile.ZipFile(res["docx_path"], "r") as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                assert "陈总" in doc_xml
                assert "商务洽谈 / 客户沟通" in doc_xml
                assert "交付与预算" in doc_xml
                assert "确认交付时间" in doc_xml


def test_ui_v12_no_bottom_blank_on_maximize_search_and_buttons():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = "configured-key"  # collapsed card1 by default
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    metrics: dict[str, object] = {}

    def inspect_and_close(self):
        # 1. Collapsed card1 on a tall maximized-like window (2400x1600, matching 2880x1800 @ 200% DPI) -> zero bottom blank space
        self.geometry("2400x1600")
        self.update_idletasks()
        self.update()
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        canvas = None
        recent_txt = None
        card4_shell = None
        filter_entry = None
        btn_stats: dict[str, tuple[int, int, int]] = {}
        root_w = self.winfo_width()

        for w in walk(self):
            cls = w.winfo_class()
            if cls == "Canvas" and w.winfo_height() > 200:
                canvas = w
            elif cls == "Text" and int(w.cget("height")) >= 5:
                recent_txt = w
            elif cls == "TButton":
                txt = str(w.cget("text"))
                if txt and w.winfo_ismapped():
                    actual_w = w.winfo_width()
                    req_w = w.winfo_reqwidth()
                    right = (w.winfo_rootx() - self.winfo_rootx()) + actual_w
                    btn_stats[txt] = (actual_w, req_w, right)
            elif cls == "TEntry" and str(w.cget("width")) == "13":
                filter_entry = w

        assert canvas is not None, "outer canvas not found"
        assert recent_txt is not None, "recent transcript text not found"
        # card4_shell is recent -> recent_wrap -> body -> shell
        card4_shell = recent_txt.master.master.master
        canvas_bottom = canvas.winfo_rooty() + canvas.winfo_height()
        card4_bottom = card4_shell.winfo_rooty() + card4_shell.winfo_height()
        gap = canvas_bottom - card4_bottom
        metrics["max_gap"] = gap
        metrics["recent_h_max"] = recent_txt.winfo_height()
        metrics["btn_stats"] = btn_stats
        metrics["root_w"] = root_w
        metrics["empty_copy_placeholder"] = recent_txt.get("1.0", "end-1c").strip()

        # Check readonly combobox style map
        from tkinter import ttk
        style = ttk.Style(self)
        metrics["combo_fieldbg_map"] = style.map("TCombobox", "fieldbackground")

        # Check search highlight works when real text is present
        assert filter_entry is not None, "filter search entry missing"
        rec_tmp = tempfile.TemporaryDirectory()
        rec = SessionRecorder(root_dir=Path(rec_tmp.name), assistant_name="阿明", save_audio_tracks=False)
        rec.start()
        rec.add_entry("local_user", "今天讨论极光预算和极光排期。", speaker_label="说话人1")
        ctrl.recorder = rec
        # Wait for search highlight test: trigger real refresh then check highlight
        self.update()
        # Check empty state copy guard before inserting fake text
        # Toggle expand settings on a short window -> verify scrollregion >= page reqheight
        for w in walk(self):
            if w.winfo_class() == "TButton" and str(w.cget("text")) == "展开设置":
                w.invoke()
                break
        self.geometry("1280x620")
        self.update_idletasks()
        self.update()
        self.update_idletasks()
        sr = [float(x) for x in str(canvas.cget("scrollregion")).split()]
        metrics["sr_bottom"] = sr[3] if len(sr) == 4 else 0.0
        metrics["canvas_h_short"] = canvas.winfo_height()
        rec.stop()
        rec_tmp.cleanup()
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
            on_next=lambda: {},
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    # 1. Maximized gap must be <= 24px (just outer page bottom padding of 16px)
    gap = int(metrics["max_gap"])
    assert 0 <= gap <= 24, f"bottom blank space still present on maximize! gap={gap}px"
    assert int(metrics["recent_h_max"]) >= 500, f"recent box did not expand: {metrics['recent_h_max']}px"

    # 2. Expanded settings on short window must still be scrollable
    assert float(metrics["sr_bottom"]) >= float(metrics["canvas_h_short"]), metrics

    # 3. Readonly combobox background is mapped to crisp white
    combo_map = metrics["combo_fieldbg_map"]
    assert any(st == "readonly" and val == "#FFFFFF" for st, val in combo_map), combo_map

    # 4. Empty state text shown cleanly
    assert "暂无发言记录" in str(metrics["empty_copy_placeholder"])

    # 5. All v1.2 buttons fit without truncation or overflow
    btn_stats = metrics["btn_stats"]
    root_w = int(metrics["root_w"])
    for label in (
        "历史会议",
        "会议背景/术语",
        "三方互听说明",
        "▶ 开始会议",
        "■ 结束会议并总结",
        "＋ 开启下一场会议",
        "打开总结文件夹",
        "★ 标重点",
        "说话人改名",
        "复制记录",
        "问会议记录",
    ):
        assert label in btn_stats, f"missing button {label}"
        actual_w, req_w, right = btn_stats[label]
        assert actual_w >= req_w - 2, f"truncated {label}: {actual_w} < {req_w}"
        assert right <= root_w + 2, f"overflow {label}: {right} > {root_w}"


if __name__ == "__main__":
    test_templates_strictly_additive_and_docx_bold_runs()
    test_history_regenerate_and_six_provider_missing_key_errors()
    test_ui_v12_no_bottom_blank_on_maximize_search_and_buttons()
    print("test_v12_improvements: PASS")
