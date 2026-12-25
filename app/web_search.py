from __future__ import annotations

"""会中与会后实时联网检索模块（v2.3.1）。

支持三引擎统一联网策略：
1. 阿里云百炼 Qwen（qwen-plus + enable_search=True，国内直连约 2~3 秒）
2. Google Gemini（gemini-helium + GoogleSearch grounding 工具）
3. Bing 中国直连兜底（零额外 Key，保障豆包单 Key 场景同样具备实时联网能力）

注意：所有异常均在内部捕获并转为 WebSearchResult(ok=False)，绝不阻断会议主流程。
"""

import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from app.config import AppConfig, normalize_provider


@dataclass
class WebSearchResult:
    ok: bool
    query: str
    summary: str
    source: str
    elapsed_sec: float = 0.0
    error: str = ""


_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SEC = 120.0
_SEARCH_CACHE: dict[tuple[str, str], tuple[float, WebSearchResult]] = {}

_CHITCHAT_EXACT = {
    "你好",
    "您好",
    "好的",
    "好",
    "谢谢",
    "收到",
    "明白",
    "知道了",
    "嗯",
    "嗯嗯",
    "哦",
    "哦哦",
    "可以",
    "没问题",
    "继续",
    "暂停",
    "暂停发言",
    "停止发言",
    "阿明阿明",
    "阿明你暂停发言",
    "阿明回答",
    "阿明发言",
}

_LOCAL_ONLY_WORDS = (
    "刚才",
    "会上",
    "会议记录",
    "发言记录",
    "待办",
    "分歧",
    "谁说",
    "纪要",
    "总结",
    "复述",
    "记录里",
)

_LIVE_WEB_SIGNALS = (
    "联网",
    "搜一下",
    "查一下",
    "网上",
    "百度",
    "谷歌",
    "最新",
    "实时",
    "今天",
    "今年",
    "最近",
    "现在",
    "目前",
    "2025",
    "2026",
    "2027",
    "新闻",
    "动态",
    "股价",
    "市值",
    "汇率",
    "天气",
    "政策",
    "法规",
    "官网",
    "财报",
    "营收",
    "融资",
    "ipo",
    "上市",
    "竞品",
    "对比",
    "排名",
    "市场规模",
    "多少钱",
    "价格",
)

_QUESTION_HINTS = ("？", "?", "如何", "怎么", "哪", "谁", "介绍", "区别", "有哪些", "什么是", "为什么", "多少", "怎么算")

_STRIP_PUNCT_RE = re.compile(r"[\s，,。\.！!？?、；;：:\"'“”‘’（）()\[\]【】]+")
_B_ALGO_RE = re.compile(r'<li[^>]*class="[^"]*\bb_algo\b[^"]*"[^>]*>(.*?)</li>', re.IGNORECASE | re.DOTALL)
_H2_RE = re.compile(r"<h2[^>]*>(.*?)</h2>", re.IGNORECASE | re.DOTALL)
_SNIP_RE = re.compile(
    r'<(?:p|div)[^>]*class="[^"]*(?:b_lineclamp\d*|b_algoSlug|b_caption)[^"]*"[^>]*>(.*?)</(?:p|div)>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")


def clear_search_cache() -> None:
    with _CACHE_LOCK:
        _SEARCH_CACHE.clear()


def get_cached_web_search(query: str, cfg: AppConfig) -> WebSearchResult | None:
    """只读查询 120s 内存缓存，不发起任何网络请求（供 Gemini 零延迟复用静默预取结果）。"""
    q = (query or "").strip()
    if not q:
        return None
    prov = normalize_provider(cfg.provider)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get((prov, q))
        if cached is not None and (now - cached[0]) < _CACHE_TTL_SEC:
            return cached[1]
    return None


def is_web_search_enabled(cfg: AppConfig) -> bool:
    ctx = dict(getattr(cfg, "context", None) or {})
    if "web_search_enabled" in ctx and ctx["web_search_enabled"] is not None:
        return bool(ctx["web_search_enabled"])
    ast = dict(getattr(cfg, "assistant", None) or {})
    if "web_search_enabled" in ast and ast["web_search_enabled"] is not None:
        return bool(ast["web_search_enabled"])
    return True


def should_search_web(query: str, background_text: str = "") -> bool:
    """判断用户发言/提问是否需要叠加实时联网检索。"""
    del background_text
    raw = (query or "").strip()
    if not raw or len(raw) < 4:
        return False
    norm = _STRIP_PUNCT_RE.sub("", raw).lower()
    if not norm or len(norm) < 4 or norm in _CHITCHAT_EXACT:
        return False
    # 纯唤醒/暂停口令不触发联网
    if any(
        k in norm
        for k in ("你暂停发言", "暂停发言", "停止发言", "先别说", "先暂停", "阿明阿明", "啊明啊明")
    ) and len(norm) <= 10:
        return False

    low = raw.lower()
    has_live_signal = any(sig in low for sig in _LIVE_WEB_SIGNALS)
    has_local_only = any(w in low for w in _LOCAL_ONLY_WORDS)
    if has_local_only and not has_live_signal:
        return False
    if has_live_signal:
        return True
    if len(raw) >= 5 and any(h in raw for h in _QUESTION_HINTS):
        return True
    return False


def _truncate_summary(text: str, max_chars: int = 450) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) > max_chars:
        return clean[:max_chars] + "…"
    return clean


def _strip_html(fragment: str) -> str:
    txt = _TAG_RE.sub(" ", fragment or "")
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _search_via_qwen(
    query: str,
    api_key: str,
    p_cfg: dict[str, Any],
    timeout_sec: float,
) -> str:
    url = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    model = str(p_cfg.get("summary_model") or "qwen-plus")
    bypass_proxy = bool(p_cfg.get("bypass_proxy", True))
    body = {
        "model": model,
        "enable_search": True,
        "search_options": {"forced_search": True},
        "messages": [
            {
                "role": "system",
                "content": "你是实时联网检索助手。请基于联网搜索结果，用简体中文给出简洁准确的最新事实摘要（不超过280字），不要编造。",
            },
            {
                "role": "user",
                "content": f"请联网查询并简要汇总最新可靠信息：{query}",
            },
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if bypass_proxy
        else urllib.request.build_opener()
    )
    with opener.open(req, timeout=max(1.0, float(timeout_sec))) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = str(data.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
    return _truncate_summary(content)


def _search_via_gemini(
    query: str,
    api_key: str,
    p_cfg: dict[str, Any],
    timeout_sec: float,
) -> str:
    del timeout_sec
    from google import genai
    from google.genai import types

    model = str(p_cfg.get("summary_model") or "gemini-helium")
    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model=model,
        contents=f"请使用 Google 搜索查询最新可靠信息，并用简体中文简明汇总（不超过280字）：{query}",
        config=types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
        ),
    )
    text = (getattr(resp, "text", None) or "").strip()
    return _truncate_summary(text)


def _search_via_bing_cn(query: str, timeout_sec: float) -> str:
    q = urllib.parse.quote_plus(query.strip())
    url = f"https://cn.bing.com/search?q={q}&mkt=zh-CN"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=max(1.0, float(timeout_sec))) as resp:
        page = resp.read().decode("utf-8", errors="ignore")

    items: list[str] = []
    for m in _B_ALGO_RE.finditer(page):
        block = m.group(1)
        h2_m = _H2_RE.search(block)
        title = _strip_html(h2_m.group(1)) if h2_m else ""
        snip = ""
        for sm in _SNIP_RE.finditer(block):
            cand = _strip_html(sm.group(1))
            if cand and cand != title:
                snip = cand
                break
        if title or snip:
            line = f"{title}：{snip}" if (title and snip) else (title or snip)
            items.append(line)
        if len(items) >= 4:
            break
    if not items:
        return ""
    # 严格相关性校验：防止搜索引擎无 Cookie 时退化成截词词典结果（如把“地上铁”搜成“地上”）
    core_terms = [
        t for t in re.findall(r"[\u4e00-\u9fff]{3,}|[a-zA-Z0-9]{3,}", query)
        if t.lower() not in {"最新", "动态", "今天", "今年", "最近", "现在", "目前", "请问", "帮我", "联网", "查一下", "搜一下"}
    ]
    if core_terms:
        joined_low = " ".join(items).lower()
        if not any(t.lower() in joined_low for t in core_terms):
            return ""
    return _truncate_summary(" | ".join(items))


def search_web_for_meeting(
    query: str,
    cfg: AppConfig,
    *,
    timeout_sec: float = 15.0,
) -> WebSearchResult:
    """为会议实时问答或会后记录问答执行多引擎实时联网检索。"""
    q = (query or "").strip()
    if not q:
        return WebSearchResult(ok=False, query="", summary="", source="", error="空查询")

    prov = normalize_provider(cfg.provider)
    cache_key = (prov, q)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _CACHE_TTL_SEC:
            return cached[1]

    t0 = time.monotonic()
    qw_cfg = dict((cfg.providers or {}).get("qwen") or {})
    gm_cfg = dict((cfg.providers or {}).get("gemini") or {})
    if getattr(cfg, "gemini", None):
        merged_gm = dict(cfg.gemini)
        merged_gm.update(gm_cfg)
        gm_cfg = merged_gm

    candidates: list[tuple[str, Any]] = []
    if prov == "qwen":
        if cfg.dashscope_api_key:
            candidates.append(("qwen_enable_search", lambda: _search_via_qwen(q, cfg.dashscope_api_key, qw_cfg, max(timeout_sec, 15.0))))
        if cfg.gemini_api_key:
            candidates.append(("gemini_google_search", lambda: _search_via_gemini(q, cfg.gemini_api_key, gm_cfg, max(timeout_sec, 25.0))))
        candidates.append(("bing_cn", lambda: _search_via_bing_cn(q, min(timeout_sec, 6.0))))
    elif prov == "gemini":
        if cfg.gemini_api_key:
            candidates.append(("gemini_google_search", lambda: _search_via_gemini(q, cfg.gemini_api_key, gm_cfg, max(timeout_sec, 25.0))))
        if cfg.dashscope_api_key:
            candidates.append(("qwen_enable_search", lambda: _search_via_qwen(q, cfg.dashscope_api_key, qw_cfg, max(timeout_sec, 15.0))))
        candidates.append(("bing_cn", lambda: _search_via_bing_cn(q, min(timeout_sec, 6.0))))
    else:
        # 豆包：有百炼 Key 优先 Qwen enable_search；有 Gemini Key 优先 Gemini Grounded；否则尝试严格相关性校验后的 Bing CN 兜底
        if cfg.dashscope_api_key:
            candidates.append(("qwen_enable_search", lambda: _search_via_qwen(q, cfg.dashscope_api_key, qw_cfg, max(timeout_sec, 15.0))))
        if cfg.gemini_api_key:
            candidates.append(("gemini_google_search", lambda: _search_via_gemini(q, cfg.gemini_api_key, gm_cfg, max(timeout_sec, 25.0))))
        candidates.append(("bing_cn", lambda: _search_via_bing_cn(q, min(timeout_sec, 6.0))))

    last_err = ""
    for src_name, fn in candidates:
        try:
            summary = (fn() or "").strip()
            if summary:
                res = WebSearchResult(
                    ok=True,
                    query=q,
                    summary=summary,
                    source=src_name,
                    elapsed_sec=round(time.monotonic() - t0, 2),
                )
                with _CACHE_LOCK:
                    _SEARCH_CACHE[cache_key] = (time.monotonic(), res)
                return res
            last_err = f"{src_name} 返回为空"
        except Exception as exc:
            last_err = f"{src_name}: {exc}"

    return WebSearchResult(
        ok=False,
        query=q,
        summary="",
        source="",
        elapsed_sec=round(time.monotonic() - t0, 2),
        error=last_err or "联网检索未返回有效结果",
    )
