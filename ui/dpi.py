"""桌面共用 96 DPI 设计尺寸。Windows 负责原生渲染，应用统一处理布局。"""

import ctypes
from ctypes import wintypes
import sys
from tkinter import font as tkfont


FONT = "Microsoft YaHei UI"
_scale = 1.0


def enable_dpi():
    """源码启动时在创建任何窗口之前启用逐显示器 DPI。EXE 已由清单声明。"""
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except AttributeError:
            ctypes.windll.user32.SetProcessDPIAware()


def window_scale(root):
    """读取主窗口所在屏幕的实际缩放比例。"""
    if sys.platform == "win32":
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(root.winfo_id()))
            if dpi:
                return dpi / 96
        except AttributeError:
            pass
        return root.winfo_fpixels("1i") / 96
    return 1.0


def px(value):
    """将逻辑像素转换到当前屏幕。"""
    return round(value * _scale)


def factor():
    return _scale


def font(widget, size=14, bold=False):
    """复用命名字体，跨屏时同时更新已存在的标签、菜单和输入框。"""
    root = widget._root()
    key = size, bold
    if key not in root.hola_fonts:
        root.hola_fonts[key] = tkfont.Font(
            root=root, family=FONT, size=-px(size), weight="bold" if bold else "normal"
        )
    return root.hola_fonts[key]


def on_scale(widget, callback):
    """回调仅与控件同寿命，动态页面销毁后不会留在全局监听列表中。"""
    widget.hola_scale = callback
    callback()


def redraw(widget):
    if hasattr(widget, "hola_scale"):
        widget.hola_scale()
    for child in widget.winfo_children():
        redraw(child)


def work_area(root):
    """使用窗口所在屏幕的可用区域，排除任务栏和其他停靠工具条。"""
    if sys.platform == "win32":
        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        monitor = user32.MonitorFromWindow(wintypes.HWND(root.winfo_id()), 2)
        info = MonitorInfo(ctypes.sizeof(MonitorInfo))
        if user32.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info)):
            return info.work.right - info.work.left, info.work.bottom - info.work.top
    return root.winfo_screenwidth(), root.winfo_screenheight()


def resize_window(root, width=1100, height=752):
    """限制窗口尺寸，避免在缩放较高的屏幕上遮挡状态栏。"""
    screen_w, screen_h = work_area(root)
    max_w, max_h = screen_w - px(24), screen_h - px(48)
    root.minsize(min(px(940), max_w), min(px(640), max_h))
    if root.state() != "zoomed":
        root.geometry(f"{min(px(width), max_w)}x{min(px(height), max_h)}")


def set_scale(root, ratio, initial=False):
    """一个主窗与其从属对话框共用一套字体和 ttk 样式。"""
    import customtkinter as ctk

    global _scale
    if not initial and abs(_scale - ratio) < 0.001:
        return
    width, height = root.winfo_width() / _scale, root.winfo_height() / _scale
    _scale = ratio
    root.tk.call("tk", "scaling", ratio * 96 / 72)
    ctk.set_widget_scaling(ratio)
    for (size, _), item in root.hola_fonts.items():
        item.configure(size=-px(size))
    if not initial:
        resize_window(root, width, height)
        redraw(root)


def watch_dpi(root):
    """原生 DPI 已在入口设置。禁用 CTk 自己的第二次乘算及只适用 CTk 窗口的轮询。"""
    import customtkinter as ctk

    ctk.deactivate_automatic_dpi_awareness()
    root.hola_fonts = {}
    set_scale(root, window_scale(root), initial=True)

    def moved(event):
        if event.widget is root and root.state() not in ("iconic", "withdrawn"):
            set_scale(root, window_scale(root))

    root.bind("<Configure>", moved, add="+")
