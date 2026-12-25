from __future__ import annotations

import asyncio
import json
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_errors import classify, is_permanent
from app.audio.engine import AudioChunk, MockAudioEngine
from app.config import AppConfig, DEFAULT_PROVIDER_META, build_system_prompt, load_config
from app.meeting import MeetingController, detect_voice_command
from app.providers.doubao_realtime import DoubaoSeedRealtimeProvider, _DoubaoCueSession
from app.providers.gemini_live import GeminiLiveProvider
from app.providers.qwen_realtime import QwenRealtimeProvider
from app.session_recorder import SessionRecorder
from app.state import AppState
from app.summary import ask_transcript_question
import app.ui.window as win
from app.web_search import (
    WebSearchResult,
    clear_search_cache,
    is_web_search_enabled,
    search_web_for_meeting,
    should_search_web,
)


def test_web_search_heuristics_and_multi_engine_fallbacks():
    clear_search_cache()
    # 1. should_search_web distinguishes live/external queries vs chitchat/local-only
    assert should_search_web("你好") is False
    assert should_search_web("好的收到") is False
    assert should_search_web("阿明阿明") is False
    assert should_search_web("刚才会议记录里的待办有哪些？") is False
    assert should_search_web("地上铁2026年最新融资和IPO进展是什么？") is True
    assert should_search_web("请帮我联网查一下今天的汇率") is True
    assert should_search_web("宁德时代现在的股价是多少") is True
    assert should_search_web("刚才提到的竞品最新市场规模是多少？") is True

    # 2. Qwen enable_search path
    cfg_q = load_config(ROOT / "config.example.yaml")
    cfg_q.provider = "qwen"
    cfg_q.dashscope_api_key = "fake-qwen-key"
    with patch("app.web_search._search_via_qwen", return_value="最新数据显示市场规模约120亿元") as m_q:
        res = search_web_for_meeting("2026年双极板市场规模", cfg_q)
        assert res.ok is True and res.source == "qwen_enable_search"
        assert "120亿元" in res.summary
        assert m_q.call_count == 1
        # Cached on repeat
        res2 = search_web_for_meeting("2026年双极板市场规模", cfg_q)
        assert res2.ok is True and m_q.call_count == 1

    # 3. Doubao solo key falls back to Bing CN direct without extra key
    clear_search_cache()
    cfg_d = load_config(ROOT / "config.example.yaml")
    cfg_d.provider = "doubao"
    cfg_d.volc_api_key = "fake-volc-key"
    cfg_d.dashscope_api_key = ""
    cfg_d.gemini_api_key = ""
    with patch("app.web_search._search_via_bing_cn", return_value="必应摘要：2026年行业动态更新") as m_b:
        res_d = search_web_for_meeting("2026年行业最新动态", cfg_d)
        assert res_d.ok is True and res_d.source == "bing_cn"
        assert "必应摘要" in res_d.summary
        assert m_b.call_count == 1

    # 4. Gemini fallback when qwen fails
    clear_search_cache()
    cfg_g = load_config(ROOT / "config.example.yaml")
    cfg_g.provider = "gemini"
    cfg_g.gemini_api_key = "fake-gem-key"
    with patch("app.web_search._search_via_gemini", return_value="Google搜索摘要：最新进展"):
        res_g = search_web_for_meeting("最新港交所递表动态", cfg_g)
        assert res_g.ok is True and res_g.source == "gemini_google_search"

    # 5. All fail -> returns ok=False without raising
    clear_search_cache()
    with (
        patch("app.web_search._search_via_gemini", side_effect=RuntimeError("boom")),
        patch("app.web_search._search_via_bing_cn", side_effect=RuntimeError("net")),
    ):
        res_err = search_web_for_meeting("不存在的查询12345", cfg_g)
        assert res_err.ok is False and res_err.error

    # 6. GeminiLiveProvider._live_config includes GoogleSearch tool when enabled
    gm = GeminiLiveProvider.__new__(GeminiLiveProvider)
    gm.model = "gemini-live-1"
    gm.voice = "Kore"
    gm.language_code = "zh-Hans"
    gm.web_search_enabled = True
    lc = gm._live_config("test prompt")
    assert lc.tools and any(getattr(t, "google_search", None) is not None for t in lc.tools)
    gm.web_search_enabled = False
    lc_off = gm._live_config("test prompt")
    assert not lc_off.tools


def test_ask_transcript_question_overlays_web_search_and_context():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "qwen"
    cfg.dashscope_api_key = "fake-qwen-key"
    cfg.context = {"background": "地上铁背景材料摘要", "web_search_enabled": True}
    captured: dict[str, str] = {}

    def fake_llm(_cfg, prompt, **_kw):
        captured["prompt"] = prompt
        return "综合材料和联网信息：回答内容", {"provider": "qwen", "model": "qwen-plus"}

    with (
        patch(
            "app.web_search.search_web_for_meeting",
            return_value=WebSearchResult(ok=True, query="q", summary="2026年最新联网摘要", source="qwen_enable_search"),
        ),
        patch("app.summary._call_provider_text_llm", side_effect=fake_llm),
    ):
        res = ask_transcript_question(
            cfg=cfg,
            transcript_text="[00:10] 说话人1：我们来聊聊地上铁。",
            question="地上铁2026年最新IPO进展是什么？",
        )
    assert res["web_search_used"] is True
    assert res["web_search_source"] == "qwen_enable_search"
    assert "地上铁背景材料摘要" in captured["prompt"]
    assert "2026年最新联网摘要" in captured["prompt"]


def test_human_priority_barge_in_defer_and_sequential_queue():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "qwen"
    cfg.dashscope_api_key = "fake-qwen"
    st = AppState(allow_speak=True, auto_mute_after_reply=False)
    ctrl = MeetingController(cfg, st)
    eng = MockAudioEngine()
    eng.play_pcm24k(b"\x01\x00" * 24000)
    ctrl.audio = eng

    class _FakeLive:
        def __init__(self):
            self._response_active = True
            self._response_started_ts = time.monotonic()
            self._last_ai_audio_ts = time.monotonic()
            self._user_speaking = False

        @property
        def is_response_active(self):
            return self._response_active

    class _FakeSess:
        def __init__(self):
            self.canceled = 0
            self.cues: list[tuple[str, bool]] = []

        async def cancel_active(self):
            self.canceled += 1

        async def send_text_cue(self, text: str, *, request_response: bool = False, speak_text: str = ""):
            self.cues.append((text, request_response))

    ctrl._live = _FakeLive()
    sess = _FakeSess()
    ctrl._prev_allow = True
    ctrl._current_answering_question = ("说话人1", "第一个被打断的问题？")

    # Simulate 2 consecutive loud voiced human frames while AI is speaking -> immediate barge-in & re-queue
    loud = (b"\xff\x3f" * 1600)
    ctrl._get_chunk_override = None
    orig_read = eng.read_chunk
    eng.read_chunk = lambda _t=0.2: AudioChunk(loud, b"\x00" * len(loud), loud)
    try:
        asyncio.run(ctrl._get_audio())
        asyncio.run(ctrl._get_audio())
    finally:
        eng.read_chunk = orig_read

    assert ctrl._barge_in_cancel_pending is True
    assert ctrl._pending_questions and ctrl._pending_questions[0] == ("说话人1", "第一个被打断的问题？")
    assert eng.is_playing is False

    # Tick immediately: cancels server response, MUST NOT answer yet while human speech is recent (< 1.5s)
    ctrl._last_human_speech_ts = time.monotonic()
    with patch("app.web_search.search_web_for_meeting", return_value=WebSearchResult(ok=False, query="", summary="", source="")):
        asyncio.run(ctrl._on_tick(sess))
    assert sess.canceled == 1
    assert not sess.cues, "AI must defer answering until human finishes speaking"

    # After human stops speaking for >= 1.5s and AI gap >= 0.8s -> answers queued question sequentially
    ctrl._last_human_speech_ts = time.monotonic() - 2.0
    ctrl._last_ai_busy_ts = time.monotonic() - 2.0
    st.vad_voiced = False
    with patch(
        "app.web_search.search_web_for_meeting",
        return_value=WebSearchResult(ok=True, query="q", summary="联网补充结果", source="qwen_enable_search"),
    ):
        asyncio.run(ctrl._on_tick(sess))
    assert len(sess.cues) == 1 and sess.cues[0][1] is True
    assert "说话人1" in sess.cues[0][0] and "联网补充结果" in sess.cues[0][0]


def test_speak_on_command_auto_mute_and_silent_recording():
    # 1. Extended wake/pause commands
    assert detect_voice_command("请阿明回答一下这个问题") == "wake"
    assert detect_voice_command("让阿明发言") == "wake"
    assert detect_voice_command("阿明你回答") == "wake"
    assert detect_voice_command("阿明你暂停发言") == "pause"

    # 2. Idle timeout from Qwen is auto-reconnectable server error, not permanent
    c, _s, _t = classify(Exception('{"type":"invalid_request_error","code":"response_idle_timeout","message":"Your session was closed because no response was generated for 300 seconds."}'))
    assert c == "server"
    assert is_permanent(Exception("response_idle_timeout")) is False

    # 3. Silent recording records all speakers & caches unanswered questions; auto-mutes after reply
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.provider = "qwen"
    cfg.context = {"web_search_enabled": False}
    st = AppState(allow_speak=False, auto_mute_after_reply=True)
    ctrl = MeetingController(cfg, st)
    rec = SessionRecorder(root_dir=ROOT / "scratch" / "test_v231_rec", save_audio_tracks=False)
    rec.start()
    ctrl.recorder = rec

    class _FakeSess:
        def __init__(self):
            self.cues: list[tuple[str, bool]] = []

        async def send_text_cue(self, text: str, *, request_response: bool = False, speak_text: str = ""):
            self.cues.append((text, request_response))

    ctrl._live = SimpleNamespace(is_response_active=False, _user_speaking=False)
    sess = _FakeSess()

    # Human speaks while AI is silent -> recorded & cached
    ctrl._on_input_transcript("请大家看下这个方案的预算", True)
    human_entries = [e for e in rec.entries if e.role != "system"]
    assert len(human_entries) == 1
    assert ctrl._recent_unanswered_questions

    # User clicks「让阿明发言 / 回答」(manual wake) -> moves cached question into sequential queue
    st.wake_assistant("手动允许发言", source="manual")
    ctrl._last_human_speech_ts = time.monotonic() - 2.0
    st.vad_voiced = False
    asyncio.run(ctrl._on_tick(sess))
    assert len(sess.cues) == 1 and "请大家看下这个方案的预算" in sess.cues[0][0]

    # AI finishes replying -> after 1.5s quiet, auto_mute_after_reply restores allow_speak=False
    ctrl._on_output_transcript("预算方面建议优先控制核心投入。", True, False)
    ctrl._last_ai_busy_ts = time.monotonic() - 2.0
    asyncio.run(ctrl._on_tick(sess))
    assert st.allow_speak is False
    rec.stop()


def test_doubao_cue_session_speak_text_and_cancel():
    class _FakeWs:
        def __init__(self):
            self.sent: list[dict] = []

        async def send(self, data: str):
            self.sent.append(json.loads(data))

    st = AppState(allow_speak=True)
    prov = DoubaoSeedRealtimeProvider("volc", DEFAULT_PROVIDER_META["doubao"], st)
    prov._system_prompt = "系统提示"
    ws = _FakeWs()
    cue_sess = _DoubaoCueSession(prov, ws)
    asyncio.run(
        cue_sess.send_text_cue(
            "【实时联网检索结果】测试摘要" * 20,
            request_response=True,
            speak_text="结合最新联网信息，这是给说话人1的回答。",
        )
    )
    assert any(m.get("type") == "session.update" for m in ws.sent)
    commits = [m for m in ws.sent if m.get("type") == "speech_text_buffer.commit"]
    assert commits and "说话人1" in commits[0]["text"]

    asyncio.run(cue_sess.cancel_active())
    assert any(m.get("type") == "response.cancel" for m in ws.sent)


def test_context_dialog_enlarged_and_maximize_button():
    cfg = load_config(ROOT / "config.example.yaml")
    st = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, st)
    orig_mainloop = tk.Tk.mainloop
    results: dict[str, object] = {}

    def fake_mainloop(self):
        self.update_idletasks()
        # Open context dialog
        def _find_btn(w, text):
            for ch in w.winfo_children():
                try:
                    if ch.winfo_class() == "TButton" and ch.cget("text").startswith(text):
                        return ch
                except Exception:
                    pass
                got = _find_btn(ch, text)
                if got is not None:
                    return got
            return None

        ctx_btn = _find_btn(self, "会议背景/术语")
        assert ctx_btn is not None
        ctx_btn.invoke()
        self.update_idletasks()
        dlgs = [c for c in self.winfo_children() if isinstance(c, tk.Toplevel)]
        assert dlgs
        dlg = dlgs[0]
        dlg.update_idletasks()
        scr_w = dlg.winfo_screenwidth()
        scr_h = dlg.winfo_screenheight()
        results["w"] = dlg.winfo_width()
        results["h"] = dlg.winfo_height()
        results["scr_w"] = scr_w
        results["scr_h"] = scr_h
        results["has_max"] = _find_btn(dlg, "最大化") is not None
        # Main card 3 button text updated
        results["has_speak_btn"] = _find_btn(self, "让阿明发言") is not None
        dlg.destroy()
        self.destroy()

    tk.Tk.mainloop = fake_mainloop
    try:
        win.run_ui(
            st,
            ctrl,
            on_start=lambda: {},
            on_stop=lambda: {},
            on_summary=lambda: {},
            on_saved=lambda *a, **k: None,
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    assert results["has_max"] is True
    assert results["has_speak_btn"] is True
    exp_min_w = min(int(results["scr_w"]) - 80, max(900, int(int(results["scr_w"]) * 0.80)))
    exp_min_h = min(int(results["scr_h"]) - 100, max(640, int(int(results["scr_h"]) * 0.78)))
    assert int(results["w"]) >= exp_min_w, f"dialog too narrow: {results}"
    assert int(results["h"]) >= exp_min_h, f"dialog too short: {results}"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"[PASS] {name}")
    print("ALL v2.3.1 TESTS PASSED!")
