from __future__ import annotations

import sys
import tempfile
import tkinter as tk
from datetime import datetime
from pathlib import Path

from docx import Document

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import APP_VERSION, build_system_prompt, load_config, update_prompt_gate
from app.docx_report import (
    build_summary_docx_filename,
    extract_meeting_topic,
    write_summary_docx,
)
from app.history import find_session_docx, list_meeting_sessions, load_recorder_from_session_dir
from app.meeting import MeetingController
from app.session_recorder import SessionRecorder
from app.state import AppState
import app.ui.window as win


def test_smart_docx_filename_and_history_compat():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rec = SessionRecorder(root_dir=root, save_audio_tracks=False)
        rec.start()
        rec.started_unix = datetime(2026, 12, 24, 23, 13, 0).timestamp()
        rec.stopped_unix = datetime(2026, 12, 24, 23, 45, 0).timestamp()

        summary_txt = "1. 讨论主题：智能驾驶项目\n2. 各角色主要立场：暂无"
        topic = extract_meeting_topic(summary_txt)
        assert topic == "智能驾驶项目", topic
        fname = build_summary_docx_filename(rec, summary_txt)
        assert fname == "20261224_2313_智能驾驶项目的会后总结.docx", fname

        # Placeholder topic falls back to pre-meeting context topic
        assert extract_meeting_topic("1. 讨论主题：未明确\n", fallback_topic="Q1预算/评审:会") == "Q1预算评审会"
        assert build_summary_docx_filename(rec, "1. 讨论主题：未明确\n", fallback_topic="") == "20261224_2313_会后总结.docx"

        # Save Word with new filename and verify history discovers it
        docx_path = write_summary_docx(
            rec,
            summary_txt,
            rec.session_dir / fname,
            ai_name="阿明",
            meeting_topic=topic,
        )
        assert docx_path.exists()
        assert find_session_docx(rec.session_dir) == docx_path
        rows = list_meeting_sessions(root)
        assert len(rows) == 1 and rows[0]["has_docx"] is True
        assert rows[0]["docx_path"] == str(docx_path)
        rec.stop()


def test_reversible_speaker_rename_auto_numbering_live_inherit_and_docx_table():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rec = SessionRecorder(root_dir=root, save_audio_tracks=False)
        rec.start()
        rec.started_unix = datetime(2026, 12, 25, 11, 0, 0).timestamp()
        rec.add_entry("local_user", "大家先看下智能驾驶方案进度。", speaker_label="说话人1")
        rec.add_entry("remote_or_room", "我觉得感知模块成本还能再降。", speaker_label="说话人2")
        rec.add_entry("remote_or_room", "我这边同步下激光雷达报价。", speaker_label="说话人3")

        # Preview rows include sample quotes
        prows = rec.speaker_preview_rows()
        assert len(prows) == 3
        assert any("智能驾驶方案" in s for s in prows[0]["samples"])

        # Rename both 说话人1 and 说话人2 to "A" -> auto-numbered A1 / A2; 说话人3 -> B (no suffix)
        changed = rec.apply_speaker_renames({"说话人1": "A", "说话人2": "A", "说话人3": "B"})
        assert changed == 3
        labels_now = [e.speaker_label for e in rec.entries if e.role != "system"]
        assert labels_now == ["A1", "A2", "B"], labels_now
        raw_now = [e.raw_speaker_label for e in rec.entries if e.role != "system"]
        assert raw_now == ["说话人1", "说话人2", "说话人3"], raw_now

        # Live inheritance: new entry arriving as raw "说话人1" MUST automatically display as "A1"
        new_e = rec.add_entry("local_user", "补充一条测试里程数据。", speaker_label="说话人1")
        assert new_e is not None and new_e.speaker_label == "A1" and new_e.raw_speaker_label == "说话人1"

        # export_for_summary includes alias mapping table for LLM
        exp = rec.export_for_summary()
        assert "【说话人名称对照" in exp and "A1" in exp and "A2" in exp and "说话人1" in exp

        # History reload preserves raw_speaker_label and A1/A2 numbering
        rec.stop()
        reloaded, _ = load_recorder_from_session_dir(rec.session_dir)
        assert [e.speaker_label for e in reloaded.entries if e.role != "system"] == ["A1", "A2", "B", "A1"]

        # Write Word doc and verify standalone alias table section + A1/A2 body
        docx_path = write_summary_docx(
            rec,
            "1. 讨论主题：智能驾驶方案\n2. 结论：继续推进。",
            rec.session_dir / "20261225_1100_智能驾驶方案的会后总结.docx",
            ai_name="阿明",
            meeting_topic="智能驾驶方案",
        )
        doc = Document(str(docx_path))
        full_text = "\n".join(p.text for p in doc.paragraphs)
        assert "说话人改名对照" in full_text
        assert "A1：" in full_text and "A2：" in full_text and "B：" in full_text
        assert "智能驾驶方案 · 会议会后总结" in full_text
        assert len(doc.tables) == 1
        tbl_vals = [[c.text for c in r.cells] for r in doc.tables[0].rows]
        assert tbl_vals[0] == ["改名前（原始标识）", "改名后填写", "正文显示名称", "说明"]
        assert tbl_vals[1][:3] == ["说话人1", "A", "A1"], tbl_vals
        assert tbl_vals[2][:3] == ["说话人2", "A", "A2"], tbl_vals
        assert tbl_vals[3][:3] == ["说话人3", "B", "B"], tbl_vals

        # Fully reversible: change 说话人2 to "C" -> 说话人1 cleanly becomes "A" (no redundant "1")!
        rec.apply_speaker_renames({"说话人2": "C"})
        labels_rev = [e.speaker_label for e in rec.entries if e.role != "system"]
        assert labels_rev == ["A", "C", "B", "A"], labels_rev


def test_prompt_has_today_date_and_direct_answer_policy():
    assert APP_VERSION.count(".") == 2
    cfg = load_config(ROOT / "config.example.yaml")
    today_cn = datetime.now().strftime("%Y年%m月%d日")
    p = build_system_prompt(cfg, allow_speak=True)
    assert today_cn in p, p
    assert "问啥答啥、结论先行" in p
    assert "问啥答啥、结论先行" in update_prompt_gate(p, True)


def test_ui_v261_stop_only_card3_single_row_and_end_triggers_rename():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    with tempfile.TemporaryDirectory() as td:
        rec = SessionRecorder(root_dir=Path(td), save_audio_tracks=False)
        rec.start()
        rec.add_entry("local_user", "关于下季度预算分配的意见", speaker_label="说话人1")
        rec.add_entry("remote_or_room", "先保核心研发投入", speaker_label="说话人2")
        ctrl.recorder = rec

        orig_mainloop = tk.Tk.mainloop
        summary_called = {"n": 0}
        res: dict[str, object] = {}

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        def inspect(self):
            self.update_idletasks()
            self.update()
            btns = {}
            for w in walk(self):
                if w.winfo_class() == "TButton":
                    try:
                        btns[str(w.cget("text"))] = w
                    except Exception:
                        pass
            res["has_stop_only"] = "■ 仅结束会议" in btns
            def _has_text(prefix: str) -> bool:
                for w in walk(self):
                    try:
                        if prefix in str(w.cget("text")):
                            return True
                    except Exception:
                        pass
                return False

            res["has_web_chk"] = _has_text("实时联网搜索（结合材料")
            # Invoke end/generate summary button -> MUST pop up rename dialog before calling on_summary
            end_btn = btns.get("■ 结束会议并总结") or btns.get("生成本场 Word 总结")
            assert end_btn is not None, list(btns.keys())
            end_btn.configure(state=tk.NORMAL)
            end_btn.invoke()
            self.update_idletasks()
            self.update()
            dlgs = [c for c in self.winfo_children() if isinstance(c, tk.Toplevel)]
            res["rename_popup_opened"] = len(dlgs) == 1
            if dlgs:
                dlg = dlgs[0]
                dlg_texts = []
                for w in walk(dlg):
                    try:
                        t = str(w.cget("text"))
                        if t:
                            dlg_texts.append(t)
                    except Exception:
                        pass
                res["has_sample_quote"] = any("关于下季度预算" in t for t in dlg_texts)
                res["has_save_gen_btn"] = any("确定并生成" in t for t in dlg_texts) and any("跳过，直接生成" in t for t in dlg_texts)
                res["summary_before_confirm"] = summary_called["n"]
                dlg.destroy()
            rec.stop()
            self.destroy()

        tk.Tk.mainloop = inspect
        try:
            win.run_ui(
                st,
                ctrl,
                on_start=lambda: None,
                on_stop=lambda: None,
                on_summary=lambda: (summary_called.__setitem__("n", summary_called["n"] + 1), {})[1],
                on_saved=lambda *a, **k: None,
                auto_start=False,
            )
        finally:
            tk.Tk.mainloop = orig_mainloop

        assert res["has_stop_only"] is True
        assert res["rename_popup_opened"] is True
        assert res["has_sample_quote"] is True
        assert res["has_save_gen_btn"] is True
        assert res["summary_before_confirm"] == 0


if __name__ == "__main__":
    test_smart_docx_filename_and_history_compat()
    print("[PASS] test_smart_docx_filename_and_history_compat")
    test_reversible_speaker_rename_auto_numbering_live_inherit_and_docx_table()
    print("[PASS] test_reversible_speaker_rename_auto_numbering_live_inherit_and_docx_table")
    test_prompt_has_today_date_and_direct_answer_policy()
    print("[PASS] test_prompt_has_today_date_and_direct_answer_policy")
    test_ui_v261_stop_only_card3_single_row_and_end_triggers_rename()
    print("[PASS] test_ui_v261_stop_only_card3_single_row_and_end_triggers_rename")
    print("ALL v2.6.1 TESTS PASSED!")
