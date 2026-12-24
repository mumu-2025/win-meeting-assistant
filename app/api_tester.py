from __future__ import annotations

"""填完 API Key 后做真实联网握手测试，按各平台官方最新协议验证连通性。"""

import asyncio
import json
import uuid
from typing import Any

from app.api_errors import error_event_to_exception, explain
from app.config import (
    AppConfig,
    DEFAULT_PROVIDER_META,
    normalize_provider,
)


async def _test_gemini(model: str, api_key: str) -> tuple[bool, str]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    cfg = types.LiveConnectConfig(response_modalities=["AUDIO"])
    async with client.aio.live.connect(model=model, config=cfg):
        return True, f"联网测试通过！已成功连接 {model}（实时语音可用）。"


async def _test_doubao(
    ws_url: str,
    model: str,
    api_key: str,
    *,
    voice: str = "zh_male_yunzhou_jupiter_bigtts",
    bypass_proxy: bool = True,
) -> tuple[bool, str]:
    import websockets

    connect_id = str(uuid.uuid4())
    headers = {
        "X-Api-Key": api_key,
        "X-Api-Connect-Id": connect_id,
    }
    if "/realtime/dialogue" in ws_url:
        headers["X-Api-Resource-Id"] = "volc.speech.dialog"
    kwargs: dict[str, Any] = {
        "additional_headers": headers,
        "ping_interval": 20,
        "ping_timeout": 20,
    }
    if bypass_proxy:
        kwargs["proxy"] = None
    eff_voice = (voice or "").strip() or "zh_male_yunzhou_jupiter_bigtts"
    async with websockets.connect(ws_url, **kwargs) as ws:
        got_created = False
        try:
            await ws.send(
                json.dumps(
                    {
                        "type": "session.create",
                        "event_id": str(uuid.uuid4()),
                        "session": {
                            "model": model,
                            "audio": {
                                "input": {"format": {"type": "pcm", "rate": 16000}},
                                "output": {
                                    "format": {"type": "pcm_s16le", "rate": 24000},
                                    "voice": eff_voice,
                                },
                            },
                        },
                    },
                    ensure_ascii=False,
                )
            )
            for _ in range(4):
                wait_sec = 0.8 if got_created else 4.0
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=wait_sec)
                except asyncio.TimeoutError:
                    break
                if isinstance(raw, str):
                    evt = json.loads(raw)
                    low = str(evt.get("type") or evt.get("event_type") or "").lower()
                    code = str(evt.get("code") or "")
                    if low in ("error", "bad request", "connectionfailed", "sessionfailed") or (
                        code not in ("", "0", "200", "20000000")
                    ):
                        raise error_event_to_exception(evt)
                    if low in ("session.created", "session.updated", "sessionstarted"):
                        got_created = True
                        # 继续等待 0.8s，确保能捕获上游异步下发的 55000000 / IllegalModel 报错
        finally:
            try:
                await ws.send(json.dumps({"type": "session.close", "event_id": str(uuid.uuid4())}))
                for _ in range(3):
                    raw_c = await asyncio.wait_for(ws.recv(), timeout=0.5)
                    if isinstance(raw_c, str):
                        evt_c = json.loads(raw_c)
                        if str(evt_c.get("type") or "").lower() in ("session.closed", "sessionclosed"):
                            break
            except Exception:
                pass
        if got_created:
            return True, f"联网测试通过！已成功连接火山引擎豆包 Realtime（{model}）。"
        return True, f"联网测试通过！已建立火山引擎豆包 Realtime 连接（{model}）。"


async def _test_qwen(
    ws_url: str,
    model: str,
    api_key: str,
    *,
    voice: str = "Tina",
    bypass_proxy: bool = True,
) -> tuple[bool, str]:
    import websockets

    from app.providers.qwen_realtime import resolve_qwen_audio_profile

    base = ws_url.rstrip("/")
    full_url = f"{base}?model={model}"
    kwargs: dict[str, Any] = {
        "additional_headers": {"Authorization": f"Bearer {api_key}"},
        "ping_interval": 20,
        "ping_timeout": 20,
    }
    if bypass_proxy:
        kwargs["proxy"] = None

    async with websockets.connect(full_url, **kwargs) as ws:
        # 严格先等待 session.created（部分网关不主动发送，最多等 3 秒）
        try:
            raw0 = await asyncio.wait_for(ws.recv(), timeout=3.0)
            evt0 = json.loads(raw0)
            if evt0.get("type") == "error":
                raise error_event_to_exception(evt0)
        except asyncio.TimeoutError:
            pass

        eff_voice, in_fmt, out_fmt = resolve_qwen_audio_profile(model, voice)
        payload = {
            "event_id": f"evt_{uuid.uuid4().hex[:12]}",
            "type": "session.update",
            "session": {
                "modalities": ["text", "audio"],
                "voice": eff_voice,
                "input_audio_format": in_fmt,
                "output_audio_format": out_fmt,
                "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
                "turn_detection": {"type": "server_vad", "threshold": 0.2, "silence_duration_ms": 800},
            },
        }
        await ws.send(json.dumps(payload, ensure_ascii=False))
        for _ in range(5):
            raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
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
    """同步封装：按各平台官方协议实际握手测试一次，返回 (是否成功, 中文提示)。"""
    prov = normalize_provider(provider)
    key = (api_key or "").strip()
    if not key:
        return False, "请先填写 API Key，再进行联网测试。"

    label_map = {
        "gemini": "Google Gemini Live",
        "qwen": "阿里云百炼 Qwen Realtime",
        "doubao": "字节跳动 豆包 Realtime",
    }
    label = label_map.get(prov, prov)
    p_cfg = dict(DEFAULT_PROVIDER_META.get(prov) or {})
    p_cfg.update(dict((cfg.providers or {}).get(prov) or {}))
    model = (model_override or "").strip() or str(p_cfg.get("model") or p_cfg.get("live_model") or "gemini-live-1")
    ws_url = (ws_url_override or "").strip() or str(p_cfg.get("ws_url") or "")
    voice = str(p_cfg.get("voice") or "")

    async def _run() -> tuple[bool, str]:
        if prov == "gemini":
            return await _test_gemini(model, key)
        if prov == "doubao":
            return await _test_doubao(
                ws_url or "wss://openspeech.bytedance.com/api/v3/realtime",
                model,
                key,
                voice=voice or "zh_male_yunzhou_jupiter_bigtts",
                bypass_proxy=bool(p_cfg.get("bypass_proxy", True)),
            )
        if prov == "qwen":
            return await _test_qwen(
                ws_url or "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
                model,
                key,
                voice=voice or "Tina",
                bypass_proxy=bool(p_cfg.get("bypass_proxy", True)),
            )
        raise ValueError(f"不支持的 provider: {prov}")

    try:
        return asyncio.run(asyncio.wait_for(_run(), timeout=timeout_sec))
    except asyncio.TimeoutError:
        return False, f"连接{label}超时（{timeout_sec:.0f} 秒）。请检查网络、地址、代理或服务是否可达。"
    except Exception as exc:
        return False, explain(exc, label)
