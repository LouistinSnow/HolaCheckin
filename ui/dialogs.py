"""签到日期与时间段选择器。"""

from calendar import Calendar
from datetime import date, time
from functools import partial
import tkinter as tk

from ui.dpi import font, on_scale, px
from ui.theme import palette


class CalendarDialog:
    """在月历表格里选择一个或多个日期。"""

    def __init__(self, root, tk, ttk, dates, minimum, maximum, single):
        """root、tk、ttk 为父窗与控件模块，dates 为 N 个当前日期。

        minimum、maximum 为可选日期边界，maximum 可为空，single 为无量纲单选标志。无返回值。
        """
        self.ttk = ttk
        self.minimum, self.maximum, self.single = minimum, maximum, single
        self.dates = {day for day in dates if self.available(day)}
        initial = min(self.dates) if self.dates else maximum or minimum
        self.month = initial.replace(day=1)
        self.result = None
        self.window = tk.Toplevel(root)
        self.window.title("选择日期")
        self.window.transient(root)
        self.window.resizable(False, False)
        self.window.bind("<Escape>", self.cancel)
        content = ttk.Frame(self.window, padding=16)
        content.pack(fill="both", expand=True)
        header = ttk.Frame(content)
        header.pack(fill="x", pady=(0, 7))
        self.previous = ttk.Button(header, text="‹", width=4, command=partial(self.shift, -1))
        self.previous.pack(side="left")
        self.next = ttk.Button(header, text="›", width=4, command=partial(self.shift, 1))
        self.next.pack(side="right")
        self.heading = ttk.Label(header, style="PickerTitle.TLabel")
        self.heading.pack()
        self.days_grid = ttk.Frame(content)
        self.days_grid.pack()
        self.selection = ttk.Label(content, style="Quiet.TLabel")
        self.selection.pack(anchor="w", pady=(8, 3))
        controls = ttk.Frame(content)
        controls.pack(fill="x", pady=(7, 0))
        ttk.Button(controls, text="清空", command=self.clear).pack(side="left")
        ttk.Button(controls, text="确定", command=self.accept, style="Primary.TButton").pack(side="right")
        ttk.Button(controls, text="取消", command=self.cancel).pack(side="right", padx=6)
        self.render()
        self.window.wait_visibility()
        self.window.grab_set()

    def available(self, day):
        """判断标量日期 day 是否处于可选范围，返回无量纲布尔值。"""
        return day >= self.minimum and (self.maximum is None or day <= self.maximum)

    def render(self):
        """重绘月份日期和选择状态。无输入，无返回值。"""
        month = self.month
        self.heading.configure(text=f"{month.year} 年 {month.month} 月")
        self.previous.state(["!disabled"] if month > self.minimum.replace(day=1) else ["disabled"])
        later = self.maximum is None or month < self.maximum.replace(day=1)
        self.next.state(["!disabled"] if later and (month.year, month.month) < (9999, 12) else ["disabled"])
        for widget in self.days_grid.winfo_children():
            widget.destroy()
        for col, label in enumerate("一二三四五六日"):
            self.ttk.Label(self.days_grid, text=label, style="Quiet.TLabel").grid(
                row=0, column=col, pady=(0, 3)
            )
        weeks = Calendar().monthdayscalendar(month.year, month.month)
        for row, week in enumerate(weeks + [[0] * 7] * (6 - len(weeks)), start=1):
            for col, number in enumerate(week):
                if not number:
                    self.ttk.Label(self.days_grid, width=4).grid(row=row, column=col, padx=2, pady=2)
                    continue
                day = month.replace(day=number)
                style = "Picked.TButton" if day in self.dates else "Picker.TButton"
                button = self.ttk.Button(
                    self.days_grid, text=str(number), width=4, style=style, command=partial(self.toggle, day)
                )
                button.state(["!disabled"] if self.available(day) else ["disabled"])
                button.grid(row=row, column=col, padx=2, pady=2, sticky="nsew")
        self.selection.configure(text=f"已选 {len(self.dates)} 天")

    def shift(self, offset):
        """相对当前月份移动标量 offset 个月。无返回值。"""
        index = self.month.year * 12 + self.month.month - 1 + offset
        year, month = divmod(index, 12)
        self.month = date(year, month + 1, 1)
        self.render()

    def toggle(self, day):
        """切换一个标量 day 的选中状态。无返回值。"""
        if day in self.dates:
            self.dates.remove(day)
        else:
            if self.single:
                self.dates.clear()
            self.dates.add(day)
        self.render()

    def clear(self):
        """清空已选日期。无输入，无返回值。"""
        self.dates.clear()
        self.render()

    def accept(self):
        """记录已选日期并关闭。无输入，无返回值。"""
        self.result = sorted(self.dates)
        self.window.destroy()

    def cancel(self, event=None):
        """放弃此次选择。event 为单个 Tk 事件或 None，无返回值。"""
        self.window.destroy()


class TimeWheel(tk.Canvas):
    """五行循环选择一列。滚轮、方向键和点击均只改变当前列。"""

    def __init__(self, parent, values, value, changed):
        super().__init__(parent, bg=palette.PAPER, highlightthickness=0, takefocus=True, cursor="hand2")
        self.values, self.changed = values, changed
        self.index = values.index(value)
        self.bind("<Button-1>", self.click)
        self.bind("<MouseWheel>", self.scroll)
        self.bind("<Up>", lambda _: self.step(-1))
        self.bind("<Down>", lambda _: self.step(1))
        self.bind("<Button-4>", lambda _: self.step(-1))
        self.bind("<Button-5>", lambda _: self.step(1))
        self.bind("<FocusIn>", self.draw)
        self.bind("<FocusOut>", self.draw)
        on_scale(self, self.draw)

    @property
    def value(self):
        return self.values[self.index]

    def scroll(self, event):
        if event.delta:
            self.step((-1 if event.delta > 0 else 1) * max(1, abs(event.delta) // 120))
        return "break"

    def click(self, event):
        self.focus_set()
        return self.step(event.y // px(36) - 2)

    def step(self, delta):
        self.index = (self.index + delta) % len(self.values)
        self.draw()
        self.changed()
        return "break"

    def draw(self, event=None):
        w, h = px(66), px(36)
        self.configure(width=w, height=5 * h)
        self.delete("all")
        self.create_rectangle(0, h * 2, w, h * 3, fill=palette.MINT, outline="")
        if self.focus_get() is self:
            self.create_line(px(9), 3*h, w-px(9), 3*h, width=px(2), fill=palette.GREEN)
        for offset in range(-2, 3):
            color = (palette.GREEN, palette.SUB, "#96a9a3")[abs(offset)]
            value = self.values[(self.index + offset) % len(self.values)]
            self.create_text(w/2, h*(2.5 + offset), text=f"{value:02d}", fill=color,
                             font=font(self, (21, 16, 14)[abs(offset)], offset == 0))


class TimeWindowDialog:
    """同时显示起止两组时分秒，确认前不修改主窗口或偏好。"""

    def __init__(self, root, tk, ttk, title, start, end, makeup):
        self.makeup = makeup
        self.result = None
        self.window = tk.Toplevel(root, bg=palette.PAPER)
        self.window.title(f"选择{title}时间段")
        self.window.transient(root)
        self.window.resizable(False, False)
        self.window.bind("<Escape>", self.cancel)
        self.window.bind("<Return>", self.accept)
        content = ttk.Frame(self.window, padding=px(18))
        content.pack(fill="both", expand=True)
        self.wheels, self.headings = [], []
        for i, bound in enumerate((start, end)):
            if i:
                tk.Frame(content, width=1, bg=palette.LINE).grid(row=0, column=1, sticky="ns", padx=px(18))
            group = ttk.Frame(content)
            group.grid(row=0, column=2*i)
            title_label = tk.Label(group, bg=palette.PAPER, fg=palette.INK, font=font(root, 16, True))
            title_label.grid(row=0, column=0, columnspan=3, pady=(0, px(10)))
            self.headings.append(title_label)
            # 手输的非法补签时刻不能出现在合法滚轮里，打开时定位到最近的有效边界。
            if makeup:
                bound = min(time(22, 59, 59), max(time(8), bound))
            row = []
            for col, value in enumerate((bound.hour, bound.minute, bound.second)):
                ttk.Label(group, text="时分秒"[col], style="Quiet.TLabel").grid(row=1, column=col)
                values = range(60) if col else range(8, 23) if makeup else range(24)
                wheel = TimeWheel(group, values, value, self.render)
                wheel.grid(row=2, column=col, pady=px(4))
                row.append(wheel)
            self.wheels.append(row)

        self.hint = tk.Label(content, bg=palette.PAPER, fg=palette.SUB, font=font(root, 13))
        self.hint.grid(row=1, column=0, columnspan=3, sticky="w", pady=px(6))
        controls = ttk.Frame(content)
        controls.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(px(6), 0))
        self.confirm = ttk.Button(controls, text="确定", style="Primary.TButton", command=self.accept)
        self.confirm.pack(side="right")
        ttk.Button(controls, text="取消", command=self.cancel).pack(side="right", padx=px(8))
        self.render()
        self.window.wait_visibility()
        self.window.grab_set()
        self.wheels[0][0].focus_set()

    def render(self):
        bounds = [time(*(wheel.value for wheel in row)) for row in self.wheels]
        for label, caption, bound in zip(self.headings, ("开始", "结束"), bounds):
            label.configure(text=f"{caption}   {bound.isoformat()}")
        valid = bounds[0] <= bounds[1]
        tip = "08:00:00 – 22:59:59，今天仅取当前秒之前" if self.makeup else "滚轮、单击或 ↑ ↓ 调整时间"
        self.hint.configure(text=tip if valid else "结束时间须等于或晚于开始时间。", fg=palette.SUB if valid else palette.RED)
        self.confirm.state(["!disabled" if valid else "disabled"])
        return tuple(t.isoformat() for t in bounds) if valid else None

    def accept(self, event=None):
        self.result = self.render()
        if self.result is not None:
            self.window.destroy()

    def cancel(self, event=None):
        self.window.destroy()
