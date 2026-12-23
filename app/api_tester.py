from __future__ import annotations

"""填完 API Key 后做真实联网握手测试，确认实时语音模型或组合管线可用。"""

import asyncio
import json
from typing import Any
from urllib.parse import urlencode

from app.api_errors import error_event_to_exception, explain
from app.config import (
    AppConfig,
    DEFAULT_PROVIDER_META,
    normalize_provider,
    provider_allows_empty_key,
)


async def _test_gemini(model: str, api_key: str) -> tuple[bool, str]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    cfg = types.LiveConnectConfig(response_modalities=["AUDIO"])
    async with client.aio.live.connect(model=model, config=cfg):
        return True, f"联网测试通过！已成功连接 {model}（实时语音可用）。"


async def _test_deepseek(
    chat_base_url: str,
    tts_ws_url: str,
    model: str,
    api_key: str,
    *,
    voice: str = "tide",
    bypass_proxy: bool = True,
) -> tuple[bool, str]:
    import httpx
    import websockets

    base = chat_base_url.rstrip("/")
    async with httpx.AsyncClient(trust_env=not bypass_proxy, timeout=10.0) as client:
        resp = await client.get(
            f"{base}/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {resp.status_code}: {resp.text[:300]}",
                request=resp.request,
                response=resp,
            )

    qs = urlencode({"voice_id": voice, "format": "pcm", "filter_markdown": "true"})
    sep = "&" if "?" in tts_ws_url else "?"
    ws_url = f"{tts_ws_url}{sep}{qs}"
    kwargs: dict[str, Any] = {
        "additional_headers": {"Authorization": f"Bearer {api_key}"},
        "ping_interval": 20,
        "ping_timeout": 20,
    }
    if bypass_proxy:
        kwargs["proxy"] = None
    async with websockets.connect(ws_url, **kwargs):
        return True, f"联网测试通过！DeepSeek 对话（{model}）与流式 TTS 握手均成功。"


async def _test_ws_realtime(
    base_url: str,
    model: str,
    api_key: str,
    *,
    bypass_proxy: bool = False,
    use_beta_header: bool = False,
    ga: bool = False,
) -> tuple[bool, str]:
    import websockets

    base = base_url.rstrip("/")
    ws_url = f"{base}?model={model}"
    headers = {"Authorization": f"Bearer {api_key}"}
    if use_beta_header and not ga:
        headers["OpenAI-Beta"] = "realtime=v1"
    kwargs: dict[str, Any] = {
        "additional_headers": headers,
        "ping_interval": 20,
        "ping_timeout": 20,
    }
    if bypass_proxy:
        kwargs["proxy"] = None
    async with websockets.connect(ws_url, **kwargs) as ws:
        if ga:
            payload = {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "output_modalities": ["audio"],
                },
            }
        else:
            payload = {
                "type": "session.update",
                "session": {"modalities": ["text", "audio"]},
            }
        await ws.send(json.dumps(payload, ensure_ascii=False))
        for _ in range(5):
            raw = await ws.recv()
            evt = json.loads(raw)
            etype = evt.get("type", "")
            if etype == "error":
                raise error_event_to_exception(evt)
            if etype in ("session.created", "session.updated"):
                return True, f"联网测试通过！已成功连接 {model}（实时语音可用）。"
    return True, f"联网测试通过！已建立 {model} 连接。"


def test_provider_connection(
    cfg: AppConfig,
    provider: str,
    api_key: str,
    *,
    model_override: str = "",
    ws_url_override: str = "",
    timeout_sec: float = 12.0,
) -> tuple[bool, str]:
    """同步封装：实际连一次服务商 Realtime / DeepSeek 语音接口，返回 (是否成功, 中文提示)。"""
    prov = normalize_provider(provider)
    allow_empty = provider_allows_empty_key(cfg, prov, ws_url_override)
    key = (api_key or "").strip()
    if not key:
        if allow_empty:
            key = "local"
        else:
            return False, "请先填写 API Key，再进行联网测试。"

    label_map = {
        "gemini": "Google Gemini Live",
        "qwen": "阿里云百炼 Qwen Realtime",
        "doubao": "字节跳动 豆包 Realtime",
        "hunyuan": "腾讯 混元 Hy Realtime",
        "xfyun": "科大讯飞 星火语音 SparkAudio",
        "deepseek": "DeepSeek 语音助手",
        "fun_audio_chat": "通义百聆 Fun-Audio-Chat-8B",
        "zhipu": "智谱清言 GLM-Realtime",
        "stepfun": "阶跃星辰 Step-Audio Realtime",
        "xai": "xAI Grok Voice Realtime",
        "openai_compatible": "OpenAI / 兼容 Realtime",
    }
    label = label_map.get(prov, prov)
    p_cfg = dict(DEFAULT_PROVIDER_META.get(prov) or {})
    p_cfg.update(dict((cfg.providers or {}).get(prov) or {}))
    model = (model_override or "").strip() or str(p_cfg.get("model") or p_cfg.get("live_model") or "gemini-live-1")
    ws_url = (ws_url_override or "").strip() or str(p_cfg.get("ws_url") or cfg.openai_realtime_url or "")

    async def _run() -> tuple[bool, str]:
        if prov == "gemini":
            return await _test_gemini(model, key)
        if prov == "deepseek":
            return await _test_deepseek(
                str(p_cfg.get("chat_base_url") or "https://api.deepseek.com/v1"),
                ws_url or "wss://api.deepseek.com/v1/tools/tts",
                model,
                key,
                voice=str(p_cfg.get("voice") or "tide"),
                bypass_proxy=bool(p_cfg.get("bypass_proxy", True)),
            )
        if prov == "qwen":
            return await _test_ws_realtime(
                ws_url or "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
                model,
                key,
                bypass_proxy=bool(p_cfg.get("bypass_proxy", True)),
                use_beta_header=False,
                ga=False,
            )
        eff_url = ws_url or "wss://api.openai.com/v1/realtime"
        ga = "api.openai.com" in eff_url
        return await _test_ws_realtime(
            eff_url,
            model,
            key,
            bypass_proxy=bool(p_cfg.get("bypass_proxy", False)),
            use_beta_header=bool(p_cfg.get("use_beta_header", False)),
            ga=ga,
        )

    try:
        return asyncio.run(asyncio.wait_for(_run(), timeout=timeout_sec))
    except asyncio.TimeoutError:
        return False, f"连接{label}超时（{timeout_sec:.0f} 秒）。请检查网络、地址、代理或本地服务是否已启动。"
    except Exception as exc:
        return False, explain(exc, label)
