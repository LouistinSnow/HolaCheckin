"""Hola 的颜色、字体、按钮、导航栏和表格样式。"""

import tkinter as tk
from tkinter import ttk

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from core.settings import ICON_PATH
from ui.dpi import FONT, font, on_scale, px, redraw, watch_dpi
from ui.palette import palette, apply_colors


def setup(root, mode="light"):
    """设置窗口 root（单个 Tk 对象）的公共样式。无返回值，无单位。"""
    apply_colors(root, mode, initial=True)
    watch_dpi(root)
    ttk.Style(root).theme_use("clam")
    on_scale(root, lambda: configure_styles(root))


def switch_theme(root, mode):
    if apply_colors(root, mode):
        redraw(root)
        return True
    return False


def configure_styles(root):
    """让原生表格、日期菜单和输入控件与圆角按钮使用同一布局尺寸。"""
    style = ttk.Style(root)
    style.configure(
        ".",
        font=font(root),
        background=palette.PAPER,
        foreground=palette.INK,
        bordercolor=palette.LINE,
        darkcolor=palette.LINE,
        lightcolor=palette.PAPER,
        focuscolor=palette.GREEN,
        insertcolor=palette.INK,
        selectbackground=palette.MINT,
        selectforeground=palette.GREEN,
        arrowcolor=palette.SUB,
    )
    style.configure("Quiet.TLabel", foreground=palette.SUB)
    style.map(".", background=[("active", palette.HOVER)], foreground=[("disabled", palette.DIM)])
    root.option_add("*TCombobox*Listbox.font", font(root))
    style.configure("PickerTitle.TLabel", font=font(root, 17, True))
    style.configure("TButton", background=palette.PAPER, padding=(px(9), px(6)), relief="flat", borderwidth=1)
    style.map("TButton", background=[("active", palette.MINT)], foreground=[("disabled", palette.DIM)])
    for name, bg, fg, active in (("Primary", palette.GREEN, palette.PAPER, palette.PRIMARY_HOVER), ("Picked", palette.MINT, palette.GREEN, palette.MINT_HOVER)):
        style.configure(name + ".TButton", background=bg, foreground=fg, padding=(px(8), px(6)))
        style.map(name + ".TButton", background=[("disabled", palette.BG), ("active", active)])
    style.configure("Picker.TButton", padding=(px(6), px(5)))
    style.configure("Clock.TButton", padding=px(7), width=0, background=palette.SOFT)
    style.map("Clock.TButton", background=[("disabled", palette.BG), ("active", palette.MINT)])
    root.option_add("*TEntry.font", font(root))
    root.option_add("*TCombobox.font", font(root))
    for typ in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(typ, fieldbackground=palette.PAPER, background=palette.PAPER,
                        padding=(px(6), px(6)), arrowsize=px(14))
        style.map(
            typ,
            background=[("active", palette.HOVER), ("readonly", palette.PAPER)],
            foreground=[("disabled", palette.DIM)],
            fieldbackground=[("readonly", palette.PAPER), ("disabled", palette.BG)],
            bordercolor=[("focus", palette.GREEN)],
            selectbackground=[("readonly", palette.PAPER)],
            selectforeground=[("readonly", palette.INK)],
        )
    for name in ("Bistro.TCombobox", "Bistro.TEntry"):
        style.configure(name, bordercolor=palette.PAPER, lightcolor=palette.PAPER,
                        darkcolor=palette.PAPER, padding=(0, px(1)))
        style.map(name, bordercolor=[("focus", palette.PAPER)], background=[("active", palette.PAPER)])
    style.configure(
        "Treeview",
        rowheight=px(43),
        background=palette.PAPER,
        fieldbackground=palette.PAPER,
        borderwidth=0,
        font=font(root),
        relief="flat",
    )
    style.configure(
        "Treeview.Heading",
        font=font(root, 13, True),
        background=palette.NEUTRAL,
        foreground=palette.SUB,
        padding=(px(5), px(9)),
        relief="flat",
        borderwidth=0,
    )
    style.map("Treeview", background=[("selected", palette.MINT)], foreground=[("selected", palette.GREEN)])
    style.map("Treeview.Heading", background=[("active", palette.HOVER)])
    style.configure("Horizontal.TProgressbar", background=palette.GREEN, troughcolor=palette.NEUTRAL,
                    lightcolor=palette.GREEN, darkcolor=palette.GREEN, thickness=px(8))
    style.configure(
        "Vertical.TScrollbar",
        background=palette.BORDER,
        troughcolor=palette.PAPER,
        arrowcolor=palette.SUB,
        arrowsize=px(11),
        borderwidth=0,
    )
    style.configure("TCheckbutton", background=palette.PAPER, foreground=palette.INK, padding=4)
    style.map("TCheckbutton", background=[("active", palette.BG)])


def panel(parent, pad=14):
    """创建圆角容器。输入 parent 为父控件，pad 为像素边距。返回单个内层 Frame。"""
    shell = ctk.CTkFrame(
        parent, fg_color=palette.PAPER, corner_radius=12, border_color=palette.LINE, border_width=1, bg_color=palette.BG
    )
    body = tk.Frame(shell, bg=palette.PAPER)
    body.pack(fill="both", expand=True)
    on_scale(body, lambda: body.pack_configure(padx=px(pad), pady=px(pad)))
    body.shell = shell
    return body


def label(parent, text="", size=14, color=None, bold=False, bg=None, **kwargs):
    """输入 parent 为容器、text 为文字、size 为像素字号、color 和 bg 为颜色、bold 为粗体，kwargs 为样式。返回 Label。"""
    return tk.Label(
        parent,
        text=text,
        bg=bg or palette.PAPER,
        fg=color or palette.INK,
        anchor="w",
        font=font(parent, size, bold),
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
            corner_radius=9,
            font=(FONT, 14, "bold" if primary else "normal"),
            fg_color=palette.GREEN if primary else palette.PAPER,
            hover_color=palette.PRIMARY_HOVER if primary else palette.HOVER,
            border_width=0 if primary else 1,
            border_color=palette.BORDER,
            bg_color=parent.cget("bg") if isinstance(parent, tk.Frame) else palette.PAPER,
            text_color=palette.PAPER if primary else palette.INK,
            text_color_disabled=palette.PRIMARY_DIM if primary else palette.DIM,
            **kwargs,
        )

    def state(self, states):
        """输入 states 为启用或禁用标志序列，无单位。无返回值。"""
        target = "disabled" if "disabled" in states else "normal"
        if self.cget("state") != target:
            self.configure(state=target)


def logo(parent):
    """输入 parent 为父控件，返回保留原始图标的单个标签。无物理单位。"""
    icon = label(parent, "H", 23, palette.GREEN, True)
    def render():
        with Image.open(ICON_PATH) as im:
            icon.image = ImageTk.PhotoImage(im.convert("RGBA").resize((px(38), px(38)), Image.Resampling.LANCZOS))
        icon.configure(image=icon.image, text="")
    if ICON_PATH.is_file():
        on_scale(icon, render)
    return icon


def symbol(widget, kind):
    """按显示器分辨率绘制图标，避免依赖系统字体中的钟表和日月字符。"""
    def render():
        image = Image.new("RGBA", (80, 80))
        pen = ImageDraw.Draw(image)
        if kind == "clock":
            pen.ellipse((7, 7, 73, 73), outline=palette.GREEN, width=6)
            pen.line((40, 19, 40, 40, 55, 50), fill=palette.GREEN, width=6)
        elif kind == "morning":
            pen.ellipse((21, 21, 59, 59), fill="#dc8a16")
            for dx, dy in ((0, 1), (1, 0), (0.7, 0.7), (0.7, -0.7)):
                for side in (-1, 1):
                    pen.line((40+dx*26*side, 40+dy*26*side, 40+dx*38*side, 40+dy*38*side),
                             fill="#dc8a16", width=6)
        else:
            pen.ellipse((6, 7, 72, 73), fill="#645aaa")
            pen.ellipse((28, -6, 82, 51), fill=(0, 0, 0, 0))
        widget.image = ImageTk.PhotoImage(image.resize((px(18), px(18)), Image.Resampling.LANCZOS))
        if kind == "clock":
            dimmed = Image.new("RGBA", image.size, "#abb9b3")
            dimmed.putalpha(image.getchannel("A"))
            widget.disabled_image = ImageTk.PhotoImage(dimmed.resize((px(18), px(18)), Image.Resampling.LANCZOS))
            widget.configure(image=(widget.image, "disabled", widget.disabled_image), compound="image")
        else:
            widget.configure(image=widget.image, compound="left")
    on_scale(widget, render)


def toggle_switch(parent, variable, text=""):
    """保留键盘切换和布尔变量绑定，用独立绘制的圆角滑块表示开关状态。"""
    control = tk.Checkbutton(
        parent, text=("  " + text) if text else "", variable=variable, indicatoron=False, compound="left",
        bg=palette.PAPER, fg=palette.INK, selectcolor=palette.PAPER, activebackground=palette.PAPER, activeforeground=palette.GREEN,
        font=font(parent), borderwidth=0, relief="flat", offrelief="flat", cursor="hand2",
        padx=0, pady=0, highlightthickness=1, highlightbackground=palette.PAPER, highlightcolor=palette.GREEN
    )

    def render():
        icons = []
        for enabled in (False, True):
            image = Image.new("RGBA", (160, 88))
            pen = ImageDraw.Draw(image)
            pen.rounded_rectangle((0, 0, 159, 87), 44, fill=palette.GREEN if enabled else "#a1b3ac")
            x = 81 if enabled else 10
            pen.ellipse((x, 10, x+68, 78), fill=palette.PAPER)
            icons.append(ImageTk.PhotoImage(image.resize((px(40), px(22)), Image.Resampling.LANCZOS)))
        control.icons = icons
        control.configure(image=icons[0], selectimage=icons[1])

    on_scale(control, render)
    return control


def row_hover(tree):
    """鼠标悬停时只重绘前后两行，保留复选、隔行和选中状态。"""
    current = None
    tree.tag_configure("hover", background=palette.HOVER)

    def move(event):
        nonlocal current
        row = tree.identify_row(event.y) if event.type == tk.EventType.Motion else ""
        if current == row:
            return
        if current and tree.exists(current):
            tree.tk.call(tree, "tag", "remove", "hover", current)
        current = row
        if row:
            tree.tk.call(tree, "tag", "add", "hover", row)

    tree.bind("<Motion>", move, add="+")
    tree.bind("<Leave>", move, add="+")


class Navigation:
    """顶部导航与标签页，页面切换保留输入状态。"""

    def __init__(self, header, body, items, on_change, *, pinned=None, order=None):
        """pinned 按页号指定独立的顶栏容器，保持页面索引和选中状态统一。"""
        self.pages, self.buttons = [], []
        self.current, self.on_change = None, on_change
        self.header = header
        self.features = []
        self.feature_names = {}
        pinned = pinned or {}
        for i, text in enumerate(items):
            group = tk.Frame(pinned.get(i, header), bg=palette.PAPER)
            group.pack(side="left", fill="y", padx=6)
            button = tk.Button(
                group,
                text=text,
                command=lambda idx=i: self.select(idx),
                relief="flat",
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                activebackground=palette.PAPER,
                activeforeground=palette.GREEN,
                padx=5,
                bg=palette.PAPER,
            )
            line = tk.Frame(group, height=3, bg=palette.PAPER)
            on_scale(line, lambda bar=line: bar.configure(height=px(3)))
            button.bind("<Enter>", lambda e: e.widget.configure(bg=palette.HOVER))
            button.bind("<Leave>", lambda e: e.widget.configure(bg=palette.PAPER))
            line.pack(side="bottom", fill="x")
            button.pack(fill="y", expand=True)
            self.buttons.append((button, line))
            if i not in pinned:
                self.features.append(button)
                self.feature_names[button] = text
            self.pages.append(tk.Frame(body, bg=palette.BG))
        if order:
            # 导航顺序与稳定页号分开，保留托盘和通知点击时的原目标。
            self.features = [self.buttons[i][0] for i in order]
            for button in self.features:
                button.master.pack_forget()
                button.master.pack(side="left", fill="y", padx=6)
        header.bind("<Configure>", self.fit_features, add="+")
        self.select(0)
        on_scale(header, self.fit_features)

    def fit_features(self, event=None):
        """根据 Tk 实际字体和控件宽度收紧间距，小屏仍不足时才用短名称。"""
        width = self.header.winfo_width()
        if width <= 1:
            return
        selected = self.buttons[self.current][0]
        for size, inside, outside, short in (
            (16, 5, 6, False), (16, 2, 2, False), (15, 1, 1, False),
            (14, 1, 1, False), (13, 0, 1, False),
            (14, 2, 2, True), (12, 0, 0, True), (10, 0, 0, True),
        ):
            for button, name in self.feature_names.items():
                compact = {"消息中心": "消息", "排行榜": "排行"}.get(name, name[-2:])
                button.configure(text=compact if short else name, padx=inside,
                                 font=font(button, size, button is selected))
            if sum(button.winfo_reqwidth() + 2 * outside for button in self.features) <= width:
                break
        for button in self.features:
            button.master.pack_configure(padx=outside)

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
                    fg=palette.GREEN if i == index else palette.SUB, font=font(button, 16, i == index)
                )
                line.configure(bg=palette.GREEN if i == index else palette.PAPER)
            self.fit_features()
            if old is not None:
                self.on_change()
        return str(self.pages[self.current])


def table(parent, columns, height=6, many=False):
    """输入 parent 为容器、columns 为 N 组列名和像素宽度、height 为可见行数、many 为多选标志。输出 Treeview。"""
    frame = tk.Frame(parent, bg=palette.PAPER)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(
        frame,
        columns=[c[0] for c in columns],
        height=height,
        show="headings",
        selectmode="extended" if many else "browse",
    )
    row_hover(tree)
    for key, title, width in columns:
        tree.heading(key, text=title, anchor="w")
        tree.column(key, width=px(width), minwidth=px(45), stretch=True)
    def size_columns():
        for key, _, width in columns:
            fixed = key in ("check", "menu")
            tree.column(key, width=px(44 if fixed else width), minwidth=px(44 if fixed else 45))
    on_scale(tree, size_columns)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    for tag, fg in (("success", palette.GREEN), ("active", palette.BLUE), ("warn", palette.GOLD), ("error", palette.RED), ("quiet", palette.SUB)):
        tree.tag_configure(tag, foreground=fg)
    tree.tag_configure("stripe", background=palette.STRIPE)
    return tree
