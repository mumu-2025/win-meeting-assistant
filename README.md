# 阿明 · 多人会议里的 AI 参会同事（Windows，v2.7.1） / A-Ming · An AI colleague for your multi-person meetings (Windows, v2.7.1)

**中文** · [English below](#english) · [中文详细说明](README.zh.md) · [English detailed description](README.en.md)

> **不只是记录会议，而是参与讨论。**
> 阿明像一位真人同事一样，坐进你的线上或线下多人会议：听各方发言，在你允许时用口语**补全、纠偏、优化**大家的观点；全程自动记录；散会后生成 **Word 总结**。

- 🗣️ **会中参与讨论**：实时语音对话，重点是补全遗漏、纠正偏差、完善观点，而不是复述流水账。问到会前材料之外的问题或实时信息时，也可以直接回答。
- 🎛️ **你决定它什么时候开口**：默认只听不说；喊「阿明阿明」、点「让阿明发言 / 回答」、按 F9 都可以控制。回答完可自动回到静默。
- 📝 **边开边记**：实时转写带时间标记，支持关键词查找高亮、★ 标重点、说话人一键改名、复制记录，以及不外放的文字「问会议记录」。
- 📎 **会前背景资料**：可导入 PPT、Excel、Word、PDF、TXT、Markdown 和图片，由大模型提炼后再给会中讨论和会后总结参考。
- 📄 **会后一份 Word**：文件名带日期、开始时间和会议主题。内容包括参会人识别、说话人改名对照、会中标记的重点、总结（含分歧共识与待办），以及按时间顺序和按说话人分开的发言记录。
- 🧩 **5 套纪要模板**：通用、项目周会/站会、商务洽谈/客户沟通、方案评审/头脑风暴、面试沟通/候选人评估。
- 🗂️ **多场会议历史库**：每场单独保存，跨场全文搜索，可按当前模板重新生成 Word。
- 🔌 **3 个实时语音模型**：Google Gemini Live（默认）、阿里云百炼 Qwen、字节跳动 豆包 Realtime，**作者已全部跑通**。

仅支持 Windows。

macOS 版 / macOS edition：[mac-meeting-assistant](https://github.com/mumu-2025/mac-meeting-assistant)。**Windows 版真机测试非常顺利。Mac 版暂未真机测试。** / The Windows edition tested very well on a real machine. The Mac edition has not yet been tested on a real Mac.

![阿明主界面 v2.7.1 / Main window v2.7.1](screenshots/main-window.png)

阿明 v2.7.1 的 Windows 主界面，当前模型平台为阿里云百炼 Qwen（国内），状态为已保存。API Key 已遮住。 / A-Ming v2.7.1 main window on Windows, with Alibaba Cloud Qwen selected and the settings saved. The API key is masked.

![模型平台下拉 / Model platform list](screenshots/model-platforms.png)

模型平台下拉的三项：Google Gemini Live（默认）、阿里云百炼 Qwen（国内）、字节跳动 豆包 Realtime（火山引擎）。 / The model list has three choices: Google Gemini Live (default), Alibaba Cloud Qwen, and ByteDance Doubao Realtime.

![会后生成的文件 / Files created after a meeting](screenshots/after-meeting-files.png)

一场会议结束后的文件夹：带日期和开始时间的 Word 总结、总结文本、发言记录、说话人信息和分轨录音。 / A meeting folder after the meeting: a Word summary named with the date and start time, summary text, transcript, speaker information, and separate recordings.

## 说明文档 / Documentation

- [中文详细说明（v2.7.1）](README.zh.md)
- [English detailed description (v2.7.1)](README.en.md)
- Word 总结样例 / Sample Word summary：[会后总结-样例.docx](会后总结-样例.docx)

## 快速开始 / Quick start

1. 解压后双击 `start.bat`。 / Unzip, then double-click `start.bat`.
2. 在「1. 模型与密钥」选择平台、填写 API Key，点「联网测试并保存」。默认是 Google Gemini Live。 / In “模型与密钥”, choose a platform, paste the API key, and click “联网测试并保存”. The default is Google Gemini Live.
3. 选择线上会议或线下围坐和纪要模板，点「▶ 开始会议」。散会后点「■ 结束会议并总结」；若暂时不需要总结，可点「■ 仅结束会议」。 / Choose an online or in-room meeting and a summary template, then click “▶ 开始会议”. When it ends, click “■ 结束会议并总结”, or click “■ 仅结束会议” if you do not need a summary yet.

## 验证情况 / Verification

**Windows 版真机测试非常顺利。** 作者已把本版的 3 个 API 模型（Gemini Live、阿里云百炼 Qwen、字节跳动豆包 Realtime）全部跑通。真实多人会议中的说话人区分和人数估计是否准确，以及线上会议里对方能否听到阿明，仍需在真实会议中确认。

**The Windows edition tested very well on a real machine.** The author has successfully run all three API models in this version: Gemini Live, Alibaba Cloud Qwen, and ByteDance Doubao Realtime. How accurate speaker separation and the participant count are in a real multi-person meeting, and whether remote participants can hear A-Ming, still need to be confirmed in real meetings.

---

<a id="english"></a>

## English

> **More than meeting notes: A-Ming takes part in the discussion.**
> A-Ming joins your online or in-room multi-person meeting like a real colleague. It listens to everyone and, when you allow it, **completes, corrects, and improves** the points being made, in spoken language. It records the whole meeting and writes a **Word summary** afterwards.

- 🗣️ **Joins the discussion live**: realtime spoken conversation focused on filling gaps, correcting weak spots, and sharpening ideas, not reciting minutes. It can also answer questions outside the prepared material, including current information.
- 🎛️ **You decide when it speaks**: it only listens by default. Wake it by saying “阿明阿明”, click “让阿明发言 / 回答”, or press F9. After it answers, it can return to listening on its own.
- 📝 **Records as you go**: live time-stamped transcript, keyword search with highlighting, ★ key-line marks, one-click speaker renaming, copying, and text questions about the meeting record that are answered silently.
- 📎 **Background before the meeting**: import PPT, Excel, Word, PDF, TXT, Markdown, and images. A model extracts the useful points for the live discussion and the later summary.
- 📄 **One Word file afterwards**: the file name includes the date, the start time, and the meeting topic. It covers participant identification, a speaker-rename table, key moments marked in the meeting, the summary (including disagreements, consensus, and action items), and the transcript in time order and by speaker.
- 🧩 **5 summary templates**: general, project weekly / standup, business negotiation / client meeting, design review / brainstorming, and interview / candidate evaluation.
- 🗂️ **History library**: each meeting in its own folder, full-text search across meetings, and Word regeneration with the current template.
- 🔌 **3 realtime voice models**: Google Gemini Live (default), Alibaba Cloud Qwen, and ByteDance Doubao Realtime, **all run successfully by the author**.

macOS edition: [mac-meeting-assistant](https://github.com/mumu-2025/mac-meeting-assistant). **The Windows edition tested very well on a real machine. The Mac edition has not yet been tested on a real Mac.**

Windows only. Full description: [README.en.md](README.en.md) · 中文说明：[README.zh.md](README.zh.md)
