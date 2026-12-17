"""两行以内的状态栏摘要与可复制的原始消息。"""

import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from ui.dpi import font, on_scale, px
from ui.theme import label, palette


def show_details(root, title, message):
    """固定本次查看的文本，便于后台有新回执时仍能选择、复制原文。"""
    win = tk.Toplevel(root, bg=palette.PAPER)
    win.title(title)
    win.transient(root)
    win.bind("<Escape>", lambda _: win.destroy())
    controls = tk.Frame(win, bg=palette.PAPER)
    controls.pack(side="bottom", fill="x", padx=px(16), pady=px(12))
    text = ScrolledText(
        win, width=66, height=13, wrap="char", font=font(win), foreground=palette.INK,
        bg=palette.BG, relief="flat", padx=px(12), pady=px(12), spacing1=px(4)
    )
    text.pack(fill="both", expand=True, padx=px(16), pady=(px(16), 0))
    text.insert("1.0", message)
    text.configure(state="disabled")

    def copy():
        win.clipboard_clear()
        win.clipboard_append(message)
        copy_btn.configure(text="已复制")

    copy_btn = ttk.Button(controls, text="复制全文", command=copy)
    copy_btn.pack(side="left")
    ttk.Button(controls, text="关闭", command=win.destroy, style="Primary.TButton").pack(side="right")
    return win


def fit(text, face, width, suffix="…"):
    """按字体实际宽度截取预览，不按字符数估算中英文混排。"""
    low, high = 0, min(len(text), max(0, width + 1))
    while low < high:
        middle = (low + high + 1) // 2
        if face.measure(text[:middle]) <= width:
            low = middle
        else:
            high = middle - 1
    if low == len(text) or not suffix:
        return text[:low]
    return fit(text[:low], face, max(0, width - face.measure(suffix)), "") + suffix


def notice_color(message):
    message = message.replace("失败 0 笔", "").replace("处理中 0 笔", "")
    if any(key in message for key in ("失败", "错误", "异常", "超时", "无法", "未成功", "HTTP 4", "HTTP 5")):
        return palette.RED
    if any(key in message for key in ("待核对", "不足", "处理中", "暂停", "请先", "等待", "未完成")):
        return palette.GOLD
    if any(key in message for key in ("成功", "已保存", "已签到", "已刷新", "已更新", "已交付", "已启用", "已完成")):
        return palette.GREEN
    return palette.SUB


class NoticeBar(tk.Frame):
    """宽度只由两侧状态以外的剩余空间决定，任意长度消息均不撑开主窗。"""

    def __init__(self, parent, variable):
        super().__init__(parent, bg=palette.BG)
        self.variable = variable
        self.face = font(self, 13)
        self.summary = label(self, size=13, bg=palette.BG, justify="left", padx=0, pady=0, borderwidth=0)
        self.more = tk.Button(
            self, text="查看详情", font=font(self, 12, True), fg=palette.GREEN, bg=palette.BG, bd=0,
            activebackground=palette.BG, relief="flat", cursor="hand2",
            command=lambda: show_details(self.winfo_toplevel(), "通知详情", variable.get())
        )
        self.pack_propagate(False)
        self.bind("<Configure>", self.render)
        variable.trace_add("write", self.render)
        on_scale(self, self.render)

    def render(self, *_):
        message = self.variable.get()
        compact = " ".join(message.split())
        width = max(1, self.winfo_width() - px(6))
        line = self.face.metrics("linespace")
        first = fit(compact, self.face, width, "")
        rest = compact[len(first):].lstrip()
        long = len(rest) > width or self.face.measure(rest) > width or "\n" in message
        if long:
            width = max(1, width - self.more.winfo_reqwidth() - px(10))
            first = fit(compact, self.face, width, "")
            rest = compact[len(first):].lstrip()
            self.more.place(relx=1, rely=0.5, anchor="e")
        else:
            self.more.place_forget()
        content = first + ("\n" + fit(rest, self.face, width) if rest else "")
        self.configure(height=max(px(24), (2 if rest else 1) * line + px(3)))
        self.summary.configure(text=content, fg=notice_color(message))
        self.summary.place(x=0, rely=0.5, anchor="w", width=width + px(4))
