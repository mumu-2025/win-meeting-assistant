from __future__ import annotations

import sys
import tempfile
import tkinter as tk
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import APP_VERSION, load_config
from app.docx_report import write_summary_docx
from app.meeting import MeetingController
from app.session_recorder import SessionRecorder
from app.state import AppState
import app.ui.window as win


def _walk(w):
    yield w
    for ch in w.winfo_children():
        yield from _walk(ch)


def test_rename_dialog_active_click_buttons_size_wrap_and_wheel():
    assert APP_VERSION == "2.7.1"
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    with tempfile.TemporaryDirectory() as td:
        rec = SessionRecorder(root_dir=Path(td), save_audio_tracks=False)
        rec.start()
        rec.add_entry("local_user", "讨论一下一季度市场推广方案和核心渠道投放比例以及复盘目标。", speaker_label="说话人1")
        rec.add_entry("remote_or_room", "我建议先聚焦华东地区核心客户做样板案例。", speaker_label="说话人2")
        ctrl.recorder = rec

        orig_mainloop = tk.Tk.mainloop
        res: dict[str, object] = {}

        def inspect(self):
            self.update_idletasks()
            self.update()
            btn = next(
                w for w in _walk(self)
                if w.winfo_class() == "TButton" and str(w.cget("text")) == "说话人改名"
            )
            btn.invoke()
            self.update_idletasks()
            self.update()
            dlg = next(c for c in self.winfo_children() if isinstance(c, tk.Toplevel))
            scr_w = dlg.winfo_screenwidth()
            scr_h = dlg.winfo_screenheight()
            res["w"] = dlg.winfo_width()
            res["h"] = dlg.winfo_height()
            res["cx_diff"] = abs((dlg.winfo_rootx() + dlg.winfo_width() / 2) - scr_w / 2)
            res["cy_diff"] = abs((dlg.winfo_rooty() + dlg.winfo_height() / 2) - scr_h / 2)

            dlg_btns = [w for w in _walk(dlg) if w.winfo_class() == "TButton"]
            res["btn_texts"] = [str(b.cget("text")) for b in dlg_btns]
            dlg.update()
            by_t = {str(b.cget("text")): b for b in dlg_btns}
            res["confirm_x"] = by_t["确认"].winfo_x()
            res["cancel_x"] = by_t["取消"].winfo_x()
            res["confirm_rootx"] = by_t["确认"].winfo_rootx()
            res["cancel_rootx"] = by_t["取消"].winfo_rootx()
            res["dlg_mapped"] = dlg.winfo_ismapped()
            res["confirm_right_of_cancel"] = by_t["确认"].winfo_rootx() > by_t["取消"].winfo_rootx()
            res["confirm_style"] = str(by_t["确认"].cget("style"))

            # Verify dynamic wraplength of sample quote labels + MouseWheel binding
            canvases = [w for w in _walk(dlg) if w.winfo_class() == "Canvas"]
            res["has_wheel_bind"] = any(bool(c.bind("<MouseWheel>")) for c in canvases)

            def _sample_wraps():
                return [
                    int(w.cget("wraplength"))
                    for w in _walk(dlg)
                    if w.winfo_class() == "Label" and str(w.cget("text")).startswith("原话参考：")
                ]

            dlg.geometry("680x500")
            self.update_idletasks()
            self.update()
            dlg.event_generate("<Configure>")
            self.update()
            w_small = _sample_wraps()
            dlg.geometry("980x620")
            self.update_idletasks()
            self.update()
            dlg.event_generate("<Configure>")
            self.update()
            w_large = _sample_wraps()
            res["wrap_small"] = w_small
            res["wrap_large"] = w_large
            dlg.destroy()
            rec.stop()
            self.destroy()

        tk.Tk.mainloop = inspect
        try:
            win.run_ui(
                st, ctrl,
                on_start=lambda: None,
                on_stop=lambda: None,
                on_summary=lambda: {},
                on_saved=lambda *a, **k: None,
                auto_start=False,
            )
        finally:
            tk.Tk.mainloop = orig_mainloop

    assert int(res["w"]) >= 740 and int(res["h"]) >= 520, res
    assert float(res["cx_diff"]) <= 80 and float(res["cy_diff"]) <= 80, res
    assert set(res["btn_texts"]) == {"取消", "确认"}, res["btn_texts"]
    assert res["confirm_right_of_cancel"] is True, res
    assert res["confirm_style"] == "Primary.TButton"
    assert res["has_wheel_bind"] is True
    assert res["wrap_small"] and res["wrap_large"] and res["wrap_large"][0] > res["wrap_small"][0], res


def test_rename_dialog_for_summary_default_skip_and_confirm_gen():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    with tempfile.TemporaryDirectory() as td:
        rec = SessionRecorder(root_dir=Path(td), save_audio_tracks=False)
        rec.start()
        rec.add_entry("local_user", "第一句测试发言", speaker_label="说话人1")
        ctrl.recorder = rec

        orig_mainloop = tk.Tk.mainloop
        res: dict[str, object] = {}

        def inspect(self):
            self.update_idletasks()
            self.update()
            end_btn = next(
                w for w in _walk(self)
                if w.winfo_class() == "TButton" and str(w.cget("text")) in ("■ 结束会议并总结", "生成本场 Word 总结")
            )
            end_btn.configure(state=tk.NORMAL)
            end_btn.invoke()
            self.update_idletasks()
            self.update()
            dlg = next(c for c in self.winfo_children() if isinstance(c, tk.Toplevel))
            dlg_btns = [w for w in _walk(dlg) if w.winfo_class() == "TButton"]
            by_t = {str(b.cget("text")): b for b in dlg_btns}
            res["btn_texts"] = [str(b.cget("text")) for b in dlg_btns]
            res["skip_style"] = str(by_t["跳过，直接生成"].cget("style"))
            res["confirm_gen_style"] = str(by_t["确定并生成"].cget("style"))
            res["focus_is_skip"] = (dlg.focus_get() is by_t["跳过，直接生成"])
            res["has_return_bind"] = bool(dlg.bind("<Return>"))
            dlg.destroy()
            rec.stop()
            self.destroy()

        tk.Tk.mainloop = inspect
        try:
            win.run_ui(
                st, ctrl,
                on_start=lambda: None,
                on_stop=lambda: None,
                on_summary=lambda: {},
                on_saved=lambda *a, **k: None,
                auto_start=False,
            )
        finally:
            tk.Tk.mainloop = orig_mainloop

    assert set(res["btn_texts"]) == {"确定并生成", "跳过，直接生成"}, res["btn_texts"]
    assert res["skip_style"] == "Primary.TButton"
    assert res["confirm_gen_style"] != "Primary.TButton"
    assert res["has_return_bind"] is True


def test_word_alias_table_column_widths_and_repeating_header():
    with tempfile.TemporaryDirectory() as td:
        rec = SessionRecorder(root_dir=Path(td), save_audio_tracks=False)
        rec.start()
        rec.started_unix = datetime(2026, 12, 25, 11, 40, 0).timestamp()
        rec.add_entry("local_user", "测试内容一", speaker_label="说话人1")
        rec.add_entry("remote_or_room", "测试内容二", speaker_label="说话人2")
        rec.apply_speaker_renames({"说话人1": "A", "说话人2": "A"})
        out = write_summary_docx(
            rec,
            "1. 讨论主题：项目复盘",
            Path(td) / "20261225_1140_项目复盘的会后总结.docx",
            ai_name="阿明",
            meeting_topic="项目复盘",
        )
        doc = Document(str(out))
        tbl = doc.tables[0]
        assert tbl.autofit is False
        # Inspect explicit tcW twips widths on header cells
        widths = []
        for cell in tbl.rows[0].cells:
            tc_w = cell._tc.tcPr.find(qn("w:tcW"))
            assert tc_w is not None
            widths.append(int(tc_w.get(qn("w:w"))))
        assert widths[3] > widths[0] * 2, widths
        assert tbl.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
        assert tbl.rows[1]._tr.trPr.find(qn("w:cantSplit")) is not None
        rec.stop()


if __name__ == "__main__":
    test_rename_dialog_active_click_buttons_size_wrap_and_wheel()
    print("[PASS] test_rename_dialog_active_click_buttons_size_wrap_and_wheel")
    test_rename_dialog_for_summary_default_skip_and_confirm_gen()
    print("[PASS] test_rename_dialog_for_summary_default_skip_and_confirm_gen")
    test_word_alias_table_column_widths_and_repeating_header()
    print("[PASS] test_word_alias_table_column_widths_and_repeating_header")
    print("ALL v2.7.1 TESTS PASSED!")
