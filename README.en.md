# A-Ming · An AI colleague for your multi-person meetings (Windows)

> **More than meeting notes: A-Ming takes part in the discussion.** A-Ming joins your online or in-room multi-person meeting like a real colleague. It listens to everyone and, when you allow it, completes, corrects, and improves the points being made, in spoken language. It records the whole meeting and writes a Word summary when the meeting ends.

Version: v2.7.1 (2026-12-25) · Windows only · [中文版](README.zh.md) · [Home / 首页](README.md)

macOS edition: [mac-meeting-assistant](https://github.com/mumu-2025/mac-meeting-assistant). **The Windows edition tested very well on a real machine. The Mac edition has not yet been tested on a real Mac.** / macOS 版：[mac-meeting-assistant](https://github.com/mumu-2025/mac-meeting-assistant)。**Windows 版真机测试非常顺利。Mac 版暂未真机测试。**

![Main window v2.7.1](screenshots/main-window.png)

A-Ming v2.7.1 main window on Windows: choose a model, start the meeting, control when A-Ming speaks, and follow the latest lines. Alibaba Cloud Qwen is selected and the settings are saved. The API key is masked.

![Model platform list](screenshots/model-platforms.png)

The model list has three choices: Google Gemini Live (default), Alibaba Cloud Qwen, and ByteDance Doubao Realtime.

## Why A-Ming

- **Note-taking tools help after the meeting. A-Ming helps during it.** Transcription and minutes tools record what was said. A-Ming’s main job is to use what each person has already said to fill gaps, point out weak spots, and improve the discussion while it is happening.
- **You decide when it speaks.** A-Ming only listens by default and does not interrupt. It joins the discussion when you let it.
- **When the meeting ends, the material is ready.** No need to go back through recordings and notes: you get a Word document with time-stamped lines, grouped by speaker.

## Key features

### 🗣️ During the meeting: joins the discussion like a colleague
- **Realtime voice conversation**: spoken back-and-forth in the style of Gemini Live. A-Ming hears everyone and answers by voice.
- **Complete / correct / improve**: instead of repeating the discussion, A-Ming adds what is missing, corrects what is off, and sharpens ideas. It speaks briefly, mainly when the discussion stalls, becomes one-sided, or someone calls on it.
- **Several ways to control speaking**:
  - With 「阿明禁言」 (mute A-Ming) checked, A-Ming only listens and will not speak even if called.
  - With it unchecked, A-Ming listens quietly. Say 「阿明阿明」 or 「请阿明回答」 to wake it to answer.
  - Click 「让阿明发言 / 回答」, or press **F9** to toggle mute. With 「回答完自动静默」 checked, A-Ming goes back to recording only after it finishes an answer.
  - While it is answering, say 「阿明暂停回答」 to stop it at once and return it to listening. If someone is speaking, A-Ming yields.
- **Prepare before the meeting**: enter the topic and a glossary of special terms (to reduce misrecognition). Paste background material, or click 「导入文件（大模型解析）…」 to import PPT (`.pptx`), Excel (`.xlsx`, including formulas), CSV, Word (`.docx`, including embedded images), PDF (including scanned pages), TXT, Markdown, and images. Older `.doc` / `.ppt` / `.xls` files must first be saved in the newer format. Background material is capped at 8,000 characters; going over that shows a warning instead of silently dropping text.
- **Live web search**: on by default. When a question is outside the prepared material or needs current information, A-Ming can answer it directly, using the prepared material together with search results, instead of steering the question back to the meeting topic.

### 📝 During the meeting: record and tidy as you go
- **Live transcript**, each line marked with the time since the meeting started, for example [03:25].
- **Search** with keyword highlighting, **★ mark key lines**, **rename speakers**, and **copy the record**.
- **One-click speaker rename**: click 「说话人改名」 during the meeting, or use the rename window that opens after 「■ 结束会议并总结」. Each row shows one or two original sentences so you can tell who is who. After a rename, that speaker’s later lines keep the new name. If voice matching split one person into two labels and you give both rows the same name, they become `A1` and `A2`, and the change can be undone. In the window shown when ending the meeting, 「跳过，直接生成」 (skip and generate) is the default button.
- **Silently “ask the meeting record”**: ask about the current meeting in text and get a text answer, with nothing played aloud and no interruption.
- **Hide from screen sharing**: when turned on, A-Ming’s window is not visible in screen sharing or screen recording. This does not share the screen with other people.

### 📄 After the meeting: a Word summary you can use right away
Click 「■ 结束会议并总结」 when the meeting ends. Recording stops, speakers are identified, the rename window opens, and then the Word file is written. The file name is `日期_开始时间_会议主题的会后总结.docx`, for example `20261225_1205_会后总结.docx`. The document header and page header show the start time, end time, and duration.

If you do not need a summary yet, click 「■ 仅结束会议」. The recording and transcript are still saved, and the button later becomes 「生成本场 Word 总结」, so the Word file can be created afterwards.

The Word file contains:

1. **Participant identification**: how many real people spoke (A-Ming is not counted).
2. **Speaker rename table**, when names were changed: the original label, the name entered, the name shown in the text, and a note.
3. **Key moments marked during the meeting**: included when you marked ★ lines; these are given priority in the summary.
4. **The summary**: topic, each side’s position, points A-Ming added, disagreements and consensus, action items, and more.
5. **The transcript in time order**.
6. **The transcript grouped by speaker**.

**5 summary templates**, one per type of meeting:

| Template | Extra content |
| --- | --- |
| General meeting minutes (standard) | The standard summary |
| Project weekly / standup | Progress this week, risks and blockers, issues needing coordination, next week’s plan |
| Business negotiation / client meeting | Client needs and pain points, budget and timeline signals, commitments made, objections and next follow-up |
| Design review / brainstorming | Problem breakdown, candidate ideas and reasons for and against, feasibility, decisions and assumptions to verify |
| Interview / candidate evaluation | Candidate highlights, key questions and answers, role fit, doubts and suggested next steps |

Chinese, English, and numbers in the Word file use Microsoft YaHei. See the sample [会后总结-样例.docx](会后总结-样例.docx).

![Files created after a meeting](screenshots/after-meeting-files.png)

A meeting folder after the meeting: a Word summary named with the date and start time (in this picture, `20261225_1205_会后总结.docx`), `summary.md`, the transcript, speaker information, and separate recordings.

### 🗂️ Multiple meetings and a history library
- Each meeting is saved in its own folder. Clicking 「▶ 开始会议」 again archives the previous meeting and starts a new one.
- 「历史会议」 (past meetings) supports **full-text search across meetings**. You can open any past meeting, ask questions about it, and **regenerate its Word file with the current template**.

### 🔌 3 realtime voice models, all run successfully by the author
v2.7.1 uses 3 realtime voice APIs: **Google Gemini Live (default)**, **Alibaba Cloud Qwen**, and **ByteDance Doubao Realtime**. The author has successfully run all three.

## Start in three steps

1. Unzip and double-click **start.bat**. If Python or required packages are missing, the program first shows an explanation and a download list. It checks, downloads, and installs only after you agree.
2. In 「1. 模型与密钥」 at the top of the window, choose a platform (Google Gemini Live by default), enter its API key, and click 「联网测试并保存」.
3. In 「2. 会议控制」, choose the scene (online meeting or in-room meeting) and a summary template, then click 「▶ 开始会议」. When the meeting ends, click 「■ 结束会议并总结」. If you do not need a summary yet, click 「■ 仅结束会议」.

No files need to be copied or edited by hand. The model and key are entered in the window and saved on this computer. Do not share files that contain a real key, and do not upload `.env` or `config.yaml`.

## Connecting the 3 model platforms

The live meeting needs an API that supports **realtime / streaming voice**. Ordinary text-chat models cannot replace it.

| Vendor | Name in the dropdown | Default model | Default endpoint | API key / env var |
| --- | --- | --- | --- | --- |
| **Google** | Google Gemini Live (default) | `gemini-live-1` (summary `gemini-helium`) | Managed by the official SDK | `GEMINI_API_KEY` |
| **Alibaba Cloud** | 阿里云百炼 Qwen（国内） | `qwen3.8-omni-flash-realtime` (summary `qwen-plus`) | `wss://dashscope.aliyuncs.com/api-ws/v1/realtime` | `DASHSCOPE_API_KEY` |
| **ByteDance** | 字节跳动 豆包 Realtime（火山引擎） | `1.3.0.0` (summary `doubao-1-5-pro-32k-250115`, falls back to Gemini / Qwen on failure) | `wss://openspeech.bytedance.com/api/v3/realtime` | `VOLC_API_KEY` |

- **Google Gemini Live**: get `GEMINI_API_KEY` from Google AI Studio.
- **Alibaba Cloud Qwen**: enable the model in the Alibaba Cloud Model Studio console and create `DASHSCOPE_API_KEY`. Default voice `Tina`, audio format `pcm`, transcription `qwen3-asr-flash-realtime`; the old `2025-09-15` model is still supported.
- **ByteDance Doubao Realtime**: documentation `https://docs.volcengine.com/docs/doubao-voice/seedrealtime?lang=zh`. Get the API key from the Volcengine Doubao voice console. Enter the version code `1.3.0.0`. Entering the marketing name `Doubao-Seed-Realtime-1.0` returns `IllegalModel`.

API usage is billed separately from a web membership.

## First launch: check, then download only after you agree

1. If a usable Python is already installed and every package is present, the window opens directly and nothing is downloaded.
2. If something is missing, the program first shows an explanation and a download list (name, purpose, and size). Enter **Y** to continue, or **N** to quit without downloading or installing.
3. Only after you agree does it check for Python 3.10 or later and each package, list what is missing or needs an upgrade, and ask once more.
4. It downloads and installs one item at a time, then opens the program window.

If Python 3.10+ is already installed, it is used even when it is not on PATH, and Python is not downloaded again. Only when no usable Python 3.10+ is found does the program install Python into `runtime\python` inside its own folder, without changing the system PATH. It does not install a virtual audio cable, VB-Cable, Voicemeeter, or any driver. The speaker model `models\speaker_campplus_zh_cn_16k.onnx` is included.

## When a connection fails

If the API cannot be used, the window explains why in Chinese, for example: no key, invalid key, no permission, model missing or retired, model does not support realtime voice, the account or billing has not enabled the API, quota used up or too many requests, network or region limits, endpoint mismatch, or a service error. It also shows the original response. Invalid keys and similar cases are not retried in a loop.

## Recording and speakers

- An online meeting uses the microphone and the Windows system-audio loopback, so hearing remote participants needs no virtual cable. An in-room meeting mainly uses the microphone.
- No voice enrollment before the meeting, and no need to enter the number of people. A local Chinese speaker model included with the program estimates how many remote people there are by voice similarity.
- A remote line that cannot be assigned reliably is labeled 「对方，未能区分是哪一位」.
- A meeting folder usually also has `summary.md`, `transcript.md`, `transcript.jsonl`, `speakers`, the separate recordings `track_ai.wav`, `track_local_user.wav`, and `track_remote_or_room.wav`, and `meta`.

## Other

- After a disconnection the program reconnects automatically and passes the speech from before the drop to the model so it can continue the discussion.
- A local program API is served only on 127.0.0.1:8765: status, start/end meeting, allow/forbid speaking, read the record, generate the summary.
- Saved keys stay on this computer.

## Verification and notes

- **The Windows edition tested very well on a real machine.**
- **Verified**: the author has successfully run all three API models in this version: **Google Gemini Live**, **Alibaba Cloud Qwen**, and **ByteDance Doubao Realtime**.
- **Still to confirm in real meetings**: how accurate speaker separation and the participant count are in a real multi-person meeting, and whether remote participants in an online meeting can hear A-Ming.
- Speaker separation is an automatic estimate. Similar voices, people talking at once, poor audio, or speakerphone leakage can make it wrong.
- People at this computer can hear A-Ming. Without a virtual audio cable, online meeting software usually does not pick up A-Ming from the speakers, so remote participants usually cannot hear A-Ming. The program does not install a driver.
