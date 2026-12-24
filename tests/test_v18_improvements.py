from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio import engine as E


class _FakePa:
    """假的 PortAudio 封装：可配置前 N 次 open 抛指定 errno。"""

    def __init__(self, fail_errnos=()):
        self._fail = list(fail_errnos)
        self.calls = []
        self.paInt16 = 8

    def open(self, **kwargs):
        self.calls.append(kwargs)
        if self._fail:
            e = self._fail.pop(0)
            raise OSError(e, "fake portaudio error")
        return f"stream-{kwargs.get('rate')}"


def test_coerce_rate():
    # 0 / None / 字符串数字 -> 规整
    assert E._coerce_rate(0) == 48000
    assert E._coerce_rate(None) == 48000
    assert E._coerce_rate("48000") == 48000
    assert E._coerce_rate(44100) == 44100
    # 离谱值回退默认
    assert E._coerce_rate(999999) == 48000  # > 384000
    assert E._coerce_rate(-5) == 48000  # < 4000
    # 自定义默认
    assert E._coerce_rate(0, default=16000) == 16000


def test_rate_candidates():
    # 合法速率排最前且去重
    assert E._rate_candidates(44100) == [44100, 48000, 16000, 8000, 96000]
    assert E._rate_candidates(0) == [48000, 44100, 16000, 8000, 96000]
    c = E._rate_candidates(48000)
    assert len(c) == len(set(c))


def test_open_audio_stream_fallback():
    # 前两次抛 -9997 回退，第三次成功，返回实际速率
    pa = _FakePa(fail_errnos=(-9997, -9997))
    stream, rate = E._open_audio_stream(
        pa, pa, rate=48000, frame_ms=40, channels=1, input=True, input_device_index=0
    )
    assert stream == "stream-16000"  # 48000/44100 都抛 -9997，第三候选 16000 成功
    assert rate == 16000
    assert len(pa.calls) == 3
    assert pa.calls[0]["rate"] == 48000
    assert pa.calls[0]["frames_per_buffer"] == max(1, int(48000 * 40 / 1000))
    assert pa.calls[1]["rate"] == 44100
    assert pa.calls[2]["rate"] == 16000  # 第三候选才成功


def test_open_audio_stream_non_recoverable_raises():
    # 非 -9997/-9999 的错误直接抛出，不回退
    pa = _FakePa(fail_errnos=(-9996,))
    try:
        E._open_audio_stream(
            pa, pa, rate=48000, frame_ms=40, channels=1, input=True, input_device_index=0
        )
        raise AssertionError("expected OSError")
    except OSError as exc:
        assert exc.errno == -9996
    assert len(pa.calls) == 1


def test_open_audio_stream_no_fpb_when_frame_ms_zero():
    # 测音/回放路径 frame_ms=0 时不传 frames_per_buffer，交给 PortAudio 自选
    pa = _FakePa()
    _stream, rate = E._open_audio_stream(
        pa, pa, rate=48000, frame_ms=0, channels=2, output=True, output_device_index=0
    )
    assert rate == 48000
    assert "frames_per_buffer" not in pa.calls[0]


if __name__ == "__main__":
    test_coerce_rate()
    test_rate_candidates()
    test_open_audio_stream_fallback()
    test_open_audio_stream_non_recoverable_raises()
    test_open_audio_stream_no_fpb_when_frame_ms_zero()
    print("test_v18_improvements: PASS")
