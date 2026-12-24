# 阿明 · 多人会议里的 AI 参会同事（Windows，v2.01） / A-Ming · An AI colleague for your multi-person meetings (Windows, v2.01)

**中文** · [English below](#english) · [中文详细说明](README.zh.md) · [English detailed description](README.en.md)

> **不只是记录会议，而是参与讨论。**
> 阿明像一位真人同事一样，坐进你的线上或线下多人会议：听各方发言，在你允许时用口语**补全、纠偏、优化**大家的观点；全程自动记录；散会后一键生成 **Word 总结**。

- 🗣️ **会中参与讨论**：实时语音对话，重点是补全遗漏、纠正偏差、完善观点，而不是复述流水账。
- 🎛️ **你决定它什么时候开口**：默认只听不说；喊「阿明阿明」唤醒、点「手动唤醒接话」、按 F9 都可以控制。
- 📝 **边开边记**：实时转写带时间标记，支持关键词查找高亮、★ 标重点、说话人改名、复制记录，以及不外放的文字「问会议记录」。
- 📄 **会后一份 Word**：参会人识别、会中标记的重点、总结（含分歧共识与待办）、按时间顺序和按说话人分开的发言记录。
- 🧩 **5 套纪要模板**：通用、项目周会/站会、商务洽谈/客户沟通、方案评审/头脑风暴、面试沟通/候选人评估。
- 🗂️ **多场会议历史库**：每场单独保存，跨场全文搜索，可按当前模板重新生成 Word。
- 🔌 **3 个实时语音模型**：Google Gemini Live（默认）、阿里云百炼 Qwen、字节跳动 豆包 Realtime，**作者已全部跑通**。

仅支持 Windows。

![阿明主界面 / Main window](screenshots/main-window.png)

阿明的 Windows 主界面。API Key 已遮住。 / A-Ming’s main window on Windows. The API key is masked.

![会后生成的文件 / Files created after a meeting](screenshots/after-meeting-files.png)

一场会议结束后的文件夹：Word 总结、总结文本、发言记录、说话人信息和分轨录音。 / A meeting folder after the meeting: Word summary, summary text, transcript, speaker information, and separate recordings.

## 说明文档 / Documentation

- [中文详细说明（v2.01）](README.zh.md)
- [English detailed description (v2.01)](README.en.md)
- Word 总结样例 / Sample Word summary：[会后总结-样例.docx](会后总结-样例.docx)

## 快速开始 / Quick start

1. 解压后双击 `start.bat`。 / Unzip, then double-click `start.bat`.
2. 在「1. 模型与密钥」选择平台、填写 API Key，点「联网测试并保存」。默认是 Google Gemini Live。 / In “模型与密钥”, choose a platform, paste the API key, and click “联网测试并保存”. The default is Google Gemini Live.
3. 选择线上会议或线下围坐和纪要模板，点「▶ 开始会议」。散会后点「■ 结束会议并总结」。 / Choose an online or in-room meeting and a summary template, then click “▶ 开始会议”. When it ends, click “■ 结束会议并总结”.

## 验证情况 / Verification

作者已把本版的 3 个 API 模型（Gemini、Qwen、豆包）全部跑通。真实多人会议中的说话人区分和人数估计是否准确，以及线上会议里对方能否听到阿明，仍需在真实会议中确认。

The author has successfully run all three API models in this version (Gemini, Qwen, and Doubao). How accurate speaker separation and the participant count are in a real multi-person meeting, and whether remote participants can hear A-Ming, still need to be confirmed in real meetings.

---

<a id="english"></a>

## English

> **More than meeting notes: A-Ming takes part in the discussion.**
> A-Ming joins your online or in-room multi-person meeting like a real colleague. It listens to everyone and, when you allow it, **completes, corrects, and improves** the points being made, in spoken language. It records the whole meeting and writes a **Word summary** with one click afterwards.

- 🗣️ **Joins the discussion live**: realtime spoken conversation focused on filling gaps, correcting weak spots, and sharpening ideas, not reciting minutes.
- 🎛️ **You decide when it speaks**: it only listens by default. Wake it by saying “阿明阿明”, click “手动唤醒接话”, or press F9.
- 📝 **Records as you go**: live time-stamped transcript, keyword search with highlighting, ★ key-line marks, speaker renaming, copying, and text questions about the meeting record that are answered silently.
- 📄 **One Word file afterwards**: participant identification, key moments marked in the meeting, the summary (including disagreements, consensus, and action items), and the transcript in time order and by speaker.
- 🧩 **5 summary templates**: general, project weekly / standup, business negotiation / client meeting, design review / brainstorming, and interview / candidate evaluation.
- 🗂️ **History library**: each meeting in its own folder, full-text search across meetings, and Word regeneration with the current template.
- 🔌 **3 realtime voice models**: Google Gemini Live (default), Alibaba Cloud Qwen, and ByteDance Doubao Realtime, **all run successfully by the author**.

Windows only. Full description: [README.en.md](README.en.md) · 中文说明：[README.zh.md](README.zh.md)
