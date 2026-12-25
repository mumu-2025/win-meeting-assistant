from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent

APP_VERSION = "2.7.1"
CONTEXT_MAX_CHARS = 8000
CONTEXT_REALTIME_OPTIMAL_CHARS = 5000


@dataclass
class AppConfig:
    provider: str = "gemini"
    assistant: dict[str, Any] = field(default_factory=dict)
    providers: dict[str, Any] = field(default_factory=dict)
    gemini: dict[str, Any] = field(default_factory=dict)  # 兼容旧字段，并入 providers.gemini
    audio: dict[str, Any] = field(default_factory=dict)
    diarization: dict[str, Any] = field(default_factory=dict)
    speak_gate: dict[str, Any] = field(default_factory=dict)
    api: dict[str, Any] = field(default_factory=dict)
    ui: dict[str, Any] = field(default_factory=dict)
    session: dict[str, Any] = field(default_factory=dict)
    reconnect: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)
    gemini_api_key: str = ""
    dashscope_api_key: str = ""
    volc_api_key: str = ""
    config_path: Path = ROOT / "config.yaml"

    @property
    def assistant_name(self) -> str:
        return str(self.assistant.get("name", "阿明"))

    @property
    def assistant_role(self) -> str:
        return str(
            self.assistant.get("role")
            or "能听懂多方讨论、善于补全和优化观点的同事"
        )

    @property
    def active_provider_cfg(self) -> dict[str, Any]:
        name = normalize_provider(self.provider)
        defaults = dict(DEFAULT_PROVIDER_META.get(name) or {})
        block = dict(self.providers.get(name) or {})
        merged = dict(defaults)
        if name == "gemini" and self.gemini:
            merged.update(self.gemini)
        merged.update(block)
        return merged

    @property
    def live_model(self) -> str:
        cfg = self.active_provider_cfg
        return str(cfg.get("model") or cfg.get("live_model") or "gemini-live-1")

    @property
    def summary_model(self) -> str:
        cfg = self.active_provider_cfg
        return str(cfg.get("summary_model") or "")

    @property
    def provider_label(self) -> str:
        name = normalize_provider(self.provider)
        mapping = {
            "gemini": "Google Gemini Live",
            "qwen": "阿里云百炼 Qwen Realtime",
            "doubao": "字节跳动 豆包 Realtime",
        }
        return mapping.get(name, self.provider)

    @property
    def api_host(self) -> str:
        return str(self.api.get("host", "127.0.0.1"))

    @property
    def api_port(self) -> int:
        return int(self.api.get("port", 8765))

    def require_key_for_provider(self) -> None:
        name = normalize_provider(self.provider)
        env_name = KEY_ENV.get(name, "API_KEY")
        if not key_for_provider(self, name):
            raise RuntimeError(f"当前 provider={name}，但未配置 {env_name}")


KEY_ENV = {
    "gemini": "GEMINI_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "doubao": "VOLC_API_KEY",
}

PROVIDER_CHOICES = [
    ("gemini", "Google Gemini Live（默认）"),
    ("qwen", "阿里云百炼 Qwen（国内）"),
    ("doubao", "字节跳动 豆包 Realtime（火山引擎）"),
]

DEFAULT_PROVIDER_META: dict[str, dict[str, Any]] = {
    "gemini": {
        "model": "gemini-live-1",
        "summary_model": "gemini-helium",
        "vision_model": "gemini-helium",
        "voice": "Kore",
        "language_code": "zh-Hans",
    },
    "qwen": {
        "model": "qwen3.8-omni-flash-realtime",
        "summary_model": "qwen-plus",
        "vision_model": "qwen3-vl-plus",
        "voice": "Tina",
        "ws_url": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
        "bypass_proxy": True,
        "vad_threshold": 0.2,
        "vad_silence_ms": 800,
    },
    "doubao": {
        "model": "1.3.0.0",
        "summary_model": "doubao-1-5-pro-32k-250115",
        "vision_model": "doubao-1-5-vision-pro-32k-250115",
        "voice": "zh_male_yunzhou_jupiter_bigtts",
        "ws_url": "wss://openspeech.bytedance.com/api/v3/realtime",
        "chat_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "input_sample_rate": 16000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
}


def normalize_provider(name: str) -> str:
    n = (name or "gemini").lower().strip()
    if n in ("dashscope",):
        return "qwen"
    if n in ("volc", "volcengine", "bytedance", "seedrealtime", "doubao_realtime"):
        return "doubao"
    if n not in KEY_ENV:
        return "gemini"
    return n


def default_model_for_provider(provider: str) -> str:
    n = normalize_provider(provider)
    return str(DEFAULT_PROVIDER_META.get(n, {}).get("model") or "gemini-live-1")


def default_ws_url_for_provider(provider: str) -> str:
    n = normalize_provider(provider)
    return str(DEFAULT_PROVIDER_META.get(n, {}).get("ws_url") or "")


def _clean_key(value: str | None) -> str:
    v = (value or "").strip().strip('"').strip("'")
    low = v.lower()
    if not v or low.startswith("your_") or low.endswith("_here") or low in ("changeme", "none", "null"):
        return ""
    return v


def key_for_provider(cfg: "AppConfig", provider: str | None = None) -> str:
    n = normalize_provider(provider or cfg.provider)
    if n == "gemini":
        return cfg.gemini_api_key
    if n == "qwen":
        return cfg.dashscope_api_key
    if n == "doubao":
        return cfg.volc_api_key
    return ""


def _read_env_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8-sig").splitlines()


def save_local_settings(
    provider: str,
    keys: dict[str, str] | None = None,
    *,
    root: Path = ROOT,
    audio_updates: dict[str, Any] | None = None,
    context_updates: dict[str, Any] | None = None,
    provider_cfg_updates: dict[str, Any] | None = None,
) -> None:
    """把窗口里选择的模型和填写的密钥保存到本机。程序自己写文件，用户不用复制或编辑。"""
    provider = normalize_provider(provider)
    cfg_path = root / "config.yaml"
    src = cfg_path if cfg_path.exists() else root / "config.example.yaml"
    raw = _read_yaml(src)
    raw["provider"] = provider
    if audio_updates:
        audio = dict(raw.get("audio") or {})
        audio.update(audio_updates)
        raw["audio"] = audio
    if context_updates is not None:
        ctx = dict(raw.get("context") or {})
        ctx.update(context_updates)
        raw["context"] = ctx
    if provider_cfg_updates:
        provs = dict(raw.get("providers") or {})
        pblock = dict(DEFAULT_PROVIDER_META.get(provider) or {})
        pblock.update(dict(provs.get(provider) or {}))
        pblock.update({k: v for k, v in provider_cfg_updates.items() if v is not None and str(v).strip() != ""})
        provs[provider] = pblock
        raw["providers"] = provs
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")

    env_path = root / ".env"
    lines = _read_env_lines(env_path)
    updates: dict[str, str] = {}
    for prov, value in (keys or {}).items():
        env_name = KEY_ENV.get(normalize_provider(prov))
        if env_name and value is not None and _clean_key(value):
            updates[env_name] = _clean_key(value)
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            name = stripped.split("=", 1)[0].strip()
            if name in updates:
                out.append(f"{name}={updates[name]}")
                seen.add(name)
                continue
        out.append(line)
    for name, value in updates.items():
        if name not in seen:
            out.append(f"{name}={value}")
    env_path.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    for name, value in updates.items():
        os.environ[name] = value


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件格式错误: {path}")
    return data


def load_config(config_path: str | Path | None = None) -> AppConfig:
    load_dotenv(ROOT / ".env")
    path = Path(config_path) if config_path else ROOT / "config.yaml"
    if not path.exists():
        example = ROOT / "config.example.yaml"
        if example.exists():
            path = example
    raw = _read_yaml(path)
    return AppConfig(
        provider=normalize_provider(str(raw.get("provider") or "gemini")),
        assistant=raw.get("assistant", {}) or {},
        providers=raw.get("providers", {}) or {},
        gemini=raw.get("gemini", {}) or {},
        audio=raw.get("audio", {}) or {},
        diarization=raw.get("diarization", {}) or {},
        speak_gate=raw.get("speak_gate", {}) or {},
        api=raw.get("api", {}) or {},
        ui=raw.get("ui", {}) or {},
        session=raw.get("session", {}) or {},
        reconnect=raw.get("reconnect", {}) or {},
        context=raw.get("context", {}) or {},
        gemini_api_key=_clean_key(os.environ.get("GEMINI_API_KEY")),
        dashscope_api_key=_clean_key(os.environ.get("DASHSCOPE_API_KEY")),
        volc_api_key=_clean_key(os.environ.get("VOLC_API_KEY")),
        config_path=path,
    )


def read_context_file(path: str | Path, max_chars: int = CONTEXT_MAX_CHARS) -> str:
    """读取会前背景资料文件（离线本地抽取，兼容旧调用方）。

    完整多格式与大模型视觉/文本解析请调用 app.context_parser.parse_context_file。
    """
    from app.context_parser import parse_context_file

    res = parse_context_file(path, cfg=None, use_llm=False, max_chars=max_chars)
    text = res.text.strip()
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars] + "\n…（资料较长，已自动截取前 %d 字）" % max_chars
    return text


def format_context_block(cfg: AppConfig, max_bg_chars: int = CONTEXT_REALTIME_OPTIMAL_CHARS) -> str:
    """把会议主题、专有名词词表与背景资料格式化成提示词段落。"""
    ctx = dict(cfg.context or {})
    topic = str(ctx.get("topic") or "").strip()
    glossary = str(ctx.get("glossary") or "").strip()
    background = str(ctx.get("background") or "").strip()
    if not (topic or glossary or background):
        return ""
    lines: list[str] = [
        "本次会议会前背景与术语（仅为辅助参考上下文，绝不是回答范围的限制；用户提问材料以外的任何问题也请正面认真回答）："
    ]
    if topic:
        lines.append(f"- 会议主题：{topic}")
    if glossary:
        lines.append(f"- 专有名词/术语（请优先按此拼写和含义理解）：{glossary}")
    if background:
        bg = background[:max_bg_chars] + ("…" if len(background) > max_bg_chars else "")
        lines.append(f"- 背景资料：\n{bg}")
    return "\n".join(lines)


def build_system_prompt(
    cfg: AppConfig,
    *,
    allow_speak: bool,
    speaker_notes: str = "",
) -> str:
    name = cfg.assistant_name
    role = cfg.assistant_role
    base = str(cfg.assistant.get("system_prompt") or "").strip()
    if not base:
        base = (
            f"你是名叫“{name}”的参会同事，角色是：{role}。"
            "用类似 Gemini Live / Realtime 的即时口语参会；"
            "根据不同人已经说过的内容补全遗漏、纠正片面、优化讨论；不是只会做会议纪要。"
        )
    identity = f"当前角色设定：{role}。当前实时引擎：{cfg.provider_label} / {cfg.live_model}。"
    from datetime import datetime
    today_str = datetime.now().strftime("%Y年%m月%d日")
    identity += f"\n当前日期：{today_str}（涉及“今天 / 最近 / 今年”均以此日期为准）。"
    if allow_speak:
        gate = (
            f"当前硬性状态：允许发言=是。"
            f"请即时口语发言：基于下面不同发言人内容做补全、纠偏与优化；不要无意义抢话。"
            f"即使有人叫“{name}”，也要结合讨论内容或用户实际问题正面回答，而不是只复述纪要。"
            "默认简洁，一两句说清即可；需要补全遗漏、纠正片面、归纳多方观点或展开解释时可以稍长，"
            "仍保持口语，不要讲长篇大论。"
        )
    else:
        gate = (
            f"当前硬性状态：允许发言=否。"
            f"此时处于纯记录监听模式，严禁生成任何语音或文字回复、严禁自言自语、不要回应任何对话；"
            f"只需静默接收人类发言即可，只有被明确允许/点名要求发言时才开口。"
        )
    gate += "\n会中状态可能变化；若收到新的【系统】允许/禁止发言指令，以最新指令为准。"

    # 无论建连时是否禁言，都永久写入开放问答 + 实时联网 + 人类优先原则
    # （修复 Gemini Live 建连默认 allow_speak=False 且无法中途改写 system_instruction 的问题）
    knowledge_policy = (
        "知识来源与问答准则（允许发言时始终适用）：\n"
        "1. 问啥答啥、结论先行：先直接准确给出核心结论、答案或具体数字，再简短补充依据来自会前材料还是实时联网，减少铺垫与套话。\n"
        "2. 材料与开放问答并重：问到会前背景资料或本场讨论相关内容时优先依据材料；"
        "问到材料之外的任何问题（实时资讯、跨行业、行情、天气、生活、常识等）必须直接、正面、专业解答，"
        "严禁以“先推进正事 / 回归会议主题 / 这与材料无关”为由拒答或强行拉回材料。\n"
        "3. 主动实时联网：凡涉及最新时间、新闻动态、价格行情、天气、政策法规、外部公司或不确定事实，"
        "必须主动调用实时联网搜索（如 Google Search）或结合【实时联网检索结果】作答，"
        "并简明区分哪些来自会前材料、哪些来自实时联网；已开启联网时不得推说无法联网。\n"
        "4. 人类发言绝对优先与按序作答：一旦人类开口，立即停下让路；"
        "多人同时或连续提问时，识别不同说话人（如说话人1、说话人2），按顺序逐一单独作答，绝不混乱穿插。"
    )
    parts = [base, identity, gate, knowledge_policy]
    ctx_block = format_context_block(cfg)
    if ctx_block:
        parts.append(ctx_block)
    if speaker_notes.strip():
        parts.append(
            "以下是本场已区分角色的发言摘录（据此补全/优化，不要整段复读）：\n"
            + speaker_notes.strip()
        )
    parts.append(
        "语音口令：用户喊“{0}{0}”或明确说“{0}回答 / 请{0}发言”时表示允许你回答；"
        "听到“{0}暂停回答”“{0}你暂停发言”或“{0}暂停发言”时立即闭嘴恢复静默。\n"
        "说话人：真人数 N 可变（可能是线下 3～5 人围坐，也可能是线上多方会议），AI 为额外一方。"
        "若对方仍标成混合，表示内录多人尚未拆开。"
        "会中做即时对话；总结只在会后。".format(name)
    )
    return "\n\n".join(p for p in parts if p)


def update_prompt_gate(prompt: str, allow_speak: bool) -> str:
    """在不重写整段人设的前提下，更新提示词中的允许/禁止发言状态行。"""
    if not prompt:
        return prompt
    if allow_speak:
        new_gate = (
            "当前硬性状态：允许发言=是。"
            "请即时口语发言，做到问啥答啥、结论先行：先直接给出核心结论/数字，再简短说明依据。"
            "既能基于各方发言与会前材料做补全、纠偏与优化，也能直接回答材料外的任意开放或实时联网问题，"
            "严禁以“先推进正事 / 回归会议主题”推脱或拒答；"
            "涉及最新动态、天气、行情、政策或外部事实时必须主动联网搜索或结合【实时联网检索结果】作答；"
            "人类发言优先，人类开口立即让路；多人提问时识别不同说话人按顺序逐一单独作答。"
        )
    else:
        new_gate = (
            "当前硬性状态：允许发言=否。"
            "此时处于纯记录监听模式，严禁生成任何语音或文字回复、严禁自言自语、不要回应任何对话；"
            "只需静默接收人类发言即可，只有被明确允许/点名要求发言时才开口。"
        )
    import re

    pattern = re.compile(r"当前硬性状态：允许发言=(?:是|否)。[^\n]*")
    if pattern.search(prompt):
        return pattern.sub(new_gate, prompt, count=1)
    return prompt + "\n\n" + new_gate
