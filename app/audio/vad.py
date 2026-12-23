from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np


def pcm16_rms(pcm16: bytes) -> float:
    """Return RMS amplitude of little-endian int16 PCM in [0, 32768]."""
    if not pcm16:
        return 0.0
    usable = len(pcm16) // 2 * 2
    if usable <= 0:
        return 0.0
    audio = np.frombuffer(pcm16[:usable], dtype=np.int16).astype(np.float32)
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio))))


def rms_to_meter(rms: float) -> float:
    """Map PCM16 RMS amplitude to a logarithmic meter level in [0.0, 1.0]."""
    if rms <= 1.0:
        return 0.0
    # -60 dBFS (~32.8) -> 0.0, -6 dBFS (~16422) -> 1.0
    db = 20.0 * math.log10(min(rms, 32768.0) / 32768.0)
    return max(0.0, min(1.0, (db + 60.0) / 54.0))


@dataclass
class VadResult:
    audio_to_send: bytes | None
    voiced: bool
    active: bool
    mic_rms: float
    loop_rms: float
    mic_level: float
    loop_level: float
    mic_threshold: float
    loop_threshold: float


class AdaptiveChannelTracker:
    """Tracks background noise floor and computes adaptive RMS threshold per channel."""

    def __init__(
        self,
        *,
        mode: str = "auto",
        initial_floor: float = 40.0,
        min_threshold: float = 120.0,
        max_threshold: float = 1800.0,
        noise_ratio: float = 2.4,
        noise_margin: float = 60.0,
        window_size: int = 50,
    ):
        self.mode = "fixed" if str(mode).lower().strip() == "fixed" else "auto"
        self.min_threshold = float(min_threshold)
        self.max_threshold = float(max(max_threshold, min_threshold))
        self.noise_ratio = float(noise_ratio)
        self.noise_margin = float(noise_margin)
        self.floor = float(max(0.0, initial_floor))
        self._window: deque[float] = deque(maxlen=max(10, int(window_size)))

    @property
    def threshold(self) -> float:
        if self.mode == "fixed":
            return self.min_threshold
        raw = max(self.min_threshold, self.floor * self.noise_ratio + self.noise_margin)
        return min(self.max_threshold, raw)

    def observe(self, rms: float) -> tuple[bool, float]:
        """Update noise estimate with current frame RMS and return (voiced, threshold)."""
        rms = float(max(0.0, rms))
        thr = self.threshold
        voiced = rms > thr

        if self.mode == "auto":
            self._window.append(rms)
            if rms < self.floor:
                # Drop quickly when the room becomes quieter.
                self.floor = 0.85 * self.floor + 0.15 * rms
            elif rms < thr:
                # Creep upward very slowly on sub-threshold frames.
                self.floor = 0.97 * self.floor + 0.03 * rms

            # Steady continuous noise (e.g. loud fan) raises p15 while keeping (p50 - p15) tight.
            if len(self._window) >= 30:
                arr = np.fromiter(self._window, dtype=np.float32)
                p15 = float(np.percentile(arr, 15))
                p50 = float(np.percentile(arr, 50))
                if p15 > self.floor * 1.3 and (p50 - p15) < p15 * 0.4:
                    self.floor = 0.85 * self.floor + 0.15 * p15

        return voiced, thr


class AdaptiveVad:
    """Dual-channel adaptive local VAD with pre-roll and hangover.

    Maintains separate noise floors for mic and system loopback because
    loopback is usually digital silence when idle while mics have analog/fan noise.
    """

    def __init__(
        self,
        *,
        mode: str = "auto",
        min_threshold: float = 120.0,
        max_threshold: float = 1800.0,
        noise_ratio: float = 2.4,
        noise_margin: float = 60.0,
        hangover_sec: float = 1.0,
        preroll_frames: int = 4,
        window_size: int = 50,
    ):
        self.mode = "fixed" if str(mode).lower().strip() == "fixed" else "auto"
        self.hangover_sec = float(hangover_sec)
        self.mic = AdaptiveChannelTracker(
            mode=self.mode,
            initial_floor=40.0,
            min_threshold=min_threshold,
            max_threshold=max_threshold,
            noise_ratio=noise_ratio,
            noise_margin=noise_margin,
            window_size=window_size,
        )
        self.loop = AdaptiveChannelTracker(
            mode=self.mode,
            initial_floor=10.0,
            min_threshold=min_threshold,
            max_threshold=max_threshold,
            noise_ratio=noise_ratio,
            noise_margin=noise_margin,
            window_size=window_size,
        )
        self._preroll: deque[bytes] = deque(maxlen=max(0, int(preroll_frames)))
        self._active = False
        self._hangover_until = 0.0

    def process(
        self,
        mic_pcm16: bytes,
        loop_pcm16: bytes,
        mixed_pcm16: bytes,
        now: float,
    ) -> VadResult:
        mic_rms = pcm16_rms(mic_pcm16)
        loop_rms = pcm16_rms(loop_pcm16)
        mic_voiced, mic_thr = self.mic.observe(mic_rms)
        loop_voiced, loop_thr = self.loop.observe(loop_rms)
        voiced = mic_voiced or loop_voiced

        if voiced:
            parts: list[bytes] = []
            if not self._active and self._preroll:
                parts.extend(self._preroll)
                self._preroll.clear()
            self._active = True
            self._hangover_until = now + self.hangover_sec
            parts.append(mixed_pcm16)
            audio_to_send: bytes | None = b"".join(parts)
        elif self._active and now <= self._hangover_until:
            audio_to_send = mixed_pcm16
        else:
            self._active = False
            self._preroll.append(mixed_pcm16)
            audio_to_send = None

        return VadResult(
            audio_to_send=audio_to_send,
            voiced=voiced,
            active=self._active,
            mic_rms=mic_rms,
            loop_rms=loop_rms,
            mic_level=rms_to_meter(mic_rms),
            loop_level=rms_to_meter(loop_rms),
            mic_threshold=mic_thr,
            loop_threshold=loop_thr,
        )
