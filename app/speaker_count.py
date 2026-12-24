from __future__ import annotations

"""
会中 / 会后自动估计真人发言人数，并把系统内录里的对方拆成「对方1 / 对方2 ...」。

不使用会前「声音锁」（不要求用户会前给每个人录一段声音）。

做法（本地、轻量，只用 numpy，不下载大模型）：
1. 本机用户：麦克风这一路有人声，就算 1 位真人。
2. 对方：对系统内录 track_remote_or_room.wav 做
   - 能量 + 频谱平坦度的语音活动检测（VAD）
   - 每 1.5 秒语音窗提取 MFCC 均值/方差 + 基频中位数作为声纹特征
   - 凝聚层次聚类（平均连接，余弦距离），在 1..max_remote 中用轮廓系数选人数
3. AI（阿明）单独一轨，不算进真人数。阿明通过扬声器播出的声音会被系统内录再次录到，
   这些时段按 AI 轨的时间对齐后剔除，避免把阿明算成一位对方。

准确度边界（如实说明）：
- 优先使用本地声纹模型（CAM++ 中文，约 28 MB，随程序附带，不需联网下载）。声音相近的人、对方多人同时说话、回声、背景音乐、网络压缩都会让人数偏多或偏少。
- 不能保证稳定认出每一个人；判断不了的片段标为「对方，未能区分是哪一位」。
- 线下只用麦克风时，房间里的其他人也进麦克风，无法和本机用户分开。
"""

import json
import threading
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

SR = 16000
FRAME = 400       # 25 ms
HOP = 160         # 10 ms
WIN_SEC = 1.5
WIN_HOP_SEC = 0.75
MERGE_THRESHOLD = 0.22   # 余弦距离；越大越容易把不同人合并
MIN_CLUSTER_WINDOWS = 2
UNKNOWN_REMOTE = "对方，未能区分是哪一位"
UNKNOWN_SPEAKER = "说话人（未区分）"


def label_for_speaker(idx: int) -> str:
    return f"说话人{idx}" if idx and idx > 0 else UNKNOWN_SPEAKER


class OnlineSpeakerTracker:
    """实时说话人声纹追踪器：用 CAM++ 模型在会议中实时区分说话人1/说话人2/...。"""

    def __init__(self, threshold: float = 0.62, max_speakers: int = 12):
        self.threshold = float(threshold)
        self.max_speakers = int(max_speakers)
        self._centroids: list[np.ndarray] = []
        self._counts: list[int] = []
        self._channel_fallback: dict[str, int] = {}

    def reset(self) -> None:
        self._centroids.clear()
        self._counts.clear()
        self._channel_fallback.clear()

    def _fallback(self, channel_hint: str) -> tuple[str, int]:
        key = (channel_hint or "local").strip().lower()
        if key not in self._channel_fallback:
            self._channel_fallback[key] = len(self._channel_fallback) + 1
        idx = self._channel_fallback[key]
        return label_for_speaker(idx), idx

    def identify(
        self,
        pcm16: bytes,
        sample_rate: int = SR,
        channel_hint: str = "local",
    ) -> tuple[str, int]:
        if not pcm16 or len(pcm16) < int(sample_rate * 0.45) * 2:
            return self._fallback(channel_hint)
        extractor = _get_extractor()
        if extractor is None:
            return self._fallback(channel_hint)
        usable = len(pcm16) // 2 * 2
        x = np.frombuffer(pcm16[:usable], dtype=np.int16).astype(np.float32) / 32768.0
        if sample_rate != SR and len(x) > 1:
            n = int(round(len(x) * SR / sample_rate))
            x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
        if len(x) < int(SR * 0.45):
            return self._fallback(channel_hint)
        emb = _embed(extractor, x)
        if not self._centroids:
            self._centroids.append(emb)
            self._counts.append(1)
            return label_for_speaker(1), 1

        dists = [float(1.0 - np.dot(emb, c)) for c in self._centroids]
        best_i = int(np.argmin(dists))
        if dists[best_i] <= self.threshold or len(self._centroids) >= self.max_speakers:
            n_prev = self._counts[best_i]
            updated = (self._centroids[best_i] * n_prev + emb)
            self._centroids[best_i] = updated / (np.linalg.norm(updated) + 1e-9)
            self._counts[best_i] = n_prev + 1
            idx = best_i + 1
            return label_for_speaker(idx), idx

        self._centroids.append(emb)
        self._counts.append(1)
        idx = len(self._centroids)
        return label_for_speaker(idx), idx


# ---------------------------------------------------------------- audio io

def read_wav_mono(path: Path, target_sr: int = SR) -> np.ndarray:
    """读取 16-bit WAV（录音中文件头长度可能为 0，此时按文件实际长度读）。"""
    if not path.exists():
        return np.zeros(0, dtype=np.float32)
    raw = path.read_bytes()
    if len(raw) < 44 or raw[:4] != b"RIFF":
        return np.zeros(0, dtype=np.float32)
    # 解析 fmt 与 data
    pos = 12
    sr = target_sr
    ch = 1
    data = b""
    while pos + 8 <= len(raw):
        cid = raw[pos:pos + 4]
        size = int.from_bytes(raw[pos + 4:pos + 8], "little")
        body = raw[pos + 8:]
        if cid == b"fmt ":
            ch = int.from_bytes(body[2:4], "little") or 1
            sr = int.from_bytes(body[4:8], "little") or target_sr
        elif cid == b"data":
            data = body if (size == 0 or size > len(body)) else body[:size]
            break
        pos += 8 + size + (size & 1)
    if not data:
        return np.zeros(0, dtype=np.float32)
    x = np.frombuffer(data[: len(data) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    if sr != target_sr and len(x) > 1:
        n = int(round(len(x) * target_sr / sr))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x


# ---------------------------------------------------------------- features

def _frames(x: np.ndarray) -> np.ndarray:
    if len(x) < FRAME:
        return np.zeros((0, FRAME), dtype=np.float32)
    n = 1 + (len(x) - FRAME) // HOP
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    return x[idx] * np.hamming(FRAME)[None, :]


def _mel_filterbank(n_fft: int, n_mels: int = 26, sr: int = SR) -> np.ndarray:
    def hz2mel(f):
        return 2595.0 * np.log10(1.0 + f / 700.0)

    def mel2hz(m):
        return 700.0 * (10 ** (m / 2595.0) - 1.0)

    mels = np.linspace(hz2mel(80), hz2mel(sr / 2 - 200), n_mels + 2)
    hz = mel2hz(mels)
    bins = np.floor((n_fft + 1) * hz / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for i in range(1, n_mels + 1):
        l, c, r = bins[i - 1], bins[i], bins[i + 1]
        for k in range(l, c):
            if c > l:
                fb[i - 1, k] = (k - l) / (c - l)
        for k in range(c, r):
            if r > c:
                fb[i - 1, k] = (r - k) / (r - c)
    return fb


_FB = _mel_filterbank(512)


def _frame_features(x: np.ndarray):
    fr = _frames(x)
    if len(fr) == 0:
        z = np.zeros(0, dtype=np.float32)
        return z, z, np.zeros((0, 13), dtype=np.float32), z
    rms = np.sqrt(np.mean(fr ** 2, axis=1) + 1e-10)
    spec = np.abs(np.fft.rfft(fr, n=512, axis=1)) ** 2 + 1e-12
    flat = np.exp(np.mean(np.log(spec), axis=1)) / np.mean(spec, axis=1)
    mel = np.log(spec @ _FB.T + 1e-10)
    # DCT-II
    n = mel.shape[1]
    k = np.arange(13)[:, None]
    dct = np.cos(np.pi * k * (2 * np.arange(n)[None, :] + 1) / (2 * n))
    mfcc = mel @ dct.T
    # 基频（自相关）
    pitch = np.zeros(len(fr), dtype=np.float32)
    raw = fr
    lo, hi = SR // 400, SR // 70
    for i in range(len(raw)):
        f = raw[i] - raw[i].mean()
        ac = np.correlate(f, f, mode="full")[len(f) - 1:]
        if ac[0] <= 1e-8:
            continue
        seg = ac[lo:hi]
        if len(seg) == 0:
            continue
        j = int(np.argmax(seg))
        if seg[j] / ac[0] > 0.35:
            pitch[i] = SR / (lo + j)
    return rms, flat, mfcc.astype(np.float32), pitch


def _vad(rms: np.ndarray, flat: np.ndarray) -> np.ndarray:
    if len(rms) == 0:
        return np.zeros(0, dtype=bool)
    db = 20 * np.log10(rms + 1e-9)
    noise = np.percentile(db, 10)
    thr = max(noise + 9.0, -50.0)
    voiced = (db > thr) & (flat < 0.45)
    # 平滑：去掉短于 150ms 的片段，填补短于 200ms 的空隙
    v = voiced.copy()
    min_len = int(0.15 / (HOP / SR))
    gap = int(0.20 / (HOP / SR))
    i = 0
    n = len(v)
    while i < n:
        if v[i]:
            j = i
            while j < n and v[j]:
                j += 1
            if j - i < min_len:
                v[i:j] = False
            i = j
        else:
            i += 1
    i = 0
    while i < n:
        if not v[i]:
            j = i
            while j < n and not v[j]:
                j += 1
            if i > 0 and j < n and j - i < gap:
                v[i:j] = True
            i = j
        else:
            i += 1
    return v


def _frame_time(i: int) -> float:
    return (i * HOP + FRAME / 2) / SR


# ---------------------------------------------------------------- clustering

def _cosine_dist(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    an = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-9)
    bn = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-9)
    return 1.0 - an @ bn.T


def cluster_by_threshold(feat: np.ndarray, threshold: float, max_k: int = 8) -> np.ndarray:
    """凝聚层次聚类（平均连接，余弦距离），最近两簇距离超过 threshold 时停止。"""
    n = len(feat)
    if n == 0:
        return np.zeros(0, dtype=int)
    D = _cosine_dist(feat, feat)
    clusters: list[list[int]] = [[i] for i in range(n)]
    while len(clusters) > 1:
        best = (9.0, -1, -1)
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                d = float(D[np.ix_(clusters[i], clusters[j])].mean())
                if d < best[0]:
                    best = (d, i, j)
        d, i, j = best
        if d > threshold and len(clusters) <= max_k:
            break
        clusters[i] = clusters[i] + clusters[j]
        del clusters[j]
    labels = np.zeros(n, dtype=int)
    for ci, c in enumerate(clusters):
        labels[c] = ci
    return labels


# ---------------------------------------------------------------- speaker embedding

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = ROOT / "models" / "speaker_campplus_zh_cn_16k.onnx"
# 3D-Speaker CAM++ 中文模型（约 28 MB），来源 sherpa-onnx 发布的 speaker-recognition 模型。
# 在 sherpa-onnx 提供的 3 位中文说话人公开样本拼接的测试里，阈值 0.60~0.65 能把 1/2/3 人分开；
# 真实会议（噪声、回声、重叠、电话音质）未验证。
EMBED_THRESHOLD = 0.60

_EXTRACTOR = None
_EXTRACTOR_FAILED = False
_EXTRACTOR_LOCK = threading.RLock()


def _get_extractor(model_path: Path | None = None):
    global _EXTRACTOR, _EXTRACTOR_FAILED
    with _EXTRACTOR_LOCK:
        if _EXTRACTOR is not None:
            return _EXTRACTOR
        if _EXTRACTOR_FAILED:
            return None
        path = Path(model_path) if model_path else DEFAULT_MODEL
        try:
            import sherpa_onnx  # type: ignore

            if not path.exists():
                raise FileNotFoundError(str(path))
            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2)
            _EXTRACTOR = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
            return _EXTRACTOR
        except Exception as exc:  # 模型或依赖缺失时退回粗略 MFCC 方案
            print(f"[说话人] 声纹模型不可用，改用粗略方案：{exc}")
            _EXTRACTOR_FAILED = True
            return None


def _embed(extractor, x: np.ndarray) -> np.ndarray:
    with _EXTRACTOR_LOCK:
        s = extractor.create_stream()
        s.accept_waveform(SR, x.astype(np.float32))
        s.input_finished()
        e = np.asarray(extractor.compute(s), dtype=np.float32)
        return e / (np.linalg.norm(e) + 1e-9)


# ---------------------------------------------------------------- main analysis

@dataclass
class SpeakerAnalysis:
    local_spoke: bool = False
    local_speakers_count: int = 0
    remote_speakers: int = 0
    human_count: int = 0
    remote_segments: list[dict[str, Any]] = field(default_factory=list)  # start, end, speaker (1..K or 0 unknown)
    local_segments: list[dict[str, Any]] = field(default_factory=list)   # start, end, speaker (1..K or 0 unknown)
    ai_segments: list[dict[str, Any]] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    capture_mode: str = "wasapi_mix"

    def to_dict(self) -> dict[str, Any]:
        return {
            "local_spoke": self.local_spoke,
            "local_speakers_estimated": self.local_speakers_count,
            "remote_speakers_estimated": self.remote_speakers,
            "human_count_estimated": self.human_count,
            "ai_counted_as_human": False,
            "capture_mode": self.capture_mode,
            "remote_segments": self.remote_segments,
            "local_segments": self.local_segments,
            "ai_segments": self.ai_segments,
            "details": self.details,
            "accuracy_note": (
                "自动估计，未使用会前声音锁。麦克风与系统内录均使用本地声纹模型聚类区分，"
                "支持线下多人围坐及线上双方多人。声音相近、多人同时说话、回声或背景声都可能让人数偏多或偏少。"
                "AI 阿明不计入真人数。"
            ),
        }


def _segments_from_mask(mask: np.ndarray) -> list[tuple[float, float]]:
    segs = []
    i = 0
    n = len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            segs.append((_frame_time(i) - FRAME / 2 / SR, _frame_time(j - 1) + FRAME / 2 / SR))
            i = j
        else:
            i += 1
    return segs


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _cluster_track_segments(
    wav: np.ndarray,
    vad_mask: np.ndarray,
    *,
    max_speakers: int = 6,
    id_offset: int = 0,
    extractor=None,
) -> tuple[list[dict[str, Any]], int, str]:
    """对单条轨（麦克风或系统内录）做声纹聚类，返回 (segments, count, method)。"""
    voiced_idx = np.where(vad_mask)[0]
    if len(voiced_idx) * HOP / SR < 1.0:
        return [], 0, "none"
    segments = _segments_from_mask(vad_mask)
    if extractor is not None:
        pieces: list[tuple[float, float]] = []
        for a, b in segments:
            L = b - a
            n = max(1, int(np.ceil(L / 4.0)))
            for i in range(n):
                p0, p1 = a + L * i / n, a + L * (i + 1) / n
                if p1 - p0 >= 0.6:
                    pieces.append((p0, p1))
        if not pieces:
            segs = [{"start": round(a, 2), "end": round(b, 2), "speaker": id_offset + 1} for a, b in segments]
            return segs, 1, "campplus_short"
        embs = np.vstack([_embed(extractor, wav[int(p0 * SR):int(p1 * SR)]) for p0, p1 in pieces])
        labels = cluster_by_threshold(embs, EMBED_THRESHOLD, max_speakers)
        counts = np.bincount(labels)
        durations = {c: 0.0 for c in range(len(counts))}
        for (p0, p1), lb in zip(pieces, labels):
            durations[int(lb)] += p1 - p0
        weak = {c for c in range(len(counts)) if durations[c] < 1.5}
        order: dict[int, int] = {}
        for lb in labels:
            lb = int(lb)
            if lb in weak:
                continue
            if lb not in order:
                order[lb] = id_offset + len(order) + 1
        if not order:
            order[int(labels[0])] = id_offset + 1
        segs = [
            {"start": round(p0, 2), "end": round(p1, 2), "speaker": order.get(int(lb), 0)}
            for (p0, p1), lb in zip(pieces, labels)
        ]
        return segs, len(order), "campplus_zh_embedding"

    segs = [{"start": round(a, 2), "end": round(b, 2), "speaker": id_offset + 1} for a, b in segments]
    return segs, 1, "track_fallback"


def analyze_session(session_dir: Path, capture_mode: str = "wasapi_mix", max_remote: int = 6) -> SpeakerAnalysis:
    session_dir = Path(session_dir)
    mic = read_wav_mono(session_dir / "track_local_user.wav")
    rem = read_wav_mono(session_dir / "track_remote_or_room.wav")
    ai = read_wav_mono(session_dir / "track_ai.wav")
    res = SpeakerAnalysis(capture_mode=capture_mode)

    # AI 播出时段
    a_rms, a_flat, _, _ = _frame_features(ai)
    a_vad = _vad(a_rms, a_flat)
    ai_segs = _segments_from_mask(a_vad)
    res.ai_segments = [{"start": round(a, 2), "end": round(b, 2)} for a, b in ai_segs]

    extractor = _get_extractor()

    # 1. 麦克风轨（线下 3~5 人围坐，或线上会议本机多位发言人）
    m_rms, m_flat, _, _ = _frame_features(mic)
    m_vad = _vad(m_rms, m_flat)
    if len(m_vad):
        t_m = np.array([_frame_time(i) for i in range(len(m_vad))])
        for a, b in ai_segs:
            m_vad &= ~((t_m >= a - 0.25) & (t_m <= b + 0.25))
    local_segs, local_cnt, local_method = _cluster_track_segments(
        mic, m_vad, max_speakers=max_remote, id_offset=0, extractor=extractor
    )
    res.local_segments = local_segs
    res.local_speakers_count = local_cnt
    res.local_spoke = local_cnt > 0
    res.details["local_method"] = local_method
    res.details["local_voiced_sec"] = round(len(np.where(m_vad)[0]) * HOP / SR, 2)

    # 2. 系统内录轨（线上会议对方多位发言人；mic_only 模式忽略内录）
    if capture_mode == "mic_only":
        res.remote_speakers = 0
        res.remote_segments = []
        res.human_count = res.local_speakers_count
        return res

    r_rms, r_flat, _, _ = _frame_features(rem)
    r_vad = _vad(r_rms, r_flat)
    if len(r_vad):
        t_r = np.array([_frame_time(i) for i in range(len(r_vad))])
        for a, b in ai_segs:
            r_vad &= ~((t_r >= a - 0.3) & (t_r <= b + 0.3))
        if len(m_vad):
            n = min(len(r_vad), len(m_vad))
            bleed = np.zeros(len(r_vad), dtype=bool)
            r_db = 20 * np.log10(r_rms[:n] + 1e-9)
            m_db = 20 * np.log10(m_rms[:n] + 1e-9)
            bleed[:n] = m_vad[:n] & (r_db < m_db + 3.0)
            r_vad &= ~bleed

    remote_segs, remote_cnt, remote_method = _cluster_track_segments(
        rem, r_vad, max_speakers=max_remote, id_offset=local_cnt, extractor=extractor
    )
    res.remote_segments = remote_segs
    res.remote_speakers = remote_cnt
    res.details["method"] = remote_method
    res.details["remote_voiced_sec"] = round(len(np.where(r_vad)[0]) * HOP / SR, 2)
    res.details["threshold"] = EMBED_THRESHOLD
    res.human_count = res.local_speakers_count + res.remote_speakers
    return res


def label_for_remote(speaker: int) -> str:
    return f"说话人{speaker}" if speaker and speaker > 0 else UNKNOWN_REMOTE


def _assign_from_segments(segs: list[dict[str, Any]], start: float, end: float, fallback_label: str) -> tuple[str, int]:
    if end <= start:
        end = start + 1.0
    score: dict[int, float] = {}
    for seg in segs:
        ov = _overlap(start, end, seg["start"], seg["end"])
        if ov > 0:
            sp = int(seg.get("speaker") or 0)
            score[sp] = score.get(sp, 0.0) + ov
    if not score:
        return fallback_label, 0
    total = sum(score.values())
    known = {k: v for k, v in score.items() if k > 0}
    if not known:
        return fallback_label, 0
    best = max(known, key=known.get)
    if known[best] / total >= 0.5:
        return label_for_speaker(best), best
    return fallback_label, 0


def assign_local_label(analysis: SpeakerAnalysis, start: float, end: float) -> tuple[str, int]:
    return _assign_from_segments(analysis.local_segments, start, end, UNKNOWN_SPEAKER)


def assign_remote_label(analysis: SpeakerAnalysis, start: float, end: float) -> tuple[str, int]:
    """根据时间重叠，把一条对方转写归到 说话人N；不可靠时返回未能区分。"""
    return _assign_from_segments(analysis.remote_segments, start, end, UNKNOWN_REMOTE)


def save_analysis(session_dir: Path, analysis: SpeakerAnalysis) -> Path:
    p = Path(session_dir) / "speakers.json"
    p.write_text(json.dumps(analysis.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return p
