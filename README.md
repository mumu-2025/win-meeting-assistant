# 阿明 · 多人会议语音助手（Windows，v1.3）

像 Gemini Live 一样做即时口语对话，但用在 Windows 的多人会议上。阿明旁听各方发言；允许说话后，用口语补全和优化大家的观点。开会过程中记录发言，散会后生成 Word 总结。

A Windows desktop meeting companion, not only a transcription tool. “阿明” (A-Ming) listens to the people in the meeting. When speaking is allowed, it completes and improves what they said, in spoken language. The meeting is recorded, and a Word summary is written afterwards.

本版只支持 Windows。

![阿明主界面 / Main window](screenshots/main-window.png)

Windows 主界面，开会前。API Key 已遮住。 / Main window on Windows, before a meeting starts. The API key is masked.

![会后生成的文件 / Files created after a meeting](screenshots/after-meeting-files.png)

开会后形成的会议文档：总结、转写、说话人信息和分轨录音。 / Files created after a meeting: summary, transcript, speaker info, and separate recordings.

## 说明文档 / Documentation

- [中文详细说明](README.zh.md)
- [English detailed description](README.en.md)

## 快速开始 / Quick start

1. 解压后双击 `start.bat`。 / Unzip, then double-click `start.bat`.
2. 在「1. 模型与密钥」选择平台、填写 API Key，点「联网测试并保存」。默认是 Google Gemini Live。 / In “模型与密钥”, choose a platform, paste the API key, and click “联网测试并保存”. The default is Google Gemini Live.
3. 选择线上会议或线下围坐，点「开始会议」。散会后点「结束会议并总结」。 / Choose an online meeting or an in-room meeting, then click “开始会议”. When it ends, click “结束会议并总结”.

## 验证情况 / Verification

作者于 2026-12-23 在 Windows 真机上用 Gemini 测试成功，并提供了上面两张可以公开的截图。除了 Gemini，其他引擎的 API 都未测试。线上会议里，对方通常要靠虚拟声卡才能听到阿明；程序不会安装虚拟声卡或驱动。

On 2026-12-23 the author reported a successful test on a real Windows PC with Gemini, and provided the two screenshots above. Except for Gemini, the APIs of the other engines have not been tested. In an online meeting, remote participants usually need a virtual audio cable to hear 阿明. This program does not install a virtual cable or any driver.

界面可以列出多个模型平台。其中多数走同一套 OpenAI 兼容的实时接口，不等于每一家都已单独验证。DeepSeek 是语音识别、对话、再合成语音的组合，不是原生的低延迟双向实时通话。

The window can list several model platforms. Most of them use one OpenAI-compatible realtime interface, which does not mean each vendor was verified separately. DeepSeek is a pipeline of speech recognition, chat, and speech synthesis, not a native low-latency two-way realtime call.
