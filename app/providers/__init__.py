from __future__ import annotations

from app.config import AppConfig, normalize_provider
from app.providers.base import BaseRealtimeProvider
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider
from app.providers.gemini_live import GeminiLiveProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState
from app.web_search import is_web_search_enabled


def create_realtime_provider(cfg: AppConfig, state: AppState) -> BaseRealtimeProvider:
    name = normalize_provider(cfg.provider)
    p_cfg = dict(cfg.active_provider_cfg)
    p_cfg["web_search_enabled"] = is_web_search_enabled(cfg)
    if name == "gemini":
        return GeminiLiveProvider(cfg.gemini_api_key, p_cfg, state)
    if name == "qwen":
        return QwenRealtimeProvider(cfg.dashscope_api_key, p_cfg, state)
    if name == "doubao":
        return DoubaoSeedRealtimeProvider(cfg.volc_api_key, p_cfg, state)
    raise ValueError(
        f"不支持的 provider: {name!r}。当前仅支持 gemini / qwen / doubao。"
    )


__all__ = [
    "BaseRealtimeProvider",
    "create_realtime_provider",
    "GeminiLiveProvider",
    "QwenRealtimeProvider",
    "DoubaoSeedRealtimeProvider",
]
