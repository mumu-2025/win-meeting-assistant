from __future__ import annotations

import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

from app.api_guide import GUIDE_TEXT, tip_for_provider
from app.api_tester import test_provider_connection
from app.audio.engine import (
    auto_resolve_scene_audio,
    list_windows_input_devices,
    list_windows_output_devices,
    play_test_tone,
    test_mic_and_speaker,
    test_microphone,
)
from app.config import (
    DEFAULT_PROVIDER_META,
    PROVIDER_CHOICES,
    default_model_for_provider,
    default_ws_url_for_provider,
    key_for_provider,
    normalize_provider,
    read_context_file,
    save_local_settings,
)
from app.history import load_session_transcript_text
from app.session_recorder import fmt_rel
from app.state import AppState
from app.summary import SUMMARY_TEMPLATE_CHOICES, get_summary_template
from app.ui.stealth import (
    enable_windows_dpi_awareness,
    get_windows_ui_font,
    set_window_capture_excluded,
    set_window_topmost,
)
from app.ui.widgets import ModernCheckbox, ModernRadio, create_app_icon

FONT = get_windows_ui_font()
DEFAULT_MIC_LABEL = "系统默认麦克风"
DEFAULT_OUT_LABEL = "系统默认扬声器"

# 现代 Windows 11 极简浅色层次配色
BG_PAGE = "#F1F5F9"
BG_CARD = "#FFFFFF"
BG_SUBTLE = "#F8FAFC"
BORDER = "#DCE4F0"
BORDER_LIGHT = "#EEF2F7"
BORDER_STRONG = "#CBD5E1"
TEXT_MAIN = "#0F172A"
TEXT_SUB = "#475569"
TEXT_MUTED = "#64748B"
PRIMARY = "#2563EB"
PRIMARY_DARK = "#1D4ED8"
INDIGO = "#4F46E5"
TEAL = "#0D9488"
TEAL_BG = "#F0FDFA"
TEAL_BORDER = "#99F6E4"
SUCCESS = "#15803D"
SUCCESS_BG = "#ECFDF5"
WARN = "#B45309"
WARN_BG = "#FFFBEB"
DANGER = "#B91C1C"
DANGER_BG = "#FEF2F2"
INFO_BG = "#EFF6FF"

STATUS_CN = {
    "idle": "未在开会",
    "starting": "正在连接…",
    "running": "会议进行中",
    "stopping": "正在结束…",
    "error": "连接出错",
}


def format_transcript_line(stamp: str, speaker_label: str, text: str, suppressed: bool = False) -> str:
    """严格按「【时间】，说话人：内容」格式输出单条发言。"""
    clean_text = (text or "").strip()
    prefix = "（未播出）" if suppressed else ""
    return f"【{stamp}】，{speaker_label}：{prefix}{clean_text}"


def run_ui(
    state: AppState,
    controller: Any,
    *,
    on_start: Callable[[], Any],
    on_stop: Callable[[], Any],
    on_summary: Callable[[], dict],
    on_saved: Callable[..., None],
    on_next: Callable[[], Any] | None = None,
    auto_start: bool = False,
) -> None:
    """v1.2 主窗口：自适应铺满无底部留白 + 兼容 v1.0 全量纪要模板 + 实时高亮搜索 + 历史重生成 Word。"""
    global FONT
    enable_windows_dpi_awareness()
    FONT = get_windows_ui_font()

    if on_next is None:
        on_next = lambda: controller.start_next_meeting(True)

    root = tk.Tk()
    root.title("阿明 · 多人会议语音助手")
    try:
        app_icon = create_app_icon(root, size=64)
        root.iconphoto(True, app_icon)
        root._app_icon_ref = app_icon  # type: ignore[attr-defined]
    except Exception:
        pass
    scr_w = root.winfo_screenwidth() or 1280
    scr_h = root.winfo_screenheight() or 800
    try:
        dpi_scale = max(1.0, float(root.tk.call("tk", "scaling")) / (96.0 / 72.0))
    except Exception:
        dpi_scale = 1.0
    # 按真实 DPI 比例自适应初始尺寸，同时夹紧不超过屏幕可用空间
    init_w = min(int(scr_w * 0.90), max(860, int(900 * min(dpi_scale, 2.0))))
    init_h = min(int(scr_h * 0.88), max(700, int(860 * min(dpi_scale, 1.8))))
    root.geometry(f"{init_w}x{init_h}")
    root.minsize(min(init_w, int(700 * min(dpi_scale, 1.5))), min(init_h, int(560 * min(dpi_scale, 1.4))))
    root.configure(bg=BG_PAGE)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    pad_btn_x = max(9, int(round(10 * min(dpi_scale, 1.4))))
    pad_btn_y = max(5, int(round(5 * min(dpi_scale, 1.3))))
    style.configure(".", font=(FONT, 9), background=BG_CARD, foreground=TEXT_MAIN)
    style.configure("Page.TFrame", background=BG_PAGE)
    style.configure("Card.TFrame", background=BG_CARD)
    style.configure("TLabel", background=BG_CARD, foreground=TEXT_MAIN, font=(FONT, 9))
    style.configure("Sub.TLabel", background=BG_CARD, foreground=TEXT_SUB, font=(FONT, 9))
    style.configure("PageSub.TLabel", background=BG_PAGE, foreground=TEXT_SUB, font=(FONT, 9))

    # 现代扁平按钮组
    style.configure(
        "TButton",
        font=(FONT, 9),
        padding=(pad_btn_x, pad_btn_y),
        background=BG_SUBTLE,
        foreground=TEXT_MAIN,
        bordercolor=BORDER_STRONG,
        lightcolor=BG_SUBTLE,
        darkcolor=BG_SUBTLE,
        focuscolor=BORDER,
        relief="flat",
        borderwidth=1,
    )
    style.map(
        "TButton",
        background=[("active", "#EFF6FF"), ("pressed", "#E2E8F0"), ("disabled", BG_SUBTLE)],
        foreground=[("disabled", "#94A3B8")],
        bordercolor=[("active", "#93C5FD"), ("disabled", "#E2E8F0")],
    )
    style.configure(
        "Primary.TButton",
        font=(FONT, 10, "bold"),
        padding=(pad_btn_x + 3, pad_btn_y + 2),
        background=PRIMARY,
        foreground="#FFFFFF",
        bordercolor=PRIMARY,
        lightcolor=PRIMARY,
        darkcolor=PRIMARY,
        focuscolor=PRIMARY,
        relief="flat",
        borderwidth=0,
    )
    style.map(
        "Primary.TButton",
        background=[("active", PRIMARY_DARK), ("pressed", "#1E40AF"), ("disabled", "#93C5FD")],
        foreground=[("disabled", "#FFFFFF")],
    )
    style.configure(
        "Danger.TButton",
        font=(FONT, 10, "bold"),
        padding=(pad_btn_x + 3, pad_btn_y + 2),
        background=DANGER_BG,
        foreground=DANGER,
        bordercolor="#FECACA",
        lightcolor=DANGER_BG,
        darkcolor=DANGER_BG,
        focuscolor=DANGER_BG,
        relief="flat",
        borderwidth=1,
    )
    style.map(
        "Danger.TButton",
        background=[("active", "#FEE2E2"), ("pressed", "#FECACA"), ("disabled", BG_SUBTLE)],
        foreground=[("disabled", "#94A3B8")],
        bordercolor=[("active", "#FCA5A5"), ("disabled", "#E2E8F0")],
    )
    style.configure(
        "Next.TButton",
        font=(FONT, 10, "bold"),
        padding=(pad_btn_x + 3, pad_btn_y + 2),
        background=TEAL_BG,
        foreground="#0F766E",
        bordercolor=TEAL_BORDER,
        lightcolor=TEAL_BG,
        darkcolor=TEAL_BG,
        focuscolor=TEAL_BG,
        relief="flat",
        borderwidth=1,
    )
    style.map(
        "Next.TButton",
        background=[("active", "#CCFBF1"), ("pressed", "#99F6E4"), ("disabled", BG_SUBTLE)],
        foreground=[("disabled", "#94A3B8")],
        bordercolor=[("active", "#5EEAD4"), ("disabled", "#E2E8F0")],
    )
    style.configure(
        "Accent.TButton",
        font=(FONT, 9, "bold"),
        padding=(pad_btn_x, pad_btn_y),
        background=INFO_BG,
        foreground=PRIMARY_DARK,
        bordercolor="#BFDBFE",
        lightcolor=INFO_BG,
        darkcolor=INFO_BG,
        focuscolor=INFO_BG,
        relief="flat",
        borderwidth=1,
    )
    style.map(
        "Accent.TButton",
        background=[("active", "#DBEAFE"), ("pressed", "#BFDBFE"), ("disabled", BG_SUBTLE)],
        foreground=[("disabled", "#94A3B8")],
        bordercolor=[("active", "#60A5FA"), ("disabled", "#E2E8F0")],
    )
    style.configure(
        "TEntry",
        fieldbackground="#FFFFFF",
        bordercolor=BORDER_STRONG,
        lightcolor=BORDER_STRONG,
        darkcolor=BORDER_STRONG,
        padding=(6, 4),
    )
    style.map("TEntry", bordercolor=[("focus", PRIMARY)])
    style.configure(
        "TCombobox",
        fieldbackground="#FFFFFF",
        background=BG_SUBTLE,
        bordercolor=BORDER_STRONG,
        lightcolor=BORDER_STRONG,
        darkcolor=BORDER_STRONG,
        arrowcolor=TEXT_SUB,
        padding=(6, 4),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", "#FFFFFF"), ("disabled", BG_SUBTLE)],
        selectbackground=[("readonly", "#FFFFFF")],
        selectforeground=[("readonly", TEXT_MAIN)],
        background=[("readonly", BG_SUBTLE), ("active", "#EFF6FF")],
        foreground=[("readonly", TEXT_MAIN), ("disabled", "#94A3B8")],
        bordercolor=[("focus", PRIMARY)],
    )
    style.configure(
        "Green.Horizontal.TProgressbar",
        troughcolor="#E2E8F0",
        background="#10B981",
        bordercolor="#E2E8F0",
        lightcolor="#10B981",
        darkcolor="#10B981",
        thickness=max(9, int(round(9 * min(dpi_scale, 1.5)))),
    )
    style.configure(
        "Blue.Horizontal.TProgressbar",
        troughcolor="#E2E8F0",
        background="#3B82F6",
        bordercolor="#E2E8F0",
        lightcolor="#3B82F6",
        darkcolor="#3B82F6",
        thickness=max(9, int(round(9 * min(dpi_scale, 1.5)))),
    )
    root.option_add("*Font", (FONT, 9))

    cfg = controller.cfg
    name = cfg.assistant_name

    # ---------- 外层自适应纵向滚动容器 ----------
    outer = tk.Frame(root, bg=BG_PAGE)
    outer.pack(fill=tk.BOTH, expand=True)
    canvas = tk.Canvas(outer, bg=BG_PAGE, highlightthickness=0, borderwidth=0)
    vscroll = ttk.Scrollbar(outer, orient=tk.VERTICAL, command=canvas.yview)
    canvas.configure(yscrollcommand=vscroll.set)
    vscroll.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    page = tk.Frame(canvas, bg=BG_PAGE, padx=int(16 * min(dpi_scale, 1.35)), pady=int(12 * min(dpi_scale, 1.35)))
    canvas_win = canvas.create_window((0, 0), window=page, anchor="nw")

    wrap_targets: list[tuple[tk.Widget, int]] = []
    _in_sync = {"flag": False}
    last_geom = {"w": 0, "h": 0}

    def _sync_layout(_e=None) -> None:
        if _in_sync["flag"]:
            return
        _in_sync["flag"] = True
        try:
            cw = canvas.winfo_width()
            ch = canvas.winfo_height()
            if cw <= 1 or ch <= 1:
                return
            w = max(560, cw)
            if w != last_geom["w"]:
                canvas.itemconfigure(canvas_win, width=w)
                for lbl, pad in wrap_targets:
                    try:
                        lbl.configure(wraplength=max(320, w - pad))
                    except Exception:
                        pass
                last_geom["w"] = w
            req_h = page.winfo_reqheight()
            target_h = max(req_h, ch)
            if target_h != last_geom["h"]:
                canvas.itemconfigure(canvas_win, height=target_h)
                last_geom["h"] = target_h
            canvas.configure(scrollregion=(0, 0, w, target_h))
            if req_h <= ch:
                canvas.yview_moveto(0.0)
        finally:
            _in_sync["flag"] = False

    def _schedule_sync_layout() -> None:
        try:
            canvas.after_idle(_sync_layout)
        except Exception:
            pass

    page.bind("<Configure>", _sync_layout)
    canvas.bind("<Configure>", _sync_layout)

    def _on_outer_mousewheel(event) -> None:
        w = root.winfo_containing(event.x_root, event.y_root)
        if isinstance(w, (tk.Text, tk.Listbox)):
            return
        if page.winfo_reqheight() <= canvas.winfo_height():
            return
        delta = int(-1 * (event.delta / 120)) if event.delta else 0
        if delta:
            canvas.yview_scroll(delta, "units")

    root.bind_all("<MouseWheel>", _on_outer_mousewheel)

    stripe_w = max(3, int(round(3.5 * min(dpi_scale, 1.5))))

    def make_card(parent: tk.Misc, *, accent_color: str = PRIMARY, expand: bool = False) -> tuple[tk.Frame, tk.Frame, tk.Frame]:
        shell = tk.Frame(
            parent,
            bg=BG_CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        if expand:
            shell.pack(fill=tk.BOTH, expand=True)
        else:
            shell.pack(fill=tk.X, pady=(0, int(10 * min(dpi_scale, 1.3))))
        stripe = tk.Frame(shell, bg=accent_color, width=stripe_w)
        stripe.pack(side=tk.LEFT, fill=tk.Y)
        body = tk.Frame(
            shell,
            bg=BG_CARD,
            padx=int(15 * min(dpi_scale, 1.3)),
            pady=int(11 * min(dpi_scale, 1.25)),
        )
        body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        return body, stripe, shell

    # ---------- 顶部现代卡片式顶栏（清爽无冗余副标题） ----------
    header_card = tk.Frame(
        page,
        bg=BG_CARD,
        highlightbackground=BORDER,
        highlightthickness=1,
        padx=int(14 * min(dpi_scale, 1.3)),
        pady=int(9 * min(dpi_scale, 1.2)),
    )
    header_card.pack(fill=tk.X, pady=(0, int(10 * min(dpi_scale, 1.3))))

    brand_bar = tk.Frame(header_card, bg=PRIMARY, width=max(4, int(round(4 * min(dpi_scale, 1.4)))), height=int(22 * min(dpi_scale, 1.4)))
    brand_bar.pack(side=tk.LEFT, padx=(0, int(10 * min(dpi_scale, 1.2))))
    tk.Label(
        header_card,
        text=f"{name} · 多人会议语音助手",
        font=(FONT, 14, "bold"),
        bg=BG_CARD,
        fg=TEXT_MAIN,
    ).pack(side=tk.LEFT, anchor="center")

    top_badge_var = tk.StringVar(value="未在开会")
    top_badge = tk.Label(
        header_card,
        textvariable=top_badge_var,
        font=(FONT, 9, "bold"),
        bg="#EEF2F7",
        fg=TEXT_SUB,
        padx=int(12 * min(dpi_scale, 1.2)),
        pady=int(4 * min(dpi_scale, 1.2)),
    )
    top_badge.pack(side=tk.RIGHT, anchor="center")

    stealth_var = tk.BooleanVar(value=False)
    topmost_var = tk.BooleanVar(value=False)
    top_opts = tk.Frame(
        header_card,
        bg=BG_SUBTLE,
        highlightbackground=BORDER_LIGHT,
        highlightthickness=1,
        padx=int(10 * min(dpi_scale, 1.2)),
        pady=int(3 * min(dpi_scale, 1.1)),
    )
    top_opts.pack(side=tk.RIGHT, padx=(0, int(12 * min(dpi_scale, 1.3))))
    stealth_chk = ModernCheckbox(
        top_opts,
        text="共享屏幕隐身",
        variable=stealth_var,
        bg=BG_SUBTLE,
        fg=TEXT_SUB,
        accent=PRIMARY,
        font=(FONT, 9),
        dpi_scale=dpi_scale,
        text_padx=6,
    )
    stealth_chk.pack(side=tk.LEFT, padx=(0, int(12 * min(dpi_scale, 1.2))))
    topmost_chk = ModernCheckbox(
        top_opts,
        text="窗口置顶",
        variable=topmost_var,
        bg=BG_SUBTLE,
        fg=TEXT_SUB,
        accent=PRIMARY,
        font=(FONT, 9),
        dpi_scale=dpi_scale,
        text_padx=6,
    )
    topmost_chk.pack(side=tk.LEFT)

    # ================================================================
    # 1. 模型与密钥（放在最上面）
    # ================================================================
    has_initial_key = bool(key_for_provider(cfg))
    card1, _c1_stripe, _c1_shell = make_card(page, accent_color=INDIGO)

    c1_head = tk.Frame(card1, bg=BG_CARD)
    c1_head.pack(fill=tk.X)
    tk.Label(c1_head, text="1. 模型与密钥", font=(FONT, 11, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)
    c1_summary_var = tk.StringVar(
        value=f"当前生效：{cfg.provider_label}（已保存，一直沿用至主动更换）"
        if has_initial_key
        else "⚠ 首次使用请先添加 API Key 并联网测试"
    )
    c1_summary_lbl = tk.Label(
        c1_head,
        textvariable=c1_summary_var,
        font=(FONT, 9, "bold" if not has_initial_key else "normal"),
        bg=SUCCESS_BG if has_initial_key else WARN_BG,
        fg=SUCCESS if has_initial_key else WARN,
        padx=8,
        pady=2,
    )
    c1_summary_lbl.pack(side=tk.LEFT, padx=(10, 0))
    toggle_cfg_btn = ttk.Button(c1_head, text="收起" if not has_initial_key else "展开设置")
    toggle_cfg_btn.pack(side=tk.RIGHT)

    settings_body = tk.Frame(card1, bg=BG_CARD)
    tk.Frame(settings_body, bg=BORDER_LIGHT, height=1).pack(fill=tk.X, pady=(8, 4))

    lock_notice_lbl = tk.Label(
        settings_body,
        text="🔒 会议进行中已锁定模型、API Key 与音频设备，如需更换请先点击「■ 结束会议并总结」。",
        font=(FONT, 9, "bold"),
        bg=WARN_BG,
        fg=WARN,
        anchor="w",
        justify=tk.LEFT,
        padx=10,
        pady=5,
        wraplength=680,
    )
    wrap_targets.append((lock_notice_lbl, 96))

    # 平台、模型型号与接口地址选择（支持 3 大实时语音平台 + 自定义模型名/兼容网关地址）
    prov_labels = [lbl for _val, lbl in PROVIDER_CHOICES]
    label_to_prov = {lbl: val for val, lbl in PROVIDER_CHOICES}
    prov_to_label = {val: lbl for val, lbl in PROVIDER_CHOICES}
    init_prov = normalize_provider(cfg.provider)
    provider_var = tk.StringVar(value=init_prov)
    provider_display_var = tk.StringVar(value=prov_to_label.get(init_prov, prov_labels[0]))
    model_name_var = tk.StringVar(value=str(cfg.live_model or default_model_for_provider(init_prov)))
    init_ws = (
        "Google 官方 SDK 自动管理"
        if init_prov == "gemini"
        else str(cfg.active_provider_cfg.get("ws_url") or default_ws_url_for_provider(init_prov))
    )
    ws_url_var = tk.StringVar(value=init_ws)

    prov_row = tk.Frame(settings_body, bg=BG_CARD)
    prov_row.pack(fill=tk.X, pady=(4, 0))
    tk.Label(prov_row, text="模型平台：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB, width=9, anchor="w").pack(side=tk.LEFT)
    prov_combo = ttk.Combobox(prov_row, textvariable=provider_display_var, values=prov_labels, state="readonly", width=30)
    prov_combo.pack(side=tk.LEFT, padx=(0, 12))
    tk.Label(prov_row, text="模型型号：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB).pack(side=tk.LEFT, padx=(0, 4))
    model_entry = ttk.Entry(prov_row, textvariable=model_name_var, font=(FONT, 9))
    model_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

    ws_url_row = tk.Frame(settings_body, bg=BG_CARD)
    ws_url_row.pack(fill=tk.X, pady=(5, 0))
    tk.Label(ws_url_row, text="接口地址：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB, width=9, anchor="w").pack(side=tk.LEFT)
    ws_url_entry = ttk.Entry(ws_url_row, textvariable=ws_url_var, font=(FONT, 9))
    ws_url_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
    if init_prov == "gemini":
        ws_url_entry.configure(state=tk.DISABLED)

    def _sync_provider_fields(chosen: str) -> None:
        pblock = dict(DEFAULT_PROVIDER_META.get(chosen) or {})
        pblock.update(dict((cfg.providers or {}).get(chosen) or {}))
        model_name_var.set(str(pblock.get("model") or default_model_for_provider(chosen)))
        if chosen == "gemini":
            ws_url_entry.configure(state=tk.NORMAL)
            ws_url_var.set("Google 官方 SDK 自动管理")
            ws_url_entry.configure(state=tk.DISABLED)
        else:
            ws_url_entry.configure(state=tk.NORMAL)
            ws_url_var.set(str(pblock.get("ws_url") or default_ws_url_for_provider(chosen)))
        provider_tip_var.set(tip_for_provider(chosen))

    def _on_prov_combo_selected(_e=None) -> None:
        chosen = label_to_prov.get(provider_display_var.get(), "gemini")
        _sync_provider_fields(chosen)
        provider_var.set(chosen)

    prov_combo.bind("<<ComboboxSelected>>", _on_prov_combo_selected)

    # API Key 行（带联网测试并保存 + 仅保存）
    key_row = tk.Frame(settings_body, bg=BG_CARD)
    key_row.pack(fill=tk.X, pady=(6, 0))
    tk.Label(key_row, text="API Key：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB, width=9, anchor="w").pack(side=tk.LEFT)
    key_var = tk.StringVar(value="")
    key_entry = ttk.Entry(key_row, textvariable=key_var, show="●", font=(FONT, 9))
    key_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
    show_var = tk.BooleanVar(value=False)
    show_key_chk = ModernCheckbox(
        key_row,
        text="显示",
        variable=show_var,
        command=lambda: key_entry.configure(show="" if show_var.get() else "●"),
        bg=BG_CARD,
        fg=TEXT_SUB,
        accent=PRIMARY,
        font=(FONT, 9),
        dpi_scale=dpi_scale,
        text_padx=5,
    )
    show_key_chk.pack(side=tk.LEFT, padx=(8, 6))
    api_test_btn = ttk.Button(key_row, text="联网测试并保存", style="Accent.TButton")
    api_test_btn.pack(side=tk.LEFT, padx=(2, 4))
    key_confirm_btn = ttk.Button(key_row, text="仅保存")
    key_confirm_btn.pack(side=tk.LEFT)
    key_status_var = tk.StringVar(value="")
    key_status_lbl = tk.Label(key_row, textvariable=key_status_var, font=(FONT, 9, "bold"), bg=BG_CARD, fg=SUCCESS)
    key_status_lbl.pack(side=tk.LEFT, padx=(6, 0))

    provider_tip_var = tk.StringVar(value=tip_for_provider(init_prov))
    provider_tip_lbl = tk.Label(
        settings_body,
        textvariable=provider_tip_var,
        font=(FONT, 9),
        bg=INFO_BG,
        fg="#1E40AF",
        anchor="w",
        justify=tk.LEFT,
        padx=10,
        pady=5,
        wraplength=680,
    )
    provider_tip_lbl.pack(fill=tk.X, pady=(6, 0))
    wrap_targets.append((provider_tip_lbl, 96))

    # 音频设备区
    def _disp(saved: str, default_lbl: str) -> str:
        s = (saved or "").strip()
        return s if s else default_lbl

    def _raw(disp: str, default_lbl: str) -> str:
        d = (disp or "").strip()
        return "" if (not d or d == default_lbl) else d

    tk.Frame(settings_body, bg=BORDER_LIGHT, height=1).pack(fill=tk.X, pady=(8, 6))

    mic_row = tk.Frame(settings_body, bg=BG_CARD)
    mic_row.pack(fill=tk.X, pady=(0, 4))
    tk.Label(mic_row, text="麦克风：", font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB, width=10, anchor="w").pack(side=tk.LEFT)
    input_device_var = tk.StringVar(value=_disp(str(cfg.audio.get("input_device_keyword") or ""), DEFAULT_MIC_LABEL))
    mic_combo = ttk.Combobox(mic_row, textvariable=input_device_var, values=[DEFAULT_MIC_LABEL])
    mic_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 6))
    test_mic_btn = ttk.Button(mic_row, text="测麦克风")
    test_mic_btn.pack(side=tk.LEFT)

    out_row = tk.Frame(settings_body, bg=BG_CARD)
    out_row.pack(fill=tk.X, pady=(0, 4))
    tk.Label(out_row, text="播音设备：", font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB, width=10, anchor="w").pack(side=tk.LEFT)
    output_device_var = tk.StringVar(value=_disp(str(cfg.audio.get("output_device_keyword") or ""), DEFAULT_OUT_LABEL))
    out_combo = ttk.Combobox(out_row, textvariable=output_device_var, values=[DEFAULT_OUT_LABEL])
    out_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 6))
    test_tone_btn = ttk.Button(out_row, text="试听扬声器")
    test_tone_btn.pack(side=tk.LEFT, padx=(0, 4))
    refresh_dev_btn = ttk.Button(out_row, text="刷新")
    refresh_dev_btn.pack(side=tk.LEFT)

    opt_row = tk.Frame(settings_body, bg=BG_CARD)
    opt_row.pack(fill=tk.X, pady=(4, 0))
    echo_guard_var = tk.BooleanVar(value=bool(cfg.audio.get("speakerphone_echo_guard", False)))
    echo_guard_chk = ModernCheckbox(
        opt_row,
        text="外放防回声（通常由「使用场景」自动决定，也可手动微调）",
        variable=echo_guard_var,
        bg=BG_CARD,
        fg=TEXT_SUB,
        accent=PRIMARY,
        font=(FONT, 9),
        dpi_scale=dpi_scale,
        text_padx=6,
    )
    echo_guard_chk.pack(side=tk.LEFT)
    test_both_btn = ttk.Button(opt_row, text="一键测试麦克风和扬声器", style="Accent.TButton")
    test_both_btn.pack(side=tk.RIGHT)

    # 购买 API 提醒（带滚动条的只读文本框）
    guide_frame = tk.Frame(settings_body, bg=BG_CARD)
    guide_frame.pack(fill=tk.X, pady=(6, 0))
    guide_scroll = ttk.Scrollbar(guide_frame, orient=tk.VERTICAL)
    guide_text = tk.Text(
        guide_frame,
        width=20,
        height=4,
        wrap=tk.WORD,
        font=(FONT, 9),
        bg="#FFFBEB",
        fg="#8A4B00",
        relief=tk.SOLID,
        borderwidth=1,
        padx=8,
        pady=4,
        yscrollcommand=guide_scroll.set,
    )
    guide_scroll.configure(command=guide_text.yview)
    guide_scroll.pack(side=tk.RIGHT, fill=tk.Y)
    guide_text.pack(side=tk.LEFT, fill=tk.X, expand=True)
    guide_text.insert("1.0", GUIDE_TEXT)
    guide_text.configure(state=tk.DISABLED)

    def _on_guide_wheel(event):
        delta = int(-1 * (event.delta / 120)) if event.delta else 0
        if delta:
            guide_text.yview_scroll(delta, "units")
        return "break"

    guide_text.bind("<MouseWheel>", _on_guide_wheel)

    settings_msg = tk.StringVar(value="")
    settings_msg_lbl = tk.Label(
        settings_body,
        textvariable=settings_msg,
        font=(FONT, 9),
        bg=BG_CARD,
        fg=TEXT_SUB,
        anchor="w",
        justify=tk.LEFT,
        wraplength=680,
    )
    settings_msg_lbl.pack(fill=tk.X, pady=(6, 0))
    wrap_targets.append((settings_msg_lbl, 80))

    # ================================================================
    # 2. 会议控制（含使用场景、纪要模板、开启下一场独立保存与历史库）
    # ================================================================
    card2, c2_stripe, c2_shell = make_card(page, accent_color=PRIMARY)
    c2_top = tk.Frame(card2, bg=BG_CARD)
    c2_top.pack(fill=tk.X)
    tk.Label(c2_top, text="2. 会议控制", font=(FONT, 11, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)
    bridge_help_btn = ttk.Button(c2_top, text="三方互听说明")
    bridge_help_btn.pack(side=tk.RIGHT, padx=(6, 0))
    context_btn = ttk.Button(c2_top, text="会议背景/术语")
    context_btn.pack(side=tk.RIGHT, padx=(6, 0))
    history_btn = ttk.Button(c2_top, text="历史会议")
    history_btn.pack(side=tk.RIGHT, padx=(8, 0))
    conn_var = tk.StringVar(value="等待开始")
    conn_lbl = tk.Label(c2_top, textvariable=conn_var, font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB)
    conn_lbl.pack(side=tk.RIGHT, padx=(0, 4))

    tk.Frame(card2, bg=BORDER_LIGHT, height=1).pack(fill=tk.X, pady=(7, 7))

    scene_row = tk.Frame(card2, bg=BG_CARD)
    scene_row.pack(fill=tk.X)
    tk.Label(scene_row, text="使用场景：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB).pack(side=tk.LEFT)
    saved_scene = str(cfg.audio.get("scene") or ("offline" if cfg.audio.get("capture_mode") == "mic_only" else "online"))
    scene_var = tk.StringVar(value=saved_scene)
    rb_online = ModernRadio(
        scene_row,
        text="线上会议（腾讯会议 / 浏览器等）",
        value="online",
        variable=scene_var,
        bg=BG_CARD,
        fg=TEXT_MAIN,
        accent=PRIMARY,
        font=(FONT, 9),
        dpi_scale=dpi_scale,
        text_padx=6,
    )
    rb_online.pack(side=tk.LEFT, padx=(8, 18))
    rb_offline = ModernRadio(
        scene_row,
        text="线下多人围坐（3～5人共用电脑）",
        value="offline",
        variable=scene_var,
        bg=BG_CARD,
        fg=TEXT_MAIN,
        accent=PRIMARY,
        font=(FONT, 9),
        dpi_scale=dpi_scale,
        text_padx=6,
    )
    rb_offline.pack(side=tk.LEFT)

    # 纪要模板选择 + 当前独立文件夹标识（源自 Meetily / Hyprnote）
    tpl_row = tk.Frame(card2, bg=BG_CARD)
    tpl_row.pack(fill=tk.X, pady=(7, 0))
    tk.Label(tpl_row, text="纪要模板：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB).pack(side=tk.LEFT)
    tpl_labels = [lbl for _k, lbl in SUMMARY_TEMPLATE_CHOICES]
    tpl_label_to_key = {lbl: k for k, lbl in SUMMARY_TEMPLATE_CHOICES}
    tpl_key_to_label = {k: lbl for k, lbl in SUMMARY_TEMPLATE_CHOICES}
    init_tpl_key, init_tpl_lbl, _ = get_summary_template(str((cfg.context or {}).get("summary_template") or "general"))
    tpl_display_var = tk.StringVar(value=tpl_key_to_label.get(init_tpl_key, init_tpl_lbl))
    tpl_combo = ttk.Combobox(tpl_row, textvariable=tpl_display_var, values=tpl_labels, state="readonly", width=24)
    tpl_combo.pack(side=tk.LEFT, padx=(8, 12))

    folder_badge_var = tk.StringVar(value="独立保存：每场会议自动新建独立文件夹")
    folder_badge = tk.Label(
        tpl_row,
        textvariable=folder_badge_var,
        font=(FONT, 9),
        bg=BG_SUBTLE,
        fg=TEXT_MUTED,
        padx=8,
        pady=3,
    )
    folder_badge.pack(side=tk.RIGHT)

    def _on_tpl_selected(_e=None) -> None:
        t_key = tpl_label_to_key.get(tpl_display_var.get(), "general")
        ctx = dict(getattr(cfg, "context", None) or {})
        ctx["summary_template"] = t_key
        cfg.context = ctx
        try:
            save_local_settings(cfg.provider, {}, context_updates={"summary_template": t_key})
        except Exception:
            pass

    tpl_combo.bind("<<ComboboxSelected>>", _on_tpl_selected)

    route_var = tk.StringVar(value="")
    route_bar = tk.Label(
        card2,
        textvariable=route_var,
        font=(FONT, 9),
        bg=INFO_BG,
        fg="#1E40AF",
        anchor="w",
        justify=tk.LEFT,
        padx=10,
        pady=5,
        wraplength=680,
    )
    route_bar.pack(fill=tk.X, pady=(7, 0))
    wrap_targets.append((route_bar, 96))

    btn_row = tk.Frame(card2, bg=BG_CARD)
    btn_row.pack(fill=tk.X, pady=(9, 0))
    start_btn = ttk.Button(btn_row, text="▶ 开始会议", style="Primary.TButton")
    start_btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
    end_btn = ttk.Button(btn_row, text="■ 结束会议并总结", style="Danger.TButton")
    end_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))
    open_btn = ttk.Button(btn_row, text="打开总结文件夹")
    open_btn.pack(side=tk.LEFT, padx=(8, 0))

    meta_row = tk.Frame(card2, bg=BG_CARD)
    meta_row.pack(fill=tk.X, pady=(8, 0))
    uptime_var = tk.StringVar(value="时长 00:00")
    tk.Label(meta_row, textvariable=uptime_var, font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT, padx=(0, 12))
    people_var = tk.StringVar(value="识别到的真人：开会后自动识别")
    tk.Label(meta_row, textvariable=people_var, font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB).pack(side=tk.LEFT)
    model_var = tk.StringVar(value="")
    tk.Label(meta_row, textvariable=model_var, font=(FONT, 9), bg=BG_CARD, fg=TEXT_MUTED).pack(side=tk.RIGHT)

    meter_box = tk.Frame(card2, bg=BG_CARD)
    meter_box.pack(fill=tk.X, pady=(6, 0))
    mic_meter_var = tk.DoubleVar(value=0.0)
    loop_meter_var = tk.DoubleVar(value=0.0)
    vad_var = tk.StringVar(value="未启动")
    tk.Label(meter_box, text="麦克风", font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB, width=7, anchor="w").grid(row=0, column=0, sticky="w")
    ttk.Progressbar(meter_box, variable=mic_meter_var, maximum=100.0, style="Green.Horizontal.TProgressbar").grid(row=0, column=1, sticky="ew", padx=(4, 14))
    tk.Label(meter_box, text="系统声音", font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB, width=8, anchor="w").grid(row=0, column=2, sticky="w")
    ttk.Progressbar(meter_box, variable=loop_meter_var, maximum=100.0, style="Blue.Horizontal.TProgressbar").grid(row=0, column=3, sticky="ew", padx=(4, 12))
    vad_label = tk.Label(meter_box, textvariable=vad_var, font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_MUTED, width=8, anchor="e")
    vad_label.grid(row=0, column=4, sticky="e")
    meter_box.columnconfigure(1, weight=1)
    meter_box.columnconfigure(3, weight=1)

    hint_var = tk.StringVar(value="")
    hint_lbl = tk.Label(card2, textvariable=hint_var, font=(FONT, 9), bg=BG_CARD, fg=TEXT_SUB, anchor="w", justify=tk.LEFT, wraplength=680)
    wrap_targets.append((hint_lbl, 80))

    def _sync_hint_visibility(*_a) -> None:
        has_txt = bool(hint_var.get().strip())
        if has_txt and not hint_lbl.winfo_ismapped():
            hint_lbl.pack(fill=tk.X, pady=(6, 0))
            _schedule_sync_layout()
        elif not has_txt and hint_lbl.winfo_ismapped():
            hint_lbl.pack_forget()
            _schedule_sync_layout()

    hint_var.trace_add("write", _sync_hint_visibility)

    # ================================================================
    # 3. 阿明禁言 / 语音唤醒
    # ================================================================
    card3, _c3_stripe, _c3_shell = make_card(page, accent_color=TEAL)
    c3_row = tk.Frame(card3, bg=BG_CARD)
    c3_row.pack(fill=tk.X)
    tk.Label(c3_row, text=f"3. {name}发言控制", font=(FONT, 11, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)

    hard_mute_var = tk.BooleanVar(value=bool(state.hard_muted))
    mute_chk = ModernCheckbox(
        c3_row,
        text=f"{name}禁言",
        variable=hard_mute_var,
        bg=BG_CARD,
        fg=DANGER,
        accent="#DC2626",
        font=(FONT, 10, "bold"),
        dpi_scale=dpi_scale,
        text_padx=6,
    )
    mute_chk.pack(side=tk.LEFT, padx=(16, 14))

    wake_badge_var = tk.StringVar(value=f"待唤醒旁听 · 喊「{name}{name}」唤醒回答")
    wake_badge = tk.Label(
        c3_row,
        textvariable=wake_badge_var,
        font=(FONT, 9, "bold"),
        bg=INFO_BG,
        fg="#1D4ED8",
        padx=10,
        pady=4,
    )
    wake_badge.pack(side=tk.LEFT)

    nudge_btn = ttk.Button(c3_row, text="手动唤醒接话", style="Accent.TButton")
    nudge_btn.pack(side=tk.RIGHT)

    mute_hint_lbl = tk.Label(
        card3,
        text=(
            f"· 勾选「{name}禁言」：{name}只听不说，喊唤醒词也不会开口。\n"
            f"· 不勾选：平时静默旁听，喊「{name}{name}」唤醒回答；说完喊「{name}你暂停发言」恢复静默（快捷键 F9 切换禁言）。"
        ),
        font=(FONT, 9),
        bg=BG_CARD,
        fg=TEXT_MUTED,
        anchor="w",
        justify=tk.LEFT,
        wraplength=max(500, init_w - 86),
    )
    mute_hint_lbl.pack(fill=tk.X, pady=(6, 0))
    wrap_targets.append((mute_hint_lbl, 86))

    # ================================================================
    # 4. 最近发言（带上下滑动条 + 静默问会议记录 AI 栏）
    # ================================================================
    card4, _c4_stripe, _c4_shell = make_card(page, accent_color=PRIMARY, expand=True)

    c4_head = tk.Frame(card4, bg=BG_CARD)
    c4_head.pack(fill=tk.X, pady=(0, 6))
    tk.Label(c4_head, text="4. 最近发言", font=(FONT, 11, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)
    tk.Label(c4_head, text="查找：", font=(FONT, 9), bg=BG_CARD, fg=TEXT_MUTED).pack(side=tk.LEFT, padx=(14, 2))
    filter_var = tk.StringVar(value="")
    filter_entry = ttk.Entry(c4_head, textvariable=filter_var, width=13, font=(FONT, 9))
    filter_entry.pack(side=tk.LEFT, padx=(0, 4))
    filter_hit_var = tk.StringVar(value="")
    tk.Label(c4_head, textvariable=filter_hit_var, font=(FONT, 9), bg=BG_CARD, fg=WARN).pack(side=tk.LEFT, padx=(0, 6))

    copy_btn = ttk.Button(c4_head, text="复制记录")
    copy_btn.pack(side=tk.RIGHT, padx=(6, 0))
    rename_btn = ttk.Button(c4_head, text="说话人改名")
    rename_btn.pack(side=tk.RIGHT, padx=(6, 0))
    bookmark_btn = ttk.Button(c4_head, text="★ 标重点")
    bookmark_btn.pack(side=tk.RIGHT, padx=(6, 0))
    recent_count_var = tk.StringVar(value="0 条")
    tk.Label(c4_head, textvariable=recent_count_var, font=(FONT, 9), bg=BG_CARD, fg=TEXT_MUTED).pack(side=tk.RIGHT, pady=(4, 0))

    recent_wrap = tk.Frame(card4, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
    recent_wrap.pack(fill=tk.BOTH, expand=True)
    recent_scroll = ttk.Scrollbar(recent_wrap, orient=tk.VERTICAL)
    recent = tk.Text(
        recent_wrap,
        width=20,
        height=5,
        wrap=tk.WORD,
        font=(FONT, 9),
        state=tk.DISABLED,
        relief=tk.FLAT,
        borderwidth=0,
        highlightthickness=0,
        bg=BG_SUBTLE,
        fg=TEXT_MAIN,
        padx=12,
        pady=10,
        spacing1=2,
        spacing3=6,
        yscrollcommand=recent_scroll.set,
    )
    recent_scroll.configure(command=recent.yview)
    recent_scroll.pack(side=tk.RIGHT, fill=tk.Y)
    recent.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    # 说话人柔和配色、空状态与搜索高亮样式
    speaker_palette = ["#1D4ED8", "#0F766E", "#7C3AED", "#C2410C", "#BE123C", "#0369A1"]
    recent.tag_configure("stamp", foreground="#64748B")
    recent.tag_configure("ai", foreground="#B91C1C", font=(FONT, 10, "bold"))
    recent.tag_configure("bookmark", foreground="#B45309", background="#FFFBEB", font=(FONT, 10, "bold"))
    recent.tag_configure("empty_hint", foreground="#94A3B8", font=(FONT, 9))
    recent.tag_configure("search_hit", background="#FEF08A", foreground="#0F172A")
    for i, col in enumerate(speaker_palette):
        recent.tag_configure(f"spk_{i}", foreground=col, font=(FONT, 10, "bold"))

    has_real_entries = {"v": False}
    EMPTY_GUIDE_TEXT = (
        "暂无发言记录。点击上方「▶ 开始会议」开始收音后，"
        "各方实时转写发言与「★ 重点标记」将按时间显示在这里。"
    )

    def _apply_recent_highlight(scroll_to_first: bool = False) -> None:
        recent.tag_remove("search_hit", "1.0", tk.END)
        kw = filter_var.get().strip()
        if not kw or not has_real_entries["v"]:
            filter_hit_var.set("")
            return
        hits = 0
        first_pos = None
        start = "1.0"
        while True:
            pos = recent.search(kw, start, stopindex=tk.END, nocase=True)
            if not pos:
                break
            end = f"{pos}+{len(kw)}c"
            recent.tag_add("search_hit", pos, end)
            if first_pos is None:
                first_pos = pos
            hits += 1
            start = end
        filter_hit_var.set(f"{hits} 处" if hits else "0 处")
        if scroll_to_first and first_pos is not None:
            recent.see(first_pos)

    filter_var.trace_add("write", lambda *_a: _apply_recent_highlight(scroll_to_first=True))

    def _on_recent_wheel(event):
        delta = int(-1 * (event.delta / 120)) if event.delta else 0
        if delta:
            recent.yview_scroll(delta, "units")
        return "break"

    recent.bind("<MouseWheel>", _on_recent_wheel)

    # 静默「问会议记录」栏（源自 Hyprnote / Meetily：会中/会后不开口打断，直接文字检索总结刚才说了什么）
    qa_bar = tk.Frame(card4, bg=BG_CARD)
    qa_bar.pack(fill=tk.X, pady=(8, 0))
    tk.Label(qa_bar, text="静默问记录：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB).pack(side=tk.LEFT)
    qa_var = tk.StringVar(value="")
    qa_entry = ttk.Entry(qa_bar, textvariable=qa_var, font=(FONT, 9))
    qa_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))
    ask_btn = ttk.Button(qa_bar, text="问会议记录", style="Accent.TButton")
    ask_btn.pack(side=tk.LEFT)

    qa_ans_box = tk.Frame(card4, bg=INFO_BG, highlightbackground="#BFDBFE", highlightthickness=1, padx=10, pady=6)
    qa_ans_head = tk.Frame(qa_ans_box, bg=INFO_BG)
    qa_ans_head.pack(fill=tk.X)
    qa_ans_title_var = tk.StringVar(value="AI 静默回答（仅自己文字查看，不语音外放）")
    tk.Label(qa_ans_head, textvariable=qa_ans_title_var, font=(FONT, 9, "bold"), bg=INFO_BG, fg=PRIMARY_DARK).pack(side=tk.LEFT)
    qa_close_lbl = tk.Label(qa_ans_head, text="收起 ✕", font=(FONT, 9), bg=INFO_BG, fg=TEXT_SUB, cursor="hand2")
    qa_close_lbl.pack(side=tk.RIGHT)
    qa_ans_text = tk.Text(
        qa_ans_box,
        width=20,
        height=4,
        wrap=tk.WORD,
        font=(FONT, 9),
        bg=INFO_BG,
        fg=TEXT_MAIN,
        relief=tk.FLAT,
        borderwidth=0,
        highlightthickness=0,
        state=tk.DISABLED,
    )
    qa_ans_text.pack(fill=tk.X, pady=(4, 0))
    qa_close_lbl.bind("<Button-1>", lambda _e: (qa_ans_box.pack_forget(), _schedule_sync_layout()))

    # ================================================================
    # 交互逻辑
    # ================================================================
    busy = {"ending": False, "testing_api": False, "asking": False}
    _filling_key = {"flag": False}
    _meeting_locked = {"v": False}

    def _is_meeting_active() -> bool:
        return state.meeting_status.value in ("running", "starting", "stopping") or bool(busy["ending"])

    def _set_settings_locked(locked: bool) -> None:
        if locked == _meeting_locked["v"]:
            return
        _meeting_locked["v"] = locked
        if locked:
            if not lock_notice_lbl.winfo_ismapped():
                lock_notice_lbl.pack(fill=tk.X, pady=(6, 2), before=prov_row)
            prov_combo.configure(state=tk.DISABLED)
            model_entry.configure(state=tk.DISABLED)
            ws_url_entry.configure(state=tk.DISABLED)
            key_entry.configure(state=tk.DISABLED)
            api_test_btn.configure(state=tk.DISABLED)
            key_confirm_btn.configure(state=tk.DISABLED)
            mic_combo.configure(state=tk.DISABLED)
            out_combo.configure(state=tk.DISABLED)
            test_mic_btn.configure(state=tk.DISABLED)
            test_tone_btn.configure(state=tk.DISABLED)
            test_both_btn.configure(state=tk.DISABLED)
            refresh_dev_btn.configure(state=tk.DISABLED)
            echo_guard_chk.configure(state=tk.DISABLED)
        else:
            if lock_notice_lbl.winfo_ismapped():
                lock_notice_lbl.pack_forget()
            prov_combo.configure(state="readonly")
            model_entry.configure(state=tk.NORMAL)
            ws_url_entry.configure(state=tk.DISABLED if normalize_provider(provider_var.get()) == "gemini" else tk.NORMAL)
            key_entry.configure(state=tk.NORMAL)
            api_test_btn.configure(state=tk.DISABLED if busy["testing_api"] else tk.NORMAL)
            key_confirm_btn.configure(state=tk.NORMAL)
            mic_combo.configure(state=tk.NORMAL)
            out_combo.configure(state=tk.NORMAL)
            test_mic_btn.configure(state=tk.NORMAL)
            test_tone_btn.configure(state=tk.NORMAL)
            test_both_btn.configure(state=tk.NORMAL)
            refresh_dev_btn.configure(state=tk.NORMAL)
            echo_guard_chk.configure(state=tk.NORMAL)
        _schedule_sync_layout()

    def _warn_locked() -> None:
        set_settings_msg("会议进行中不能更换模型、密钥或测试音频设备，请先点击「■ 结束会议并总结」。", WARN)

    def set_settings_msg(text: str, color: str = TEXT_SUB) -> None:
        settings_msg.set(text)
        settings_msg_lbl.configure(fg=color)

    def bg(fn: Callable[[], Any], done: Callable[[Any, Exception | None], None] | None = None) -> None:
        def worker() -> None:
            err = None
            res = None
            try:
                res = fn()
            except Exception as exc:  # noqa: BLE001
                err = exc
            if done is not None:
                root.after(0, lambda: done(res, err))
        threading.Thread(target=worker, daemon=True).start()

    def refresh_devices() -> None:
        if _is_meeting_active():
            _warn_locked()
            return
        mics = [DEFAULT_MIC_LABEL] + list_windows_input_devices()
        outs = [DEFAULT_OUT_LABEL] + list_windows_output_devices()
        mic_combo.configure(values=mics)
        out_combo.configure(values=outs)
        _refresh_route_banner()

    def _refresh_route_banner() -> None:
        sc = scene_var.get()
        plan = auto_resolve_scene_audio(sc, cfg.audio)
        route_var.set(plan.route_note)
        if plan.virtual_device_detected or sc == "offline":
            route_bar.configure(bg=SUCCESS_BG, fg=SUCCESS)
        else:
            route_bar.configure(bg=INFO_BG, fg="#1E40AF")

    def _effective_ws_url(prov: str | None = None) -> str:
        p = normalize_provider(prov or provider_var.get())
        if p == "gemini":
            return ""
        raw_url = ws_url_var.get().strip()
        return "" if raw_url == "Google 官方 SDK 自动管理" else raw_url

    def _key_ready(prov: str | None = None, key_override: str = "") -> bool:
        p = normalize_provider(prov or provider_var.get())
        k = (key_override or key_for_provider(cfg, p)).strip()
        return bool(k)

    def fill_key_for_selected(*_a) -> None:
        _filling_key["flag"] = True
        try:
            prov = provider_var.get()
            existing = key_for_provider(cfg, prov)
            key_var.set(existing)
            if existing:
                key_status_var.set("已保存")
                key_status_lbl.configure(fg=SUCCESS)
            else:
                key_status_var.set("未填写")
                key_status_lbl.configure(fg=WARN)
        finally:
            _filling_key["flag"] = False

    def on_key_edited(*_a) -> None:
        if _filling_key["flag"]:
            return
        prov = provider_var.get()
        cur = key_var.get().strip()
        saved = key_for_provider(cfg, prov).strip()
        if not cur:
            key_status_var.set("未填写")
            key_status_lbl.configure(fg=WARN)
        elif cur == saved:
            key_status_var.set("已保存")
            key_status_lbl.configure(fg=SUCCESS)
        else:
            key_status_var.set("未保存")
            key_status_lbl.configure(fg=DANGER)

    def on_scene_changed(*_a) -> None:
        sc = scene_var.get()
        cm = "mic_only" if sc == "offline" else "wasapi_mix"
        cfg.audio["scene"] = sc
        cfg.audio["capture_mode"] = cm
        if sc == "offline":
            echo_guard_var.set(True)
            cfg.audio["speakerphone_echo_guard"] = True
        try:
            save_local_settings(cfg.provider, {}, audio_updates={"scene": sc, "capture_mode": cm})
        except Exception:
            pass
        _refresh_route_banner()

    provider_var.trace_add("write", fill_key_for_selected)
    key_var.trace_add("write", on_key_edited)
    scene_var.trace_add("write", on_scene_changed)

    def show_settings(show: bool) -> None:
        if show:
            if not _meeting_locked["v"] and not _is_meeting_active():
                refresh_devices()
            settings_body.pack(fill=tk.X, pady=(2, 0))
            toggle_cfg_btn.configure(text="收起")
        else:
            settings_body.pack_forget()
            toggle_cfg_btn.configure(text="展开设置")
        _schedule_sync_layout()

    toggle_cfg_btn.configure(command=lambda: show_settings(not settings_body.winfo_ismapped()))
    refresh_dev_btn.configure(
        command=lambda: (_warn_locked() if _is_meeting_active() else (refresh_devices(), set_settings_msg("已刷新本机音频设备列表。", SUCCESS)))
    )

    def on_bridge_help() -> None:
        messagebox.showinfo(
            "线上会议三方互听说明",
            "选中「线上会议」后，程序会自动帮你判断音频路径，无需手动修改麦克风和扬声器：\n\n"
            "• 普通电脑（未装虚拟声卡）：自动开启「外放防自回声」，并柔和提升阿明播音清晰度。"
            "用电脑扬声器公放即可实现阿明、你这边、线上对方三方互听（不改动系统设置；若对方听阿明偏小，可把腾讯会议的降噪调为低）。\n\n"
            "• 已装 VB-Cable 等虚拟声卡：程序会自动识别并把「本机麦克风 + 阿明」混音送入虚拟声卡，"
            "同时把本机听音避开虚拟声卡（此时只需在会议软件里把麦克风选为 CABLE Output）。\n\n"
            "注：本程序遵循安全原则，不会擅自安装任何驱动程序。",
        )

    bridge_help_btn.configure(command=on_bridge_help)

    def _persist_settings() -> bool:
        if _is_meeting_active():
            _warn_locked()
            return False
        prov = normalize_provider(provider_var.get())
        key = key_var.get().strip()
        eff_ws = _effective_ws_url(prov)
        if not key and not _key_ready(prov):
            set_settings_msg("请先填写 API Key。", DANGER)
            return False
        scene = scene_var.get()
        capture_mode = "mic_only" if scene == "offline" else "wasapi_mix"
        try:
            on_saved(
                prov,
                key,
                output_device_keyword=_raw(output_device_var.get(), DEFAULT_OUT_LABEL),
                input_device_keyword=_raw(input_device_var.get(), DEFAULT_MIC_LABEL),
                meeting_output_device_keyword=str(cfg.audio.get("meeting_output_device_keyword") or ""),
                speakerphone_echo_guard=bool(echo_guard_var.get()),
                scene=scene,
                capture_mode=capture_mode,
                model_name=model_name_var.get().strip(),
                ws_url=eff_ws,
            )
        except Exception as exc:  # noqa: BLE001
            set_settings_msg(f"保存失败：{exc}", DANGER)
            return False
        key_status_var.set("已保存")
        key_status_lbl.configure(fg=SUCCESS)
        c1_summary_var.set(f"当前生效：{cfg.provider_label}（已保存，一直沿用至主动更换）")
        c1_summary_lbl.configure(bg=SUCCESS_BG, fg=SUCCESS)
        return True

    def on_confirm_key() -> None:
        if _is_meeting_active():
            _warn_locked()
            return
        if _persist_settings():
            set_settings_msg("已写入本机（模型、接口地址、API Key 和设备下次打开会自动沿用，直到您主动更换）。", SUCCESS)

    def on_test_and_save_api() -> None:
        if _is_meeting_active():
            _warn_locked()
            return
        if busy["testing_api"]:
            return
        prov = normalize_provider(provider_var.get())
        key = key_var.get().strip() or key_for_provider(cfg, prov).strip()
        eff_ws = _effective_ws_url(prov)
        if not key:
            set_settings_msg("请先填写 API Key，再进行联网测试。", DANGER)
            return
        busy["testing_api"] = True
        api_test_btn.configure(state=tk.DISABLED)
        set_settings_msg("正在联网测试实时语音接口，请稍候（最多 12 秒）…", PRIMARY)

        def done(res, err):
            busy["testing_api"] = False
            if not _is_meeting_active():
                api_test_btn.configure(state=tk.NORMAL)
            if err is not None:
                set_settings_msg(f"联网测试出错：{err}", DANGER)
                return
            ok, msg = res
            if ok:
                if _is_meeting_active():
                    _warn_locked()
                    return
                if _persist_settings():
                    key_status_var.set("✓ 可用")
                    key_status_lbl.configure(fg=SUCCESS)
                    c1_summary_var.set(f"当前生效：{cfg.provider_label}（✓ 联网已通过，一直沿用）")
                    c1_summary_lbl.configure(bg=SUCCESS_BG, fg=SUCCESS)
                    set_settings_msg(msg + " 已自动保存到本机，可以点「▶ 开始会议」。", SUCCESS)
            else:
                key_status_var.set("不可用")
                key_status_lbl.configure(fg=DANGER)
                set_settings_msg(msg, DANGER)

        cur_model = model_name_var.get().strip()
        bg(
            lambda: test_provider_connection(
                cfg,
                prov,
                key,
                model_override=cur_model,
                ws_url_override=eff_ws,
                timeout_sec=12.0,
            ),
            done,
        )

    api_test_btn.configure(command=on_test_and_save_api)
    key_confirm_btn.configure(command=on_confirm_key)

    def _set_test_buttons(enabled: bool) -> None:
        st = tk.NORMAL if enabled else tk.DISABLED
        test_tone_btn.configure(state=st)
        test_mic_btn.configure(state=st)
        test_both_btn.configure(state=st)

    def on_test_tone() -> None:
        if _is_meeting_active():
            _warn_locked()
            return
        kw = _raw(output_device_var.get(), DEFAULT_OUT_LABEL)
        set_settings_msg("正在播放扬声器提示音…", PRIMARY)
        _set_test_buttons(False)

        def done(res, err):
            if not _is_meeting_active():
                _set_test_buttons(True)
            if err is not None:
                set_settings_msg(f"扬声器试听出错：{err}", DANGER)
            else:
                ok, msg = res
                set_settings_msg(msg, SUCCESS if ok else DANGER)

        bg(lambda: play_test_tone(kw), done)

    def on_test_mic() -> None:
        if _is_meeting_active():
            _warn_locked()
            return
        in_kw = _raw(input_device_var.get(), DEFAULT_MIC_LABEL)
        out_kw = _raw(output_device_var.get(), DEFAULT_OUT_LABEL)
        set_settings_msg("请对着麦克风说一句话（2.5 秒），随后自动回放到扬声器…", PRIMARY)
        _set_test_buttons(False)

        def done(res, err):
            if not _is_meeting_active():
                _set_test_buttons(True)
            if err is not None:
                set_settings_msg(f"麦克风测试出错：{err}", DANGER)
            else:
                ok, _lvl, msg = res
                set_settings_msg(msg, SUCCESS if ok else WARN)

        bg(lambda: test_microphone(in_kw, out_kw, duration_sec=2.5, playback=True), done)

    def on_test_both() -> None:
        if _is_meeting_active():
            _warn_locked()
            return
        in_kw = _raw(input_device_var.get(), DEFAULT_MIC_LABEL)
        out_kw = _raw(output_device_var.get(), DEFAULT_OUT_LABEL)
        _set_test_buttons(False)

        def on_phase(msg: str) -> None:
            root.after(0, lambda m=msg: set_settings_msg(m, PRIMARY))

        def done(res, err):
            if not _is_meeting_active():
                _set_test_buttons(True)
            if err is not None:
                set_settings_msg(f"联合测试出错：{err}", DANGER)
            else:
                ok, _lvl, msg = res
                set_settings_msg(msg, SUCCESS if ok else WARN)

        bg(lambda: test_mic_and_speaker(in_kw, out_kw, duration_sec=2.5, on_phase=on_phase), done)

    test_tone_btn.configure(command=on_test_tone)
    test_mic_btn.configure(command=on_test_mic)
    test_both_btn.configure(command=on_test_both)

    def _clear_recent_view() -> None:
        last_recent["key"] = None
        has_real_entries["v"] = False
        filter_hit_var.set("")
        recent_count_var.set("0 条")
        recent.configure(state=tk.NORMAL)
        recent.delete("1.0", tk.END)
        recent.insert("1.0", EMPTY_GUIDE_TEXT, "empty_hint")
        recent.configure(state=tk.DISABLED)

    def _sync_ui_back_to_saved_provider() -> None:
        active_prov = normalize_provider(cfg.provider)
        provider_display_var.set(prov_to_label.get(active_prov, prov_labels[0]))
        _sync_provider_fields(active_prov)
        provider_var.set(active_prov)

    def on_start_click() -> None:
        if _is_meeting_active():
            return
        saved_prov = normalize_provider(cfg.provider)
        saved_ready = bool(key_for_provider(cfg, saved_prov))
        if saved_ready:
            # 固定沿用已保存的 API：仅浏览下拉框未点保存时，不覆盖当前生效平台
            if normalize_provider(provider_var.get()) != saved_prov:
                _sync_ui_back_to_saved_provider()
                set_settings_msg(f"未点击保存，继续沿用当前生效的 {cfg.provider_label}。", TEXT_SUB)
        else:
            if not _key_ready(provider_var.get(), key_var.get().strip()):
                show_settings(True)
                set_settings_msg("首次使用请先填写 API Key 并点「联网测试并保存」。", WARN)
                hint_var.set("请先在上方「1. 模型与密钥」里填写并保存 API Key。")
                return
            if not _persist_settings():
                show_settings(True)
                return
        _on_tpl_selected()
        _clear_recent_view()
        hint_lbl.configure(fg=PRIMARY)
        hint_var.set("正在连接实时语音服务并在新文件夹中创建本场记录…")

        def done(_res, err):
            if err is not None:
                hint_var.set(f"没能开始会议：{err}")
                hint_lbl.configure(fg=DANGER)
            else:
                sdir = state.session_dir or ""
                folder_name = Path(sdir).name if sdir else ""
                hint_lbl.configure(fg=SUCCESS)
                hint_var.set(f"已开启会议，本场独立保存在：sessions/{folder_name}" if folder_name else "")

        bg(on_start, done)

    def open_folder(path: str | None) -> None:
        if not path:
            sroot = controller.session_root_dir() if hasattr(controller, "session_root_dir") else None
            if sroot and Path(sroot).exists():
                path = str(sroot)
            else:
                hint_lbl.configure(fg=TEXT_SUB)
                hint_var.set("还没有已生成的会议文件夹。")
                return
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        try:
            if sys.platform == "win32":
                os.startfile(folder)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception:
            pass

    def open_file_direct(path: str | None) -> None:
        if not path or not os.path.exists(path):
            return
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            open_folder(path)

    def on_end_click() -> None:
        if busy["ending"]:
            return
        if controller.recorder is None:
            hint_var.set("还没有开始会议。")
            return
        _on_tpl_selected()
        busy["ending"] = True
        end_btn.configure(state=tk.DISABLED, text="正在结束并总结…")
        _set_settings_locked(True)
        hint_lbl.configure(fg=PRIMARY)
        hint_var.set("正在结束会议、区分说话人并按所选模板生成 Word 总结，请稍等…")

        def work():
            if state.meeting_status.value in ("running", "starting", "stopping"):
                on_stop()
            return on_summary()

        def done(res, err):
            busy["ending"] = False
            end_btn.configure(text="■ 结束会议并总结")
            if err is not None:
                hint_lbl.configure(fg=DANGER)
                hint_var.set(f"生成总结失败：{err}")
                return
            path = (res or {}).get("docx_path")
            folder_name = Path(path).parent.name if path else ""
            msg = f"总结已保存至独立文件夹 sessions/{folder_name}/会后总结.docx" if folder_name else "总结已保存为 Word：会后总结.docx"
            if (res or {}).get("summary_error"):
                msg += "（总结正文没生成成功，发言记录已写入）"
            hint_lbl.configure(fg=SUCCESS)
            hint_var.set(msg)
            open_folder(path)

        bg(work, done)

    def on_ask_transcript(_e=None) -> None:
        if busy["asking"]:
            return
        q = qa_var.get().strip()
        if not q:
            hint_lbl.configure(fg=WARN)
            hint_var.set("请先在底部「静默问记录」输入框里输入问题（例如：刚才讨论的待办和分歧有哪些？）。")
            qa_entry.focus_set()
            return
        if not _key_ready(cfg.provider):
            show_settings(True)
            set_settings_msg("静默问会议记录需要先配置 API Key。", WARN)
            return
        busy["asking"] = True
        ask_btn.configure(state=tk.DISABLED, text="思考中…")
        qa_ans_title_var.set(f"AI 静默回答 · 正在检索分析：「{q[:28]}」…")
        qa_ans_box.pack(fill=tk.X, pady=(6, 0))
        qa_ans_text.configure(state=tk.NORMAL)
        qa_ans_text.delete("1.0", tk.END)
        qa_ans_text.insert("1.0", "正在结合当前会议发言记录与重点标记静默分析，不会外放打断会议…")
        qa_ans_text.configure(state=tk.DISABLED)
        _schedule_sync_layout()

        def done(res, err):
            busy["asking"] = False
            ask_btn.configure(state=tk.NORMAL, text="问会议记录")
            qa_ans_text.configure(state=tk.NORMAL)
            qa_ans_text.delete("1.0", tk.END)
            if err is not None:
                qa_ans_title_var.set("AI 静默回答 · 请求出错")
                qa_ans_text.insert("1.0", f"提问失败：{err}")
            else:
                ans = str((res or {}).get("answer") or "（无结果）")
                sid = str((res or {}).get("session_id") or "")
                suffix = f"（会议 {sid}）" if sid else ""
                qa_ans_title_var.set(f"AI 静默回答{suffix}（仅文字呈现，不语音外放）")
                qa_ans_text.insert("1.0", ans)
            qa_ans_text.configure(state=tk.DISABLED)
            _schedule_sync_layout()

        bg(lambda: controller.ask_question(q), done)

    qa_entry.bind("<Return>", on_ask_transcript)
    ask_btn.configure(command=on_ask_transcript)

    def on_open_history_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("历史会议库 · 多场独立文件夹浏览与全文搜索")
        dlg_w = min(int(scr_w * 0.85), max(760, int(780 * min(dpi_scale, 1.8))))
        dlg_h = min(int(scr_h * 0.82), max(500, int(540 * min(dpi_scale, 1.6))))
        dlg.geometry(f"{dlg_w}x{dlg_h}")
        dlg.configure(bg=BG_PAGE)
        dlg.transient(root)
        if topmost_var.get():
            dlg.attributes("-topmost", True)

        wrap = tk.Frame(dlg, bg=BG_PAGE, padx=14, pady=12)
        wrap.pack(fill=tk.BOTH, expand=True)

        # 搜索栏
        sbar = tk.Frame(wrap, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
        sbar.pack(fill=tk.X, pady=(0, 10))
        tk.Label(sbar, text="跨场全文搜索：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)
        q_var = tk.StringVar(value="")
        q_entry = ttk.Entry(sbar, textvariable=q_var, font=(FONT, 9))
        q_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 8))
        cnt_var = tk.StringVar(value="0 场会议")
        tk.Label(sbar, textvariable=cnt_var, font=(FONT, 9), bg=BG_CARD, fg=TEXT_MUTED).pack(side=tk.RIGHT)

        # 左右分栏：左侧场次列表，右侧记录预览与针对该场提问
        main_pane = tk.Frame(wrap, bg=BG_PAGE)
        main_pane.pack(fill=tk.BOTH, expand=True)

        left_card = tk.Frame(main_pane, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=8, pady=8)
        left_card.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))
        tk.Label(left_card, text="独立会议文件夹（按时间倒序）", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB).pack(anchor="w", pady=(0, 4))
        lb_wrap = tk.Frame(left_card, bg=BG_CARD)
        lb_wrap.pack(fill=tk.BOTH, expand=True)
        lb_scroll = ttk.Scrollbar(lb_wrap, orient=tk.VERTICAL)
        sess_lb = tk.Listbox(
            lb_wrap,
            width=30,
            font=(FONT, 9),
            bg=BG_SUBTLE,
            fg=TEXT_MAIN,
            selectbackground=PRIMARY,
            selectforeground="#FFFFFF",
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=BORDER,
            activestyle="none",
            yscrollcommand=lb_scroll.set,
        )
        lb_scroll.configure(command=sess_lb.yview)
        lb_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        sess_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        right_card = tk.Frame(main_pane, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        right_card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        detail_head = tk.Frame(right_card, bg=BG_CARD)
        detail_head.pack(fill=tk.X, pady=(0, 6))
        detail_title_var = tk.StringVar(value="请选择左侧一场会议查看")
        tk.Label(detail_head, textvariable=detail_title_var, font=(FONT, 10, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)
        btn_open_docx = ttk.Button(detail_head, text="打开 Word 总结", style="Accent.TButton")
        btn_open_docx.pack(side=tk.RIGHT, padx=(6, 0))
        btn_regen_docx = ttk.Button(detail_head, text="按当前模板重生成 Word")
        btn_regen_docx.pack(side=tk.RIGHT, padx=(6, 0))
        btn_open_dir = ttk.Button(detail_head, text="打开该场文件夹")
        btn_open_dir.pack(side=tk.RIGHT)

        pv_wrap = tk.Frame(right_card, bg=BG_CARD)
        pv_wrap.pack(fill=tk.BOTH, expand=True)
        pv_scroll = ttk.Scrollbar(pv_wrap, orient=tk.VERTICAL)
        pv_text = tk.Text(
            pv_wrap,
            width=20,
            height=12,
            wrap=tk.WORD,
            font=(FONT, 9),
            bg=BG_SUBTLE,
            fg=TEXT_MAIN,
            relief=tk.SOLID,
            borderwidth=1,
            padx=10,
            pady=8,
            state=tk.DISABLED,
            yscrollcommand=pv_scroll.set,
        )
        pv_scroll.configure(command=pv_text.yview)
        pv_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        pv_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        hist_qa_row = tk.Frame(right_card, bg=BG_CARD)
        hist_qa_row.pack(fill=tk.X, pady=(8, 0))
        tk.Label(hist_qa_row, text="问该场会议：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_SUB).pack(side=tk.LEFT)
        hist_q_var = tk.StringVar(value="")
        hist_q_entry = ttk.Entry(hist_qa_row, textvariable=hist_q_var, font=(FONT, 9))
        hist_q_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))
        hist_ask_btn = ttk.Button(hist_qa_row, text="AI 提问", style="Primary.TButton")
        hist_ask_btn.pack(side=tk.LEFT)

        sessions_cache: list[dict[str, Any]] = []
        selected_item: dict[str, Any] = {}

        def _render_selected(*_a) -> None:
            sel = sess_lb.curselection()
            if not sel or sel[0] >= len(sessions_cache):
                selected_item.clear()
                detail_title_var.set("暂无匹配的历史会议")
                btn_open_docx.configure(state=tk.DISABLED)
                btn_regen_docx.configure(state=tk.DISABLED)
                btn_open_dir.configure(state=tk.DISABLED)
                pv_text.configure(state=tk.NORMAL)
                pv_text.delete("1.0", tk.END)
                pv_text.insert("1.0", "每开启一场会议都会在 sessions/ 下建立独立文件夹保存录音、转写与 Word 总结。")
                pv_text.configure(state=tk.DISABLED)
                return
            item = sessions_cache[sel[0]]
            selected_item.clear()
            selected_item.update(item)
            sid = item["session_id"]
            spks = "、".join(item.get("speakers") or []) or "未记录说话人"
            detail_title_var.set(f"文件夹：{sid}  （{item['entry_count']} 条发言 · {spks[:26]}）")
            btn_open_dir.configure(state=tk.NORMAL)
            btn_regen_docx.configure(state=tk.NORMAL)
            btn_open_docx.configure(state=tk.NORMAL if item.get("has_docx") else tk.DISABLED)

            parts: list[str] = [f"【存放路径】{item['session_dir']}"]
            if item.get("summary_excerpt"):
                parts.append("\n【会后总结摘要】\n" + str(item["summary_excerpt"]))
            full_tx = load_session_transcript_text(item["session_dir"])
            parts.append("\n【发言与重点记录】\n" + (full_tx or "（该场暂无文字发言记录）"))

            pv_text.configure(state=tk.NORMAL)
            pv_text.delete("1.0", tk.END)
            pv_text.insert("1.0", "\n".join(parts))
            pv_text.configure(state=tk.DISABLED)

        def _reload_list(*_a) -> None:
            rows = controller.list_history(q_var.get().strip()) if hasattr(controller, "list_history") else []
            sessions_cache.clear()
            sessions_cache.extend(rows)
            sess_lb.delete(0, tk.END)
            for r in rows:
                tag_docx = " [Word]" if r.get("has_docx") else ""
                sess_lb.insert(tk.END, f"{r['session_id']} ({r['entry_count']}条){tag_docx}")
            cnt_var.set(f"共 {len(rows)} 场")
            if rows:
                sess_lb.selection_set(0)
            _render_selected()

        def _ask_selected_history(_e=None) -> None:
            if not selected_item:
                return
            hq = hist_q_var.get().strip()
            if not hq:
                return
            sid = selected_item["session_id"]
            hist_ask_btn.configure(state=tk.DISABLED, text="思考中…")

            def done(res, err):
                if not dlg.winfo_exists():
                    return
                hist_ask_btn.configure(state=tk.NORMAL, text="AI 提问")
                pv_text.configure(state=tk.NORMAL)
                if err is not None:
                    pv_text.insert("1.0", f"【AI 问答出错】{err}\n\n" + "─" * 36 + "\n\n")
                else:
                    ans = str((res or {}).get("answer") or "")
                    pv_text.insert("1.0", f"【问：{hq}】\n{ans}\n\n" + "─" * 36 + "\n\n")
                pv_text.see("1.0")
                pv_text.configure(state=tk.DISABLED)

            bg(lambda: controller.ask_question(hq, session_id=sid), done)

        def _regen_selected_docx() -> None:
            if not selected_item:
                return
            t_key = tpl_label_to_key.get(tpl_display_var.get(), "general")
            sdir = selected_item["session_dir"]
            btn_regen_docx.configure(state=tk.DISABLED, text="正在生成…")

            def done(res, err):
                if not dlg.winfo_exists():
                    return
                btn_regen_docx.configure(state=tk.NORMAL, text="按当前模板重生成 Word")
                if err is not None:
                    messagebox.showerror("重生成失败", str(err), parent=dlg)
                    return
                dpath = (res or {}).get("docx_path")
                _reload_list()
                pv_text.configure(state=tk.NORMAL)
                pv_text.insert("1.0", f"【已按「{tpl_display_var.get()}」重新生成 Word 总结】\n{dpath or ''}\n\n" + "─" * 36 + "\n\n")
                pv_text.see("1.0")
                pv_text.configure(state=tk.DISABLED)

            bg(lambda: controller.regenerate_session_summary(sdir, template_key=t_key), done)

        sess_lb.bind("<<ListboxSelect>>", _render_selected)
        q_entry.bind("<KeyRelease>", _reload_list)
        hist_q_entry.bind("<Return>", _ask_selected_history)
        hist_ask_btn.configure(command=_ask_selected_history)
        btn_regen_docx.configure(command=_regen_selected_docx)
        btn_open_dir.configure(command=lambda: open_folder(selected_item.get("session_dir")))
        btn_open_docx.configure(command=lambda: open_file_direct(selected_item.get("docx_path")))

        _reload_list()
        q_entry.focus_set()

    history_btn.configure(command=on_open_history_dialog)

    def on_mute_toggle() -> None:
        state.set_hard_muted(bool(hard_mute_var.get()))

    def on_nudge_click() -> None:
        if state.hard_muted:
            hard_mute_var.set(False)
            state.set_hard_muted(False)
        state.wake_assistant(f"手动唤醒，{name}正在接话…")
        hint_lbl.configure(fg=PRIMARY)
        hint_var.set(f"已手动唤醒{name}，正在准备回答…")

    def _refresh_context_btn_label() -> None:
        ctx = dict(getattr(cfg, "context", None) or {})
        has_ctx = any(str(ctx.get(k) or "").strip() for k in ("topic", "glossary", "background"))
        context_btn.configure(text="会议背景/术语 ✓" if has_ctx else "会议背景/术语")

    def on_stealth_toggle() -> None:
        want = bool(stealth_var.get())
        ok = set_window_capture_excluded(root, want)
        if ok:
            hint_lbl.configure(fg=SUCCESS if want else TEXT_SUB)
            hint_var.set("已开启共享屏幕隐身：腾讯会议 / Chrome 共享屏幕和录屏均看不到本窗口。" if want else "已关闭共享屏幕隐身。")
        else:
            stealth_var.set(False)
            hint_lbl.configure(fg=WARN)
            hint_var.set("当前系统不支持共享屏幕隐身。")

    def on_topmost_toggle() -> None:
        want = bool(topmost_var.get())
        set_window_topmost(root, want)
        hint_lbl.configure(fg=TEXT_SUB)
        hint_var.set("窗口已始终置顶。" if want else "已取消窗口置顶。")

    def on_open_context_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("会前背景资料与专有名词词表")
        dlg.geometry("560x480")
        dlg.configure(bg=BG_CARD)
        dlg.transient(root)
        dlg.grab_set()
        if topmost_var.get():
            dlg.attributes("-topmost", True)

        body = tk.Frame(dlg, bg=BG_CARD, padx=16, pady=12)
        body.pack(fill=tk.BOTH, expand=True)
        ctx = dict(getattr(cfg, "context", None) or {})

        tk.Label(body, text="会议主题：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(anchor="w")
        topic_var = tk.StringVar(value=str(ctx.get("topic") or ""))
        ttk.Entry(body, textvariable=topic_var).pack(fill=tk.X, pady=(2, 8))

        tk.Label(body, text="专有名词 / 术语（逗号或换行分隔，减少识别错词）：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(anchor="w")
        glossary_var = tk.StringVar(value=str(ctx.get("glossary") or ""))
        ttk.Entry(body, textvariable=glossary_var).pack(fill=tk.X, pady=(2, 8))

        bg_head = tk.Frame(body, bg=BG_CARD)
        bg_head.pack(fill=tk.X)
        tk.Label(bg_head, text="会前背景资料（粘贴或导入 Word / TXT / MD）：", font=(FONT, 9, "bold"), bg=BG_CARD, fg=TEXT_MAIN).pack(side=tk.LEFT)
        import_btn = ttk.Button(bg_head, text="导入文件…")
        import_btn.pack(side=tk.RIGHT)

        bg_txt = tk.Text(body, width=20, height=11, wrap=tk.WORD, font=(FONT, 9), relief=tk.SOLID, borderwidth=1, bg=BG_SUBTLE)
        bg_txt.pack(fill=tk.BOTH, expand=True, pady=(4, 10))
        bg_txt.insert("1.0", str(ctx.get("background") or ""))

        def do_import() -> None:
            fp = filedialog.askopenfilename(
                parent=dlg,
                title="选择会前背景资料",
                filetypes=[("文档与文本", "*.docx *.txt *.md"), ("全部文件", "*.*")],
            )
            if not fp:
                return
            try:
                content = read_context_file(fp, max_chars=4000)
                bg_txt.delete("1.0", tk.END)
                bg_txt.insert("1.0", content)
            except Exception as exc:
                messagebox.showerror("导入失败", str(exc), parent=dlg)

        import_btn.configure(command=do_import)

        btn_bar = tk.Frame(body, bg=BG_CARD)
        btn_bar.pack(fill=tk.X)

        def do_clear() -> None:
            topic_var.set("")
            glossary_var.set("")
            bg_txt.delete("1.0", tk.END)

        def do_save_ctx() -> None:
            merged_ctx = dict(getattr(cfg, "context", None) or {})
            updates = {
                "topic": topic_var.get().strip(),
                "glossary": glossary_var.get().strip(),
                "background": bg_txt.get("1.0", "end-1c").strip(),
            }
            merged_ctx.update(updates)
            try:
                save_local_settings(cfg.provider, {}, context_updates=merged_ctx)
            except Exception as exc:
                messagebox.showerror("保存失败", str(exc), parent=dlg)
                return
            cfg.context = merged_ctx
            _refresh_context_btn_label()
            hint_lbl.configure(fg=SUCCESS)
            hint_var.set("已保存会议背景与专有名词词表（阿明发言与会后总结将自动参考）。")
            dlg.destroy()

        ttk.Button(btn_bar, text="保存", style="Primary.TButton", command=do_save_ctx).pack(side=tk.RIGHT)
        ttk.Button(btn_bar, text="清空", command=do_clear).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="取消", command=dlg.destroy).pack(side=tk.RIGHT, padx=(0, 8))

    def on_add_bookmark() -> None:
        if controller.recorder is None:
            hint_lbl.configure(fg=WARN)
            hint_var.set("请先点击「▶ 开始会议」，再标记重点。")
            return
        note = simpledialog.askstring("★ 标记会议重点", "输入简短备注（直接回车表示快速打点）：", parent=root)
        if note is None:
            return
        bm = controller.recorder.add_bookmark(note)
        last_recent["key"] = None
        hint_lbl.configure(fg=WARN)
        hint_var.set(f"已标记重点：★ {bm.note}（会后总结与 Word 将重点突出）")

    def on_rename_speakers() -> None:
        rec = controller.recorder
        labels = rec.known_speaker_labels() if rec is not None else []
        if not labels:
            hint_lbl.configure(fg=WARN)
            hint_var.set("当前还没有可改名的说话人记录（开会发言后即可把「说话人1」改为真名）。")
            return
        dlg = tk.Toplevel(root)
        dlg.title("说话人一键改名")
        dlg.geometry("400x320")
        dlg.configure(bg=BG_CARD)
        dlg.transient(root)
        dlg.grab_set()
        if topmost_var.get():
            dlg.attributes("-topmost", True)

        body = tk.Frame(dlg, bg=BG_CARD, padx=16, pady=12)
        body.pack(fill=tk.BOTH, expand=True)
        tk.Label(
            body,
            text="填入真实姓名后，本场全部历史与后续发言及 Word 总结会同步更新：",
            font=(FONT, 9),
            bg=BG_CARD,
            fg=TEXT_SUB,
            wraplength=360,
            justify=tk.LEFT,
        ).pack(anchor="w", pady=(0, 8))

        vars_map: list[tuple[str, tk.StringVar]] = []
        for lb in labels[:8]:
            row = tk.Frame(body, bg=BG_CARD)
            row.pack(fill=tk.X, pady=3)
            tk.Label(row, text=f"{lb} →", font=(FONT, 10, "bold"), bg=BG_CARD, fg=TEXT_MAIN, width=12, anchor="w").pack(side=tk.LEFT)
            v = tk.StringVar(value=lb)
            ttk.Entry(row, textvariable=v).pack(side=tk.LEFT, fill=tk.X, expand=True)
            vars_map.append((lb, v))

        def do_apply() -> None:
            total = 0
            for old_lb, v in vars_map:
                new_lb = v.get().strip()
                if new_lb and new_lb != old_lb:
                    total += rec.rename_speaker(old_lb, new_lb)
            last_recent["key"] = None
            hint_lbl.configure(fg=SUCCESS)
            hint_var.set(f"说话人名称已更新（共替换 {total} 条发言记录）。")
            dlg.destroy()

        bar = tk.Frame(body, bg=BG_CARD)
        bar.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(bar, text="保存并更新", style="Primary.TButton", command=do_apply).pack(side=tk.RIGHT)
        ttk.Button(bar, text="取消", command=dlg.destroy).pack(side=tk.RIGHT, padx=(0, 8))

    stealth_chk.configure(command=on_stealth_toggle)
    topmost_chk.configure(command=on_topmost_toggle)
    context_btn.configure(command=on_open_context_dialog)
    bookmark_btn.configure(command=on_add_bookmark)
    rename_btn.configure(command=on_rename_speakers)

    def on_copy_transcript() -> None:
        if not has_real_entries["v"]:
            hint_lbl.configure(fg=TEXT_SUB)
            hint_var.set("当前还没有可复制的发言记录。")
            return
        text = recent.get("1.0", "end-1c").strip()
        if not text:
            hint_lbl.configure(fg=TEXT_SUB)
            hint_var.set("当前还没有可复制的发言记录。")
            return
        try:
            root.clipboard_clear()
            root.clipboard_append(text)
            hint_lbl.configure(fg=SUCCESS)
            hint_var.set("已复制全部发言记录到剪贴板。")
        except Exception as exc:
            hint_lbl.configure(fg=DANGER)
            hint_var.set(f"复制失败：{exc}")

    start_btn.configure(command=on_start_click)
    end_btn.configure(command=on_end_click)
    open_btn.configure(command=lambda: open_folder(state.summary_docx or state.session_dir))
    mute_chk.configure(command=on_mute_toggle)
    nudge_btn.configure(command=on_nudge_click)
    copy_btn.configure(command=on_copy_transcript)

    # ================================================================
    # 刷新循环（150ms）
    # ================================================================
    last_recent = {"key": None}
    last_wake_shown = {"val": ""}

    def _speaker_tag(label: str) -> str:
        if label == name:
            return "ai"
        if label.startswith("说话人") and label[3:].isdigit():
            return f"spk_{(int(label[3:]) - 1) % len(speaker_palette)}"
        return "spk_0"

    def refresh() -> None:
        snap = state.snapshot()
        st = snap["meeting_status"]
        connected = bool(snap.get("connected"))
        conn_detail = str(snap.get("connection_detail") or "")

        # 顶部状态胶囊与卡片动态侧边栏颜色
        if st == "running" and connected:
            top_badge_var.set("● 已连麦")
            top_badge.configure(bg=SUCCESS_BG, fg=SUCCESS)
            c2_stripe.configure(bg="#10B981")
            c2_shell.configure(highlightbackground="#A7F3D0")
        elif st == "running":
            top_badge_var.set("● 连接/重连中")
            top_badge.configure(bg=WARN_BG, fg=WARN)
            c2_stripe.configure(bg="#F59E0B")
            c2_shell.configure(highlightbackground=BORDER)
        elif st == "starting":
            top_badge_var.set("正在连接…")
            top_badge.configure(bg=INFO_BG, fg=PRIMARY)
            c2_stripe.configure(bg=PRIMARY)
            c2_shell.configure(highlightbackground="#BFDBFE")
        elif st == "error":
            top_badge_var.set("连接出错")
            top_badge.configure(bg=DANGER_BG, fg=DANGER)
            c2_stripe.configure(bg=DANGER)
            c2_shell.configure(highlightbackground="#FECACA")
        elif st == "idle" and controller.recorder is not None:
            top_badge_var.set("会议已结束")
            top_badge.configure(bg="#E2E8F0", fg=TEXT_MAIN)
            c2_stripe.configure(bg=PRIMARY)
            c2_shell.configure(highlightbackground=BORDER)
        else:
            top_badge_var.set("未在开会")
            top_badge.configure(bg="#EEF2F7", fg=TEXT_SUB)
            c2_stripe.configure(bg=PRIMARY)
            c2_shell.configure(highlightbackground=BORDER)

        # 当前独立文件夹显示
        sdir = snap.get("session_dir")
        if sdir:
            folder_badge_var.set(f"当前文件夹：sessions/{Path(str(sdir)).name}")
            folder_badge.configure(bg=INFO_BG if st in ("running", "starting") else BG_SUBTLE, fg=PRIMARY_DARK if st in ("running", "starting") else TEXT_SUB)
        else:
            folder_badge_var.set("独立保存：每场会议自动新建独立文件夹")
            folder_badge.configure(bg=BG_SUBTLE, fg=TEXT_MUTED)

        # 会议按钮状态、场景锁与模型/密钥锁定（会议进行中严禁换 API 或操作音频设备）
        meeting_active = st in ("running", "starting", "stopping") or bool(busy["ending"])
        _set_settings_locked(meeting_active)
        if st in ("running", "starting", "stopping"):
            start_btn.configure(state=tk.DISABLED, text="会议进行中…")
            if busy["ending"]:
                end_btn.configure(state=tk.DISABLED, text="正在结束并总结…")
            else:
                end_btn.configure(state=tk.NORMAL, text="■ 结束会议并总结")
            rb_online.configure(state=tk.DISABLED)
            rb_offline.configure(state=tk.DISABLED)
            conn_var.set(conn_detail or ("已连麦" if connected else "正在连接…"))
            conn_lbl.configure(fg=SUCCESS if connected else WARN)
            uptime_var.set(f"时长 {fmt_rel(float(snap.get('uptime_sec') or 0.0))}")
            if snap.get("audio_route_note"):
                route_var.set(str(snap["audio_route_note"]))
        else:
            start_btn.configure(state=tk.DISABLED if busy["ending"] else tk.NORMAL, text="▶ 开始会议")
            if busy["ending"]:
                end_btn.configure(state=tk.DISABLED, text="正在结束并总结…")
            else:
                end_btn.configure(state=tk.NORMAL if controller.recorder is not None else tk.DISABLED, text="■ 结束会议并总结")
            rb_online.configure(state=tk.DISABLED if busy["ending"] else tk.NORMAL)
            rb_offline.configure(state=tk.DISABLED if busy["ending"] else tk.NORMAL)
            conn_var.set("等待开始" if st == "idle" else STATUS_CN.get(st, st))
            conn_lbl.configure(fg=DANGER if st == "error" else TEXT_SUB)
            if st == "idle" and controller.recorder is None:
                uptime_var.set("时长 00:00")

        # 禁言与唤醒显示同步（F9 或语音口令可能改了状态）
        if bool(snap.get("hard_muted")) != bool(hard_mute_var.get()):
            hard_mute_var.set(bool(snap.get("hard_muted")))
        if snap.get("hard_muted"):
            wake_badge_var.set(f"{name}已禁言（只听不说，喊唤醒词不唤醒）")
            wake_badge.configure(bg=DANGER_BG, fg=DANGER)
        elif snap.get("allow_speak"):
            wake_badge_var.set(f"{name}对话中 · 说「{name}你暂停发言」暂停")
            wake_badge.configure(bg=SUCCESS_BG, fg=SUCCESS)
        else:
            wake_badge_var.set(f"待唤醒旁听 · 喊「{name}{name}」唤醒回答")
            wake_badge.configure(bg=INFO_BG, fg="#1D4ED8")

        wake_ev = str(snap.get("last_wake_event") or "")
        if wake_ev and wake_ev != last_wake_shown["val"]:
            last_wake_shown["val"] = wake_ev
            if st == "running":
                hint_lbl.configure(fg=PRIMARY)
                hint_var.set(wake_ev)

        # 说话人统计
        n = snap.get("human_count")
        if n is None:
            people_var.set("识别到的真人：开会后自动识别" if st != "running" else "识别到的真人：分析中…")
        else:
            note = str(snap.get("people_note") or "").strip()
            if note:
                people_var.set(f"识别到真人：{n} 位（{note}）")
            else:
                remote = snap.get("remote_speakers") or 0
                local = "现场 1 + " if snap.get("local_spoke") else ""
                people_var.set(f"识别到真人：{n} 位（{local}线上约 {remote}，{name}不算）")

        model_var.set(f"当前模型：{snap.get('provider_label') or cfg.provider_label}")

        # 实时音量条
        if st == "running":
            mic_meter_var.set(round(float(snap.get("mic_level") or 0.0) * 100.0, 1))
            loop_meter_var.set(round(float(snap.get("loop_level") or 0.0) * 100.0, 1))
            if snap.get("vad_active"):
                vad_var.set("● 收音中")
                vad_label.configure(fg=SUCCESS)
            else:
                vad_var.set("静音省流")
                vad_label.configure(fg=TEXT_MUTED)
        else:
            mic_meter_var.set(0.0)
            loop_meter_var.set(0.0)
            vad_var.set("未启动")
            vad_label.configure(fg=TEXT_MUTED)

        if st == "error" and snap.get("last_error"):
            hint_lbl.configure(fg=DANGER)
            hint_var.set(str(snap["last_error"]))

        # 最近发言（按 session_id 隔离，切换下一场会议立即清空旧场显示；空状态显示温和指引）
        rec = controller.recorder
        if rec is None:
            if last_recent["key"] != ("empty",):
                _clear_recent_view()
                last_recent["key"] = ("empty",)
        else:
            items = [e for e in list(rec.entries) if e.role != "system" and e.text.strip()]
            bms = list(getattr(rec, "bookmarks", []) or [])
            if not items and not bms:
                render_key: Any = (rec.session_id, "empty")
                if render_key != last_recent["key"]:
                    _clear_recent_view()
                    last_recent["key"] = render_key
            else:
                render_key = (
                    rec.session_id,
                    len(items),
                    len(bms),
                    items[-1].speaker_label if items else "",
                    items[-1].text if items else "",
                    tuple(e.speaker_label for e in items[-20:]),
                )
                if render_key != last_recent["key"]:
                    last_recent["key"] = render_key
                    has_real_entries["v"] = True
                    recent_count_var.set(f"{len(items)} 条" + (f" · {len(bms)} 重点" if bms else ""))
                    at_bottom = recent.yview()[1] >= 0.98
                    timeline: list[tuple[float, str, Any]] = []
                    for e in items:
                        timeline.append((e.start_ts or e.ts, "entry", e))
                    for bm in bms:
                        timeline.append((bm.ts, "bm", bm))
                    timeline.sort(key=lambda x: x[0])
                    base_ts = rec.started_unix or (timeline[0][0] if timeline else 0.0)
                    recent.configure(state=tk.NORMAL)
                    recent.delete("1.0", tk.END)
                    for idx, (_ts, kind, obj) in enumerate(timeline):
                        if idx > 0:
                            recent.insert(tk.END, "\n")
                        if kind == "bm":
                            st_bm = fmt_rel(max(0.0, obj.ts - base_ts))
                            recent.insert(tk.END, f"【{st_bm}】 ★ 重点标记：{obj.note}", "bookmark")
                        else:
                            label = obj.speaker_label or ("说话人1" if obj.role == "local_user" else (name if obj.role == "ai" else "说话人2"))
                            stamp = rec.rel_stamp(obj)
                            flag = "（未播出）" if obj.suppressed else ""
                            recent.insert(tk.END, f"【{stamp}】，", "stamp")
                            recent.insert(tk.END, f"{label}：", _speaker_tag(label))
                            recent.insert(tk.END, f"{flag}{obj.text.strip()}")
                    recent.configure(state=tk.DISABLED)
                    _apply_recent_highlight(scroll_to_first=False)
                    if at_bottom:
                        recent.see(tk.END)

        root.after(150, refresh)

    root.protocol("WM_DELETE_WINDOW", root.destroy)

    # 初始化显示
    fill_key_for_selected()
    _refresh_context_btn_label()
    _refresh_route_banner()
    show_settings(not has_initial_key)
    refresh()
    _schedule_sync_layout()
    if auto_start and has_initial_key:
        root.after(300, on_start_click)
    root.mainloop()
