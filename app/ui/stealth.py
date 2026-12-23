from __future__ import annotations

"""Windows 窗口隐身（共享屏幕/录屏排除）、置顶、DPI 高清感知与系统字体检测辅助。"""

import ctypes
import sys
import tkinter as tk

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def enable_windows_dpi_awareness() -> bool:
    """在创建 tk.Tk() 前声明 DPI 感知，避免高分屏缩放下文字模糊。"""
    if sys.platform != "win32":
        return False
    try:
        # Per-Monitor V2 (-4)
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return True
    except Exception:
        pass
    try:
        return bool(ctypes.windll.user32.SetProcessDPIAware())
    except Exception:
        return False


def get_windows_ui_font() -> str:
    """读取 Windows 资源管理器/系统对话框使用的标准 UI 字体（通常为 Microsoft YaHei UI）。"""
    if sys.platform != "win32":
        return "微软雅黑"
    try:
        class LOGFONTW(ctypes.Structure):
            _fields_ = [
                ("lfHeight", ctypes.c_long), ("lfWidth", ctypes.c_long),
                ("lfEscapement", ctypes.c_long), ("lfOrientation", ctypes.c_long),
                ("lfWeight", ctypes.c_long), ("lfItalic", ctypes.c_byte),
                ("lfUnderline", ctypes.c_byte), ("lfStrikeOut", ctypes.c_byte),
                ("lfCharSet", ctypes.c_byte), ("lfOutPrecision", ctypes.c_byte),
                ("lfClipPrecision", ctypes.c_byte), ("lfQuality", ctypes.c_byte),
                ("lfPitchAndFamily", ctypes.c_byte), ("lfFaceName", ctypes.c_wchar * 32),
            ]

        class NONCLIENTMETRICSW(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint), ("iBorderWidth", ctypes.c_int),
                ("iScrollWidth", ctypes.c_int), ("iScrollHeight", ctypes.c_int),
                ("iCaptionWidth", ctypes.c_int), ("iCaptionHeight", ctypes.c_int),
                ("lfCaptionFont", LOGFONTW), ("iSmCaptionWidth", ctypes.c_int),
                ("iSmCaptionHeight", ctypes.c_int), ("lfSmCaptionFont", LOGFONTW),
                ("iMenuWidth", ctypes.c_int), ("iMenuHeight", ctypes.c_int),
                ("lfMenuFont", LOGFONTW), ("lfStatusFont", LOGFONTW),
                ("lfMessageFont", LOGFONTW), ("iPaddedBorderWidth", ctypes.c_int),
            ]

        ncm = NONCLIENTMETRICSW()
        ncm.cbSize = ctypes.sizeof(ncm)
        ok = ctypes.windll.user32.SystemParametersInfoW(0x0029, ncm.cbSize, ctypes.byref(ncm), 0)
        name = (ncm.lfMessageFont.lfFaceName or "").strip() if ok else ""
        if name:
            return name
    except Exception:
        pass
    return "Microsoft YaHei UI"


def set_window_capture_excluded(root: tk.Misc, exclude: bool) -> bool:
    """在 Windows 上启用/关闭 WDA_EXCLUDEFROMCAPTURE，使窗口对共享屏幕与录屏不可见。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        root.update_idletasks()
        user32 = ctypes.windll.user32
        child_hwnd = root.winfo_id()
        top_hwnd = user32.GetParent(child_hwnd) or child_hwnd
        flag = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
        return bool(user32.SetWindowDisplayAffinity(top_hwnd, flag))
    except Exception:
        return False


def set_window_topmost(root: tk.Misc, topmost: bool) -> None:
    """切换窗口始终置顶。"""
    try:
        root.attributes("-topmost", bool(topmost))
    except Exception:
        pass
