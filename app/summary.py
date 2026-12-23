from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

from app.config import AppConfig, format_context_block, provider_allows_empty_key


V10_CORE_REQUIREMENTS = (
    "1. 讨论主题（若无法判断写“未明确”）\n"
    "2. 各角色/发言方的主要立场与局限（人数可能不是固定 3 人）\n"
    "3. AI 实际播出的补全/纠偏/优化要点（忽略“抑制未播出”）\n"
    "4. 仍存在的分歧与已达成的共识\n"
    "5. 待办事项（Action Items；含责任人与时间节点，没有就写无）\n"
    "6. 会中重点标记提炼（若记录中含有“★ 会中重点标记”，请在总结和待办中优先提炼这些时刻）"
)

_WEEKLY_EXTRA = (
    "7. 【项目周会 / 站会 · 专项细化】\n"
    "   - 本周核心进展与已完成事项（按发言人或模块归纳）\n"
    "   - 当前风险、延期项与卡点（Blockers）\n"
    "   - 需要跨角色/跨团队协同解决的问题\n"
    "   - 下周计划与明确里程碑节点（没有就写无）"
)

_BUSINESS_EXTRA = (
    "7. 【商务洽谈 / 客户沟通 · 专项细化】\n"
    "   - 客户/合作方核心诉求与业务痛点\n"
    "   - 提及的预算、排期、采购流程或商务条件信号\n"
    "   - 我方在会中作出的承诺与方案回应\n"
    "   - 对方顾虑、异议点与下一步跟进动作（含资料发送/二次演示/报价等）"
)

_REVIEW_EXTRA = (
    "7. 【方案评审 / 头脑风暴 · 专项细化】\n"
    "   - 评审议题或头脑风暴核心问题拆解\n"
    "   - 提出的候选方案/创意清单及各方赞成与质疑理由\n"
    "   - 技术/成本/落地可行性评估\n"
    "   - 已拍板采纳的结论、暂缓项与待验证假设"
)

_INTERVIEW_EXTRA = (
    "7. 【面试沟通 / 候选人评估 · 专项细化】\n"
    "   - 候选人核心背景、项目经历与主要亮点\n"
    "   - 面试官关键追问及候选人回答表现\n"
    "   - 专业能力、沟通逻辑与岗位匹配度观察\n"
    "   - 暴露的短板、疑点、需背调/复试核实的问题及后续流程建议"
)

SUMMARY_TEMPLATES: dict[str, dict[str, str]] = {
    "general": {
        "label": "通用会议纪要（标准版）",
        "extra_requirements": "",
        "requirements": V10_CORE_REQUIREMENTS,
    },
    "weekly": {
        "label": "项目周会 / 站会",
        "extra_requirements": _WEEKLY_EXTRA,
        "requirements": V10_CORE_REQUIREMENTS + "\n" + _WEEKLY_EXTRA,
    },
    "business": {
        "label": "商务洽谈 / 客户沟通",
        "extra_requirements": _BUSINESS_EXTRA,
        "requirements": V10_CORE_REQUIREMENTS + "\n" + _BUSINESS_EXTRA,
    },
    "review": {
        "label": "方案评审 / 头脑风暴",
        "extra_requirements": _REVIEW_EXTRA,
        "requirements": V10_CORE_REQUIREMENTS + "\n" + _REVIEW_EXTRA,
    },
    "interview": {
        "label": "面试沟通 / 候选人评估",
        "extra_requirements": _INTERVIEW_EXTRA,
        "requirements": V10_CORE_REQUIREMENTS + "\n" + _INTERVIEW_EXTRA,
    },
}

SUMMARY_TEMPLATE_CHOICES: list[tuple[str, str]] = [
    (k, v["label"]) for k, v in SUMMARY_TEMPLATES.items()
]


def get_summary_template(key: str | None) -> tuple[str, str, str]:
    k = (key or "").strip().lower()
    if k not in SUMMARY_TEMPLATES:
        k = "general"
    meta = SUMMARY_TEMPLATES[k]
    return k, meta["label"], meta["requirements"]


def build_summary_prompt(
    cfg: AppConfig,
    transcript_text: str,
    template_key: str | None = None,
) -> tuple[str, str, str]:
    chosen_key = template_key or str((cfg.context or {}).get("summary_template") or "general")
    t_key, t_label, reqs = get_summary_template(chosen_key)
    ctx_block = format_context_block(cfg, max_bg_chars=3000)
    extra_rule = (
        "并且必须额外完整输出第 7 项【专项细化】章节，不得与第 1～6 项合并省略。"
        if t_key != "general"
        else ""
    )
    header = (
        "你在协助回顾一场有 AI 拟人参会者加入的多人会议对话。\n"
        "会中已进行类似 Gemini Live / Realtime 的口语交流；本文件只做会后结构化回顾。\n"
        f"当前选用的总结模板：【{t_label}】。\n"
        "重要要求：无论选用哪个模板，都必须完整保留并输出第 1～6 项标准核心内容，严禁漏掉或删减任何一项；"
        f"{extra_rule}\n"
        "请严格使用简体中文按以下结构输出，忠实于实际发言，不要编造未提及的事实：\n\n"
        f"要求：\n{reqs}\n\n"
    )
    prompt = header + ((ctx_block + "\n\n") if ctx_block else "") + "记录：\n" + transcript_text
    return prompt, t_key, t_label


SUMMARY_PROMPT = build_summary_prompt.__doc__ or ""


def generate_summary(
    *,
    cfg: AppConfig,
    transcript_text: str,
    out_path: Path | None = None,
    template_key: str | None = None,
) -> dict[str, Any]:
    chosen_key = template_key or str((cfg.context or {}).get("summary_template") or "general")
    t_key, t_label, _ = get_summary_template(chosen_key)
    if not transcript_text.strip():
        text = "（本场没有可用的发言记录）"
        meta: dict[str, Any] = {
            "provider": cfg.provider,
            "model": None,
            "fallback": None,
            "template_key": t_key,
            "template_label": t_label,
        }
    else:
        prompt, t_key, t_label = build_summary_prompt(cfg, transcript_text, template_key=t_key)
        text, meta = _call_provider_text_llm(cfg, prompt, empty_placeholder="（总结生成结果为空）")
        meta["template_key"] = t_key
        meta["template_label"] = t_label
    if out_path is not None:
        out_path.write_text(text + "\n", encoding="utf-8")
        side = {
            "summary_meta": meta,
            "note": "会后总结；不替代会中即时拟人对话",
        }
        (out_path.with_suffix(".meta.json")).write_text(
            json.dumps(side, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return {"summary": text, **meta}


def ask_transcript_question(
    *,
    cfg: AppConfig,
    transcript_text: str,
    question: str,
) -> dict[str, Any]:
    """针对当前或历史会议记录做静默文字问答（不触发语音外放，不打断线上会议）。"""
    q = (question or "").strip()
    if not q:
        raise ValueError("请输入要询问的问题。")
    if not (transcript_text or "").strip():
        return {
            "answer": "当前这场会议还没有可用的发言记录，请等产生发言记录后再提问，或在「历史会议」中选择过往场次提问。",
            "provider": cfg.provider,
            "model": None,
        }
    ctx_block = format_context_block(cfg, max_bg_chars=2000)
    prompt = (
        "你是会议记录静默分析助手。用户正在针对一场会议的转写记录和重点标记向你文字提问。\n"
        "请遵守以下规则：\n"
        "1. 严格依据下方提供的【会议发言记录】（及会前背景）作答，引用具体说话人和时间点（如 [01:20] 说话人1）；\n"
        "2. 如果记录中没有提到相关信息，请直接说明“当前会议记录中尚未提及这一点”，不要编造；\n"
        "3. 回答简洁清晰、重点突出，使用简体中文。\n\n"
        + ((ctx_block + "\n\n") if ctx_block else "")
        + "【会议发言记录】\n"
        + transcript_text.strip()
        + "\n\n【用户提问】\n"
        + q
    )
    answer, meta = _call_provider_text_llm(cfg, prompt, empty_placeholder="（未能生成回答）")
    return {"answer": answer, "question": q, **meta}


def _summarize_with_provider(cfg: AppConfig, transcript_text: str) -> tuple[str, dict[str, Any]]:
    prompt, t_key, t_label = build_summary_prompt(cfg, transcript_text)
    text, meta = _call_provider_text_llm(cfg, prompt, empty_placeholder="（总结生成结果为空）")
    meta["template_key"] = t_key
    meta["template_label"] = t_label
    return text, meta


def _call_provider_text_llm(
    cfg: AppConfig,
    prompt: str,
    *,
    empty_placeholder: str = "（生成结果为空）",
) -> tuple[str, dict[str, Any]]:
    name = cfg.provider.lower().strip()
    if name == "gemini":
        if not cfg.gemini_api_key:
            raise ValueError("缺少 GEMINI_API_KEY，无法调用文字模型。")
        from google import genai

        model = cfg.summary_model or cfg.active_provider_cfg.get("summary_model") or "gemini-helium"
        client = genai.Client(api_key=cfg.gemini_api_key)
        resp = client.models.generate_content(model=model, contents=prompt)
        text = (getattr(resp, "text", None) or "").strip() or empty_placeholder
        return text, {"provider": "gemini", "model": model, "fallback": None}

    if name in ("qwen", "dashscope"):
        if not cfg.dashscope_api_key:
            raise ValueError("缺少 DASHSCOPE_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or cfg.active_provider_cfg.get("summary_model") or "qwen-plus"
        text = _dashscope_text(cfg.dashscope_api_key, model, prompt)
        return text, {"provider": "qwen", "model": model, "fallback": None}

    if name in ("doubao", "volc", "volcengine", "bytedance", "seedrealtime"):
        if not cfg.volc_api_key:
            raise ValueError("缺少 VOLC_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "doubao-1-5-pro-32k-250115"
        text = _openai_chat(cfg.volc_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "doubao", "model": model, "fallback": "chat_completions_http"}

    if name in ("hunyuan", "tencent", "hy", "hy_realtime"):
        if not cfg.hunyuan_api_key:
            raise ValueError("缺少 HUNYUAN_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "hunyuan-turbos-latest"
        text = _openai_chat(cfg.hunyuan_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "hunyuan", "model": model, "fallback": "chat_completions_http"}

    if name in ("xfyun", "spark", "sparkaudio", "iflytek", "xunfei"):
        if not cfg.xfyun_api_key:
            raise ValueError("缺少 XFYUN_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "generalv3.5"
        text = _openai_chat(cfg.xfyun_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "xfyun", "model": model, "fallback": "chat_completions_http"}

    if name in ("deepseek", "deepseek_voice", "ds"):
        if not cfg.deepseek_api_key:
            raise ValueError("缺少 DEEPSEEK_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "deepseek-chat"
        text = _openai_chat(cfg.deepseek_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "deepseek", "model": model, "fallback": "chat_completions_http"}

    if name in ("fun_audio_chat", "funaudio", "fun_audio", "bailing"):
        key = cfg.fun_audio_api_key
        if not key:
            if provider_allows_empty_key(cfg, "fun_audio_chat"):
                key = "local"
            else:
                raise ValueError("缺少 FUN_AUDIO_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "Fun-Audio-Chat-8B"
        text = _openai_chat(key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "fun_audio_chat", "model": model, "fallback": "chat_completions_http"}

    if name in ("zhipu", "glm", "bigmodel"):
        if not cfg.zhipu_api_key:
            raise ValueError("缺少 ZHIPU_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "glm-4-flash"
        text = _openai_chat(cfg.zhipu_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "zhipu", "model": model, "fallback": "chat_completions_http"}

    if name in ("stepfun", "step", "stepaudio"):
        if not cfg.stepfun_api_key:
            raise ValueError("缺少 STEPFUN_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "step-1-8k"
        text = _openai_chat(cfg.stepfun_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "stepfun", "model": model, "fallback": "chat_completions_http"}

    if name in ("xai", "grok", "x.ai"):
        if not cfg.xai_api_key:
            raise ValueError("缺少 XAI_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or "grok-3-mini"
        text = _openai_chat(cfg.xai_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {"provider": "xai", "model": model, "fallback": "chat_completions_http"}

    if name in ("openai_compatible", "openai"):
        if not cfg.openai_api_key:
            raise ValueError("缺少 OPENAI_API_KEY，无法调用文字模型。")
        model = cfg.summary_model or cfg.active_provider_cfg.get("summary_model") or "gpt-4o-mini"
        # Realtime WS 不能直接当文字接口；回退到 Chat Completions HTTP
        text = _openai_chat(cfg.openai_api_key, model, prompt, cfg.active_provider_cfg)
        return text, {
            "provider": "openai_compatible",
            "model": model,
            "fallback": "chat_completions_http（非 Realtime WS）",
        }

    raise ValueError(f"未知 provider: {name}")


def _dashscope_text(api_key: str, model: str, prompt: str) -> str:
    url = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (
        data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
        or "（总结生成结果为空）"
    )


def _openai_chat(api_key: str, model: str, prompt: str, p_cfg: dict) -> str:
    base = str(p_cfg.get("chat_base_url") or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/chat/completions"
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (
        data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
        or "（总结生成结果为空）"
    )
