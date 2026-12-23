from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

from app.api.server import create_app, start_api_server
from app.config import ROOT, key_for_provider, load_config, save_local_settings
from app.meeting import MeetingController
from app.state import AppState, MeetingStatus


def log_error(text: str) -> None:
    try:
        with (ROOT / "运行日志.txt").open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except Exception:
        pass


def show_error_box(text: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("阿明 · 启动出错", text)
        r.destroy()
    except Exception:
        print(text)


def try_start_hotkey(state: AppState, enabled: bool, key: str) -> None:
    if not enabled or sys.platform != "win32":
        return
    try:
        import keyboard  # type: ignore
    except Exception:
        return
    keyboard.add_hotkey(key, lambda: state.set_hard_muted(not state.hard_muted))


def main() -> int:
    parser = argparse.ArgumentParser(description="多人会议 · 拟人 AI 即时对话")
    parser.add_argument("--config", default=None)
    parser.add_argument("--no-ui", action="store_true")
    parser.add_argument("--no-auto-start", action="store_true")
    parser.add_argument("--mock-audio", action="store_true")
    parser.add_argument("--provider", default=None)
    args = parser.parse_args()

    # 缺 .env / config.yaml 时直接用默认值，不退出，也不要求复制文件。
    cfg = load_config(args.config)
    if args.provider:
        cfg.provider = args.provider.strip()
    if args.mock_audio:
        cfg.audio["capture_mode"] = "mock"

    state = AppState(
        allow_speak=False,  # 默认不让阿明说话，直到用户点「让阿明说话」
        assistant_name=cfg.assistant_name,
        live_model=cfg.live_model,
        provider=cfg.provider,
        provider_label=cfg.provider_label,
        api_base="http://%s:%s" % (cfg.api_host, cfg.api_port),
    )
    controller = MeetingController(cfg, state)

    app = create_app(
        state,
        start_meeting=controller.start_meeting,
        stop_meeting=controller.stop_meeting,
        get_transcript=controller.get_transcript,
        make_summary=controller.make_summary,
        rename_speaker=controller.rename_speaker,
        add_bookmark=controller.add_bookmark,
        next_meeting=controller.start_next_meeting,
        list_history=controller.list_history,
        ask_question=controller.ask_question,
    )
    server = None
    try:
        server, _ = start_api_server(app, host=cfg.api_host, port=cfg.api_port)
    except Exception as exc:
        log_error("本地 API 启动失败：%s" % exc)

    try_start_hotkey(
        state,
        enabled=bool(cfg.speak_gate.get("hotkey_enabled", True)),
        key=str(cfg.speak_gate.get("toggle_key", "f9")),
    )

    def on_saved(
        provider: str,
        key: str,
        output_device_keyword: str = "",
        input_device_keyword: str = "",
        meeting_output_device_keyword: str = "",
        speakerphone_echo_guard: bool = False,
        scene: str = "online",
        capture_mode: str = "wasapi_mix",
        model_name: str = "",
        ws_url: str = "",
    ) -> None:
        keys = {provider: key} if key else {}
        audio_updates = {
            "scene": scene,
            "capture_mode": capture_mode,
            "output_device_keyword": output_device_keyword,
            "input_device_keyword": input_device_keyword,
            "meeting_output_device_keyword": meeting_output_device_keyword,
            "speakerphone_echo_guard": bool(speakerphone_echo_guard),
        }
        p_upd: dict[str, str] = {}
        if model_name.strip():
            p_upd["model"] = model_name.strip()
        if ws_url.strip():
            p_upd["ws_url"] = ws_url.strip()
        provider_cfg_updates = p_upd or None
        save_local_settings(
            provider,
            keys,
            audio_updates=audio_updates,
            provider_cfg_updates=provider_cfg_updates,
        )
        new = load_config(args.config)
        cfg.provider = new.provider
        cfg.providers = new.providers
        cfg.gemini_api_key = new.gemini_api_key
        cfg.dashscope_api_key = new.dashscope_api_key
        cfg.volc_api_key = new.volc_api_key
        cfg.hunyuan_api_key = new.hunyuan_api_key
        cfg.xfyun_api_key = new.xfyun_api_key
        cfg.deepseek_api_key = new.deepseek_api_key
        cfg.fun_audio_api_key = new.fun_audio_api_key
        cfg.zhipu_api_key = new.zhipu_api_key
        cfg.stepfun_api_key = new.stepfun_api_key
        cfg.xai_api_key = new.xai_api_key
        cfg.openai_api_key = new.openai_api_key
        cfg.audio = new.audio
        state.provider = cfg.provider
        state.provider_label = cfg.provider_label
        state.live_model = cfg.live_model
        if controller.audio is not None and hasattr(controller.audio, "set_speakerphone_echo_guard"):
            controller.audio.set_speakerphone_echo_guard(bool(speakerphone_echo_guard))

    ui_enabled = bool(cfg.ui.get("enabled", True)) and not args.no_ui
    try:
        if ui_enabled:
            from app.ui.window import run_ui

            # v0.6：由用户点击「开始会议」启动，避免未测试 API 或设备就自动连麦消耗额度。
            run_ui(
                state,
                controller,
                on_start=controller.start_meeting,
                on_stop=controller.stop_meeting,
                on_summary=lambda: controller.make_summary(True),
                on_saved=on_saved,
                on_next=lambda: controller.start_next_meeting(True),
                auto_start=False,
            )
        else:
            if key_for_provider(cfg) and "--auto-start" in sys.argv:
                controller.start_meeting()
            while True:
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if controller.recorder is not None and controller.recorder.active:
                controller.stop_meeting()
        except Exception:
            pass
        if server is not None:
            server.should_exit = True
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        tb = traceback.format_exc()
        log_error(tb)
        show_error_box("程序启动出错，详情已写入「运行日志.txt」。\n\n" + tb[-800:])
        raise SystemExit(1)
