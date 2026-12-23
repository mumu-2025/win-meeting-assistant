from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import load_config
from app.providers import create_realtime_provider
from app.state import AppState


def test_default_provider_gemini():
    cfg = load_config(ROOT / "config.example.yaml")
    assert cfg.provider == "gemini"
    assert "Gemini" in cfg.provider_label


def test_factory_requires_keys():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState()
    cfg.gemini_api_key = ""
    try:
        create_realtime_provider(cfg, st)
        raise AssertionError("expected error")
    except ValueError as e:
        assert "GEMINI_API_KEY" in str(e)


def test_switch_provider_name():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "qwen"
    assert "Qwen" in cfg.provider_label
    cfg.dashscope_api_key = "sk-test"
    p = create_realtime_provider(cfg, AppState())
    assert p.name == "qwen"


if __name__ == "__main__":
    test_default_provider_gemini()
    test_factory_requires_keys()
    test_switch_provider_name()
    print("test_providers: PASS")
