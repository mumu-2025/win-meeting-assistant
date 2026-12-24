# 阿明 · 多人会议语音助手（Windows，v2.01） / A-Ming · Multi-person meeting voice assistant (Windows, v2.01)

**中文** · [English below](#english) · [中文详细说明](README.zh.md) · [English detailed description](README.en.md)

像 Gemini Live 一样做即时口语对话，但用在 Windows 的线上、远程或线下多人会议。阿明旁听各方发言；允许说话后，用口语补全和优化大家的观点。开会过程中记录发言，散会后生成 Word 总结。

本版只支持 Windows。v2.01 只保留 3 个实时语音 API 模型：**Google Gemini Live（默认）**、**阿里云百炼 Qwen**、**字节跳动 豆包 Realtime**。作者已把这 3 个 API 模型全部跑通。

![阿明主界面 / Main window](screenshots/main-window.png)

Windows 主界面，开会前。API Key 已遮住。 / Main window on Windows, before a meeting starts. The API key is masked.

![会后生成的文件 / Files created after a meeting](screenshots/after-meeting-files.png)

开会后形成的会议文档：总结、转写、说话人信息和分轨录音。 / Files created after a meeting: summary, transcript, speaker info, and separate recordings.

## 说明文档 / Documentation

- [中文详细说明（v2.01）](README.zh.md)
- [English detailed description (v2.01)](README.en.md)

## 模型平台 / Model platforms

| 平台 / Platform | 默认模型 / Default model | API Key |
| --- | --- | --- |
| Google Gemini Live（默认 / default） | `gemini-live-1` | `GEMINI_API_KEY` |
| 阿里云百炼 Qwen / Alibaba Cloud Qwen | `qwen3.8-omni-flash-realtime` | `DASHSCOPE_API_KEY` |
| 字节跳动 豆包 Realtime / ByteDance Doubao Realtime | `1.3.0.0` | `VOLC_API_KEY` |

## 快速开始 / Quick start

1. 解压后双击 `start.bat`。 / Unzip, then double-click `start.bat`.
2. 在「1. 模型与密钥」选择平台、填写 API Key，点「联网测试并保存」。默认是 Google Gemini Live。 / In “模型与密钥”, choose a platform, paste the API key, and click “联网测试并保存”. The default is Google Gemini Live.
3. 选择线上会议或线下围坐，点「▶ 开始会议」。散会后点「■ 结束会议并总结」。 / Choose an online meeting or an in-room meeting, then click “▶ 开始会议”. When it ends, click “■ 结束会议并总结”.

## 验证情况 / Verification

作者已把本版的 3 个 API 模型（Gemini、Qwen、豆包）全部跑通。真实多人会议中的人数识别是否准确，以及线上会议里对方能否听到阿明，仍未验证。线上会议里，对方通常要靠虚拟声卡才能听到阿明；程序不会安装虚拟声卡或驱动。

The author has successfully run all three API models in this version (Gemini, Qwen, and Doubao). How accurate the participant count is in a real multi-person meeting, and whether remote participants can hear A-Ming, are not yet verified. In an online meeting, remote participants usually need a virtual audio cable to hear 阿明. This program does not install a virtual cable or any driver.

---

<a id="english"></a>

## English

A Windows desktop meeting companion, not only a transcription tool. “阿明” (A-Ming) listens to the people in an online, remote, or in-room meeting. When speaking is allowed, it completes and improves what they said, in spoken language. The meeting is recorded, and a Word summary is written afterwards.

This release is for Windows only. Version v2.01 keeps only three realtime voice API models: **Google Gemini Live (default)**, **Alibaba Cloud Qwen**, and **ByteDance Doubao Realtime**. The author has successfully run all three.

- Full description: [README.en.md](README.en.md) · 中文说明：[README.zh.md](README.zh.md)
- Quick start: unzip, double-click `start.bat`, choose a platform and enter its API key in “模型与密钥”, click “联网测试并保存”, then click “▶ 开始会议”. When the meeting ends, click “■ 结束会议并总结”.
- A sample Word summary is included as `会后总结-样例.docx`.
