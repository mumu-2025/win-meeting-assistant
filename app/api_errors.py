from __future__ import annotations

"""把连接大模型时的失败原因翻译成中文说明。

只根据服务方返回的状态码和原文判断；判断不出来时，说明无法确定原因，并附上原文，不编造原因。
"""

import json
import re
import socket
from typing import Any

# 原因类别 -> (中文标题, 建议)
CAUSES: dict[str, tuple[str, str]] = {
    "missing_key": ("没有填写 API Key", "请在「模型与密钥」里填写当前模型的 API Key 并保存。"),
    "invalid_key": ("API Key 无效或填写错误", "请检查 Key 是否复制完整、有没有多余空格，以及这个 Key 是不是当前所选服务商的 Key。"),
    "no_permission": ("这个 Key 没有权限", "Key 本身可能有效，但没有开通这个模型或接口的权限。请到服务商控制台检查 Key 的权限和可用模型。"),
    "model_not_found": ("模型名称不存在或已下线", "服务方找不到程序要连接的模型。请核对服务商接口实际要求的模型版本号（例如豆包 /api/v3/realtime 需填 1.3.0.0，勿填营销名）。请查看 README 里的模型说明。"),
    "no_realtime": ("所选模型不支持实时语音对话", "这个模型可能只能文字对话。会中对话需要支持实时语音的模型，请查看「模型与密钥」里的说明。"),
    "billing": ("账户或计费没有开通这个 API", "请到服务商控制台检查账户是否已开通该 API、是否已开通计费或充值、是否欠费。"),
    "quota": ("额度用完或请求过于频繁", "可能是免费额度或账户余额用完，或短时间内请求太多。请稍后重试，或到控制台查看额度和余额。"),
    "region": ("网络或地区受限", "服务方拒绝了当前网络或所在地区的访问，或网络无法连到服务方。可以检查网络、代理或 VPN 所在地区后重试。"),
    "endpoint": ("接口地址不匹配", "程序连接的接口地址不对，或这个地址不提供实时语音接口。请检查接口地址设置。"),
    "bad_request": ("请求参数或协议格式不被服务方接受", "请核对模型型号、接口地址或确认已使用最新版程序；详情见下方服务方原文。"),
    "server": ("服务方服务器出错或连接超时", "服务方暂时出错或空闲超时，程序将自动重连。"),
    "network": ("网络连接失败", "无法连接到服务方。请检查网络、代理或防火墙后重试。"),
    "unknown": ("无法确定原因", "服务方返回的信息不能确定具体原因，下面是原文。"),
}

# 这些原因重试也不会好，不再反复重连。
# bad_request（4xx 参数/协议错误，如豆包 45000000 "event_type is empty"）重试无意义，
# 会无限占满服务端并发配额导致越连越失败，应停止重连并提示核对配置。
PERMANENT = {"missing_key", "invalid_key", "no_permission", "model_not_found", "no_realtime", "billing", "region", "endpoint", "bad_request"}


def _text_of(exc: BaseException) -> tuple[int | None, str]:
    """取出状态码和原文。"""
    status: int | None = None
    parts: list[str] = []
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        status = code
    resp = getattr(exc, "response", None)
    if resp is not None:
        sc = getattr(resp, "status_code", None)
        if isinstance(sc, int):
            status = sc
        body = getattr(resp, "body", None)
        if body:
            try:
                parts.append(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body))
            except Exception:
                pass
    for attr in ("status", "message", "details"):
        v = getattr(exc, attr, None)
        if v:
            parts.append(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str))
    parts.append(str(exc))
    # 异常链
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        s2, t2 = _text_of(cause)
        if status is None:
            status = s2
        parts.append(t2)
    text = " | ".join(p for p in parts if p)
    if status is None:
        m = re.search(r"HTTP (\d{3})|\b(4\d\d|5\d\d)\b", text)
        if m:
            status = int(m.group(1) or m.group(2))
    return status, text


def classify(exc: BaseException) -> tuple[str, int | None, str]:
    if isinstance(exc, ProviderError):
        return exc.cause, exc.status, exc.raw
    status, text = _text_of(exc)
    low = text.lower()

    def has(*words: str) -> bool:
        return any(w in low for w in words)

    cause = "unknown"
    if has(
        "缺少 gemini_api_key",
        "缺少 dashscope_api_key",
        "缺少 volc_api_key",
        "未配置 gemini_api_key",
        "未配置 dashscope_api_key",
        "未配置 volc_api_key",
        "还没有填写当前模型的 api key",
    ):
        cause = "missing_key"
    elif has("api key not valid", "api_key_invalid", "invalid api key", "invalid_api_key", "incorrect api key",
             "invalidapikey", "invalid api-key", "unauthorized", "authentication", "api key expired", "no api key"):
        cause = "invalid_key"
    elif has("user location is not supported", "country, region, or territory not supported", "unsupported_country",
             "region", "location is not supported", "not available in your"):
        cause = "region"
    elif has("does not support", "not supported for", "not a realtime", "realtime is not supported",
             "does not support realtime", "not supported with the realtime", "不支持"):
        cause = "no_realtime"
    elif has("model_not_found", "model not found", "model not exist", "model does not exist", "does not exist or you do not have access",
             "is not found for api version", "unknown model", "invalid model", "model_not_exist", "illegalmodel", "illegal model"):
        if status == 404 or has("model"):
            cause = "model_not_found"
    elif has("insufficient_quota", "exceeded your current quota", "quota", "rate limit", "rate_limit", "resource_exhausted",
             "throttl", "too many requests", "arrearage", "allocationquota"):
        cause = "quota"
    elif has("billing", "payment", "not enabled", "not activated", "has not been used", "disabled", "free tier", "balance"):
        cause = "billing"
    elif has(
        "receive batching backend response failed",
        "client inactivity",
        "session closed due to client inactivity",
        "response_idle_timeout",
        "no response was generated for",
    ):
        cause = "server"
    elif has(
        "bad request",
        "event_type is empty",
        "unknown event name",
        "45000000",
        "invalidparameter",
        "invalid_parameter",
    ) or (has("voice") and has("not supported")):
        cause = "bad_request"
    elif has("permission", "forbidden", "access denied", "accessdenied", "not authorized", "permission_denied"):
        cause = "no_permission"

    if cause == "unknown":
        if isinstance(exc, (socket.gaierror, ConnectionError, TimeoutError)) or has(
            "getaddrinfo", "timed out", "timeout", "connection refused", "connection reset", "network is unreachable",
            "name or service not known", "temporary failure in name resolution", "proxy",
        ):
            cause = "network"
        elif status == 401:
            cause = "invalid_key"
        elif status == 403:
            cause = "no_permission"
        elif status == 404:
            cause = "endpoint"
        elif status == 429:
            cause = "quota"
        elif status is not None and status >= 500:
            cause = "server"
    return cause, status, text


class ProviderError(Exception):
    """服务方在会话中返回的错误事件。"""

    def __init__(self, raw: str, status: int | None = None):
        super().__init__(raw)
        self.raw = raw
        self.status = status
        self.cause = classify_text(raw, status)


def classify_text(text: str, status: int | None) -> str:
    class _E(Exception):
        pass
    e = _E(text)
    if status is not None:
        e.code = status  # type: ignore[attr-defined]
    return classify(e)[0]


def explain(exc: BaseException, provider_label: str = "") -> str:
    """生成窗口里显示的中文说明。"""
    cause, status, text = classify(exc)
    title, advice = CAUSES.get(cause, CAUSES["unknown"])
    head = f"连接{provider_label}失败：" if provider_label else "连接失败："
    lines = [head + title + "。", advice]
    raw = text.strip().replace("\n", " ")
    if len(raw) > 300:
        raw = raw[:300] + "…"
    detail = "服务方返回：" + (f"HTTP {status}；" if status else "") + (raw or "（没有返回内容）")
    lines.append(detail)
    return "\n".join(lines)


def is_permanent(exc: BaseException) -> bool:
    return classify(exc)[0] in PERMANENT


def error_event_to_exception(event: dict[str, Any]) -> ProviderError:
    err = event.get("error", event)
    raw = json.dumps(err, ensure_ascii=False) if not isinstance(err, str) else err
    status = None
    if isinstance(err, dict):
        for k in ("status", "code", "status_code"):
            v = err.get(k)
            if isinstance(v, int):
                status = v
                break
    return ProviderError(raw, status)
