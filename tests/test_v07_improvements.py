from __future__ import annotations

import sys
import tempfile
import tkinter as tk
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.engine import auto_resolve_scene_audio
from app.config import load_config
from app.docx_report import write_summary_docx
from app.meeting import MeetingController
from app.session_recorder import SessionRecorder
from app.speaker_count import SpeakerAnalysis
from app.state import AppState
import app.ui.window as win


def test_auto_resolve_scene_audio():
    # 1. Offline mode: mic_only, no meeting bridge, echo guard ON
    p_off = auto_resolve_scene_audio(
        "offline",
        {"meeting_output_device_keyword": "CABLE Input"},
        output_devices=["扬声器 (Realtek)", "CABLE Input (VB-Audio Virtual Cable)"],
    )
    assert p_off.capture_mode == "mic_only"
    assert p_off.meeting_output_device_keyword == ""
    assert p_off.speakerphone_echo_guard is True
    assert p_off.ai_output_gain == 1.0

    # 2. Online mode WITH virtual cable: auto-detects bridge and picks physical speaker for local listening
    p_on_vb = auto_resolve_scene_audio(
        "online",
        {},
        output_devices=["CABLE Input (VB-Audio Virtual Cable)", "扬声器 (Senary Audio)"],
    )
    assert p_on_vb.capture_mode == "wasapi_mix"
    assert "CABLE Input" in p_on_vb.meeting_output_device_keyword
    assert p_on_vb.output_device_keyword == "扬声器 (Senary Audio)"
    assert p_on_vb.virtual_device_detected != ""
    assert p_on_vb.ai_output_gain == 1.0

    # 3. Online mode WITHOUT virtual cable: auto speakerphone mutual-hearing mode (no manual bridge)
    p_on_plain = auto_resolve_scene_audio(
        "online",
        {},
        output_devices=["扬声器 (Senary Audio)"],
    )
    assert p_on_plain.capture_mode == "wasapi_mix"
    assert p_on_plain.meeting_output_device_keyword == ""
    assert p_on_plain.speakerphone_echo_guard is True
    assert p_on_plain.ai_output_gain > 1.0


def test_docx_has_page_x_of_y_and_local_count():
    with tempfile.TemporaryDirectory() as tmp:
        rec = SessionRecorder(root_dir=Path(tmp), assistant_name="阿明", save_audio_tracks=False)
        rec.start()
        rec.add_entry("local_user", "大家好，今天讨论进度。", speaker_label="说话人1")
        rec.add_entry("local_user", "我补充一下预算。", speaker_label="说话人2")
        rec.add_entry("ai", "建议把下周里程碑拆细。", speaker_label="阿明")
        rec.stop()

        analysis = SpeakerAnalysis(
            local_spoke=True,
            local_speakers_count=2,
            remote_speakers=1,
            human_count=3,
        )
        out = Path(tmp) / "会后总结.docx"
        write_summary_docx(rec, "核心结论测试", out, analysis=analysis, ai_name="阿明", capture_mode="wasapi_mix")
        assert out.exists()

        with zipfile.ZipFile(out, "r") as zf:
            names = zf.namelist()
            footers = [n for n in names if n.startswith("word/footer") and n.endswith(".xml")]
            assert footers, f"no footer xml found: {names}"
            footer_xml = "".join(zf.read(f).decode("utf-8") for f in footers)
            assert "PAGE" in footer_xml, footer_xml
            assert "NUMPAGES" in footer_xml, footer_xml
            assert " / " in footer_xml, footer_xml
            assert "微软雅黑" in footer_xml, footer_xml

            settings_xml = zf.read("word/settings.xml").decode("utf-8")
            assert "updateFields" in settings_xml, settings_xml

            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert "现场（麦克风）约 2 位" in doc_xml
            assert "线上（系统声音）约 1 位" in doc_xml


def test_ui_v07_scene_in_meeting_control():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    ys: dict[str, int] = {}
    texts: set[str] = set()

    def inspect_and_close(self):
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for w in walk(self):
            cls = w.winfo_class()
            if cls in ("Label", "TLabel", "Button", "TButton", "Radiobutton", "TRadiobutton"):
                try:
                    t = str(w.cget("text"))
                except Exception:
                    continue
                if t:
                    texts.add(t)
                    if t in ("1. 模型与密钥", "2. 会议控制", "使用场景：", "3. 阿明发言控制", "4. 最近发言"):
                        ys[t] = w.winfo_rooty() - self.winfo_rooty()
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

    assert ys["1. 模型与密钥"] < ys["2. 会议控制"] < ys["使用场景："] < ys["3. 阿明发言控制"] < ys["4. 最近发言"], ys
    assert "复制记录" in texts
    assert "三方互听说明" in texts
    assert "送入会议：" not in texts


if __name__ == "__main__":
    test_auto_resolve_scene_audio()
    test_docx_has_page_x_of_y_and_local_count()
    test_ui_v07_scene_in_meeting_control()
    print("test_v07_improvements: PASS")
