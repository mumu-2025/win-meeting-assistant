from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_guide import GUIDE_TEXT
from app.audio.engine import _prepare_playback_pcm16
from app.config import load_config
from app.meeting import MeetingController
from app.state import AppState
import app.ui.window as win


def test_prepare_playback_pcm16():
    # Empty input
    assert _prepare_playback_pcm16(np.zeros(0, dtype=np.float32), 16000, 48000, 2) == b""

    # Quiet mono 16k -> stereo 48k with gentle gain normalization
    t = np.arange(1600) / 16000.0
    quiet = (0.05 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    pcm = _prepare_playback_pcm16(quiet, 16000, 48000, 2)
    arr = np.frombuffer(pcm, dtype=np.int16)
    assert arr.size == 4800 * 2, arr.size
    # Boosted by gain cap 6.0x (0.05 * 6 * 32767 ~= 9830) and safely below clipping
    peak = int(np.max(np.abs(arr)))
    assert 9000 < peak < 32500, peak
    # Stereo channels match
    assert np.array_equal(arr[0::2], arr[1::2])


def test_ui_v05_controls_and_layout():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    found: dict = {"buttons": set()}

    def inspect_and_close(self):
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for w in walk(self):
            if isinstance(w, tk.Text):
                content = w.get("1.0", "end-1c")
                if "购买 API 前请看" in content:
                    found["guide_matches"] = (content == GUIDE_TEXT)
                    found["guide_h"] = w.winfo_height()
            if w.winfo_class() == "TButton":
                txt = str(w.cget("text"))
                found["buttons"].add(txt)
                if txt == "保存并开始":
                    found["save_bottom"] = (w.winfo_rooty() - self.winfo_rooty()) + w.winfo_height()
        found["root_h"] = self.winfo_height()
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

    assert found.get("guide_matches") is True, found
    expected_btns = {"联网测试并保存", "仅保存", "测麦克风", "试听扬声器", "一键测试麦克风和扬声器", "▶ 开始会议", "■ 结束会议并总结", "刷新"}
    missing = expected_btns - found["buttons"]
    assert not missing, f"missing buttons: {missing}"


if __name__ == "__main__":
    test_prepare_playback_pcm16()
    test_ui_v05_controls_and_layout()
    print("test_v05_improvements: PASS")
