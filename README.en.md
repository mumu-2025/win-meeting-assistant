# A-Ming · Multi-person meeting voice assistant (Windows)

Version: v1.3 (2026-12-23)

This Windows desktop program holds a spoken conversation in the style of Gemini Live, but inside a multi-person meeting. 阿明 (A-Ming) listens to everyone. It stays silent by default. When speaking is allowed, it completes and improves what people just said. It records the meeting and writes a Word summary afterwards.

This release is for Windows only.

![Main window](screenshots/main-window.png)

Main window on Windows, before a meeting starts. The API key is masked.

![Files created after a meeting](screenshots/after-meeting-files.png)

Files created after a meeting: the Word summary, `summary`, `transcript`, `speakers`, and the recordings `track_ai`, `track_local_user`, and `track_remote_or_room`.

## What it does

- A-Ming is an extra participant, not only a transcript.
- It is muted by default and only listens. It speaks after speaking is allowed.
- During the meeting you can search the transcript, mark key lines, rename speakers, copy the record, and ask about the meeting record in text, without playing an answer out loud.
- After the meeting it writes `会后总结.docx`. If the summary request fails, the recorded transcript is still kept when possible.
- “开启下一场会议” archives the previous meeting and starts the next one in a new folder. Past meetings can be searched across folders, and a Word summary can be generated again with the current template.

## How to use it

1. Unzip and double-click `start.bat`. If Python or required packages are missing, the program first shows an explanation and a download list. It downloads and installs only after you agree.
2. In “1. 模型与密钥”, choose a platform, paste the API key, and click “联网测试并保存”. The default is Google Gemini Live, model `gemini-live-1`.
3. In “2. 会议控制”, choose an online meeting or an in-room meeting, and choose a summary template. Click “开始会议”.
4. Clear “阿明禁言” when A-Ming should speak. Leave it checked when A-Ming should only listen.
5. When the meeting ends, click “结束会议并总结”, or click “开启下一场会议”.

The model and key are entered in the window and saved on this computer. Do not share files that contain a real key, and do not upload `.env` or `config.yaml`.

## First start

After `start.bat` is double-clicked:

1. If a usable Python and the required packages are already present, the window opens and nothing is downloaded.
2. If something is missing, the program shows what it needs and a list of files, with name, purpose, and size. Type `Y` to continue, or `N` to exit without downloading or installing.
3. Only after that agreement does it check for Python 3.10 or later and for each package.
4. It lists what is missing or needs an upgrade, and asks once more. Installation starts only after the second agreement.
5. The program window opens when installation finishes.

If Python 3.10 or later is already installed, it is used even when it is not on PATH. Python is downloaded only when no usable installation is found. The program does not change PATH, and it does not install a virtual audio cable, VB-Cable, Voicemeeter, or any driver.

The speaker model `models/speaker_campplus_zh_cn_16k.onnx` is included and does not need a separate download.

## Model platforms

The default is Google Gemini Live. The window can also select Alibaba Cloud Qwen, Doubao, Tencent Hunyuan, iFLYTEK, DeepSeek, Fun-Audio-Chat, Zhipu, StepFun, OpenAI or a compatible endpoint, and xAI Grok Voice. The model name and endpoint can be changed.

Except for Gemini, the APIs of the other engines have not been tested. The code has four engines: Gemini Live, Qwen Realtime, a DeepSeek pipeline of speech recognition, chat, and speech synthesis, and one OpenAI-compatible realtime interface. Doubao, Hunyuan, iFLYTEK, Zhipu, StepFun, xAI, Fun-Audio, and OpenAI use that compatible interface.

The meeting needs a model that supports realtime spoken conversation. An ordinary text chat model cannot be used for the live meeting. API usage is billed separately from a web membership.

If the key is wrong, lacks permission, or the model does not exist or does not support realtime speech, the window explains the reason in Chinese and shows the provider’s original response.

## Recording during the meeting

- An online meeting uses the microphone and the Windows system-audio loopback. Hearing remote participants does not require a virtual cable.
- An in-room meeting mainly uses the microphone.
- There is no voice enrollment before the meeting, and the number of people is not entered by hand.
- If a remote line cannot be assigned reliably, it is labeled 「对方，未能区分是哪一位」. A-Ming is listed separately and is not counted as a person.
- Each line is marked with the time since the meeting started, for example `[03:25]`.

Speaker separation is an automatic estimate. It can be wrong when voices are similar, people talk over each other, audio quality is poor, or a speakerphone leaks into the microphone.

## Sound

- People at this computer can hear A-Ming.
- Without a virtual audio cable, online meeting software usually does not pick up A-Ming from the speakers, so remote participants usually cannot hear A-Ming. The program does not install a driver.
- With speakers, the microphone can still pick up A-Ming. While A-Ming is speaking, the program reduces loopback of that playback. This is not full echo cancellation.

## Files after the meeting

A finished meeting folder usually contains:

- `会后总结.docx`: the Word summary
- `summary.md`: the summary text
- `transcript.md` and `transcript.jsonl`: the transcript
- `speakers`: speaker information
- `track_ai.wav`, `track_local_user.wav`, and `track_remote_or_room.wav`: separate recordings
- `meta`: information about that meeting

Chinese, English, and numbers in the Word file use Microsoft YaHei. A sample is included as `会后总结-样例.docx`.

## Verification

On 2026-12-23 the author reported a successful test on a real Windows PC with Gemini. The main-window screenshot and the after-meeting file list above may be published. Except for Gemini, the APIs of the other engines have not been tested.

That report did not confirm every other platform, whether remote participants can hear A-Ming, or how accurate speaker separation is in a real multi-person meeting.

## Cost-related behavior

- Local silence detection sends less silence to the model. Recordings are still saved in full.
- While muted, some platforms turn off automatic replies, so listening does not generate unused speech.
- Gemini uses context compression, so a long meeting does not keep growing the history in the same way.
- A-Ming is brief by default, and can speak a little longer when completing or correcting a point.
