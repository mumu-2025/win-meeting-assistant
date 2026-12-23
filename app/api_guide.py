"""「模型与密钥」窗口里显示的购买与接入提醒（共 11 大平台）。"""

GUIDE_TEXT = (
    "【购买 API 前请看】会中实时对话需支持实时语音接口，普通文字模型不能直接做实时语音。\n"
    "· Google Gemini Live（默认）：会中 gemini-live-1（免费层和付费层均可），总结 gemini-helium。\n"
    "· 阿里云百炼 Qwen（国内）：qwen3-omni-flash-realtime 或 qwen3.8-omni-flash-realtime（需专用地址）；总结 qwen-plus。\n"
    "· 字节跳动 豆包 Realtime（火山引擎）：Doubao-Seed-Realtime-1.0（或方舟 ep-xxx 接入点），默认地址 wss://openspeech.bytedance.com/api/v3/realtime/dialogue；总结 doubao-1-5-pro-32k-250115。\n"
    "· 腾讯 混元 Hy Realtime（腾讯云）：hy-realtime（或 hunyuan-realtime），默认地址 wss://api.hunyuan.cloud.tencent.com/v1/realtime；注：部分账号走腾讯云 TRTC AI 方案，若使用网关可在「接口地址」改填。\n"
    "· 科大讯飞 星火语音 SparkAudio（国内）：SparkAudio-Realtime，默认地址 wss://spark-api-open.xf-yun.com/v1/realtime；不同账号如走极速超拟人专有协议，需填兼容网关地址。\n"
    "· DeepSeek 语音助手（国内）：已内置官方组合管线（ASR /v1/tools/asr + 对话 deepseek-chat + 流式 TTS wss://api.deepseek.com/v1/tools/tts），只需一个 DEEPSEEK_API_KEY；支持打字/口语切换与总结。\n"
    "· 通义百聆 Fun-Audio-Chat-8B（开源/本地）：本地部署 OpenAI Realtime 兼容网关后填 ws://127.0.0.1:8000/v1/realtime，本机地址可免填 API Key。\n"
    "· 智谱清言 GLM-Realtime（国内）：glm-realtime-flash（支持直连免代理）；总结 glm-4-flash。\n"
    "· 阶跃星辰 Step-Audio（国内）：stepaudio-2.5-realtime / stepaudio-3-realtime（免代理）；总结 step-1-8k。\n"
    "· OpenAI 或兼容接口：gpt-realtime-2.1 / gpt-realtime-2.1-mini（旧 gpt-4o-realtime-preview 已关闭）；总结 gpt-4o-mini。\n"
    "· xAI Grok Voice（海外）：grok-voice-latest；总结 grok-3-mini。\n"
    "提示：如服务商上线新型号或提供专属网关，可直接在上方「模型型号」和「接口地址」框内修改并点「联网测试并保存」。"
)
