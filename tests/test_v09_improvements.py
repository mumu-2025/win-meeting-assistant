from __future__ import annotations

import sys
import tempfile
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_tester import test_provider_connection
from app.config import PROVIDER_CHOICES, load_config, save_local_settings
from app.meeting import MeetingController
from app.providers import create_realtime_provider
from app.state import AppState
from app.ui.stealth import get_windows_ui_font
import app.ui.window as win


def test_windows_ui_font():
    name = get_windows_ui_font()
    assert isinstance(name, str) and len(name) > 0
    if sys.platform == "win32":
        assert "YaHei" in name or "Segoe" in name, f"unexpected Windows UI font: {name!r}"


def test_six_realtime_providers_factory_and_persistence():
    keys = [val for val, _lbl in PROVIDER_CHOICES]
    assert {"gemini", "qwen", "zhipu", "stepfun", "openai_compatible", "xai"}.issubset(set(keys)), keys

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = "test-g"
    cfg.dashscope_api_key = "test-q"
    cfg.volc_api_key = "test-v"
    cfg.hunyuan_api_key = "test-h"
    cfg.xfyun_api_key = "test-xf"
    cfg.deepseek_api_key = "test-ds"
    cfg.fun_audio_api_key = ""
    cfg.zhipu_api_key = "test-z"
    cfg.stepfun_api_key = "test-s"
    cfg.xai_api_key = "test-x"
    cfg.openai_api_key = "test-o"
    st = AppState()

    for prov in keys:
        cfg.provider = prov
        p = create_realtime_provider(cfg, st)
        assert p.name == prov, (prov, p.name)

    # New providers report clear Chinese prompt when API key is missing
    for prov in ("zhipu", "stepfun", "xai"):
        ok, msg = test_provider_connection(cfg, prov, "")
        assert ok is False and "API Key" in msg, (prov, msg)

    # Custom model name persists via save_local_settings
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "config.example.yaml").write_text(
            (ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        save_local_settings(
            "zhipu",
            {},
            root=root,
            provider_cfg_updates={"model": "glm-realtime-custom"},
        )
        loaded = load_config(root / "config.yaml")
        assert loaded.provider == "zhipu"
        assert loaded.live_model == "glm-realtime-custom"


def test_ui_v09_no_button_truncation_and_dpi():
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
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    # All 6 platforms present in model platform combobox
    expected_labels = {lbl for _v, lbl in PROVIDER_CHOICES}
    assert any(expected_labels.issubset(set(vals)) for vals in combo_values), combo_values

    # Strict non-truncation check for key Chinese buttons
    must_fit = ("会议背景/术语", "三方互听说明", "▶ 开始会议", "■ 结束会议并总结", "★ 标重点", "说话人改名", "复制记录")
    for label in must_fit:
        assert label in btn_stats, f"button not rendered: {label} (got {list(btn_stats)})"
        actual_w, req_w, right = btn_stats[label]
        assert actual_w >= req_w - 2, f"button truncated: {label} actual={actual_w} < req={req_w}"
        assert right <= root_w["v"] + 2, f"button clipped off right: {label} right={right} > root_w={root_w['v']}"


if __name__ == "__main__":
    test_windows_ui_font()
    test_six_realtime_providers_factory_and_persistence()
    test_ui_v09_no_button_truncation_and_dpi()
    print("test_v09_improvements: PASS")
