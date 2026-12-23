from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent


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
    hunyuan_api_key: str = ""
    xfyun_api_key: str = ""
    deepseek_api_key: str = ""
    fun_audio_api_key: str = ""
    zhipu_api_key: str = ""
    stepfun_api_key: str = ""
    xai_api_key: str = ""
    openai_api_key: str = ""
    openai_realtime_url: str = "wss://api.openai.com/v1/realtime"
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
            "hunyuan": "腾讯 混元 Hy Realtime",
            "xfyun": "科大讯飞 星火语音 SparkAudio",
            "deepseek": "DeepSeek 语音助手",
            "fun_audio_chat": "通义百聆 Fun-Audio-Chat-8B",
            "zhipu": "智谱清言 GLM-Realtime",
            "stepfun": "阶跃星辰 Step-Audio Realtime",
            "xai": "xAI Grok Voice Realtime",
            "openai_compatible": "OpenAI / 兼容 Realtime",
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
        if provider_allows_empty_key(self, name):
            return
        env_name = KEY_ENV.get(name, "API_KEY")
        if not key_for_provider(self, name):
            raise RuntimeError(f"当前 provider={name}，但未配置 {env_name}")


KEY_ENV = {
    "gemini": "GEMINI_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "doubao": "VOLC_API_KEY",
    "hunyuan": "HUNYUAN_API_KEY",
    "xfyun": "XFYUN_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "fun_audio_chat": "FUN_AUDIO_API_KEY",
    "zhipu": "ZHIPU_API_KEY",
    "stepfun": "STEPFUN_API_KEY",
    "openai_compatible": "OPENAI_API_KEY",
    "xai": "XAI_API_KEY",
}

PROVIDER_CHOICES = [
    ("gemini", "Google Gemini Live（默认）"),
    ("qwen", "阿里云百炼 Qwen（国内）"),
    ("doubao", "字节跳动 豆包 Realtime（火山引擎）"),
    ("hunyuan", "腾讯 混元 Hy Realtime（腾讯云）"),
    ("xfyun", "科大讯飞 星火语音 SparkAudio（国内）"),
    ("deepseek", "DeepSeek 语音助手（ASR+对话+TTS）"),
    ("fun_audio_chat", "通义百聆 Fun-Audio-Chat-8B（开源/本地）"),
    ("zhipu", "智谱清言 GLM-Realtime（国内）"),
    ("stepfun", "阶跃星辰 Step-Audio（国内）"),
    ("openai_compatible", "OpenAI 或兼容接口"),
    ("xai", "xAI Grok Voice（海外）"),
]

DEFAULT_PROVIDER_META: dict[str, dict[str, Any]] = {
    "gemini": {
        "model": "gemini-live-1",
        "summary_model": "gemini-helium",
        "voice": "Kore",
        "language_code": "zh-Hans",
    },
    "qwen": {
        "model": "qwen3-omni-flash-realtime",
        "summary_model": "qwen-plus",
        "voice": "Ethan",
        "ws_url": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
        "bypass_proxy": True,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "doubao": {
        "model": "Doubao-Seed-Realtime-1.0",
        "summary_model": "doubao-1-5-pro-32k-250115",
        "voice": "zh_male_yunzhou_jupiter_bigtts",
        "ws_url": "wss://openspeech.bytedance.com/api/v3/realtime/dialogue",
        "chat_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "input_sample_rate": 16000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "hunyuan": {
        "model": "hy-realtime",
        "summary_model": "hunyuan-turbos-latest",
        "voice": "alloy",
        "ws_url": "wss://api.hunyuan.cloud.tencent.com/v1/realtime",
        "chat_base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "input_sample_rate": 24000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "xfyun": {
        "model": "SparkAudio-Realtime",
        "summary_model": "generalv3.5",
        "voice": "alloy",
        "ws_url": "wss://spark-api-open.xf-yun.com/v1/realtime",
        "chat_base_url": "https://spark-api-open.xf-yun.com/v1",
        "input_sample_rate": 16000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "deepseek": {
        "model": "deepseek-chat",
        "summary_model": "deepseek-chat",
        "voice": "tide",
        "ws_url": "wss://api.deepseek.com/v1/tools/tts",
        "asr_url": "https://api.deepseek.com/v1/tools/asr",
        "chat_base_url": "https://api.deepseek.com/v1",
        "input_sample_rate": 16000,
        "bypass_proxy": True,
        "use_beta_header": False,
    },
    "fun_audio_chat": {
        "model": "Fun-Audio-Chat-8B",
        "summary_model": "Fun-Audio-Chat-8B",
        "voice": "alloy",
        "ws_url": "ws://127.0.0.1:8000/v1/realtime",
        "chat_base_url": "http://127.0.0.1:8000/v1",
        "input_sample_rate": 16000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "key_optional_for_local": True,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "zhipu": {
        "model": "glm-realtime-flash",
        "summary_model": "glm-4-flash",
        "voice": "tongtong",
        "ws_url": "wss://open.bigmodel.cn/api/paas/v4/realtime",
        "chat_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "input_sample_rate": 16000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "stepfun": {
        "model": "stepaudio-2.5-realtime",
        "summary_model": "step-1-8k",
        "voice": "cixingnansheng",
        "ws_url": "wss://api.stepfun.com/v1/realtime",
        "chat_base_url": "https://api.stepfun.com/v1",
        "input_sample_rate": 24000,
        "bypass_proxy": True,
        "use_beta_header": False,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "openai_compatible": {
        "model": "gpt-realtime-2.1",
        "summary_model": "gpt-4o-mini",
        "voice": "alloy",
        "ws_url": "wss://api.openai.com/v1/realtime",
        "chat_base_url": "https://api.openai.com/v1",
        "input_sample_rate": 24000,
        "bypass_proxy": False,
        "use_beta_header": True,
        "vad_threshold": 0.5,
        "vad_silence_ms": 800,
    },
    "xai": {
        "model": "grok-voice-latest",
        "summary_model": "grok-3-mini",
        "voice": "Rex",
        "ws_url": "wss://api.x.ai/v1/realtime",
        "chat_base_url": "https://api.x.ai/v1",
        "input_sample_rate": 24000,
        "bypass_proxy": False,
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
    if n in ("tencent", "hy", "hy_realtime", "hunyuan_realtime"):
        return "hunyuan"
    if n in ("spark", "sparkaudio", "iflytek", "xunfei"):
        return "xfyun"
    if n in ("deepseek_voice", "ds"):
        return "deepseek"
    if n in ("funaudio", "fun_audio", "bailing", "fun-audio-chat-8b", "fun_audio_chat_8b"):
        return "fun_audio_chat"
    if n in ("glm", "bigmodel"):
        return "zhipu"
    if n in ("step", "stepaudio"):
        return "stepfun"
    if n in ("grok", "x.ai"):
        return "xai"
    if n in ("openai",):
        return "openai_compatible"
    if n not in KEY_ENV:
        return "gemini"
    return n


def default_model_for_provider(provider: str) -> str:
    n = normalize_provider(provider)
    return str(DEFAULT_PROVIDER_META.get(n, {}).get("model") or "gemini-live-1")


def default_ws_url_for_provider(provider: str) -> str:
    n = normalize_provider(provider)
    return str(DEFAULT_PROVIDER_META.get(n, {}).get("ws_url") or "")


def provider_allows_empty_key(
    cfg: "AppConfig",
    provider: str | None = None,
    ws_url_override: str = "",
) -> bool:
    """本地部署的开源语音模型（如 Fun-Audio-Chat-8B 连接本机 127.0.0.1 / localhost）允许免填 API Key。"""
    n = normalize_provider(provider or cfg.provider)
    if n != "fun_audio_chat":
        return False
    pblock = dict(DEFAULT_PROVIDER_META.get(n) or {})
    pblock.update(dict((cfg.providers or {}).get(n) or {}))
    url = (ws_url_override or "").strip() or str(pblock.get("ws_url") or "")
    low = url.lower()
    return low.startswith((
        "ws://127.0.0.1",
        "ws://localhost",
        "http://127.0.0.1",
        "http://localhost",
    ))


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
    if n == "hunyuan":
        return cfg.hunyuan_api_key
    if n == "xfyun":
        return cfg.xfyun_api_key
    if n == "deepseek":
        return cfg.deepseek_api_key
    if n == "fun_audio_chat":
        return cfg.fun_audio_api_key
    if n == "zhipu":
        return cfg.zhipu_api_key
    if n == "stepfun":
        return cfg.stepfun_api_key
    if n == "xai":
        return cfg.xai_api_key
    return cfg.openai_api_key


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
        hunyuan_api_key=_clean_key(os.environ.get("HUNYUAN_API_KEY")),
        xfyun_api_key=_clean_key(os.environ.get("XFYUN_API_KEY")),
        deepseek_api_key=_clean_key(os.environ.get("DEEPSEEK_API_KEY")),
        fun_audio_api_key=_clean_key(os.environ.get("FUN_AUDIO_API_KEY")),
        zhipu_api_key=_clean_key(os.environ.get("ZHIPU_API_KEY")),
        stepfun_api_key=_clean_key(os.environ.get("STEPFUN_API_KEY")),
        xai_api_key=_clean_key(os.environ.get("XAI_API_KEY")),
        openai_api_key=_clean_key(os.environ.get("OPENAI_API_KEY")),
        openai_realtime_url=(
            os.environ.get("OPENAI_REALTIME_URL") or "wss://api.openai.com/v1/realtime"
        ).strip(),
        config_path=path,
    )


def read_context_file(path: str | Path, max_chars: int = 4000) -> str:
    """读取会前背景资料文件（支持 .txt / .md / .docx），超长时自动截断。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"未找到文件：{p}")
    suf = p.suffix.lower()
    if suf == ".docx":
        from docx import Document

        doc = Document(str(p))
        lines = [para.text.strip() for para in doc.paragraphs if para.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        text = "\n".join(lines)
    else:
        for enc in ("utf-8-sig", "utf-8", "gbk"):
            try:
                text = p.read_text(encoding=enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = p.read_text(encoding="utf-8", errors="replace")
    text = text.strip()
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars] + "\n…（资料较长，已自动截取前 %d 字）" % max_chars
    return text


def format_context_block(cfg: AppConfig, max_bg_chars: int = 2500) -> str:
    """把会议主题、专有名词词表与背景资料格式化成提示词段落。"""
    ctx = dict(cfg.context or {})
    topic = str(ctx.get("topic") or "").strip()
    glossary = str(ctx.get("glossary") or "").strip()
    background = str(ctx.get("background") or "").strip()
    if not (topic or glossary or background):
        return ""
    lines: list[str] = ["本次会议会前背景与术语（供理解上下文和准确用词，不要生硬复读）："]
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
    if allow_speak:
        gate = (
            f"当前硬性状态：允许发言=是。"
            f"请即时口语发言：基于下面不同发言人内容做补全、纠偏与优化；不要无意义抢话。"
            f"即使有人叫“{name}”，也要结合讨论内容说话，而不是只复述纪要。"
            "默认简洁，一两句说清即可；需要补全遗漏、纠正片面或归纳多方观点时可以稍长，"
            "仍保持口语，不要讲长篇大论。"
        )
    else:
        gate = (
            f"当前硬性状态：允许发言=否。"
            f"你必须完全静默，不要生成任何口头回复；即使有人叫“{name}”也不要开口。"
        )
    gate += "\n会中状态可能变化；若收到新的【系统】允许/禁止发言指令，以最新指令为准。"
    parts = [base, identity, gate]
    ctx_block = format_context_block(cfg)
    if ctx_block:
        parts.append(ctx_block)
    if speaker_notes.strip():
        parts.append(
            "以下是本场已区分角色的发言摘录（据此补全/优化，不要整段复读）：\n"
            + speaker_notes.strip()
        )
    parts.append(
        "语音口令：用户喊“{0}{0}”时表示唤醒你回答；听到“{0}你暂停发言”或“{0}暂停发言”时立即闭嘴恢复静默。\n"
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
            "请即时口语发言：基于各方发言做补全、纠偏与优化；不要无意义抢话。"
            "默认简洁，一两句说清即可；需要补全遗漏、纠正片面或归纳多方观点时可以稍长，"
            "仍保持口语，不要讲长篇大论。"
        )
    else:
        new_gate = (
            "当前硬性状态：允许发言=否。"
            "你必须完全静默，不要生成任何口头回复；即使有人叫你的名字也不要开口。"
        )
    import re

    pattern = re.compile(r"当前硬性状态：允许发言=(?:是|否)。[^\n]*")
    if pattern.search(prompt):
        return pattern.sub(new_gate, prompt, count=1)
    return prompt + "\n\n" + new_gate
