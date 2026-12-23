from __future__ import annotations

from app.config import AppConfig, normalize_provider, provider_allows_empty_key
from app.providers.base import BaseRealtimeProvider
from app.providers.deepseek_voice import DeepSeekVoiceProvider
from app.providers.gemini_live import GeminiLiveProvider
from app.providers.openai_realtime import OpenAICompatibleRealtimeProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.state import AppState


def create_realtime_provider(cfg: AppConfig, state: AppState) -> BaseRealtimeProvider:
    name = normalize_provider(cfg.provider)
    p_cfg = cfg.active_provider_cfg
    if name == "gemini":
        return GeminiLiveProvider(cfg.gemini_api_key, p_cfg, state)
    if name == "qwen":
        return QwenRealtimeProvider(cfg.dashscope_api_key, p_cfg, state)
    if name == "doubao":
        if not cfg.volc_api_key:
            raise ValueError("未配置 VOLC_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.volc_api_key,
            str(p_cfg.get("ws_url") or "wss://openspeech.bytedance.com/api/v3/realtime/dialogue"),
            p_cfg,
            state,
            provider_name="doubao",
            display_name="字节跳动 豆包 Realtime",
        )
    if name == "hunyuan":
        if not cfg.hunyuan_api_key:
            raise ValueError("未配置 HUNYUAN_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.hunyuan_api_key,
            str(p_cfg.get("ws_url") or "wss://api.hunyuan.cloud.tencent.com/v1/realtime"),
            p_cfg,
            state,
            provider_name="hunyuan",
            display_name="腾讯 混元 Hy Realtime",
        )
    if name == "xfyun":
        if not cfg.xfyun_api_key:
            raise ValueError("未配置 XFYUN_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.xfyun_api_key,
            str(p_cfg.get("ws_url") or "wss://spark-api-open.xf-yun.com/v1/realtime"),
            p_cfg,
            state,
            provider_name="xfyun",
            display_name="科大讯飞 星火语音 SparkAudio",
        )
    if name == "deepseek":
        return DeepSeekVoiceProvider(cfg.deepseek_api_key, p_cfg, state)
    if name == "fun_audio_chat":
        ws_url = str(p_cfg.get("ws_url") or "ws://127.0.0.1:8000/v1/realtime")
        key = cfg.fun_audio_api_key
        if not key:
            if provider_allows_empty_key(cfg, name, ws_url):
                key = "local"
            else:
                raise ValueError("未配置 FUN_AUDIO_API_KEY（连接非本机远程地址时需填写密钥）")
        return OpenAICompatibleRealtimeProvider(
            key,
            ws_url,
            p_cfg,
            state,
            provider_name="fun_audio_chat",
            display_name="通义百聆 Fun-Audio-Chat-8B",
        )
    if name == "zhipu":
        if not cfg.zhipu_api_key:
            raise ValueError("未配置 ZHIPU_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.zhipu_api_key,
            str(p_cfg.get("ws_url") or "wss://open.bigmodel.cn/api/paas/v4/realtime"),
            p_cfg,
            state,
            provider_name="zhipu",
            display_name="智谱清言 GLM-Realtime",
        )
    if name == "stepfun":
        if not cfg.stepfun_api_key:
            raise ValueError("未配置 STEPFUN_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.stepfun_api_key,
            str(p_cfg.get("ws_url") or "wss://api.stepfun.com/v1/realtime"),
            p_cfg,
            state,
            provider_name="stepfun",
            display_name="阶跃星辰 Step-Audio Realtime",
        )
    if name == "xai":
        if not cfg.xai_api_key:
            raise ValueError("未配置 XAI_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.xai_api_key,
            str(p_cfg.get("ws_url") or "wss://api.x.ai/v1/realtime"),
            p_cfg,
            state,
            provider_name="xai",
            display_name="xAI Grok Voice Realtime",
        )
    if name == "openai_compatible":
        if not cfg.openai_api_key:
            raise ValueError("未配置 OPENAI_API_KEY")
        return OpenAICompatibleRealtimeProvider(
            cfg.openai_api_key,
            str(p_cfg.get("ws_url") or cfg.openai_realtime_url),
            p_cfg,
            state,
            provider_name="openai_compatible",
            display_name="OpenAI / 兼容 Realtime",
        )
    raise ValueError(
        f"不支持的 provider: {name!r}。请在 config.yaml 选择已支持的平台。"
    )


__all__ = [
    "BaseRealtimeProvider",
    "create_realtime_provider",
    "GeminiLiveProvider",
    "QwenRealtimeProvider",
    "DeepSeekVoiceProvider",
    "OpenAICompatibleRealtimeProvider",
]
