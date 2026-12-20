"""共享配色。切换时只重绘已有控件，不重建页面或丢弃输入。"""

from types import SimpleNamespace
import sys
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk


MODES = {"light": "浅色模式", "dark": "深色模式", "system": "跟随系统"}
# 每种外观中的值各不重复，已创建的 Tk 控件可以从当前颜色找到对应的新色。
SWATCHES = {
    "INK": ("#162f2b", "#e7f3ef"),
    "SUB": ("#506862", "#acc4bd"),
    "GREEN": ("#08684e", "#70e4b5"),
    "MINT": ("#d9f4e8", "#21483c"),
    "LINE": ("#dce6e2", "#344b47"),
    "PAPER": ("#ffffff", "#192a27"),
    "BG": ("#f2f6f4", "#101c1b"),
    "BLUE": ("#185cb4", "#98caff"),
    "GOLD": ("#a65b06", "#ffca7c"),
    "RED": ("#b63f35", "#ff9e91"),
    "VIOLET": ("#534990", "#c0baff"),
    "BORDER": ("#ccdcd5", "#44635c"),
    "DIM": ("#91a39c", "#849f97"),
    "NEUTRAL": ("#edf3f0", "#253834"),
    "STRIPE": ("#f7faf8", "#1e302d"),
    "SOFT": ("#edf8f4", "#203d36"),
    "CHECKED": ("#effaf4", "#214137"),
    "HOVER": ("#e8f6ef", "#29463f"),
    "MINT_HOVER": ("#c2eddb", "#2a5b4b"),
    "PRIMARY_HOVER": ("#06523e", "#96f4cf"),
    "PRIMARY_DIM": ("#a8cebd", "#376551"),
    "BLUE_BG": ("#e0efff", "#203d56"),
    "RED_BG": ("#fcebe6", "#502f2c"),
    "GOLD_BG": ("#fff1d6", "#473722"),
    "CULTIVATION": ("#edf8f1", "#1a382e"),
}
palette = SimpleNamespace(dark=False, **{key: pair[0] for key, pair in SWATCHES.items()})


def system_dark():
    if sys.platform == "win32":
        import winreg
        try:
            path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            pass
    return False


def _retint(widget, colors):
    """Tk 和 CTk 保存的是具体色值。仅改动应用色板中的属性，保留插画和自定义样式。"""
    if isinstance(widget, ttk.Treeview):
        for tag in widget.tk.splitlist(widget.tk.call(widget, "tag", "names")):
            for key in ("background", "foreground"):
                value = str(widget.tag_configure(tag, key))
                if value in colors:
                    widget.tag_configure(tag, **{key: colors[value]})
    elif not isinstance(widget, ttk.Widget):
        if isinstance(widget, ctk.CTkButton):
            keys = ("fg_color", "bg_color", "hover_color", "border_color", "text_color", "text_color_disabled")
        elif isinstance(widget, ctk.CTkLabel):
            keys = ("bg_color", "fg_color", "text_color")
        elif isinstance(widget, ctk.CTkProgressBar):
            keys = ("fg_color", "bg_color", "border_color", "progress_color")
        elif isinstance(widget, ctk.CTkFrame):
            keys = ("fg_color", "bg_color", "border_color")
        else:
            keys = set(widget.keys()).intersection((
                "foreground", "background", "highlightbackground", "highlightcolor", "selectcolor",
                "activebackground", "activeforeground", "insertbackground", "disabledforeground",
                "selectbackground", "selectforeground",
            ))
        updates = {k: colors[v] for k in keys if (v := str(widget.cget(k))) in colors}
        if updates:
            # CTk 会给原生父容器的实例绑定回调，可能引用已被农场刷新销毁的按钮。
            # 直接调用控件类的实现，再沿实际存在的子控件逐个换色。
            type(widget).configure(widget, **updates)
        if isinstance(widget, (ctk.CTkButton, ctk.CTkLabel, ctk.CTkProgressBar)):
            return
    for child in widget.winfo_children():
        _retint(child, colors)
    if hasattr(widget, "hola_theme"):
        widget.hola_theme()


def apply_colors(root, mode, initial=False):
    dark = system_dark() if mode == "system" else mode == "dark"
    if dark == palette.dark and not initial:
        return False
    changes = {pair[palette.dark]: pair[dark] for pair in SWATCHES.values()}
    palette.dark = dark
    for name, pair in SWATCHES.items():
        setattr(palette, name, pair[dark])
    ctk.set_appearance_mode("dark" if dark else "light")
    for name, value in {
        "background": palette.PAPER, "foreground": palette.INK, "activeBackground": palette.MINT,
        "activeForeground": palette.GREEN, "insertBackground": palette.INK, "disabledForeground": palette.DIM,
        "selectBackground": palette.MINT, "selectForeground": palette.GREEN,
    }.items():
        root.option_add("*" + name, value)
    if not initial:
        _retint(root, changes)
    tk.Tk.configure(root, bg=palette.BG)
    return True
