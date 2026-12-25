from __future__ import annotations

import queue
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np


TARGET_IN_RATE = 16000
TARGET_OUT_RATE = 24000
LOOPBACK_GATE_TAIL_SEC = 0.4

# Windows WASAPI 常用可接受采样率：设备报告速率无效时按此阶梯回退重试
_SAFE_RATES = (48000, 44100, 16000, 8000, 96000)
# PortAudio 错误码
_PA_INVALID_SAMPLE_RATE = -9997
_PA_UNANTICIPATED_HOST_ERROR = -9999


def _lowpass_ma(audio: np.ndarray, src_rate: int, cutoff_hz: float) -> np.ndarray:
    """Cheap moving-average low-pass before downsampling (anti-alias)."""
    if len(audio) == 0:
        return audio.astype(np.float32, copy=False)
    # Window length ~ 1 / cutoff, clamped for stability on short frames.
    win = max(3, int(round(src_rate / max(cutoff_hz, 1.0))))
    if win % 2 == 0:
        win += 1
    if win >= len(audio):
        return audio.astype(np.float32, copy=False)
    kernel = np.ones(win, dtype=np.float32) / float(win)
    padded = np.pad(audio.astype(np.float32, copy=False), (win // 2, win // 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid").astype(np.float32)


def resample_mono(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Resample mono float audio with a light anti-alias filter when downsampling.

    Avoids a heavy SciPy dependency; uses moving-average low-pass then linear
    interpolation. Better than bare np.interp for 48k→16k meeting audio.
    """
    if src_rate == dst_rate or len(audio) == 0:
        return audio.astype(np.float32, copy=False)
    src = int(src_rate)
    dst = int(dst_rate)
    x = audio.astype(np.float32, copy=False)
    if dst < src:
        # Cut slightly below destination Nyquist.
        x = _lowpass_ma(x, src, cutoff_hz=0.45 * dst)
    new_len = int(round(len(x) * dst / src))
    if new_len <= 0:
        return np.zeros(0, dtype=np.float32)
    if len(x) == 1:
        return np.full(new_len, x[0], dtype=np.float32)
    x_old = np.linspace(0.0, 1.0, num=len(x), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
    return np.interp(x_new, x_old, x).astype(np.float32)


def to_mono_float(pcm_bytes: bytes, channels: int) -> np.ndarray:
    audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1 and len(audio) >= channels:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return audio


def float_to_pcm16(audio: np.ndarray) -> bytes:
    clipped = np.clip(audio, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


def pcm16_duration_sec(pcm16: bytes, sample_rate: int) -> float:
    if not pcm16 or sample_rate <= 0:
        return 0.0
    return (len(pcm16) // 2) / float(sample_rate)


@dataclass
class AudioChunk:
    mixed_pcm16: bytes
    mic_pcm16: bytes
    loopback_pcm16: bytes


class AudioEngine:
    """音频引擎抽象：Windows 用 WASAPI；其它平台可用 mock。"""

    def start(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def read_chunk(self, timeout_sec: float = 0.2) -> Optional[AudioChunk]:
        raise NotImplementedError

    def play_pcm24k(self, pcm16: bytes) -> None:
        raise NotImplementedError

    def stop_playback(self) -> None:
        raise NotImplementedError

    @property
    def is_playing(self) -> bool:
        return False

    def close(self) -> None:
        raise NotImplementedError

    def list_output_devices(self) -> list[str]:
        return []

    def list_input_devices(self) -> list[str]:
        return []

    def set_speakerphone_echo_guard(self, enabled: bool) -> None:
        pass


def _should_gate_mic_echo(
    *,
    echo_guard: bool,
    gated: bool,
    mic_rms_norm: float,
    play_rms_norm: float,
) -> bool:
    """Weak mic echo gate while assistant speaker is playing (speakerphone mode).

    Suppresses acoustic speaker bleed while still letting a louder near-end voice interrupt.
    """
    if not echo_guard or not gated:
        return False
    barge_in_thr = max(0.08, min(0.35, play_rms_norm * 0.75))
    return mic_rms_norm < barge_in_thr


def _coerce_rate(value, default: int = 48000) -> int:
    """把设备报告的采样率规整成合理整数；0/None/离谱值回退到默认。"""
    try:
        rate = int(value)
    except (TypeError, ValueError):
        return default
    if rate < 4000 or rate > 384000:
        return default
    return rate


def _rate_candidates(rate: int) -> list[int]:
    out: list[int] = []
    for r in (rate, *_SAFE_RATES):
        r = _coerce_rate(r)
        if r not in out:
            out.append(r)
    return out


def _open_audio_stream(pa, pyaudio, *, rate, frame_ms, **kwargs):
    """打开音频流；WASAPI 拒绝设备报告速率时按安全阶梯回退重试。

    仅对 paInvalidSampleRate(-9997) 与 paUnanticipatedHostError(-9999)
    这两种可恢复错误做回退，其余错误直接抛出。返回 (stream, actual_rate)。
    frame_ms<=0 时不传 frames_per_buffer，交给 PortAudio 自选。
    """
    candidates = _rate_candidates(rate)
    last_exc = None
    for r in candidates:
        open_kwargs = dict(kwargs)
        fpb = open_kwargs.pop("frames_per_buffer", None)
        if frame_ms > 0 and not fpb:
            fpb = max(1, int(r * frame_ms / 1000))
        if fpb:
            open_kwargs["frames_per_buffer"] = fpb
        try:
            return pa.open(format=pyaudio.paInt16, rate=r, **open_kwargs), r
        except OSError as exc:
            last_exc = exc
            if getattr(exc, "errno", 0) not in (_PA_INVALID_SAMPLE_RATE, _PA_UNANTICIPATED_HOST_ERROR):
                raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("无法打开音频流")


class MockAudioEngine(AudioEngine):
    """无声卡环境用于 API/闸门/记录逻辑自测。"""

    def __init__(self, frame_ms: int = 100, *, speakerphone_echo_guard: bool = False):
        self.frame_ms = frame_ms
        self.speakerphone_echo_guard = bool(speakerphone_echo_guard)
        self._q: queue.Queue[AudioChunk] = queue.Queue(maxsize=50)
        self._play_bytes = 0
        self._stopped = False
        self._thread: threading.Thread | None = None
        self._loop_gate_until = 0.0
        self._play_rms = 0.0
        self._play_gen = 0
        self._play_lock = threading.Lock()
        self._next_mic: np.ndarray | None = None

    def set_speakerphone_echo_guard(self, enabled: bool) -> None:
        self.speakerphone_echo_guard = bool(enabled)

    def _build_chunk(self, mic: np.ndarray, loop: np.ndarray) -> AudioChunk:
        with self._play_lock:
            gated = time.monotonic() < self._loop_gate_until
            play_rms = self._play_rms
        out_loop = np.zeros_like(loop) if gated else loop
        out_mic = mic
        if self.speakerphone_echo_guard and gated and len(mic) > 0:
            mic_rms = float(np.sqrt(np.mean(np.square(mic))))
            if _should_gate_mic_echo(
                echo_guard=self.speakerphone_echo_guard,
                gated=gated,
                mic_rms_norm=mic_rms,
                play_rms_norm=play_rms,
            ):
                out_mic = np.zeros_like(mic)
        mixed = np.clip(out_mic + out_loop, -1.0, 1.0)
        return AudioChunk(
            mixed_pcm16=float_to_pcm16(mixed),
            mic_pcm16=float_to_pcm16(out_mic),
            loopback_pcm16=float_to_pcm16(out_loop),
        )

    def start(self) -> None:
        self._stopped = False

        def _feed():
            samples = int(TARGET_IN_RATE * self.frame_ms / 1000)
            silence = np.zeros(samples, dtype=np.float32)
            while not self._stopped:
                mic = self._next_mic if self._next_mic is not None else silence
                loop = silence
                chunk = self._build_chunk(mic, loop)
                try:
                    self._q.put(chunk, timeout=0.2)
                except queue.Full:
                    pass
                time.sleep(self.frame_ms / 1000.0)

        self._thread = threading.Thread(target=_feed, daemon=True)
        self._thread.start()

    def read_chunk(self, timeout_sec: float = 0.2) -> Optional[AudioChunk]:
        try:
            return self._q.get(timeout=timeout_sec)
        except queue.Empty:
            return None

    def play_pcm24k(self, pcm16: bytes) -> None:
        self._play_bytes += len(pcm16)
        dur = pcm16_duration_sec(pcm16, TARGET_OUT_RATE)
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0 if pcm16 else np.zeros(0, dtype=np.float32)
        rms = float(np.sqrt(np.mean(np.square(audio)))) if audio.size else 0.0
        with self._play_lock:
            self._play_rms = max(rms, self._play_rms * 0.5)
            self._loop_gate_until = max(
                self._loop_gate_until,
                time.monotonic() + dur + LOOPBACK_GATE_TAIL_SEC,
            )

    @property
    def is_playing(self) -> bool:
        with self._play_lock:
            return time.monotonic() < self._loop_gate_until

    def stop_playback(self) -> None:
        with self._play_lock:
            self._play_gen += 1
            self._loop_gate_until = 0.0
            self._play_rms = 0.0

    def close(self) -> None:
        self._stopped = True
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)


class WindowsAudioEngine(AudioEngine):
    """
    Windows WASAPI：
    - 麦克风 = 本机用户
    - loopback = 系统播放（线上会议对方/环境）
    - 混音后送给模型
    - 播放走默认扬声器或关键词匹配设备

    限制：不安装 VB-Cable / Voicemeeter 时，线上会议软件通常采集不到 AI 扬声器出声，
    对方听不到 AI；本机可以听见。

    v0.3：
    - 播阿明时对 loopback 做门控静音（含尾音），避免自回声/死循环；麦克风不停。
    - 麦克风与 loopback 分线程采集；loopback 卡住时麦克风仍可用，混音侧补静音。
    """

    def __init__(
        self,
        *,
        capture_mode: str = "wasapi_mix",
        mic_gain: float = 1.0,
        loopback_gain: float = 1.2,
        input_device_keyword: str = "",
        output_device_keyword: str = "",
        meeting_output_device_keyword: str = "",
        speakerphone_echo_guard: bool = False,
        ai_output_gain: float = 1.0,
        frame_ms: int = 100,
    ):
        try:
            import pyaudiowpatch as pyaudio  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "Windows 音频需要 pyaudiowpatch。请执行: pip install pyaudiowpatch"
            ) from exc
        self.pyaudio = pyaudio
        self.capture_mode = capture_mode
        self.mic_gain = mic_gain
        self.loopback_gain = loopback_gain
        self.input_device_keyword = (input_device_keyword or "").strip().lower()
        self.output_device_keyword = (output_device_keyword or "").strip().lower()
        self.meeting_output_device_keyword = (meeting_output_device_keyword or "").strip().lower()
        self.speakerphone_echo_guard = bool(speakerphone_echo_guard)
        self.ai_output_gain = float(max(0.5, min(2.0, ai_output_gain)))
        self.frame_ms = frame_ms
        self._pa = None
        self._mic_stream = None
        self._loop_stream = None
        self._out_stream = None
        self._meeting_out_stream = None
        self._q: queue.Queue[AudioChunk] = queue.Queue(maxsize=100)
        self._mic_q: queue.Queue[bytes] = queue.Queue(maxsize=30)
        self._loop_q: queue.Queue[bytes] = queue.Queue(maxsize=30)
        self._bridge_ai_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=60)
        self._play_q: queue.Queue[tuple[int, bytes, float, float]] = queue.Queue(maxsize=400)
        self._play_gen: int = 0
        self._writing_audio: bool = False
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._mic_rate = TARGET_IN_RATE
        self._mic_channels = 1
        self._loop_rate = TARGET_IN_RATE
        self._loop_channels = 1
        self._out_rate = TARGET_OUT_RATE
        self._out_channels = 1
        self._meeting_out_rate = TARGET_IN_RATE
        self._meeting_out_channels = 1
        self._play_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = False
        self._loop_gate_until = 0.0
        self._play_rms = 0.0

    def set_speakerphone_echo_guard(self, enabled: bool) -> None:
        self.speakerphone_echo_guard = bool(enabled)

    def start(self) -> None:
        pa = self.pyaudio.PyAudio()
        self._pa = pa
        mic_idx, self._mic_rate, self._mic_channels = self._find_mic(pa)
        out_idx, self._out_rate = self._find_output(pa)

        self._mic_stream, self._mic_rate = _open_audio_stream(
            pa, self.pyaudio,
            rate=self._mic_rate,
            frame_ms=self.frame_ms,
            channels=self._mic_channels,
            input=True,
            input_device_index=mic_idx,
        )

        if self.capture_mode != "mic_only":
            loop_idx, self._loop_rate, self._loop_channels = self._find_loopback(pa)
            # Newer PyAudioWPatch: silence_on_idle avoids blocking when speakers are quiet.
            try:
                self._loop_stream, self._loop_rate = _open_audio_stream(
                    pa, self.pyaudio,
                    rate=self._loop_rate,
                    frame_ms=self.frame_ms,
                    channels=self._loop_channels,
                    input=True,
                    input_device_index=loop_idx,
                    silence_on_idle=True,
                )
            except TypeError:
                self._loop_stream, self._loop_rate = _open_audio_stream(
                    pa, self.pyaudio,
                    rate=self._loop_rate,
                    frame_ms=self.frame_ms,
                    channels=self._loop_channels,
                    input=True,
                    input_device_index=loop_idx,
                )

        out_info = pa.get_device_info_by_index(out_idx) if out_idx is not None else pa.get_default_output_device_info()
        self._out_channels = max(1, min(2, int(out_info.get("maxOutputChannels") or 1)))
        self._out_stream, self._out_rate = _open_audio_stream(
            pa, self.pyaudio,
            rate=self._out_rate,
            frame_ms=self.frame_ms,
            channels=self._out_channels,
            output=True,
            output_device_index=out_idx,
        )

        # 可选：线上会议送音桥接（把「本机麦克风 + 阿明」混音送到虚拟声卡如 CABLE Input）
        if self.meeting_output_device_keyword:
            m_idx = _match_device_index(pa, self.pyaudio, self.meeting_output_device_keyword, is_input=False)
            if m_idx is not None and m_idx != out_idx:
                try:
                    m_info = pa.get_device_info_by_index(m_idx)
                    self._meeting_out_rate = _coerce_rate(m_info.get("defaultSampleRate"))
                    self._meeting_out_channels = max(1, min(2, int(m_info.get("maxOutputChannels") or 1)))
                    self._meeting_out_stream, self._meeting_out_rate = _open_audio_stream(
                        pa, self.pyaudio,
                        rate=self._meeting_out_rate,
                        frame_ms=self.frame_ms,
                        channels=self._meeting_out_channels,
                        output=True,
                        output_device_index=m_idx,
                    )
                    print(f"[音频] 已启用会议送音桥接：{m_info.get('name')}")
                except Exception as exc:
                    print(f"[音频] 会议送音桥接打开失败，已忽略：{exc}")
                    self._meeting_out_stream = None

        self._stop.clear()
        t_mic = threading.Thread(target=self._mic_capture_loop, daemon=True, name="mic-capture")
        t_mix = threading.Thread(target=self._mix_loop, daemon=True, name="audio-mix")
        t_play = threading.Thread(target=self._playback_loop, daemon=True, name="audio-playback")
        t_mic.start()
        t_mix.start()
        t_play.start()
        self._threads.extend([t_mic, t_mix, t_play])
        if self._loop_stream is not None:
            t_loop = threading.Thread(target=self._loop_capture_loop, daemon=True, name="loop-capture")
            t_loop.start()
            self._threads.append(t_loop)

    def list_output_devices(self) -> list[str]:
        if self._pa is None:
            return list_windows_output_devices()
        return _enumerate_devices(self._pa, self.pyaudio, is_input=False)

    def list_input_devices(self) -> list[str]:
        if self._pa is None:
            return list_windows_input_devices()
        return _enumerate_devices(self._pa, self.pyaudio, is_input=True)

    def _find_mic(self, pa) -> tuple[int, int, int]:
        if self.input_device_keyword:
            idx = _match_device_index(pa, self.pyaudio, self.input_device_keyword, is_input=True)
            if idx is not None:
                info = pa.get_device_info_by_index(idx)
                return (
                    int(info["index"]),
                    _coerce_rate(info.get("defaultSampleRate")),
                    int(info.get("maxInputChannels") or 1),
                )
        default = pa.get_default_input_device_info()
        return int(default["index"]), _coerce_rate(default.get("defaultSampleRate")), int(default.get("maxInputChannels") or 1)

    def _find_output(self, pa) -> tuple[int | None, int]:
        if self.output_device_keyword:
            idx = _match_device_index(pa, self.pyaudio, self.output_device_keyword, is_input=False)
            if idx is not None:
                info = pa.get_device_info_by_index(idx)
                return int(info["index"]), _coerce_rate(info.get("defaultSampleRate"))
        info = pa.get_default_output_device_info()
        # 若默认输出恰好是虚拟声卡且同时启用了送入会议桥接，自动避开改选物理扬声器作为本机听音。
        if self.meeting_output_device_keyword and _is_virtual_audio_device(str(info.get("name", ""))):
            for dev_name in _enumerate_devices(pa, self.pyaudio, is_input=False):
                if not _is_virtual_audio_device(dev_name):
                    alt = _match_device_index(pa, self.pyaudio, dev_name, is_input=False)
                    if alt is not None:
                        alt_info = pa.get_device_info_by_index(alt)
                        return int(alt_info["index"]), _coerce_rate(alt_info.get("defaultSampleRate"))
        return int(info["index"]), _coerce_rate(info.get("defaultSampleRate"))

    def _find_loopback(self, pa) -> tuple[int, int, int]:
        try:
            wasapi_info = pa.get_host_api_info_by_type(self.pyaudio.paWASAPI)
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("当前系统没有 WASAPI，无法系统内录。") from exc
        default_out = pa.get_device_info_by_index(int(wasapi_info["defaultOutputDevice"]))
        target_name = str(default_out.get("name", ""))
        # loopback 与输出设备同速：以默认输出设备速率为准，避免 loopback 报告 0/异常值
        out_rate = _coerce_rate(default_out.get("defaultSampleRate"))
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if not info.get("isLoopbackDevice"):
                continue
            if target_name and target_name.split(" (")[0] in str(info.get("name", "")):
                return (
                    int(info["index"]),
                    out_rate,
                    int(info.get("maxInputChannels") or 2),
                )
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if info.get("isLoopbackDevice"):
                return (
                    int(info["index"]),
                    out_rate,
                    int(info.get("maxInputChannels") or 2),
                )
        raise RuntimeError("未找到 WASAPI Loopback 设备。请确认系统音频输出可用。")

    def _put_drop_old(self, q: queue.Queue, item) -> None:
        try:
            q.put_nowait(item)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(item)
            except queue.Full:
                pass

    def _mic_capture_loop(self) -> None:
        mic_frames = max(1, int(self._mic_rate * self.frame_ms / 1000))
        while not self._stop.is_set():
            try:
                raw = self._mic_stream.read(mic_frames, exception_on_overflow=False)
                self._put_drop_old(self._mic_q, raw)
            except Exception:
                time.sleep(0.05)

    def _loop_capture_loop(self) -> None:
        loop_frames = max(1, int(self._loop_rate * self.frame_ms / 1000))
        while not self._stop.is_set():
            try:
                raw = self._loop_stream.read(loop_frames, exception_on_overflow=False)
                self._put_drop_old(self._loop_q, raw)
            except Exception:
                # Keep thread alive; mixer will feed silence if queue empties.
                time.sleep(0.05)

    def _mix_loop(self) -> None:
        target_samples = max(1, int(TARGET_IN_RATE * self.frame_ms / 1000))
        silence16 = float_to_pcm16(np.zeros(target_samples, dtype=np.float32))
        while not self._stop.is_set():
            try:
                try:
                    mic_raw = self._mic_q.get(timeout=self.frame_ms / 1000.0)
                except queue.Empty:
                    continue
                mic = to_mono_float(mic_raw, self._mic_channels) * self.mic_gain
                mic = resample_mono(mic, self._mic_rate, TARGET_IN_RATE)

                loop_raw = None
                if self._loop_stream is not None:
                    try:
                        loop_raw = self._loop_q.get_nowait()
                    except queue.Empty:
                        loop_raw = None

                if loop_raw is not None:
                    loop = to_mono_float(loop_raw, self._loop_channels) * self.loopback_gain
                    loop = resample_mono(loop, self._loop_rate, TARGET_IN_RATE)
                else:
                    loop = np.zeros(len(mic), dtype=np.float32)

                # Gate loopback while 阿明 is playing (+ tail).
                # In speakerphone mode, apply a weak mic gate so speaker bleed won't self-interrupt.
                with self._play_lock:
                    gated = time.monotonic() < self._loop_gate_until
                    play_rms = self._play_rms
                if gated:
                    loop = np.zeros_like(loop)
                    if self.speakerphone_echo_guard and len(mic) > 0:
                        mic_rms = float(np.sqrt(np.mean(np.square(mic))))
                        if _should_gate_mic_echo(
                            echo_guard=self.speakerphone_echo_guard,
                            gated=gated,
                            mic_rms_norm=mic_rms,
                            play_rms_norm=play_rms,
                        ):
                            mic = np.zeros_like(mic)

                n = min(len(mic), len(loop)) if len(loop) else len(mic)
                if n == 0:
                    continue
                mic = mic[:n]
                loop = loop[:n] if len(loop) else np.zeros(n, dtype=np.float32)

                # 若开启了会议送音桥接：将本机麦克风与阿明播音混音送到虚拟声卡
                if self._meeting_out_stream is not None:
                    try:
                        ai_frame = self._bridge_ai_q.get_nowait()
                        if len(ai_frame) < n:
                            ai_frame = np.pad(ai_frame, (0, n - len(ai_frame)))
                        else:
                            ai_frame = ai_frame[:n]
                    except queue.Empty:
                        ai_frame = np.zeros(n, dtype=np.float32)
                    bridge_mix = np.clip(mic + ai_frame, -1.0, 1.0)
                    bridge_out = resample_mono(bridge_mix, TARGET_IN_RATE, self._meeting_out_rate)
                    bridge_pcm = float_to_pcm16(bridge_out)
                    if self._meeting_out_channels == 2:
                        mono = np.frombuffer(bridge_pcm, dtype=np.int16)
                        bridge_pcm = np.column_stack([mono, mono]).reshape(-1).tobytes()
                    try:
                        self._meeting_out_stream.write(bridge_pcm)
                    except Exception:
                        pass

                mixed = np.clip(mic + loop, -1.0, 1.0)
                chunk = AudioChunk(
                    mixed_pcm16=float_to_pcm16(mixed),
                    mic_pcm16=float_to_pcm16(mic),
                    loopback_pcm16=float_to_pcm16(loop),
                )
                self._put_drop_old(self._q, chunk)
            except Exception:
                time.sleep(0.05)
                self._put_drop_old(
                    self._q,
                    AudioChunk(mixed_pcm16=silence16, mic_pcm16=silence16, loopback_pcm16=silence16),
                )

    def read_chunk(self, timeout_sec: float = 0.2) -> Optional[AudioChunk]:
        try:
            return self._q.get(timeout=timeout_sec)
        except queue.Empty:
            return None

    @property
    def is_playing(self) -> bool:
        play_q = getattr(self, "_play_q", None)
        with self._play_lock:
            has_q = (play_q is not None) and (not play_q.empty())
            writing = bool(getattr(self, "_writing_audio", False))
            gated = time.monotonic() < self._loop_gate_until
            return has_q or writing or gated

    def _playback_loop(self) -> None:
        """独立单线程串行播放 AI 语音，避免阻塞 WebSocket 读循环导致卡顿/断连。"""
        play_q = getattr(self, "_play_q", None)
        if play_q is None:
            return
        while not self._stop.is_set():
            try:
                item_gen, data, _dur, rms = play_q.get(timeout=0.05)
            except queue.Empty:
                continue
            with self._play_lock:
                cur_gen = int(getattr(self, "_play_gen", 0))
                out_s = self._out_stream
                if item_gen != cur_gen or out_s is None or self._closed:
                    continue
                self._writing_audio = True
                self._play_rms = max(rms, self._play_rms * 0.5)
            try:
                out_s.write(data)
            except Exception:
                pass
            finally:
                with self._play_lock:
                    self._writing_audio = False

    def play_pcm24k(self, pcm16: bytes) -> None:
        if not pcm16 or self._closed or self._out_stream is None:
            return
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        if self.ai_output_gain != 1.0:
            audio = np.clip(audio * self.ai_output_gain, -0.95, 0.95)
        rms = float(np.sqrt(np.mean(np.square(audio)))) if audio.size else 0.0
        if self._meeting_out_stream is not None and not self._closed:
            ai16 = resample_mono(audio, TARGET_OUT_RATE, TARGET_IN_RATE)
            step = max(1, int(TARGET_IN_RATE * self.frame_ms / 1000))
            for i in range(0, len(ai16), step):
                self._put_drop_old(self._bridge_ai_q, ai16[i:i + step])
        out_audio = resample_mono(audio, TARGET_OUT_RATE, self._out_rate)
        data = float_to_pcm16(out_audio)
        if self._out_channels == 2:
            mono = np.frombuffer(data, dtype=np.int16)
            data = np.column_stack([mono, mono]).reshape(-1).tobytes()
        dur = pcm16_duration_sec(pcm16, TARGET_OUT_RATE)
        play_q = getattr(self, "_play_q", None)
        with self._play_lock:
            out_s = self._out_stream
            if out_s is None or self._closed:
                return
            self._play_rms = max(rms, self._play_rms * 0.5)
            now = time.monotonic()
            base_t = max(self._loop_gate_until, now)
            if play_q is not None:
                self._loop_gate_until = base_t + dur + LOOPBACK_GATE_TAIL_SEC if base_t == now else base_t + dur
                gen = int(getattr(self, "_play_gen", 0))
                try:
                    play_q.put_nowait((gen, data, dur, rms))
                except queue.Full:
                    try:
                        play_q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        play_q.put_nowait((gen, data, dur, rms))
                    except queue.Full:
                        pass
                return
            try:
                out_s.write(data)
            except Exception:
                pass
            self._loop_gate_until = max(
                self._loop_gate_until,
                now + dur + LOOPBACK_GATE_TAIL_SEC,
            )

    def stop_playback(self) -> None:
        """毫秒级打断并清空待播 AI 语音队列，防止旧回复与新回复重叠。"""
        play_q = getattr(self, "_play_q", None)
        bridge_q = getattr(self, "_bridge_ai_q", None)
        with self._play_lock:
            self._play_gen = int(getattr(self, "_play_gen", 0)) + 1
            self._loop_gate_until = 0.0
            self._play_rms = 0.0
        if play_q is not None:
            while True:
                try:
                    play_q.get_nowait()
                except queue.Empty:
                    break
        if bridge_q is not None:
            while True:
                try:
                    bridge_q.get_nowait()
                except queue.Empty:
                    break

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
        self.stop_playback()

        # 先在 _play_lock 内摘下输出流，确保 play_pcm24k 不会写入正在关闭的句柄
        with self._play_lock:
            out_s, self._out_stream = self._out_stream, None
            m_s, self._meeting_out_stream = self._meeting_out_stream, None

        mic_s, self._mic_stream = self._mic_stream, None
        loop_s, self._loop_stream = self._loop_stream, None

        # 先 stop_stream() 唤醒阻塞在 WASAPI C 层 read() 的采集线程
        for stream in (mic_s, loop_s):
            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass

        threads, self._threads = list(self._threads), []
        cur = threading.current_thread()
        for t in threads:
            if t is not cur and t.is_alive():
                t.join(timeout=3.0)

        still_alive = any(t is not cur and t.is_alive() for t in threads)

        # 输出流已无写入线程持有，可安全关闭
        for stream in (out_s, m_s):
            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

        # 关键保护：绝不在仍有原生读线程存活时关闭输入流或调用 pa.terminate()，
        # 防止 Windows PortAudio 触发 Access Violation 无栈闪退。
        if not still_alive:
            for stream in (mic_s, loop_s):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            pa, self._pa = self._pa, None
            if pa is not None:
                try:
                    pa.terminate()
                except Exception:
                    pass


VIRTUAL_DEVICE_KEYWORDS = (
    "cable input",
    "vb-audio",
    "virtual cable",
    "voicemeeter",
    "blackhole",
    "virtual audio",
    "soundflower",
)


def _is_virtual_audio_device(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(k in low for k in VIRTUAL_DEVICE_KEYWORDS)


@dataclass
class SceneAudioPlan:
    scene: str
    capture_mode: str
    output_device_keyword: str
    meeting_output_device_keyword: str
    speakerphone_echo_guard: bool
    ai_output_gain: float
    virtual_device_detected: str
    route_note: str


def auto_resolve_scene_audio(
    scene: str,
    audio_cfg: dict | None = None,
    *,
    output_devices: list[str] | None = None,
) -> SceneAudioPlan:
    """根据使用场景自动决定音频采集与「送入会议」路由策略（不调整系统默认麦/扬声器，不装驱动）。"""
    cfg = dict(audio_cfg or {})
    sc = "offline" if str(scene or "").strip().lower() == "offline" else "online"
    user_out = str(cfg.get("output_device_keyword") or "").strip()
    user_bridge = str(cfg.get("meeting_output_device_keyword") or "").strip()

    if sc == "offline":
        return SceneAudioPlan(
            scene="offline",
            capture_mode="mic_only",
            output_device_keyword=user_out,
            meeting_output_device_keyword="",
            speakerphone_echo_guard=True,
            ai_output_gain=1.0,
            virtual_device_detected="",
            route_note="线下围坐模式：仅录本机麦克风，自动开启外放防回声（无需送入会议）。",
        )

    # online 线上会议
    devs = list(output_devices) if output_devices is not None else list_windows_output_devices()
    virtual_dev = next((d for d in devs if _is_virtual_audio_device(d)), "")
    real_devs = [d for d in devs if not _is_virtual_audio_device(d)]

    if user_bridge or virtual_dev:
        bridge = user_bridge or virtual_dev
        out_kw = user_out
        if not out_kw and real_devs:
            out_kw = real_devs[0]
        return SceneAudioPlan(
            scene="online",
            capture_mode="wasapi_mix",
            output_device_keyword=out_kw,
            meeting_output_device_keyword=bridge,
            speakerphone_echo_guard=bool(cfg.get("speakerphone_echo_guard", False)),
            ai_output_gain=1.0,
            virtual_device_detected=virtual_dev or bridge,
            route_note=(
                f"线上会议 · 已自动启用「{bridge}」送入会议"
                f"（会议软件麦克风选对应 Output 即可三方清晰互听）。"
            ),
        )

    return SceneAudioPlan(
        scene="online",
        capture_mode="wasapi_mix",
        output_device_keyword=user_out,
        meeting_output_device_keyword="",
        speakerphone_echo_guard=True,
        ai_output_gain=1.15,
        virtual_device_detected="",
        route_note=(
            "线上会议（自动外放互听模式）：不改动系统麦/扬声器，已自动开启防自回声。"
            "公放时对方即可听到阿明；如偏小可调低会议软件降噪，或自装免费 VB-Cable 后将自动识别。"
        ),
    )


def create_audio_engine(audio_cfg: dict) -> AudioEngine:
    mode = str(audio_cfg.get("capture_mode", "wasapi_mix")).lower()
    echo_guard = bool(audio_cfg.get("speakerphone_echo_guard", False))
    ai_gain = float(audio_cfg.get("ai_output_gain", 1.0))
    if mode == "mock" or sys.platform != "win32":
        if mode != "mock" and sys.platform != "win32":
            print("[音频] 非 Windows 环境，使用 mock 音频引擎（仅用于逻辑自测）。")
        return MockAudioEngine(speakerphone_echo_guard=echo_guard)
    return WindowsAudioEngine(
        capture_mode=mode,
        mic_gain=float(audio_cfg.get("mic_gain", 1.0)),
        loopback_gain=float(audio_cfg.get("loopback_gain", 1.2)),
        input_device_keyword=str(audio_cfg.get("input_device_keyword", "")),
        output_device_keyword=str(audio_cfg.get("output_device_keyword", "")),
        meeting_output_device_keyword=str(audio_cfg.get("meeting_output_device_keyword", "")),
        speakerphone_echo_guard=echo_guard,
        ai_output_gain=ai_gain,
    )


def _wasapi_host_index(pa, pyaudio) -> int | None:
    try:
        return int(pa.get_host_api_info_by_type(pyaudio.paWASAPI)["index"])
    except Exception:
        return None


def _enumerate_devices(pa, pyaudio, *, is_input: bool) -> list[str]:
    """Enumerate unique device names, preferring WASAPI to avoid duplicate MME/DirectSound entries."""
    wasapi_idx = _wasapi_host_index(pa, pyaudio)
    wasapi_names: list[str] = []
    all_names: list[str] = []
    for i in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(i)
        if info.get("isLoopbackDevice"):
            continue
        channels = int(info.get("maxInputChannels" if is_input else "maxOutputChannels") or 0)
        if channels <= 0:
            continue
        name = str(info.get("name", f"device-{i}")).strip()
        if not name:
            continue
        if name not in all_names:
            all_names.append(name)
        if wasapi_idx is not None and int(info.get("hostApi", -1)) == wasapi_idx and name not in wasapi_names:
            wasapi_names.append(name)
    return wasapi_names if wasapi_names else all_names


def _match_device_index(pa, pyaudio, keyword: str, *, is_input: bool) -> int | None:
    kw = (keyword or "").strip().lower()
    if not kw:
        return None
    wasapi_idx = _wasapi_host_index(pa, pyaudio)
    candidates: list[tuple[int, bool, str]] = []
    for i in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(i)
        if info.get("isLoopbackDevice"):
            continue
        channels = int(info.get("maxInputChannels" if is_input else "maxOutputChannels") or 0)
        if channels <= 0:
            continue
        name = str(info.get("name", "")).strip()
        is_wasapi = wasapi_idx is not None and int(info.get("hostApi", -1)) == wasapi_idx
        candidates.append((i, is_wasapi, name.lower()))
    # Priority: WASAPI exact -> WASAPI substring -> any exact -> any substring
    for i, is_wasapi, low in candidates:
        if is_wasapi and low == kw:
            return i
    for i, is_wasapi, low in candidates:
        if is_wasapi and kw in low:
            return i
    for i, _is_wasapi, low in candidates:
        if low == kw:
            return i
    for i, _is_wasapi, low in candidates:
        if kw in low:
            return i
    return None


def list_windows_output_devices() -> list[str]:
    """List unique output device names (preferring WASAPI) when pyaudiowpatch is available."""
    if sys.platform != "win32":
        return []
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
    except Exception:
        return []
    pa = pyaudio.PyAudio()
    try:
        return _enumerate_devices(pa, pyaudio, is_input=False)
    finally:
        pa.terminate()


def list_windows_input_devices() -> list[str]:
    """List unique input device names (preferring WASAPI) when pyaudiowpatch is available."""
    if sys.platform != "win32":
        return []
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
    except Exception:
        return []
    pa = pyaudio.PyAudio()
    try:
        return _enumerate_devices(pa, pyaudio, is_input=True)
    finally:
        pa.terminate()


def _make_test_tone_pcm16(sample_rate: int) -> bytes:
    """Gentle two-note chime (523Hz -> 659Hz, ~0.35s) with smooth fade in/out."""
    sr = max(8000, int(sample_rate))
    n1 = int(sr * 0.16)
    n_gap = int(sr * 0.03)
    n2 = int(sr * 0.18)

    def _note(freq: float, count: int) -> np.ndarray:
        t = np.arange(count, dtype=np.float32) / float(sr)
        wave = 0.22 * np.sin(2.0 * np.pi * freq * t)
        fade = min(count // 4, int(sr * 0.02))
        if fade > 1:
            env = np.ones(count, dtype=np.float32)
            env[:fade] = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            env[-fade:] = np.linspace(1.0, 0.0, fade, dtype=np.float32)
            wave *= env
        return wave

    full = np.concatenate([_note(523.25, n1), np.zeros(n_gap, dtype=np.float32), _note(659.25, n2)])
    return float_to_pcm16(full)


def play_test_tone(output_device_keyword: str = "") -> tuple[bool, str]:
    """Play a short test chime to the selected output device (or system default)."""
    if sys.platform != "win32":
        return False, "当前非 Windows 环境，无法试听播放设备。"
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
    except Exception as exc:
        return False, f"缺少 pyaudiowpatch，无法试听：{exc}"
    pa = pyaudio.PyAudio()
    stream = None
    try:
        kw = (output_device_keyword or "").strip()
        idx = _match_device_index(pa, pyaudio, kw, is_input=False) if kw else None
        if idx is not None:
            info = pa.get_device_info_by_index(idx)
        else:
            info = pa.get_default_output_device_info()
            idx = int(info["index"])
        rate = _coerce_rate(info.get("defaultSampleRate"))
        channels = max(1, min(2, int(info.get("maxOutputChannels") or 1)))
        name = str(info.get("name", f"设备 {idx}"))
        stream, actual_rate = _open_audio_stream(
            pa, pyaudio,
            rate=rate,
            frame_ms=0,
            channels=channels,
            output=True,
            output_device_index=idx,
        )
        mono_pcm = _make_test_tone_pcm16(actual_rate)
        if channels == 2:
            mono = np.frombuffer(mono_pcm, dtype=np.int16)
            data = np.column_stack([mono, mono]).reshape(-1).tobytes()
        else:
            data = mono_pcm
        stream.write(data)
        if kw and kw.lower() not in name.lower():
            return True, f"未找到匹配「{kw}」的设备，已改用默认设备试听：{name}"
        return True, f"已向「{name}」播放试听提示音。"
    except Exception as exc:
        return False, f"试听失败：{exc}"
    finally:
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
def _prepare_playback_pcm16(
    mono_float: np.ndarray,
    src_rate: int,
    dst_rate: int,
    channels: int,
) -> bytes:
    """Resample recorded mono float audio, apply gentle gain normalization, and pack int16 PCM."""
    if mono_float is None or len(mono_float) == 0:
        return b""
    x = np.asarray(mono_float, dtype=np.float32)
    peak = float(np.max(np.abs(x)))
    if peak > 0.005:
        gain = min(6.0, 0.7 / peak)
        x = np.clip(x * gain, -0.95, 0.95)
    x = resample_mono(x, src_rate, dst_rate)
    mono_pcm = float_to_pcm16(x)
    ch = max(1, min(2, int(channels)))
    if ch == 2:
        mono = np.frombuffer(mono_pcm, dtype=np.int16)
        return np.column_stack([mono, mono]).reshape(-1).tobytes()
    return mono_pcm


def test_microphone(
    input_device_keyword: str = "",
    output_device_keyword: str = "",
    duration_sec: float = 2.5,
    playback: bool = True,
) -> tuple[bool, int, str]:
    """Record a short clip from the selected mic, compute peak meter level, and optionally play it back."""
    if sys.platform != "win32":
        return False, 0, "当前非 Windows 环境，无法测试麦克风。"
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
    except Exception as exc:
        return False, 0, f"缺少 pyaudiowpatch，无法测试麦克风：{exc}"

    from app.audio.vad import rms_to_meter

    pa = pyaudio.PyAudio()
    in_stream = None
    out_stream = None
    try:
        in_kw = (input_device_keyword or "").strip()
        in_idx = _match_device_index(pa, pyaudio, in_kw, is_input=True) if in_kw else None
        if in_idx is not None:
            in_info = pa.get_device_info_by_index(in_idx)
        else:
            in_info = pa.get_default_input_device_info()
            in_idx = int(in_info["index"])
        in_rate = _coerce_rate(in_info.get("defaultSampleRate"))
        in_ch = max(1, min(2, int(in_info.get("maxInputChannels") or 1)))
        in_name = str(in_info.get("name", f"麦克风 {in_idx}"))

        in_stream, actual_in_rate = _open_audio_stream(
            pa, pyaudio,
            rate=in_rate,
            frame_ms=100,
            channels=in_ch,
            input=True,
            input_device_index=in_idx,
        )
        chunk_frames = max(256, int(actual_in_rate * 0.1))
        total_chunks = max(5, int(round(max(0.5, float(duration_sec)) / 0.1)))
        raw_parts: list[bytes] = []
        peak_rms = 0.0
        for _ in range(total_chunks):
            raw = in_stream.read(chunk_frames, exception_on_overflow=False)
            raw_parts.append(raw)
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            if arr.size:
                rms = float(np.sqrt(np.mean(np.square(arr))))
                if rms > peak_rms:
                    peak_rms = rms
        in_stream.stop_stream()
        in_stream.close()
        in_stream = None

        level_pct = int(round(rms_to_meter(peak_rms) * 100.0))
        heard = peak_rms >= 120.0
        mono_float = to_mono_float(b"".join(raw_parts), in_ch)

        if playback and len(mono_float) > 0 and heard:
            out_kw = (output_device_keyword or "").strip()
            out_idx = _match_device_index(pa, pyaudio, out_kw, is_input=False) if out_kw else None
            if out_idx is not None:
                out_info = pa.get_device_info_by_index(out_idx)
            else:
                out_info = pa.get_default_output_device_info()
                out_idx = int(out_info["index"])
            out_rate = _coerce_rate(out_info.get("defaultSampleRate"))
            out_ch = max(1, min(2, int(out_info.get("maxOutputChannels") or 1)))
            out_name = str(out_info.get("name", f"扬声器 {out_idx}"))
            out_stream, actual_out_rate = _open_audio_stream(
                pa, pyaudio,
                rate=out_rate,
                frame_ms=0,
                channels=out_ch,
                output=True,
                output_device_index=out_idx,
            )
            pcm_out = _prepare_playback_pcm16(mono_float, actual_in_rate, actual_out_rate, out_ch)
            out_stream.write(pcm_out)
            out_stream.stop_stream()
            out_stream.close()
            out_stream = None
            return True, level_pct, f"麦克风「{in_name}」收音正常（峰值音量 {level_pct}%），已回放到「{out_name}」。"

        if heard:
            return True, level_pct, f"麦克风「{in_name}」收音正常（峰值音量 {level_pct}%）。"
        return False, level_pct, f"麦克风「{in_name}」几乎没收到声音（峰值音量 {level_pct}%），请检查是否静音或说大声一点。"
    except Exception as exc:
        return False, 0, f"麦克风测试失败：{exc}"
    finally:
        for st in (in_stream, out_stream):
            if st is not None:
                try:
                    st.stop_stream()
                    st.close()
                except Exception:
                    pass
        try:
            pa.terminate()
        except Exception:
            pass


def test_mic_and_speaker(
    input_device_keyword: str = "",
    output_device_keyword: str = "",
    duration_sec: float = 2.5,
    on_phase: Callable[[str], None] | None = None,
) -> tuple[bool, int, str]:
    """Combined speaker + microphone test: play chime first, then record mic and play back."""
    if on_phase is not None:
        on_phase("1/2 正在播放扬声器提示音，请听是否有声音…")
    spk_ok, spk_msg = play_test_tone(output_device_keyword)
    time.sleep(0.25)
    if on_phase is not None:
        on_phase(f"2/2 扬声器已发声！请对着麦克风说一句话（{duration_sec:.1f} 秒），随后自动回放…")
    mic_ok, level_pct, mic_msg = test_microphone(
        input_device_keyword=input_device_keyword,
        output_device_keyword=output_device_keyword,
        duration_sec=duration_sec,
        playback=True,
    )
    ok = spk_ok and mic_ok
    spk_tag = "扬声器正常" if spk_ok else f"扬声器异常（{spk_msg}）"
    return ok, level_pct, f"测试完成：{spk_tag}；{mic_msg}"
