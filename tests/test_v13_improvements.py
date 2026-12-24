from __future__ import annotations

import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_errors import classify
from app.api_tester import test_provider_connection
from app.config import (
    DEFAULT_PROVIDER_META,
    KEY_ENV,
    PROVIDER_CHOICES,
    load_config,
    normalize_provider,
    save_local_settings,
)
from app.meeting import MeetingController
from app.providers import create_realtime_provider
from app.state import AppState
from app.summary import _call_provider_text_llm
import app.ui.window as win


def test_three_platforms_config_aliases_and_factory():
    keys = [val for val, _lbl in PROVIDER_CHOICES]
    expected = ["gemini", "qwen", "doubao"]
    assert keys == expected, keys
    assert set(expected) == set(DEFAULT_PROVIDER_META.keys())
    assert set(expected) == set(KEY_ENV.keys())

    # Aliases for kept platforms
    assert normalize_provider("dashscope") == "qwen"
    assert normalize_provider("volcengine") == "doubao"
    assert normalize_provider("SeedRealtime") == "doubao"
    assert normalize_provider("bytedance") == "doubao"

    # Removed platforms safely fall back to gemini
    for removed in ("hunyuan", "xfyun", "deepseek", "fun_audio_chat", "zhipu", "stepfun", "xai", "openai_compatible"):
        assert normalize_provider(removed) == "gemini", removed

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = "g"
    cfg.dashscope_api_key = "q"
    cfg.volc_api_key = "d"

    st = AppState()
    for prov in expected:
        cfg.provider = prov
        p = create_realtime_provider(cfg, st)
        assert p.name == prov, (prov, p.name)


def test_persistence_error_classification_and_summary_missing_keys():
    env_keys = ("GEMINI_API_KEY", "DASHSCOPE_API_KEY", "VOLC_API_KEY")
    old_env = {k: os.environ.get(k) for k in env_keys}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.example.yaml").write_text(
                (ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8"
            )
            save_local_settings(
                "doubao",
                {
                    "gemini": "gm-secret",
                    "qwen": "qw-secret",
                    "doubao": "volc-secret",
                },
                root=root,
                provider_cfg_updates={
                    "model": "ep-2026-test",
                    "ws_url": "wss://openspeech.bytedance.com/api/v3/realtime/dialogue",
                },
            )
            loaded = load_config(root / "config.yaml")
            assert loaded.provider == "doubao"
            assert loaded.live_model == "ep-2026-test"
            assert loaded.active_provider_cfg["ws_url"].startswith("wss://openspeech.bytedance.com")
            assert loaded.gemini_api_key == "gm-secret"
            assert loaded.dashscope_api_key == "qw-secret"
            assert loaded.volc_api_key == "volc-secret"
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # Missing key classification & friendly API tester prompt
    cfg = load_config(ROOT / "config.example.yaml")
    for prov, env_name in (
        ("gemini", "GEMINI_API_KEY"),
        ("qwen", "DASHSCOPE_API_KEY"),
        ("doubao", "VOLC_API_KEY"),
    ):
        cause, _st, _raw = classify(ValueError(f"缺少 {env_name}"))
        assert cause == "missing_key", (prov, cause)
        ok, msg = test_provider_connection(cfg, prov, "")
        assert ok is False and "API Key" in msg, (prov, msg)

        cfg.provider = prov
        cfg.gemini_api_key = ""
        cfg.dashscope_api_key = ""
        cfg.volc_api_key = ""
        try:
            _call_provider_text_llm(cfg, "hello")
            raise AssertionError(f"expected missing key ValueError for {prov}")
        except ValueError as e:
            assert env_name in str(e), (prov, e)


def test_ui_v13_all_3_platforms_and_ws_url_switching():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    res: dict[str, object] = {}

    def inspect_and_close(self):
        self.update_idletasks()
        self.update()
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        prov_combo = None
        entries = []
        btn_stats: dict[str, tuple[int, int, int]] = {}
        root_w = self.winfo_width()
        labels: set[str] = set()

        for w in walk(self):
            cls = w.winfo_class()
            if cls == "TCombobox":
                vals = w.cget("values")
                if isinstance(vals, (list, tuple)) and len(vals) == 3 and any("Gemini" in str(v) for v in vals):
                    prov_combo = w
            elif cls == "TEntry":
                entries.append(w)
            elif cls == "Label":
                t = str(w.cget("text"))
                if t:
                    labels.add(t)
            elif cls == "TButton":
                txt = str(w.cget("text"))
                if txt and w.winfo_ismapped():
                    actual_w = w.winfo_width()
                    req_w = w.winfo_reqwidth()
                    right = (w.winfo_rootx() - self.winfo_rootx()) + actual_w
                    btn_stats[txt] = (actual_w, req_w, right)

        assert prov_combo is not None, "model platform combobox with 3 items not found"
        res["combo_values"] = tuple(prov_combo.cget("values"))
        res["has_ws_label"] = "接口地址：" in labels
        res["btn_stats"] = btn_stats
        res["root_w"] = root_w

        prov_to_lbl = {val: lbl for val, lbl in PROVIDER_CHOICES}

        # Switch to doubao and qwen and verify fields update cleanly
        prov_combo.set(prov_to_lbl["doubao"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["doubao_model"] = entries[0].get()
        res["doubao_ws"] = entries[1].get()

        prov_combo.set(prov_to_lbl["qwen"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["qwen_model"] = entries[0].get()
        res["qwen_ws"] = entries[1].get()

        prov_combo.set(prov_to_lbl["gemini"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["gemini_model"] = entries[0].get()
        res["gemini_ws"] = entries[1].get()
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

    expected_labels = [lbl for _v, lbl in PROVIDER_CHOICES]
    assert list(res["combo_values"]) == expected_labels, res["combo_values"]
    assert res["has_ws_label"] is True
    assert res["doubao_model"] == "1.3.0.0", res["doubao_model"]
    assert "openspeech.bytedance.com" in str(res["doubao_ws"]), res["doubao_ws"]
    assert res["qwen_model"] == "qwen3.8-omni-flash-realtime", res["qwen_model"]
    assert "dashscope.aliyuncs.com" in str(res["qwen_ws"]), res["qwen_ws"]
    assert res["gemini_model"] == "gemini-live-1", res["gemini_model"]
    assert "SDK" in str(res["gemini_ws"]), res["gemini_ws"]

    btn_stats = res["btn_stats"]
    root_w = int(res["root_w"])
    for label in ("联网测试并保存", "仅保存", "历史会议", "会议背景/术语", "三方互听说明", "▶ 开始会议", "■ 结束会议并总结"):
        assert label in btn_stats, f"missing button {label}"
        actual_w, req_w, right = btn_stats[label]
        assert actual_w >= req_w - 2, f"truncated {label}: {actual_w} < {req_w}"
        assert right <= root_w + 2, f"overflow {label}: {right} > {root_w}"


if __name__ == "__main__":
    test_three_platforms_config_aliases_and_factory()
    test_persistence_error_classification_and_summary_missing_keys()
    test_ui_v13_all_3_platforms_and_ws_url_switching()
    print("test_v13_improvements: PASS")
