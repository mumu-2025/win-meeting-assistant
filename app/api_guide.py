"""「模型与密钥」窗口里显示的购买与接入提醒（共 3 大平台，依据官方帮助文档与实测整理）。"""

from app.config import normalize_provider

GUIDE_TEXT = (
    "【购买 API 前请看】会中实时对话需支持实时语音接口，普通文字模型不能直接做实时语音。详见 README.md《3 大模型平台官方接入指南》。\n"
    "· Google Gemini Live（默认，已实测可用）：会中 gemini-live-1（免费层和付费层均可），总结 gemini-helium。\n"
    "· 阿里云百炼 Qwen（国内，已实测可用）：默认 qwen3.8-omni-flash-realtime（音色 Tina，格式 pcm，内置转写 qwen3-asr-flash-realtime，直连 dashscope.aliyuncs.com）；旧 2025-09-15 因 gummy 下线已失效；总结 qwen-plus。\n"
    "· 字节跳动 豆包 Realtime（火山引擎 SeedRealtime，已实测可用）：默认版本代码 1.3.0.0（填营销名会报 IllegalModel），地址 wss://openspeech.bytedance.com/api/v3/realtime，X-Api-Key 鉴权 + 官方事件集（20ms 音频分片）；语音 Key 与方舟文字总结 Key 独立，如有 Gemini/百炼 Key 将自动用于会后总结。\n"
    "提示：如服务商上线新型号或提供专属网关，可直接在上方「模型型号」和「接口地址」框内修改并点「联网测试并保存」。"
)

PROVIDER_TIPS: dict[str, str] = {
    "gemini": "官方提示（已实测 OK）：填写 Google AI Studio 的 GEMINI_API_KEY；默认模型 gemini-live-1，接口地址由官方 SDK 自动管理。",
    "qwen": "官方提示（已实测 OK）：填写阿里云百炼 DASHSCOPE_API_KEY；默认升级为官方主推 qwen3.8-omni-flash-realtime（音色 Tina，格式 pcm，内置 qwen3-asr-flash-realtime，国内直连免代理）。旧版 2025-09-15 已自动兼容 Cherry/pcm16/pcm24。",
    "doubao": "官方提示（已实测 OK）：默认地址 wss://openspeech.bytedance.com/api/v3/realtime（X-Api-Key 鉴权 + 官方 Seed-Realtime 协议，20ms 实时分片），模型型号填 1.3.0.0，无需 AppID。注：语音 Key 与方舟总结 Key 独立，可同时填写 Gemini/百炼 Key 自动兜底总结。",
}


def tip_for_provider(provider: str) -> str:
    n = normalize_provider(provider)
    return PROVIDER_TIPS.get(n, "提示：填好模型型号、接口地址与 API Key 后，点击「联网测试并保存」验证连通性。")
