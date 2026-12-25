from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import load_config
from app.meeting import MeetingController
from app.state import AppState
from app.ui.stealth import enable_windows_dpi_awareness
from app.ui.widgets import ModernCheckbox, ModernRadio, create_app_icon
import app.ui.window as win


def test_modern_widgets_and_icon():
    enable_windows_dpi_awareness()
    r = tk.Tk()
    r.withdraw()
    try:
        dpi_scale = max(1.0, float(r.tk.call("tk", "scaling")) / (96.0 / 72.0))
        icon = create_app_icon(r, size=64)
        assert icon.width() == 64 and icon.height() == 64

        bvar = tk.BooleanVar(value=False)
        cb = ModernCheckbox(r, text="阿明禁言", variable=bvar, dpi_scale=dpi_scale)
        assert cb.box_size >= 15
        if dpi_scale >= 1.8:
            assert 24 <= cb.box_size <= 32, f"expected balanced checkbox at high DPI, got {cb.box_size}"
        cb._on_click()
        assert bvar.get() is True
        cb.configure(state=tk.DISABLED)
        cb._on_click()
        assert bvar.get() is True  # disabled ignores click

        svar = tk.StringVar(value="online")
        rb1 = ModernRadio(r, text="线上", value="online", variable=svar, dpi_scale=dpi_scale)
        rb2 = ModernRadio(r, text="线下", value="offline", variable=svar, dpi_scale=dpi_scale)
        assert rb1.circle_size >= 15
        rb2._on_click()
        assert svar.get() == "offline"
        rb1.configure(state=tk.DISABLED)
        rb1._on_click()
        assert svar.get() == "offline"
    finally:
        r.destroy()


def test_ui_v10_clean_header_and_large_controls():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    all_texts: set[str] = set()
    checkbox_sizes: dict[str, int] = {}
    radio_sizes: dict[str, int] = {}
    btn_stats: dict[str, tuple[int, int, int]] = {}
    root_w = {"v": 0}
    title_out = {"v": ""}

    def inspect_and_close(self):
        self.update_idletasks()
        root_w["v"] = self.winfo_width()
        title_out["v"] = self.title()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for w in walk(self):
            if isinstance(w, ModernCheckbox):
                checkbox_sizes[w.cget("text")] = w.box_size
                all_texts.add(w.cget("text"))
            elif isinstance(w, ModernRadio):
                radio_sizes[w.cget("text")] = w.circle_size
                all_texts.add(w.cget("text"))
            elif w.winfo_class() == "TButton":
                txt = str(w.cget("text"))
                if txt and w.winfo_ismapped():
                    actual_w = w.winfo_width()
                    req_w = w.winfo_reqwidth()
                    right = (w.winfo_rootx() - self.winfo_rootx()) + actual_w
                    btn_stats[txt] = (actual_w, req_w, right)
                    all_texts.add(txt)
            elif w.winfo_class() in ("Label", "TLabel"):
                try:
                    t = str(w.cget("text"))
                    if t:
                        all_texts.add(t)
                except Exception:
                    pass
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

    # Redundant subtitle completely removed
    from app.config import APP_VERSION
    assert not any("Windows 原生清晰字体" in t for t in all_texts), all_texts
    assert not any("6 大实时语音模型" in t for t in all_texts), all_texts
    assert title_out["v"] == f"阿明 · 多人会议语音助手 v{APP_VERSION}", title_out["v"]

    # High-DPI checkboxes and radios rendered at balanced sizes
    for cb_name in ("共享屏幕隐身", "窗口置顶", "阿明禁言"):
        assert cb_name in checkbox_sizes and checkbox_sizes[cb_name] >= 15, checkbox_sizes
    for rb_name in ("线上会议（腾讯会议 / 浏览器等）", "线下多人围坐（3～5人共用电脑）"):
        assert rb_name in radio_sizes and radio_sizes[rb_name] >= 15, radio_sizes

    # Key buttons still fit with zero truncation or right-edge overflow
    for label in ("会议背景/术语", "三方互听说明", "▶ 开始会议", "■ 结束会议并总结", "★ 标重点", "说话人改名", "复制记录"):
        actual_w, req_w, right = btn_stats[label]
        assert actual_w >= req_w - 2, f"{label}: {actual_w} < {req_w}"
        assert right <= root_w["v"] + 2, f"{label}: right={right} > root_w={root_w['v']}"


if __name__ == "__main__":
    test_modern_widgets_and_icon()
    test_ui_v10_clean_header_and_large_controls()
    print("test_v10_improvements: PASS")
