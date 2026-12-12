"""Hola 的颜色、字体、按钮、导航栏和表格样式。"""

import tkinter as tk
from tkinter import ttk

import customtkinter as ctk
from PIL import Image, ImageTk

from core.settings import ICON_PATH

INK = "#162f2b"
SUB = "#506862"
GREEN = "#08684e"
MINT = "#d9f4e8"
LINE = "#dce6e2"
PAPER = "#ffffff"
BG = "#f2f6f4"
BLUE = "#185cb4"
GOLD = "#a65b06"
RED = "#b63f35"
FONT = "Microsoft YaHei UI"


def setup(root):
    """设置窗口 root（单个 Tk 对象）的公共样式。无返回值，无单位。"""
    ctk.set_appearance_mode("light")
    ctk.deactivate_automatic_dpi_awareness()
    root.configure(bg=BG)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        ".",
        font=(FONT, -14),
        background=PAPER,
        foreground=INK,
        bordercolor=LINE,
        darkcolor=LINE,
        lightcolor=PAPER,
        focuscolor=GREEN,
    )
    style.configure("Quiet.TLabel", foreground=SUB)
    style.configure("Balance.TLabel", font=(FONT, -30, "bold"), foreground=GREEN)
    style.configure("PickerTitle.TLabel", font=(FONT, -17, "bold"))
    style.configure("TButton", background=PAPER, padding=(10, 6), relief="flat", borderwidth=1)
    style.map("TButton", background=[("active", MINT)], foreground=[("disabled", "#9ba7a3")])
    for name, bg, fg, active in (("Primary", GREEN, PAPER, "#06523e"), ("Picked", MINT, GREEN, "#c2eddb")):
        style.configure(name + ".TButton", background=bg, foreground=fg, padding=(7, 5))
        style.map(name + ".TButton", background=[("active", active)])
    style.configure("Picker.TButton", padding=(6, 5))
    for typ in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(typ, fieldbackground=PAPER, padding=(8, 6), arrowsize=14)
        style.map(
            typ,
            fieldbackground=[("readonly", PAPER), ("disabled", BG)],
            bordercolor=[("focus", GREEN)],
            selectbackground=[("readonly", PAPER)],
            selectforeground=[("readonly", INK)],
        )
    style.configure(
        "Treeview",
        rowheight=43,
        background=PAPER,
        fieldbackground=PAPER,
        borderwidth=0,
        font=(FONT, -14),
        relief="flat",
    )
    style.configure(
        "Treeview.Heading",
        font=(FONT, -13, "bold"),
        background="#edf3f0",
        foreground=SUB,
        padding=(6, 9),
        relief="flat",
        borderwidth=0,
    )
    style.map("Treeview", background=[("selected", "#dff5ec")], foreground=[("selected", GREEN)])
    style.configure(
        "Vertical.TScrollbar",
        background="#d8e3df",
        troughcolor=PAPER,
        arrowcolor=SUB,
        arrowsize=11,
        borderwidth=0,
    )
    style.configure("TCheckbutton", background=PAPER, foreground=INK, padding=4)
    style.map("TCheckbutton", background=[("active", BG)])


def panel(parent, pad=14):
    """创建白色圆角容器。输入 parent 为父控件，pad 为像素边距。返回单个内层 Frame。"""
    shell = ctk.CTkFrame(
        parent, fg_color=PAPER, corner_radius=12, border_color=LINE, border_width=1, bg_color=BG
    )
    body = tk.Frame(shell, bg=PAPER)
    body.pack(fill="both", expand=True, padx=pad, pady=pad)
    body.shell = shell
    return body


def label(parent, text="", size=14, color=INK, bold=False, bg=PAPER, **kwargs):
    """输入 parent 为容器、text 为文字、size 为像素字号、color 和 bg 为颜色、bold 为粗体，kwargs 为样式。返回 Label。"""
    return tk.Label(
        parent,
        text=text,
        bg=bg,
        fg=color,
        anchor="w",
        font=(FONT, -size, "bold" if bold else "normal"),
        **kwargs,
    )


class Action(ctk.CTkButton):
    """具有统一尺寸和禁用状态的圆角按钮。"""

    def __init__(self, parent, text, command, primary=False, width=None, **kwargs):
        """输入 parent 为父控件、text 为标签、command 为回调、primary 为主按钮标志、width 为像素宽度、kwargs 为样式。无返回值。"""
        super().__init__(
            parent,
            text=text,
            command=command,
            width=width or max(44, 16 * len(text) + 24),
            height=34,
            corner_radius=7,
            font=(FONT, 14, "bold" if primary else "normal"),
            fg_color=GREEN if primary else PAPER,
            hover_color="#045340" if primary else "#e7f6ef",
            border_width=0 if primary else 1,
            border_color="#ccdcd5",
            bg_color=PAPER,
            text_color=PAPER if primary else INK,
            text_color_disabled="#96aaa2",
            **kwargs,
        )

    def state(self, states):
        """输入 states 为启用或禁用标志序列，无单位。无返回值。"""
        target = "disabled" if "disabled" in states else "normal"
        if self.cget("state") != target:
            self.configure(state=target)


def logo(parent):
    """输入 parent 为父控件，返回保留原始图标的单个标签。无物理单位。"""
    icon = label(parent, "H", 23, GREEN, True)
    if ICON_PATH.is_file():
        with Image.open(ICON_PATH) as im:
            icon.image = ImageTk.PhotoImage(im.convert("RGBA").resize((38, 38), Image.Resampling.LANCZOS))
        icon.configure(image=icon.image, text="")
    return icon


class Navigation:
    """顶部导航与标签页，页面切换保留输入状态。"""

    def __init__(self, header, body, items, on_change):
        """header、body 为容器，items 为 N 项标题，on_change 为切页回调。均无单位，无返回值。"""
        self.pages, self.buttons = [], []
        self.current, self.on_change = None, on_change
        for i, text in enumerate(items):
            group = tk.Frame(header, bg=PAPER)
            group.pack(side="left", fill="y", padx=8)
            button = tk.Button(
                group,
                text=text,
                command=lambda idx=i: self.select(idx),
                relief="flat",
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                activebackground=PAPER,
                activeforeground=GREEN,
                padx=5,
                bg=PAPER,
            )
            line = tk.Frame(group, height=3, bg=PAPER)
            line.pack(side="bottom", fill="x")
            button.pack(fill="y", expand=True)
            self.buttons.append((button, line))
            self.pages.append(tk.Frame(body, bg=BG))
        self.select(0)

    def select(self, index=None):
        """输入 index 为可选页号（从零起，无单位）。切页后返回当前控件路径字符串。"""
        if index is not None and index != self.current:
            old = self.current
            if old is not None:
                self.pages[old].pack_forget()
            self.current = index
            self.pages[index].pack(fill="both", expand=True)
            for i, (button, line) in enumerate(self.buttons):
                button.configure(
                    fg=GREEN if i == index else SUB, font=(FONT, -16, "bold" if i == index else "normal")
                )
                line.configure(bg=GREEN if i == index else PAPER)
            if old is not None:
                self.on_change()
        return str(self.pages[self.current])


def table(parent, columns, height=6, many=False):
    """输入 parent 为容器、columns 为 N 组列名和像素宽度、height 为可见行数、many 为多选标志。输出 Treeview。"""
    frame = tk.Frame(parent, bg=PAPER)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(
        frame,
        columns=[c[0] for c in columns],
        height=height,
        show="headings",
        selectmode="extended" if many else "browse",
    )
    for key, title, width in columns:
        tree.heading(key, text=title, anchor="w")
        tree.column(key, width=width, minwidth=45, stretch=True)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    for tag, fg in (("success", GREEN), ("active", BLUE), ("warn", GOLD), ("error", RED), ("quiet", SUB)):
        tree.tag_configure(tag, foreground=fg)
    tree.tag_configure("stripe", background="#f7faf8")
    return tree
