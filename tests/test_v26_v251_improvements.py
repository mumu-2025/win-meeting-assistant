from __future__ import annotations

import asyncio
import sys
import time
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.engine import MockAudioEngine
from app.config import APP_VERSION, build_system_prompt, format_context_block, load_config, update_prompt_gate
from app.meeting import MeetingController, detect_voice_command
from app.state import AppState
import app.ui.window as win
from app.web_search import WebSearchResult, clear_search_cache, get_cached_web_search


def test_prompts_unshackled_and_permanent_web_policy():
    assert APP_VERSION.count(".") == 2
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.context = {"topic": "地上铁IPO", "glossary": "TCU", "background": "地上铁物流车背景"}

    ctx_blk = format_context_block(cfg)
    assert "绝不是回答范围的限制" in ctx_blk

    # Both allow_speak=False (Gemini session start!) and True MUST contain open-Q&A & web search policy
    for allow in (False, True):
        p = build_system_prompt(cfg, allow_speak=allow)
        assert "知识来源与问答准则" in p, f"missing policy for allow={allow}"
        assert "严禁以“先推进正事" in p, f"missing anti-deflect for allow={allow}"
        assert "Google Search" in p, f"missing Google Search hint for allow={allow}"
        assert "阿明暂停回答" in p, f"missing pause-answer voice cmd for allow={allow}"

    p_upd = update_prompt_gate(build_system_prompt(cfg, allow_speak=False), True)
    assert "严禁以“先推进正事" in p_upd
    assert "实时联网" in p_upd


def test_pause_answer_command_cuts_speech_immediately_even_after_recent_wake():
    for phrase in ("阿明暂停回答", "啊明暂停回答", "阿明你暂停回答", "阿明停止回答", "阿明别回答了"):
        assert detect_voice_command(phrase) == "pause", phrase
    # Pause still takes priority over wake in combined phrase
    assert detect_voice_command("阿明阿明你暂停回答") == "pause"

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "qwen"
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    eng = MockAudioEngine()
    ctrl.audio = eng

    class _FakeLive:
        def __init__(self):
            self._response_active = True
            self._response_started_ts = time.monotonic()
            self._last_ai_audio_ts = time.monotonic()
            self.canceled = 0

        @property
        def is_response_active(self):
            return self._response_active

        def cancel_active(self):
            self.canceled += 1

    fake_live = _FakeLive()
    ctrl._live = fake_live

    # Wake AI just 1.0s ago (inside old 3.0s wake cooldown!)
    ctrl._on_input_transcript("阿明阿明", False)
    assert st.allow_speak is True
    ctrl._last_cmd_ts = time.time() - 1.0
    eng.play_pcm24k(b"\x01\x00" * 24000)
    assert eng.is_playing is True
    ctrl._pending_questions.append(("说话人2", "第二个问题"))

    # Streaming partial transcript says "阿明暂停回答" -> MUST silence IMMEDIATELY!
    ctrl._on_input_transcript("阿明暂停回答", False)
    assert st.allow_speak is False, "must pause immediately even 1s after wake"
    assert eng.is_playing is False, "must stop playback immediately"
    assert not ctrl._pending_questions, "must clear queued questions"
    assert ctrl._barge_in_cancel_pending is True
    assert fake_live.canceled >= 1
    assert "暂停回答" in st.last_wake_event


def test_gemini_queue_prompt_no_blank_misleading_and_voice_wake_clean():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "gemini"
    cfg.context = {"web_search_enabled": True}
    st = AppState(allow_speak=True, auto_mute_after_reply=False)
    ctrl = MeetingController(cfg, st)
    clear_search_cache()

    # Raw Gemini Live session stub (has send_client_content, NO send_text_cue)
    class _RawGeminiSess:
        def __init__(self):
            self.calls: list[tuple[str, bool]] = []

        async def send_client_content(self, *, turns, turn_complete=False):
            txt = turns.parts[0].text if turns.parts else ""
            self.calls.append((txt, bool(turn_complete)))

    sess = _RawGeminiSess()
    ctrl._live = type("L", (), {"is_response_active": False, "_user_speaking": False})()
    ctrl._prev_allow = True

    # 1. Voice wake MUST NOT inject unclosed turn_complete=False text block into raw Gemini Live
    st.wake_assistant("语音唤醒", source="voice")
    asyncio.run(ctrl._on_tick(sess))
    assert sess.calls == [], f"must not inject turn_complete=False into raw Gemini Live: {sess.calls}"

    # 2. Queued question cue for Gemini MUST explicitly tell it to call Google Search (no misleading blank field)
    ctrl._pending_questions.append(("说话人1", "今天北京天气怎么样？"))
    ctrl._last_human_speech_ts = time.monotonic() - 2.0
    ctrl._last_ai_busy_ts = time.monotonic() - 2.0
    st.vad_voiced = False
    asyncio.run(ctrl._on_tick(sess))
    assert len(sess.calls) == 1 and sess.calls[0][1] is True
    cue_txt = sess.calls[0][0]
    assert "Google Search" in cue_txt
    assert "下方联网检索结果（如有）" not in cue_txt
    assert "严禁以“先推进正事" in cue_txt

    # 3. Cached read-only lookup returns None when cache empty
    assert get_cached_web_search("未缓存的问题", cfg) is None


def test_doubao_compose_real_answer_and_fallback():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "doubao"
    cfg.volc_api_key = "fake-volc"
    cfg.dashscope_api_key = "fake-qwen"
    st = AppState(allow_speak=True)
    ctrl = MeetingController(cfg, st)

    with patch(
        "app.summary._call_provider_text_llm",
        return_value=("今天北京晴转多云，气温零下五度到二度，注意保暖。", {"provider": "qwen"}),
    ):
        ans = ctrl._compose_doubao_speak_text("说话人1", "今天北京天气怎么样", "【实时联网检索结果】北京晴转多云")
        assert "北京晴转多云" in ans and "注意保暖" in ans

    # Fallback when text LLM raises (e.g. Ark 401 on solo Doubao key)
    with patch("app.summary._call_provider_text_llm", side_effect=RuntimeError("HTTP 401")):
        fb = ctrl._compose_doubao_speak_text("说话人1", "今天北京天气怎么样", "【实时联网检索结果】北京晴转多云")
        assert "结合最新联网信息" in fb and "北京晴转多云" in fb


def test_ui_v251_pause_answer_hint_and_version_title():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    orig_mainloop = tk.Tk.mainloop
    captured: dict[str, object] = {}

    def walk(w):
        yield w
        for ch in w.winfo_children():
            yield from walk(ch)

    def inspect(self):
        self.update_idletasks()
        captured["title"] = self.title()
        texts = []
        for w in walk(self):
            if w.winfo_class() == "Label":
                try:
                    texts.append(str(w.cget("text")))
                except Exception:
                    pass
        captured["has_pause_answer_hint"] = any("阿明暂停回答" in t for t in texts)
        self.destroy()

    tk.Tk.mainloop = inspect
    try:
        win.run_ui(
            st,
            ctrl,
            on_start=lambda: None,
            on_stop=lambda: None,
            on_summary=lambda: {},
            on_saved=lambda *a, **k: None,
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    assert captured["title"] == f"阿明 · 多人会议语音助手 v{APP_VERSION}", captured["title"]
    assert captured["has_pause_answer_hint"] is True, captured


if __name__ == "__main__":
    test_prompts_unshackled_and_permanent_web_policy()
    print("[PASS] test_prompts_unshackled_and_permanent_web_policy")
    test_pause_answer_command_cuts_speech_immediately_even_after_recent_wake()
    print("[PASS] test_pause_answer_command_cuts_speech_immediately_even_after_recent_wake")
    test_gemini_queue_prompt_no_blank_misleading_and_voice_wake_clean()
    print("[PASS] test_gemini_queue_prompt_no_blank_misleading_and_voice_wake_clean")
    test_doubao_compose_real_answer_and_fallback()
    print("[PASS] test_doubao_compose_real_answer_and_fallback")
    test_ui_v251_pause_answer_hint_and_version_title()
    print("[PASS] test_ui_v251_pause_answer_hint_and_version_title")
    print("ALL v2.5.1 TESTS PASSED!")
