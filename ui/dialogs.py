"""签到日期与时间段选择器。"""

from calendar import Calendar
from datetime import date, time
from functools import partial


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


class TimeWindowDialog:
    """分别从数字表格选择开始、结束的时、分、秒。"""

    def __init__(self, root, tk, ttk, title, start, end, makeup):
        """root、tk、ttk 为父窗与控件模块，title 为时段名。start、end 为标量北京时间。

        makeup 为无量纲补签标志，无返回值。
        """
        self.ttk = ttk
        self.makeup = makeup
        self.values = [[part.hour, part.minute, part.second] for part in (start, end)]
        self.endpoint, self.part = 0, 0
        self.result = None
        self.window = tk.Toplevel(root)
        self.window.title(f"选择{title}时间段")
        self.window.transient(root)
        self.window.resizable(False, False)
        self.window.bind("<Escape>", self.cancel)
        content = ttk.Frame(self.window, padding=16)
        content.pack(fill="both", expand=True)
        bounds = ttk.Frame(content)
        bounds.pack(fill="x", pady=(0, 10))
        self.ends = []
        for index in range(2):
            button = ttk.Button(bounds, width=19, command=partial(self.select, index, None))
            button.pack(side="left", padx=(0, 6))
            self.ends.append(button)
        parts = ttk.Frame(content)
        parts.pack(fill="x", pady=(0, 7))
        self.parts = []
        for index, text in enumerate(("小时", "分钟", "秒")):
            button = ttk.Button(parts, text=text, width=8, command=partial(self.select, None, index))
            button.pack(side="left", padx=(0, 6))
            self.parts.append(button)
        self.grid = ttk.Frame(content)
        self.grid.pack(fill="x")
        self.hint = ttk.Label(content, style="Quiet.TLabel")
        self.hint.pack(fill="x", pady=(7, 0))
        controls = ttk.Frame(content)
        controls.pack(fill="x", pady=(7, 0))
        ttk.Button(controls, text="确定", style="Primary.TButton", command=self.accept).pack(side="right")
        ttk.Button(controls, text="取消", command=self.cancel).pack(side="right", padx=6)
        self.render()
        self.window.wait_visibility()
        self.window.grab_set()

    def render(self):
        """刷新端点、字段和数字表。无输入，无返回值。"""
        for index, button in enumerate(self.ends):
            value = ":".join(f"{n:02d}" for n in self.values[index])
            label = "开始" if index == 0 else "结束"
            button.configure(
                text=f"{label} {value}", style="Picked.TButton" if index == self.endpoint else "TButton"
            )
        for index, button in enumerate(self.parts):
            button.configure(style="Picked.TButton" if index == self.part else "TButton")
        for widget in self.grid.winfo_children():
            widget.destroy()
        active = self.values[self.endpoint][self.part]
        for number in range(24 if self.part == 0 else 60):
            style = "Picked.TButton" if number == active else "Picker.TButton"
            button = self.ttk.Button(
                self.grid, text=f"{number:02d}", width=3, style=style, command=partial(self.choose, number)
            )
            if self.makeup and self.part == 0 and not 8 <= number <= 22:
                button.state(["disabled"])
            button.grid(row=number // 10, column=number % 10, padx=2, pady=2, sticky="nsew")

    def select(self, endpoint, part):
        """切换所选端点 endpoint 或时分秒字段 part。二者为无量纲编号或 None。无返回值。"""
        if endpoint is not None:
            self.endpoint = endpoint
        if part is not None:
            self.part = part
        self.render()

    def choose(self, number):
        """为所选字段写入标量 number，单位随字段为时、分或秒。无返回值。"""
        self.values[self.endpoint][self.part] = number
        self.hint.configure(text="")
        self.render()

    def accept(self):
        """记录合法的时间段并关闭。无输入，无返回值。"""
        start, end = (time(*parts) for parts in self.values)
        if start > end:
            self.hint.configure(text="结束时间须等于或晚于开始时间。")
        elif self.makeup and not (time(8) <= start <= end <= time(22, 59, 59)):
            self.hint.configure(text="补签时间范围是 08:00:00–22:59:59。")
        else:
            self.result = (start.isoformat(), end.isoformat())
            self.window.destroy()

    def cancel(self, event=None):
        """放弃此次时间选择。event 为单个 Tk 事件或 None，无返回值。"""
        self.window.destroy()
