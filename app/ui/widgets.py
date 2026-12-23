from __future__ import annotations

"""现代高清自定义 Tkinter 控件：DPI 自适应适中尺寸复选框、单选框与应用图标。"""

import tkinter as tk
from typing import Callable


def _rounded_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    **kwargs,
) -> int:
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kwargs)


class ModernCheckbox(tk.Frame):
    """按 DPI 比例放大绘制的圆角方形复选框，清晰易点。"""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        text: str,
        variable: tk.BooleanVar,
        command: Callable[[], None] | None = None,
        bg: str = "#FFFFFF",
        fg: str = "#1E293B",
        accent: str = "#2563EB",
        border: str = "#94A3B8",
        font: tuple = ("Microsoft YaHei UI", 9),
        dpi_scale: float = 1.0,
        text_padx: int = 7,
    ):
        super().__init__(parent, bg=bg, cursor="hand2")
        self.variable = variable
        self.command = command
        self._bg = bg
        self._fg = fg
        self._accent = accent
        self._border = border
        self._disabled = False
        self._hovered = False
        self._text = text

        scale = max(1.0, float(dpi_scale))
        self.box_size = max(15, int(round(14.5 * scale)))
        pad = max(2, int(round(1.5 * scale)))
        csize = self.box_size + pad * 2
        self._pad = pad
        self._stroke = max(1.3, 1.35 * scale)

        self.canvas = tk.Canvas(
            self,
            width=csize,
            height=csize,
            bg=bg,
            highlightthickness=0,
            borderwidth=0,
            cursor="hand2",
        )
        self.canvas.pack(side=tk.LEFT)

        self.label = tk.Label(
            self,
            text=text,
            font=font,
            bg=bg,
            fg=fg,
            cursor="hand2",
        )
        self.label.pack(side=tk.LEFT, padx=(text_padx, 0))

        self._trace_id = self.variable.trace_add("write", lambda *_a: self._redraw())
        for w in (self, self.canvas, self.label):
            w.bind("<Button-1>", self._on_click)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)
        self.bind("<Destroy>", self._on_destroy)
        self._redraw()

    def _on_destroy(self, event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self._trace_id)
            except Exception:
                pass

    def _on_enter(self, _e=None) -> None:
        if not self._disabled:
            self._hovered = True
            self._redraw()

    def _on_leave(self, _e=None) -> None:
        self._hovered = False
        self._redraw()

    def _on_click(self, _e=None) -> None:
        if self._disabled:
            return
        self.variable.set(not bool(self.variable.get()))
        if self.command is not None:
            self.command()

    def cget(self, key: str):
        if key == "text":
            return self._text
        return super().cget(key)

    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        if "state" in kw:
            st = kw.pop("state")
            self._disabled = (str(st) == tk.DISABLED)
            cur = "arrow" if self._disabled else "hand2"
            for w in (self, self.canvas, self.label):
                w.configure(cursor=cur)
            self._redraw()
        if "text" in kw:
            self._text = kw.pop("text")
            self.label.configure(text=self._text)
        if "command" in kw:
            self.command = kw.pop("command")
        if kw:
            super().configure(**kw)

    config = configure

    def _redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        p = self._pad
        s = self.box_size
        checked = bool(self.variable.get())
        r = max(4, s * 0.22)
        if self._disabled:
            fill = "#CBD5E1" if checked else "#F1F5F9"
            outline = "#CBD5E1"
            self.label.configure(fg="#94A3B8")
        elif checked:
            fill = self._accent
            outline = self._accent
            self.label.configure(fg=self._fg)
        else:
            fill = "#F8FAFF" if self._hovered else "#FFFFFF"
            outline = self._accent if self._hovered else self._border
            self.label.configure(fg=self._fg)

        _rounded_rect(c, p, p, p + s, p + s, r, fill=fill, outline=outline, width=self._stroke)
        if checked:
            x1, y1 = p + s * 0.24, p + s * 0.52
            x2, y2 = p + s * 0.43, p + s * 0.72
            x3, y3 = p + s * 0.78, p + s * 0.30
            c.create_line(
                x1, y1, x2, y2, x3, y3,
                fill="#FFFFFF",
                width=max(1.8, s * 0.125),
                capstyle=tk.ROUND,
                joinstyle=tk.ROUND,
            )


class ModernRadio(tk.Frame):
    """按 DPI 比例放大绘制的大圆形单选框，清晰易点。"""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        text: str,
        value: str,
        variable: tk.StringVar,
        command: Callable[[], None] | None = None,
        bg: str = "#FFFFFF",
        fg: str = "#1E293B",
        accent: str = "#2563EB",
        border: str = "#94A3B8",
        font: tuple = ("Microsoft YaHei UI", 9),
        dpi_scale: float = 1.0,
        text_padx: int = 7,
    ):
        super().__init__(parent, bg=bg, cursor="hand2")
        self.value = value
        self.variable = variable
        self.command = command
        self._bg = bg
        self._fg = fg
        self._accent = accent
        self._border = border
        self._disabled = False
        self._hovered = False
        self._text = text

        scale = max(1.0, float(dpi_scale))
        self.circle_size = max(15, int(round(14.5 * scale)))
        pad = max(2, int(round(1.5 * scale)))
        csize = self.circle_size + pad * 2
        self._pad = pad
        self._stroke = max(1.3, 1.45 * scale)

        self.canvas = tk.Canvas(
            self,
            width=csize,
            height=csize,
            bg=bg,
            highlightthickness=0,
            borderwidth=0,
            cursor="hand2",
        )
        self.canvas.pack(side=tk.LEFT)

        self.label = tk.Label(
            self,
            text=text,
            font=font,
            bg=bg,
            fg=fg,
            cursor="hand2",
        )
        self.label.pack(side=tk.LEFT, padx=(text_padx, 0))

        self._trace_id = self.variable.trace_add("write", lambda *_a: self._redraw())
        for w in (self, self.canvas, self.label):
            w.bind("<Button-1>", self._on_click)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)
        self.bind("<Destroy>", self._on_destroy)
        self._redraw()

    def _on_destroy(self, event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self._trace_id)
            except Exception:
                pass

    def _on_enter(self, _e=None) -> None:
        if not self._disabled:
            self._hovered = True
            self._redraw()

    def _on_leave(self, _e=None) -> None:
        self._hovered = False
        self._redraw()

    def _on_click(self, _e=None) -> None:
        if self._disabled:
            return
        if self.variable.get() != self.value:
            self.variable.set(self.value)
            if self.command is not None:
                self.command()

    def cget(self, key: str):
        if key == "text":
            return self._text
        return super().cget(key)

    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        if "state" in kw:
            st = kw.pop("state")
            self._disabled = (str(st) == tk.DISABLED)
            cur = "arrow" if self._disabled else "hand2"
            for w in (self, self.canvas, self.label):
                w.configure(cursor=cur)
            self._redraw()
        if "text" in kw:
            self._text = kw.pop("text")
            self.label.configure(text=self._text)
        if "command" in kw:
            self.command = kw.pop("command")
        if kw:
            super().configure(**kw)

    config = configure

    def _redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        p = self._pad
        s = self.circle_size
        selected = (self.variable.get() == self.value)
        if self._disabled:
            outline = "#CBD5E1"
            dot_fill = "#CBD5E1"
            self.label.configure(fg="#94A3B8")
        elif selected:
            outline = self._accent
            dot_fill = self._accent
            self.label.configure(fg=self._fg)
        else:
            outline = self._accent if self._hovered else self._border
            dot_fill = self._accent
            self.label.configure(fg=self._fg)

        c.create_oval(
            p, p, p + s, p + s,
            fill="#F8FAFF" if (self._hovered and not selected and not self._disabled) else "#FFFFFF",
            outline=outline,
            width=self._stroke + (0.5 if selected else 0.0),
        )
        if selected:
            inset = s * 0.26
            c.create_oval(
                p + inset, p + inset, p + s - inset, p + s - inset,
                fill=dot_fill,
                outline="",
            )


def create_app_icon(root: tk.Misc, size: int = 64) -> tk.PhotoImage:
    """生成简洁现代的蓝白声波应用图标，替换 Tkinter 默认羽毛图标。"""
    img = tk.PhotoImage(master=root, width=size, height=size)
    radius = size * 0.22
    half = size / 2.0

    # 圆角蓝色背景（带轻微竖向渐变）
    for y in range(size):
        t = y / max(1, size - 1)
        rr = int(37 * (1 - t) + 29 * t)
        gg = int(99 * (1 - t) + 78 * t)
        bb = int(235 * (1 - t) + 216 * t)
        col = f"#{rr:02x}{gg:02x}{bb:02x}"
        row_pixels = []
        for x in range(size):
            dx = max(0.0, abs(x + 0.5 - half) - (half - radius))
            dy = max(0.0, abs(y + 0.5 - half) - (half - radius))
            if dx * dx + dy * dy <= radius * radius:
                row_pixels.append(col)
            else:
                row_pixels.append("#2563eb")
        # 仅在圆角内绘制透明外缘
        xs = []
        for x in range(size):
            dx = max(0.0, abs(x + 0.5 - half) - (half - radius))
            dy = max(0.0, abs(y + 0.5 - half) - (half - radius))
            if dx * dx + dy * dy <= radius * radius:
                xs.append(x)
        if xs:
            img.put(col, to=(xs[0], y, xs[-1] + 1, y + 1))

    # 居中 5 条简洁白色声波柱
    bars = [
        (0.24, 0.34),
        (0.37, 0.54),
        (0.50, 0.68),
        (0.63, 0.48),
        (0.76, 0.30),
    ]
    bar_w = max(4, int(round(size * 0.075)))
    for cx_rel, h_rel in bars:
        cx = int(round(size * cx_rel))
        bh = int(round(size * h_rel))
        x0 = cx - bar_w // 2
        x1 = x0 + bar_w
        y0 = int(round(half - bh / 2))
        y1 = y0 + bh
        img.put("#FFFFFF", to=(x0, y0, x1, y1))

    return img
