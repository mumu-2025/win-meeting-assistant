from __future__ import annotations

import sys
import tempfile
import tkinter as tk
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app.api.server import create_app
from app.config import load_config
from app.docx_report import write_summary_docx
from app.history import list_meeting_sessions, load_session_transcript_text
from app.meeting import MeetingController
from app.session_recorder import SessionRecorder
from app.state import AppState, MeetingStatus
from app.summary import (
    SUMMARY_TEMPLATE_CHOICES,
    SUMMARY_TEMPLATES,
    ask_transcript_question,
    build_summary_prompt,
    generate_summary,
)
from app.ui.stealth import enable_windows_dpi_awareness
from app.ui.widgets import ModernCheckbox, ModernRadio
import app.ui.window as win


def test_slightly_smaller_checkbox_and_radio():
    enable_windows_dpi_awareness()
    r = tk.Tk()
    r.withdraw()
    try:
        # Explicit 200% DPI check: v1.0 was 36px, v1.1 is refined to ~29px (slightly smaller, crisp)
        bvar = tk.BooleanVar(value=True)
        cb_200 = ModernCheckbox(r, text="测试", variable=bvar, dpi_scale=2.0)
        assert 26 <= cb_200.box_size <= 32, f"expected ~29px at 200% DPI, got {cb_200.box_size}"

        svar = tk.StringVar(value="a")
        rb_200 = ModernRadio(r, text="测试", value="a", variable=svar, dpi_scale=2.0)
        assert 26 <= rb_200.circle_size <= 32, f"expected ~29px at 200% DPI, got {rb_200.circle_size}"

        cb_100 = ModernCheckbox(r, text="测试100", variable=bvar, dpi_scale=1.0)
        assert 14 <= cb_100.box_size <= 16, cb_100.box_size
    finally:
        r.destroy()


def test_separate_folders_and_start_next_meeting():
    with tempfile.TemporaryDirectory() as tmp:
        root_sessions = Path(tmp) / "sessions"

        # 1. Even if two SessionRecorders start within the exact same second, they get 2 distinct folders
        rec1 = SessionRecorder(root_dir=root_sessions, assistant_name="阿明", save_audio_tracks=False)
        rec2 = SessionRecorder(root_dir=root_sessions, assistant_name="阿明", save_audio_tracks=False)
        dir1 = rec1.start()
        rec1.add_entry("local_user", "第一场会议讨论产品定价。", speaker_label="王总")
        rec1.stop()

        dir2 = rec2.start()
        rec2.add_entry("local_user", "第二场会议讨论技术架构。", speaker_label="李工")
        rec2.stop()

        assert dir1 != dir2, f"two meetings shared folder: {dir1}"
        assert dir1.exists() and dir2.exists()
        assert "产品定价" in (dir1 / "transcript.md").read_text(encoding="utf-8")
        assert "技术架构" not in (dir1 / "transcript.md").read_text(encoding="utf-8")
        assert "技术架构" in (dir2 / "transcript.md").read_text(encoding="utf-8")
        assert "产品定价" not in (dir2 / "transcript.md").read_text(encoding="utf-8")

        # 2. MeetingController.start_next_meeting archives Meeting A (including Word summary) and opens Folder B
        cfg = load_config(ROOT / "config.example.yaml")
        cfg.gemini_api_key = "fake-test-key"
        cfg.audio["capture_mode"] = "mock"
        cfg.session["root_dir"] = str(Path(tmp) / "ctrl_sessions")
        cfg.session["save_audio_tracks"] = False
        state = AppState(allow_speak=False)
        ctrl = MeetingController(cfg, state)

        async def _fake_run_session(**kwargs):
            import asyncio
            should_stop = kwargs["should_stop"]
            while not should_stop():
                await asyncio.sleep(0.03)

        class _DummyProvider:
            name = "gemini"
            run_session = staticmethod(_fake_run_session)

        with patch("app.meeting.create_realtime_provider", return_value=_DummyProvider()), patch(
            "app.summary._call_provider_text_llm",
            return_value=("【第一场自动归档纪要】结论明确。", {"provider": "gemini", "model": "mock"}),
        ):
            snap_a = ctrl.start_meeting()
            folder_a = Path(snap_a["session_dir"])
            assert ctrl.recorder is not None
            ctrl.recorder.add_entry("local_user", "第一场：确定周五上线。", speaker_label="说话人1")

            snap_b = ctrl.start_next_meeting(save_prev_summary=True)
            folder_b = Path(snap_b["session_dir"])
            assert folder_a != folder_b, (folder_a, folder_b)
            assert snap_b["previous_session_dir"] == str(folder_a)
            assert list(folder_a.glob("*会后总结.docx")), "previous meeting Word summary was not archived in Folder A"
            assert (folder_a / "summary.md").exists()

            assert ctrl.recorder is not None
            assert len([e for e in ctrl.recorder.entries if e.role != "system"]) == 0
            ctrl.recorder.add_entry("local_user", "第二场：评审客户合同。", speaker_label="说话人2")
            ctrl.stop_meeting()

            tx_a = load_session_transcript_text(folder_a)
            tx_b = load_session_transcript_text(folder_b)
            assert "周五上线" in tx_a and "客户合同" not in tx_a
            assert "客户合同" in tx_b and "周五上线" not in tx_b


def test_summary_templates_history_search_and_ask_transcript():
    assert set(SUMMARY_TEMPLATES.keys()) >= {"general", "weekly", "business", "review", "interview"}

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = "fake-key"
    cfg.context["summary_template"] = "business"

    prompt, t_key, t_label = build_summary_prompt(cfg, "[00:10] 客户张总: 预算 30 万。")
    assert t_key == "business"
    assert "商务洽谈" in t_label
    assert "预算、排期" in prompt

    with tempfile.TemporaryDirectory() as tmp:
        root_dir = Path(tmp) / "sessions"
        r1 = SessionRecorder(root_dir=root_dir, assistant_name="阿明", save_audio_tracks=False)
        d1 = r1.start()
        r1.add_entry("local_user", "星辰科技采购预算是三十万。", speaker_label="张总")
        r1.add_bookmark("预算三十万")
        r1.stop()

        with patch(
            "app.summary._call_provider_text_llm",
            return_value=("客户核心诉求：采购预算30万。", {"provider": "gemini", "model": "mock"}),
        ):
            sum_res = generate_summary(
                cfg=cfg,
                transcript_text=r1.export_for_summary(),
                out_path=d1 / "summary.md",
                template_key="business",
            )
            assert sum_res["template_key"] == "business"
            docx_out = write_summary_docx(
                r1,
                sum_res["summary"],
                d1 / "会后总结.docx",
                ai_name="阿明",
                template_label=sum_res["template_label"],
            )
            with zipfile.ZipFile(docx_out, "r") as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                assert "商务洽谈" in doc_xml

        r2 = SessionRecorder(root_dir=root_dir, assistant_name="阿明", save_audio_tracks=False)
        d2 = r2.start()
        r2.add_entry("local_user", "后端接口压测 QPS 达到八千。", speaker_label="陈工")
        r2.stop()

        # History full-text search across separate folders
        all_sessions = list_meeting_sessions(root_dir)
        assert len(all_sessions) == 2
        hit_budget = list_meeting_sessions(root_dir, query="星辰科技")
        assert len(hit_budget) == 1 and hit_budget[0]["session_id"] == d1.name
        hit_qps = list_meeting_sessions(root_dir, query="QPS")
        assert len(hit_qps) == 1 and hit_qps[0]["session_id"] == d2.name

        # Silent Ask Transcript Q&A + FastAPI endpoints
        with patch(
            "app.summary._call_provider_text_llm",
            return_value=("张总在 [00:00] 提到采购预算是三十万。", {"provider": "gemini", "model": "mock"}),
        ):
            qa_res = ask_transcript_question(
                cfg=cfg,
                transcript_text=load_session_transcript_text(d1),
                question="预算多少？",
            )
            assert "三十万" in qa_res["answer"]

            cfg.session["root_dir"] = str(root_dir)
            st = AppState()
            ctrl = MeetingController(cfg, st)
            app = create_app(
                st,
                start_meeting=ctrl.start_meeting,
                stop_meeting=ctrl.stop_meeting,
                get_transcript=ctrl.get_transcript,
                make_summary=ctrl.make_summary,
                next_meeting=ctrl.start_next_meeting,
                list_history=ctrl.list_history,
                ask_question=ctrl.ask_question,
            )
            client = TestClient(app)
            h_resp = client.get("/v1/history", params={"q": "星辰科技"})
            assert h_resp.status_code == 200 and len(h_resp.json()["sessions"]) == 1

            a_resp = client.post("/v1/transcript/ask", json={"question": "预算多少？", "session_id": d1.name})
            assert a_resp.status_code == 200 and "三十万" in a_resp.json()["answer"]


def test_ui_v11_controls_and_no_truncation():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    btn_stats: dict[str, tuple[int, int, int]] = {}
    combo_values: list[tuple[str, ...]] = []
    root_w = {"v": 0}

    def inspect_and_close(self):
        self.update_idletasks()
        root_w["v"] = self.winfo_width()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for w in walk(self):
            cls = w.winfo_class()
            if cls == "TButton":
                txt = str(w.cget("text"))
                if txt and w.winfo_ismapped():
                    actual_w = w.winfo_width()
                    req_w = w.winfo_reqwidth()
                    right = (w.winfo_rootx() - self.winfo_rootx()) + actual_w
                    btn_stats[txt] = (actual_w, req_w, right)
            elif cls == "TCombobox":
                vals = w.cget("values")
                if isinstance(vals, (list, tuple)):
                    combo_values.append(tuple(vals))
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

    # Summary templates combobox present
    expected_tpls = {lbl for _k, lbl in SUMMARY_TEMPLATE_CHOICES}
    assert any(expected_tpls.issubset(set(vals)) for vals in combo_values), combo_values

    # All v1.1 buttons rendered without truncation or right-edge overflow (v1.6 removed ＋ 开启下一场会议)
    must_fit = (
        "历史会议",
        "会议背景/术语",
        "三方互听说明",
        "▶ 开始会议",
        "■ 结束会议并总结",
        "打开总结文件夹",
        "★ 标重点",
        "说话人改名",
        "复制记录",
        "问会议记录",
    )
    for label in must_fit:
        assert label in btn_stats, f"missing v1.1 button: {label} (rendered: {list(btn_stats)})"
        actual_w, req_w, right = btn_stats[label]
        assert actual_w >= req_w - 2, f"truncated button: {label} actual={actual_w} < req={req_w}"
        assert right <= root_w["v"] + 2, f"overflowed button: {label} right={right} > root_w={root_w['v']}"


if __name__ == "__main__":
    test_slightly_smaller_checkbox_and_radio()
    test_separate_folders_and_start_next_meeting()
    test_summary_templates_history_search_and_ask_transcript()
    test_ui_v11_controls_and_no_truncation()
    print("test_v11_improvements: PASS")
