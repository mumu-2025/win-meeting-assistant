from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import build_system_prompt, load_config
from app.diarization import DiarizationConfig, PartyModel, assign_speakers, capability_blurb
from app.session_recorder import SessionRecorder, float_to_pcm16
from app.state import AppState


def test_default_forbid_and_toggle():
    st = AppState(allow_speak=False)
    assert st.snapshot()["allow_speak"] is False
    st.set_allow_speak(True)
    assert st.snapshot()["allow_speak"] is True
    st.toggle_allow_speak()
    assert st.snapshot()["allow_speak"] is False


def test_prompt_is_participant_not_only_minutes():
    cfg = load_config(ROOT / "config.example.yaml")
    assert "投融资顾问" not in cfg.assistant_role
    p_forbid = build_system_prompt(cfg, allow_speak=False, speaker_notes="本机用户: A\n对方（内录）/混合: B")
    assert "允许发言=否" in p_forbid
    p_allow = build_system_prompt(cfg, allow_speak=True, speaker_notes="本机用户: 方案偏乐观\n对方（内录）/混合: 担心现金流")
    assert "允许发言=是" in p_allow
    assert "补全" in p_allow or "优化" in p_allow


def test_party_model_not_hardcoded_to_three():
    pm = PartyModel(expected_human_count=0)
    assert "可变" in pm.describe() or "N" in pm.describe()
    blurb = capability_blurb(DiarizationConfig(expected_human_count=0))
    assert "remote_01" in blurb or "remote_K" in blurb or "N 可变" in blurb


def test_recorder_roles_speaker_ids_and_suppressed():
    root = ROOT / "sessions" / "_unittest_recorder"
    if root.exists():
        import shutil

        shutil.rmtree(root)
    rec = SessionRecorder(root_dir=root, assistant_name="阿明", party_blurb=capability_blurb())
    d = rec.start()
    rec.add_entry("local_user", "我先说两句", speaker_id="local")
    rec.add_entry(
        "remote_or_room",
        "对方甲的观点",
        speaker_id="remote_mix",
        attribution_note="内录未拆分",
    )
    rec.add_entry("ai", "不该播出的话", suppressed=True, speaker_id="ai")
    rec.add_entry("ai", "我补一句风险前提", suppressed=False, speaker_id="ai")
    rec.write_audio("local_user", float_to_pcm16(np.zeros(1600, dtype=np.float32)))
    rec.write_audio("remote_or_room", float_to_pcm16(np.zeros(1600, dtype=np.float32)))
    rec.write_audio("ai", float_to_pcm16(np.zeros(2400, dtype=np.float32)))
    rec.stop()
    md = (d / "transcript.md").read_text(encoding="utf-8")
    assert "本机用户" in md
    assert "已抑制未播出" in md
    meta = (d / "meta.json").read_text(encoding="utf-8")
    assert "N variable" in meta or "可变" in meta
    assert (d / "track_local_user.wav").stat().st_size > 44


def test_mute_discards_playback_bytes():
    st = AppState(allow_speak=False)
    played = []

    def maybe_play(pcm: bytes) -> None:
        if st.allow_speak:
            played.append(len(pcm))

    maybe_play(b"\x00\x01" * 100)
    assert played == []
    st.set_allow_speak(True)
    maybe_play(b"\x00\x01" * 100)
    assert played == [200]


def test_energy_guess_attribution():
    a = assign_speakers(cfg=DiarizationConfig(), mic_energy=5000, loop_energy=100)
    assert a.role == "local_user"
    assert a.speaker_id == "local"
    b = assign_speakers(cfg=DiarizationConfig(), mic_energy=10, loop_energy=3000)
    assert b.role == "remote_or_room"
    assert b.speaker_id == "remote_mix"


if __name__ == "__main__":
    test_default_forbid_and_toggle()
    test_prompt_is_participant_not_only_minutes()
    test_party_model_not_hardcoded_to_three()
    test_recorder_roles_speaker_ids_and_suppressed()
    test_mute_discards_playback_bytes()
    test_energy_guess_attribution()
    print("test_mute_and_recorder: PASS")
