# A-Ming · Multi-person meeting voice assistant (Windows)

Version: v2.01 (2026-12-24)

[中文版](README.zh.md) · [首页 / Home](README.md)

This Windows desktop program holds a spoken conversation in the style of Gemini Live, but inside an online, remote, or in-room multi-person meeting. 阿明 (A-Ming) listens to everyone. When speaking is allowed, it completes and improves what people said, like a colleague. It records the meeting as it goes and writes a Word summary afterwards.

This release is for Windows only. Android, iPhone, Mac, and Linux are planned for later and are not available yet.

![Main window](screenshots/main-window.png)

Main window on Windows, before a meeting starts. The API key is masked.

![Files created after a meeting](screenshots/after-meeting-files.png)

Files created after a meeting: the Word summary, `summary`, `transcript`, `speakers`, and the recordings `track_ai`, `track_local_user`, and `track_remote_or_room`.

## Highlights of v2.01

- **Reduced to 3 realtime voice API providers that have been verified**: the platform list, configuration, drivers, connection test, and summary logic keep only **Google Gemini Live (default)**, **Alibaba Cloud Qwen (China)**, and **ByteDance Doubao Realtime (Volcano Engine)**. The other providers that had not been verified with real keys, and their driver files, were removed. The author has successfully run all three API models.
- **Fixed the Doubao Realtime error `45000000 unknown event name:input_audio_buffer.clear`**: checked against the Volcano Engine Seed-Realtime documentation and tested with a real API key. The unofficial `input_audio_buffer.clear` and `response.create` messages were removed (now `session.update`, plus `speech_text_buffer.commit` for a manual wake-up while silent). `response.canceled`, the AI reply events `response.output_text.delta/done`, and the cumulative user transcription `delta/completed` were added. Outgoing audio is sent in official 20 ms (640 B) chunks. The connection test now sends `voice` and ends with `session.close` to release the concurrency quota. If the after-meeting summary gets `HTTP 401` from Volcano Ark (the voice key and the Ark key are separate), it falls back to a Gemini or Alibaba Cloud Qwen key that is already filled in.
- **Fixed Alibaba Cloud Qwen “connected but 0 transcription, no response to wake-up”**: the old default model `qwen3-omni-flash-realtime-2025-09-15` was bound on the server to the retired `gummy-realtime-v1`, so nothing was transcribed and nothing was answered. The default is now **`qwen3.8-omni-flash-realtime`** (default voice **`Tina`**, audio format **`pcm`**, built-in transcription **`qwen3-asr-flash-realtime`**). A leftover `Cherry` from an old config is corrected to `Tina` automatically. The old `2025-09-15` model is still supported.
- **Separate folders and a history library**: each click on “▶ 开始会议” archives the previous meeting (recordings, transcript, and `会后总结.docx`) and starts a new folder. “历史会议” can search across folders and regenerate the Word file with the current template.
- **5 summary templates**: besides the standard template, the project weekly / standup, business negotiation / client, design review / brainstorming, and interview templates keep all sections of the standard Word summary and add a topic-specific section.
- **In-meeting tools**: “最近发言” supports keyword search with highlighting, ★ marking key lines, renaming speakers, copying the record, and asking about the meeting record in text (answered in text, not spoken aloud).

## Connecting the 3 model platforms

The live meeting needs an API that supports **realtime / streaming voice**. An ordinary text-chat plan cannot replace it. From v2.01 only the 3 platforms below remain, and the author has run all 3 successfully with real API keys. If a provider adds a new model or a dedicated endpoint, change “模型型号” and “接口地址” in the window and click “联网测试并保存”.

| Vendor | Name in the dropdown | Default model | Default endpoint | API key / env var | Status |
| --- | --- | --- | --- | --- | --- |
| **Google** | Google Gemini Live (default) | `gemini-live-1` (summary `gemini-helium`) | Managed by the official SDK | `GEMINI_API_KEY` | Verified by the author |
| **Alibaba Cloud** | 阿里云百炼 Qwen（国内） | `qwen3.8-omni-flash-realtime` (summary `qwen-plus`) | `wss://dashscope.aliyuncs.com/api-ws/v1/realtime` | `DASHSCOPE_API_KEY` | Verified by the author; old `2025-09-15` still supported |
| **ByteDance** | 字节跳动 豆包 Realtime（火山引擎） | `1.3.0.0` (summary `doubao-1-5-pro-32k-250115`, falls back to Gemini / Qwen on failure) | `wss://openspeech.bytedance.com/api/v3/realtime` | `VOLC_API_KEY` | Verified by the author |

1. **Google Gemini Live (default)**: get `GEMINI_API_KEY` from Google AI Studio. The endpoint is managed by the official `google-genai` SDK and does not need to be entered.
2. **Alibaba Cloud Qwen (direct connection in mainland China)**: enable the model in the Alibaba Cloud Model Studio console and create `DASHSCOPE_API_KEY`. Defaults: `qwen3.8-omni-flash-realtime`, voice `Tina`, format `pcm`, transcription `qwen3-asr-flash-realtime`. For a workspace-specific domain, enter its `wss://` address in “接口地址”.
3. **ByteDance Doubao Realtime (Volcano Engine)**: documentation at `https://docs.volcengine.com/docs/doubao-voice/seedrealtime?lang=zh`. Apply for an **API Key** in the Volcano Engine Doubao voice console; the old AppID / AccessKey pair is no longer needed. Enter the version code **`1.3.0.0`** as the model; the marketing name `Doubao-Seed-Realtime-1.0` returns `IllegalModel`.

## How to use it (three steps)

1. Unzip and double-click **start.bat**. If Python or required packages are missing, the program first shows an explanation and a download list. It checks, downloads, and installs only after you agree.
2. On first launch, in “1. 模型与密钥” at the top of the window:
   - Read “购买 API 前请看” to confirm the chosen model supports realtime spoken conversation.
   - Choose a platform (Google Gemini Live by default, or Alibaba Cloud Qwen or ByteDance Doubao Realtime) and enter its API key.
   - Click “联网测试并保存”, and start once the connection succeeds.
3. In “2. 会议控制”, choose the scene (online meeting or in-room meeting) and a summary template, then click “▶ 开始会议”. When the meeting ends, click “■ 结束会议并总结”; the program archives the meeting and writes the Word summary.

No files need to be copied or edited in Notepad. The model and key are entered in the window and saved on this computer. To change the model or key later, open “模型与密钥”, edit, and save again. Do not share files that contain a real key, and do not upload `.env` or `config.yaml`.

## First start: check, agree, then download

1. **Quick check first**: if a usable Python and all packages are already present, the window opens directly and nothing is downloaded.
2. **Explanation**: if something is missing, the program explains what it needs (internet access, where files come from, no PATH changes, no drivers, nothing downloaded without consent).
3. **Download list**: lists files that may be needed, with name, purpose, and size. Type **Y** to continue or **N** to exit. With N, nothing is downloaded or installed.
4. **Check this computer**: only after consent does it check for Python 3.10 or later and for each package and its version.
5. **Results**: lists what is missing and what needs an upgrade, and asks once more.
6. **Download and install one by one**, then open the program window.

If Python 3.10+ is already installed, it is used even when it is not on PATH, and Python is not downloaded again. Only when no usable Python 3.10+ is found does the program download the official Python installer and install it into `runtime\python` inside the program folder, without changing PATH. The program does not install a virtual audio cable, VB-Cable, Voicemeeter, or any driver. The speaker model `models\speaker_campplus_zh_cn_16k.onnx` is included and does not need to be downloaded.

## Before buying an API: which models support realtime voice

The meeting needs a model and API that support realtime spoken conversation. Ordinary text-chat models cannot be used for the live meeting. API usage is billed separately from a web membership.

| Choice | Model used in the meeting | Models that support realtime voice | Common models that cannot be used live |
| --- | --- | --- | --- |
| Google Gemini (default) | `gemini-live-1` | `gemini-live-1`; `gemini-4-live` is also a realtime voice model | Text models such as `gemini-helium` (used for the after-meeting summary) |
| Alibaba Cloud Qwen | `qwen3.8-omni-flash-realtime` | The Qwen-Omni-Realtime series | Text models such as `qwen-plus` |
| ByteDance Doubao Realtime | Version code `1.3.0.0` | Volcano Engine SeedRealtime / Doubao realtime voice dialogue | Doubao text models (doubao-pro, etc.); the voice key and the Ark summary key are separate |

## When a connection fails

If the API cannot be used, the window explains the reason in Chinese instead of only saying “connection failed”. It can distinguish: no API key, invalid API key, key without permission, model name missing or retired, model does not support realtime voice, account or billing not enabled, quota used up or too many requests, network or region restriction, wrong endpoint, and provider server errors. Each explanation includes the provider’s original response; when the reason cannot be determined, it says so.

For an invalid key, missing permission, missing model, unsupported realtime voice, or region restriction, the program stops instead of reconnecting repeatedly.

## Buttons in the window

- **让阿明说话 / 让阿明先别说**: A-Ming is silent by default and only listens. When speaking is allowed, it responds to what people just said and completes or improves their points. F9 toggles this too. Someone saying “阿明” does not by itself allow it to speak.
- **结束会议并生成总结**: ends the meeting, identifies speakers, writes the Word file “会后总结.docx”, and opens its folder.
- **打开总结文件夹**: shows earlier summaries and records.
- **模型与密钥**: choose the model, enter the API key, and read the notes about buying an API.

## After-meeting summary (Word)

Each meeting folder is under `sessions`. The summary file is “会后总结.docx” and contains:

1. Participant identification: how many real people spoke, not counting A-Ming.
2. The summary.
3. The transcript in time order.
4. The transcript grouped by speaker.

Each line is marked with the time since the meeting started, for example [03:25]. A remote line that cannot be assigned reliably is labeled 「对方，未能区分是哪一位」. The text records `transcript.md` / `transcript.jsonl` are kept as well. Chinese, English, and numbers in the Word file use Microsoft YaHei. A sample is included as `会后总结-样例.docx`.

A finished folder usually also has `summary.md`, `speakers`, the separate recordings `track_ai.wav`, `track_local_user.wav`, and `track_remote_or_room.wav`, and `meta`.

## How the number of people is estimated

- No voice enrollment before the meeting, and no need to enter the number of people.
- The local user is separated through the microphone.
- Remote voices are mixed in the system-audio loopback. A local Chinese speaker model included with the program groups remote speech by voice similarity and estimates how many remote people there are.
- It updates about every 20 seconds during the meeting and runs a full analysis after it ends.

This is an automatic estimate. Similar voices, people talking at once, poor network audio, or speakerphone leakage can make the count and assignment wrong.

## Sound

- Hearing remote participants: the Windows system-audio loopback, with no virtual cable needed.
- Hearing the local user: the local microphone.
- People at this computer can hear A-Ming.
- Without a virtual audio cable, online meeting software usually does not pick up A-Ming from the speakers, so remote participants usually cannot hear A-Ming. The program does not install a driver.

## Other

- After a disconnection the program reconnects automatically and passes the speech from before the drop to the model so it can continue the discussion. It does not keep retrying for an invalid API key.
- A local program API is served only on 127.0.0.1:8765: status, start/end meeting, allow/forbid speaking, read the record, generate the summary.
- Saved keys stay on this computer. Do not share files that contain keys or upload them to GitHub.

## Verification

The author has successfully run all three API models kept in this version: **Google Gemini Live**, **Alibaba Cloud Qwen**, and **ByteDance Doubao Realtime**. All three were verified for the connection test, realtime transcription, voice wake-up, spoken AI replies, and the after-meeting summary.

Not yet verified: how accurate the participant count is in a real multi-person meeting, and whether remote participants in an online meeting can hear A-Ming. These need testing in a real meeting.
