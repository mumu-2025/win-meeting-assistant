from __future__ import annotations

import json
import sys
import tempfile
import tkinter as tk
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document

from app.config import build_system_prompt, load_config, read_context_file, save_local_settings
from app.docx_report import write_summary_docx
from app.meeting import MeetingController
from app.post_analysis import label_entries
from app.session_recorder import SessionRecorder
from app.speaker_count import SpeakerAnalysis
from app.state import AppState
from app.ui.stealth import set_window_capture_excluded, set_window_topmost
import app.ui.window as win


def test_stealth_and_topmost():
    if sys.platform != "win32":
        return
    r = tk.Tk()
    r.withdraw()
    try:
        assert set_window_capture_excluded(r, True) is True
        assert set_window_capture_excluded(r, False) is True
        set_window_topmost(r, True)
        set_window_topmost(r, False)
    finally:
        r.destroy()


def test_speaker_rename_and_bookmarks_end_to_end():
    with tempfile.TemporaryDirectory() as tmp:
        rec = SessionRecorder(root_dir=Path(tmp), assistant_name="阿明", save_audio_tracks=False)
        d = rec.start()
        rec.add_entry("local_user", "Q3 预算需要再核对一下。", speaker_label="说话人1", ts=rec.started_unix + 2.0, start_ts=rec.started_unix + 1.0)
        rec.add_entry("remote_or_room", "同意，明天给我明细。", speaker_label="说话人2", ts=rec.started_unix + 6.0, start_ts=rec.started_unix + 4.0)

        bm = rec.add_bookmark("确认 Q3 预算负责人", ts=rec.started_unix + 7.0)
        assert bm.speaker_label == "说话人2"

        # Rename speakers and ensure aliases propagate to past entries, bookmarks, new entries, and post-analysis
        changed = rec.rename_speaker("说话人1", "王总")
        assert changed == 1
        rec.rename_speaker("说话人2", "小李")
        assert rec.bookmarks[0].speaker_label == "小李"

        rec.add_entry("local_user", "好的，我来跟进。", speaker_label="说话人1", ts=rec.started_unix + 10.0, start_ts=rec.started_unix + 9.0)
        assert rec.entries[-1].speaker_label == "王总"

        analysis = SpeakerAnalysis(
            local_spoke=True,
            local_speakers_count=1,
            remote_speakers=1,
            human_count=2,
            local_segments=[{"start": 0.0, "end": 12.0, "speaker": 1}],
            remote_segments=[{"start": 3.0, "end": 8.0, "speaker": 2}],
        )
        label_entries(rec, analysis, ai_name="阿明")
        labels = {e.speaker_label for e in rec.entries if e.role != "system"}
        assert "王总" in labels and "小李" in labels, labels

        assert (d / "speaker_aliases.json").exists()
        assert (d / "bookmarks.json").exists()
        aliases = json.loads((d / "speaker_aliases.json").read_text(encoding="utf-8"))
        assert aliases["说话人1"] == "王总"

        exported = rec.export_for_summary()
        assert "★ 确认 Q3 预算负责人" in exported
        assert "王总" in exported and "小李" in exported

        out_docx = Path(tmp) / "会后总结.docx"
        write_summary_docx(rec, "测试总结", out_docx, analysis=analysis, ai_name="阿明")
        with zipfile.ZipFile(out_docx, "r") as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert "会中标记的重点" in doc_xml
            assert "确认 Q3 预算负责人" in doc_xml
            assert "王总" in doc_xml and "小李" in doc_xml
            footers = [n for n in zf.namelist() if n.startswith("word/footer") and n.endswith(".xml")]
            footer_xml = "".join(zf.read(f).decode("utf-8") for f in footers)
            assert "PAGE" in footer_xml and "NUMPAGES" in footer_xml
        rec.stop()


def test_context_file_and_prompt_injection():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        txt = root / "brief.txt"
        txt.write_text("本项目代号极光，Q3 发布 v2.0。", encoding="utf-8")
        assert "极光" in read_context_file(txt)

        doc_path = root / "notes.docx"
        d = Document()
        d.add_paragraph("客户名称：星辰科技")
        d.add_paragraph("关键指标：DAU 达到 50 万")
        d.save(str(doc_path))
        doc_text = read_context_file(doc_path)
        assert "星辰科技" in doc_text and "DAU" in doc_text

        # save_local_settings persists context block cleanly
        (root / "config.example.yaml").write_text(
            (ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        save_local_settings(
            "gemini",
            {},
            root=root,
            context_updates={"topic": "极光发布评审", "glossary": "星辰科技, DAU, SLA", "background": doc_text},
        )
        cfg = load_config(root / "config.yaml")
        assert cfg.context["topic"] == "极光发布评审"
        prompt = build_system_prompt(cfg, allow_speak=True)
        assert "极光发布评审" in prompt
        assert "星辰科技, DAU, SLA" in prompt
        assert "DAU 达到 50 万" in prompt


def test_ui_v08_controls():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    texts: set[str] = set()

    def inspect_and_close(self):
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for w in walk(self):
            cls = w.winfo_class()
            if cls in ("Label", "TLabel", "Button", "TButton", "Checkbutton", "TCheckbutton"):
                try:
                    t = str(w.cget("text"))
                except Exception:
                    continue
                if t:
                    texts.add(t)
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

    for needed in ("共享屏幕隐身", "窗口置顶", "会议背景/术语", "★ 标重点", "说话人改名", "复制记录"):
        assert needed in texts, f"missing v0.8 widget: {needed}"


if __name__ == "__main__":
    test_stealth_and_topmost()
    test_speaker_rename_and_bookmarks_end_to_end()
    test_context_file_and_prompt_injection()
    test_ui_v08_controls()
    print("test_v08_improvements: PASS")
