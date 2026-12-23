from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api_errors import classify
from app.api_tester import test_provider_connection
from app.config import (
    DEFAULT_PROVIDER_META,
    KEY_ENV,
    PROVIDER_CHOICES,
    load_config,
    normalize_provider,
    provider_allows_empty_key,
    save_local_settings,
)
from app.meeting import MeetingController
from app.providers import DeepSeekVoiceProvider, create_realtime_provider
from app.providers.deepseek_voice import pcm16_to_wav_bytes
from app.state import AppState
from app.summary import _call_provider_text_llm
import app.ui.window as win


def test_eleven_platforms_config_aliases_and_factory():
    keys = [val for val, _lbl in PROVIDER_CHOICES]
    expected = {
        "gemini",
        "qwen",
        "doubao",
        "hunyuan",
        "xfyun",
        "deepseek",
        "fun_audio_chat",
        "zhipu",
        "stepfun",
        "openai_compatible",
        "xai",
    }
    assert set(keys) == expected, keys
    assert expected.issubset(set(DEFAULT_PROVIDER_META.keys()))
    assert expected.issubset(set(KEY_ENV.keys()))

    # Aliases
    assert normalize_provider("volcengine") == "doubao"
    assert normalize_provider("SeedRealtime") == "doubao"
    assert normalize_provider("tencent") == "hunyuan"
    assert normalize_provider("hy-realtime".replace("-", "_")) == "hunyuan"
    assert normalize_provider("sparkaudio") == "xfyun"
    assert normalize_provider("iflytek") == "xfyun"
    assert normalize_provider("ds") == "deepseek"
    assert normalize_provider("bailing") == "fun_audio_chat"
    assert normalize_provider("Fun-Audio-Chat-8B") == "fun_audio_chat"

    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = "g"
    cfg.dashscope_api_key = "q"
    cfg.volc_api_key = "d"
    cfg.hunyuan_api_key = "h"
    cfg.xfyun_api_key = "xf"
    cfg.deepseek_api_key = "ds"
    cfg.fun_audio_api_key = ""  # localhost allows empty key!
    cfg.zhipu_api_key = "z"
    cfg.stepfun_api_key = "s"
    cfg.xai_api_key = "x"
    cfg.openai_api_key = "o"

    st = AppState()
    for prov in expected:
        cfg.provider = prov
        p = create_realtime_provider(cfg, st)
        assert p.name == prov, (prov, p.name)
        if prov == "deepseek":
            assert isinstance(p, DeepSeekVoiceProvider)

    # Localhost Fun-Audio-Chat-8B allows empty key; remote URL requires key
    assert provider_allows_empty_key(cfg, "fun_audio_chat", "ws://127.0.0.1:8000/v1/realtime") is True
    assert provider_allows_empty_key(cfg, "fun_audio_chat", "wss://example.com/v1/realtime") is False
    cfg.provider = "fun_audio_chat"
    cfg.providers["fun_audio_chat"] = {"ws_url": "wss://example.com/v1/realtime"}
    try:
        create_realtime_provider(cfg, st)
        raise AssertionError("expected ValueError for remote fun_audio_chat without key")
    except ValueError as e:
        assert "FUN_AUDIO_API_KEY" in str(e)


def test_persistence_error_classification_and_summary_missing_keys():
    import os
    env_keys = ("VOLC_API_KEY", "HUNYUAN_API_KEY", "XFYUN_API_KEY", "DEEPSEEK_API_KEY", "FUN_AUDIO_API_KEY")
    old_env = {k: os.environ.get(k) for k in env_keys}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.example.yaml").write_text(
                (ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8"
            )
            save_local_settings(
                "doubao",
                {
                    "doubao": "volc-secret",
                    "hunyuan": "hy-secret",
                    "xfyun": "xf-secret",
                    "deepseek": "ds-secret",
                    "fun_audio_chat": "fa-secret",
                },
                root=root,
                provider_cfg_updates={
                    "model": "ep-2026-test",
                    "ws_url": "wss://openspeech.bytedance.com/api/v3/realtime/dialogue",
                },
            )
            loaded = load_config(root / "config.yaml")
            assert loaded.provider == "doubao"
            assert loaded.live_model == "ep-2026-test"
            assert loaded.active_provider_cfg["ws_url"].startswith("wss://openspeech.bytedance.com")
            assert loaded.volc_api_key == "volc-secret"
            assert loaded.hunyuan_api_key == "hy-secret"
            assert loaded.xfyun_api_key == "xf-secret"
            assert loaded.deepseek_api_key == "ds-secret"
            assert loaded.fun_audio_api_key == "fa-secret"
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # Missing key classification & friendly API tester prompt
    cfg = load_config(ROOT / "config.example.yaml")
    for prov, env_name in (
        ("doubao", "VOLC_API_KEY"),
        ("hunyuan", "HUNYUAN_API_KEY"),
        ("xfyun", "XFYUN_API_KEY"),
        ("deepseek", "DEEPSEEK_API_KEY"),
    ):
        cause, _st, _raw = classify(ValueError(f"缺少 {env_name}"))
        assert cause == "missing_key", (prov, cause)
        ok, msg = test_provider_connection(cfg, prov, "")
        assert ok is False and "API Key" in msg, (prov, msg)

        cfg.provider = prov
        cfg.volc_api_key = ""
        cfg.hunyuan_api_key = ""
        cfg.xfyun_api_key = ""
        cfg.deepseek_api_key = ""
        try:
            _call_provider_text_llm(cfg, "hello")
            raise AssertionError(f"expected missing key ValueError for {prov}")
        except ValueError as e:
            assert env_name in str(e), (prov, e)


def test_deepseek_wav_and_mocked_pipeline():
    pcm = b"\x00\x01" * 16000  # 1s of 16kHz 16-bit mono
    wav = pcm16_to_wav_bytes(pcm, sample_rate=16000, channels=1)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE" and len(wav) == 44 + len(pcm)

    st = AppState(allow_speak=True)
    prov = DeepSeekVoiceProvider("fake-ds-key", DEFAULT_PROVIDER_META["deepseek"], st)

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None, lines=None, text=""):
            self.status_code = status_code
            self._json = json_data or {}
            self._lines = lines or []
            self.text = text
            self.request = None

        def json(self):
            return self._json

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

        async def aread(self):
            return self.text.encode("utf-8")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _FakeHttpClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **k):
            assert url.endswith("/models")
            return _FakeResp(200)

        async def post(self, url, **k):
            assert url.endswith("/tools/asr")
            return _FakeResp(200, json_data={"text": "大家好，我是王总。"})

        def stream(self, method, url, **k):
            assert url.endswith("/chat/completions")
            lines = [
                'data: {"choices":[{"delta":{"content":"收到，"}}]}',
                'data: {"choices":[{"delta":{"content":"王总。"}}]}',
                "data: [DONE]",
            ]
            return _FakeResp(200, lines=lines)

    class _FakeWs:
        def __init__(self):
            self.sent = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, data):
            self.sent.append(json.loads(data))

        def __aiter__(self):
            self._msgs = [b"\x01\x02" * 40, json.dumps({"event": "finished"})]
            self._i = 0
            return self

        async def __anext__(self):
            if self._i >= len(self._msgs):
                raise StopAsyncIteration
            v = self._msgs[self._i]
            self._i += 1
            return v

    fake_ws = _FakeWs()
    in_tx: list[str] = []
    out_tx: list[str] = []
    out_pcm: list[bytes] = []
    chunks = [pcm, None, None, None]
    idx = {"i": 0}

    async def get_chunk():
        i = idx["i"]
        idx["i"] += 1
        return chunks[i] if i < len(chunks) else None

    async def on_audio(b: bytes):
        out_pcm.append(b)

    def should_stop() -> bool:
        return idx["i"] >= 6 or len(out_pcm) >= 1

    async def run():
        with patch("app.providers.deepseek_voice.httpx.AsyncClient", _FakeHttpClient), patch(
            "app.providers.deepseek_voice.websockets.connect", return_value=fake_ws
        ):
            await prov.run_session(
                system_prompt="你是阿明",
                get_audio_chunk=get_chunk,
                on_audio_output=on_audio,
                on_input_transcript=lambda t, done: in_tx.append(t) if done else None,
                on_output_transcript=lambda t, done, _sup: out_tx.append(t) if done else None,
                should_stop=should_stop,
            )

    asyncio.run(run())
    assert in_tx == ["大家好，我是王总。"], in_tx
    assert out_tx == ["收到，王总。"], out_tx
    assert len(out_pcm) == 1 and out_pcm[0] == b"\x01\x02" * 40
    assert any(m.get("event") == "finish_text" for m in fake_ws.sent)


def test_ui_v13_all_11_platforms_and_ws_url_switching():
    cfg = load_config(ROOT / "config.example.yaml")
    cfg.gemini_api_key = ""
    state = AppState(allow_speak=False)
    ctrl = MeetingController(cfg, state)

    orig_mainloop = tk.Tk.mainloop
    res: dict[str, object] = {}

    def inspect_and_close(self):
        self.update_idletasks()
        self.update()
        self.update_idletasks()

        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        prov_combo = None
        entries = []
        btn_stats: dict[str, tuple[int, int, int]] = {}
        root_w = self.winfo_width()
        labels: set[str] = set()

        for w in walk(self):
            cls = w.winfo_class()
            if cls == "TCombobox":
                vals = w.cget("values")
                if isinstance(vals, (list, tuple)) and len(vals) >= 11:
                    prov_combo = w
            elif cls == "TEntry":
                entries.append(w)
            elif cls == "Label":
                t = str(w.cget("text"))
                if t:
                    labels.add(t)
            elif cls == "TButton":
                txt = str(w.cget("text"))
                if txt and w.winfo_ismapped():
                    actual_w = w.winfo_width()
                    req_w = w.winfo_reqwidth()
                    right = (w.winfo_rootx() - self.winfo_rootx()) + actual_w
                    btn_stats[txt] = (actual_w, req_w, right)

        assert prov_combo is not None, "model platform combobox with 11 items not found"
        res["combo_values"] = tuple(prov_combo.cget("values"))
        res["has_ws_label"] = "接口地址：" in labels
        res["btn_stats"] = btn_stats
        res["root_w"] = root_w

        # Switch to doubao, deepseek, and fun_audio_chat and verify fields update cleanly
        label_map = {lbl: val for val, lbl in PROVIDER_CHOICES}
        prov_to_lbl = {val: lbl for val, lbl in PROVIDER_CHOICES}

        prov_combo.set(prov_to_lbl["doubao"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["doubao_model"] = entries[0].get()
        res["doubao_ws"] = entries[1].get()

        prov_combo.set(prov_to_lbl["deepseek"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["deepseek_model"] = entries[0].get()
        res["deepseek_ws"] = entries[1].get()

        prov_combo.set(prov_to_lbl["fun_audio_chat"])
        prov_combo.event_generate("<<ComboboxSelected>>")
        self.update_idletasks()
        res["fun_model"] = entries[0].get()
        res["fun_ws"] = entries[1].get()
        def _lbl_text(w) -> str:
            tv = str(w.cget("textvariable"))
            if tv:
                return str(self.getvar(tv))
            return str(w.cget("text"))

        res["fun_key_status_labels"] = [
            _lbl_text(w) for w in walk(self) if w.winfo_class() == "Label" and _lbl_text(w) == "本机免密"
        ]
        self.destroy()

    tk.Tk.mainloop = inspect_and_close
    try:
        win.run_ui(
            state,
            ctrl,
            on_start=lambda: None,
            on_stop=lambda: None,
            on_summary=lambda: {},
            on_saved=lambda *a, **k: None,
            on_next=lambda: {},
            auto_start=False,
        )
    finally:
        tk.Tk.mainloop = orig_mainloop

    expected_labels = {lbl for _v, lbl in PROVIDER_CHOICES}
    assert expected_labels.issubset(set(res["combo_values"])), res["combo_values"]
    assert res["has_ws_label"] is True
    assert res["doubao_model"] == "Doubao-Seed-Realtime-1.0", res["doubao_model"]
    assert "openspeech.bytedance.com" in str(res["doubao_ws"]), res["doubao_ws"]
    assert res["deepseek_model"] == "deepseek-chat", res["deepseek_model"]
    assert "api.deepseek.com/v1/tools/tts" in str(res["deepseek_ws"]), res["deepseek_ws"]
    assert res["fun_model"] == "Fun-Audio-Chat-8B", res["fun_model"]
    assert "127.0.0.1:8000" in str(res["fun_ws"]), res["fun_ws"]
    assert res["fun_key_status_labels"], "expected 本机免密 status label for localhost Fun-Audio-Chat-8B"

    btn_stats = res["btn_stats"]
    root_w = int(res["root_w"])
    for label in ("联网测试并保存", "仅保存", "历史会议", "会议背景/术语", "三方互听说明", "▶ 开始会议", "■ 结束会议并总结", "＋ 开启下一场会议"):
        assert label in btn_stats, f"missing button {label}"
        actual_w, req_w, right = btn_stats[label]
        assert actual_w >= req_w - 2, f"truncated {label}: {actual_w} < {req_w}"
        assert right <= root_w + 2, f"overflow {label}: {right} > {root_w}"


if __name__ == "__main__":
    test_eleven_platforms_config_aliases_and_factory()
    test_persistence_error_classification_and_summary_missing_keys()
    test_deepseek_wav_and_mocked_pipeline()
    test_ui_v13_all_11_platforms_and_ws_url_switching()
    print("test_v13_improvements: PASS")
