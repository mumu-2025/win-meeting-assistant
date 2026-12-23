from __future__ import annotations

"""
人数可变的说话人模型（不要写死成 3 人）。

典型线上会议举例（仅举例）：
  对方 2 人（系统内录混在一起）+ 本机用户 1 人 = 3 位真人，再加拟人 AI = 四方。
也可以是五位真人再加 AI。真人数 N 可变；AI 始终是额外一方。

音频路径：
  - 本机用户 → 麦克风轨
  - 对方 1..K 人 → 通常都从 WASAPI 系统内录这一路混进来（关键难点）
  - AI → 独立输出轨

当前实现能力（诚实）：
  1. 稳定分轨：local_user / remote_mix(内录) / ai
  2. 可选：用音量粗分，把混音转写标成本机或「对方混合」
  3. 尚不能可靠把内录里的多个对方拆成 remote_01/remote_02/...
  4. assign_remote_speakers() 预留后续 diarization；记录字段已按可变 N 设计
"""

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

SpeakerRole = Literal["local_user", "remote_or_room", "ai", "system"]


@dataclass
class DiarizationConfig:
    mode: str = "energy_guess"  # off | energy_guess | future_provider
    future_provider: str = ""
    # 预期真人总数（含本机）。0 或负数表示不假设固定人数（推荐）。
    expected_human_count: int = 0
    # 仅作界面/提示参考的举例人数，不参与硬编码逻辑
    example_note: str = "例如对方2人+本机1人=3位真人，再加AI为四方；也可以五位真人再加AI"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "DiarizationConfig":
        raw = raw or {}
        return cls(
            mode=str(raw.get("mode", "energy_guess")),
            future_provider=str(raw.get("future_provider", "") or ""),
            expected_human_count=int(raw.get("expected_human_count", 0) or 0),
            example_note=str(
                raw.get("example_note")
                or "例如对方2人+本机1人=3位真人，再加AI为四方；也可以五位真人再加AI"
            ),
        )


@dataclass
class Attribution:
    role: SpeakerRole
    method: str
    confidence: float
    # 可变人数：本机=local；对方未拆分前用 remote_mix；拆分后用 remote_01..remote_K
    speaker_id: str = ""
    note: str = ""


@dataclass
class PartyModel:
    """人数可变的参会方模型：N 位真人 + AI 一方。"""

    expected_human_count: int = 0
    local_label: str = "本机用户"
    remote_mix_label: str = "对方（内录混合，可能含多人）"
    ai_label: str = "AI参会者"
    known_remote_ids: list[str] = field(default_factory=list)

    def describe(self) -> str:
        if self.expected_human_count and self.expected_human_count > 0:
            humans = f"预期约 {self.expected_human_count} 位真人（可配置，非写死）"
        else:
            humans = "真人数 N 可变（未假定固定人数）"
        remotes = (
            "、".join(self.known_remote_ids)
            if self.known_remote_ids
            else "对方多人尚未从内录可靠拆分，暂记为对方混合"
        )
        return (
            f"{humans}；本机=麦克风；对方={remotes}；"
            f"{self.ai_label}=额外一方，根据在场每位真人的发言做补全与优化。"
        )


def guess_from_energy(
    *,
    mic_energy: float,
    loop_energy: float,
    mic_bias: float = 1.35,
    min_mic_energy: float = 200.0,
) -> Attribution:
    """混音转写粗分：本机 vs 对方混合。不是多人 diarization。"""
    if mic_energy > loop_energy * mic_bias and mic_energy > min_mic_energy:
        return Attribution(
            role="local_user",
            method="energy_guess",
            confidence=0.55,
            speaker_id="local",
            note="麦克风能量明显高于内录，粗标为本机用户",
        )
    return Attribution(
        role="remote_or_room",
        method="energy_guess",
        confidence=0.45,
        speaker_id="remote_mix",
        note="粗标为对方混合（内录可能含 1..K 位真人，本版未再拆分）",
    )


def assign_speakers(
    *,
    cfg: DiarizationConfig,
    mic_energy: float = 0.0,
    loop_energy: float = 0.0,
) -> Attribution:
    if cfg.mode == "off":
        return Attribution(
            role="remote_or_room",
            method="off",
            confidence=0.0,
            speaker_id="remote_mix",
            note="diarization.mode=off",
        )
    if cfg.mode == "future_provider" and cfg.future_provider:
        return Attribution(
            role="remote_or_room",
            method=f"future_provider:{cfg.future_provider}:not_implemented",
            confidence=0.0,
            speaker_id="remote_mix",
            note="已配置 future_provider，但尚未实现把内录拆成 remote_01..remote_K",
        )
    return guess_from_energy(mic_energy=mic_energy, loop_energy=loop_energy)


def assign_remote_speakers(
    *,
    cfg: DiarizationConfig,
    remote_wav_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    预留：对系统内录做多人分离，返回
      [{"speaker_id":"remote_01","segments":[...]}, ...]
    人数按实际检出的 K 可变，不写死为 2 或 3。
    当前版本返回空列表，表示未实现。
    """
    _ = (cfg, remote_wav_path)
    return []


def capability_blurb(cfg: DiarizationConfig | None = None) -> str:
    cfg = cfg or DiarizationConfig()
    n = cfg.expected_human_count
    n_txt = f"配置中预期真人约 {n} 位（可改，非写死）；" if n > 0 else "真人数 N 可变；"
    return (
        n_txt
        + "已分轨：本机麦克风 / 对方内录混合 / AI。"
        + "内录中多个对方发言人尚未可靠分开（例如对方2人或更多时仍可能并在 remote_mix）。"
        + "AI 是额外一方。"
        + f"举例：{cfg.example_note}。"
        + "分轨 WAV 与 speaker_id 字段已预留，可后续接入 diarization 写成 remote_01..remote_K。"
    )
