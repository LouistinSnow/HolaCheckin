"""农场分享与黄金收藏。只把站点允许的引用字段发到聊天。"""

from datetime import datetime
from time import monotonic, time
import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from core import notifications
from core.goldens import collection, match_crop
from core.farm import load_farm_settings
from core.settings import BEIJING, CheckinError, identity_key, token_for
from ui.atlas_art import CROPS, thumbnail
from ui.dpi import font, px
from ui.farm_details import crop_icons
from ui.theme import label, palette, toggle_switch


def date_text(value):
    return datetime.fromisoformat(value).astimezone(BEIJING).strftime("%Y-%m-%d %H:%M") if value else "—"


def farm_share(snapshot, plot=None, golden=None):
    if not snapshot.get("isOwner") or not snapshot.get("opened"):
        raise CheckinError("只能分享自己的农场。")
    data = {}
    preview = dict(ownerName=snapshot.get("ownerName"), level=snapshot["level"])
    title = "邀请你来我的农场看看"
    if golden is not None:
        code = golden["code"]
        item = next((r for r in snapshot.get("goldens", []) if r["code"] == code and int(r["count"]) > 0), None)
        if not item:
            raise CheckinError("请先选择已发现的黄金作物。")
        data["goldenCode"] = code
        preview.update(goldenCode=code, cropName=item["crop"]["name"])
        title = f"黄金收藏 · 累计获得 {item['count']} 个"
    elif plot is not None:
        if not plot.get("crop") or not plot.get("seasonId") or plot not in snapshot["plots"]:
            raise CheckinError("请先选择一块正在种植的自家地块。")
        data["seasonId"] = plot["seasonId"]
        preview.update(cropCode=plot["crop"]["code"], cropName=plot["crop"]["name"], slot=plot["slot"])
        title = "来看看我种的作物"
    return dict(kind="farm.visit", title=title, data=data, preview=preview)


class GoldenFarm:
    def open_goldens(self):
        if self.app.busy:
            self.app.notice.set("当前操作结束后即可查看黄金作物。")
            return
        if self.app.active_kind() != "farm":
            self.section = "goldens" if not self.data else self.section
            self.app.tabs.select(2)
            if self.app.busy:
                return
        self.go("goldens")

    def check_goldens(self):
        # 计划任务在独立进程中运行，窗口只从本机读取当前绑定的新事件。
        if not self.app.origin or monotonic() < self.golden_check:
            return
        self.golden_check = monotonic() + 8
        try:
            settings = load_farm_settings()
            state = settings["accounts"].get(settings["active"], {})
            event = state.get("goldenEvent")
            if not event or event["at"] <= self.golden_seen:
                return
            self.golden_seen = event["at"]
            if event["binding"] != identity_key(self.app.origin, token_for(self.app.origin)):
                return
            alerts = self.app.messaging.alerts
            if alerts.settings["golden"] and not notifications.silenced(alerts.settings):
                alerts.golden(event["items"], self.open_goldens)
        except (OSError, KeyError, ValueError, TypeError):
            return

    def reset_goldens(self):
        self.golden_seen, self.golden_check = time(), 0
        self.golden_filter, self.golden_text = "全部品种", ""

    def share_farm(self, plot=None, golden=None):
        try:
            share = farm_share(self.s, plot=plot, golden=golden)
            self.app.messaging.navigate({"gameShare": share})
        except CheckinError as exc:
            self.tip.set(str(exc))

    def share_plot(self):
        plots = [p for p in self.s["plots"] if int(p["slot"]) in self.selected]
        if len(plots) != 1:
            self.tip.set("请选中一块种有作物的地再分享。")
            return
        self.share_farm(plot=plots[0])

    def share_golden(self):
        row = self.pick()
        if row and self.section == "logs":
            row = match_crop(row["text"], collection(self.s))
            if not row:
                self.tip.set("这条日志未指明唯一的已发现作物，请从黄金收藏选择。")
        if row:
            self.share_farm(golden=row)

    def show_goldens(self):
        data = self.data["golden"]
        rows = data["rows"]
        found = sum(r["count"] > 0 for r in rows)
        totals = f"黄金收藏    已发现 {found} / {len(rows)} 种    ·    累计 {sum(r['count'] for r in rows):,} 个"
        if data["stats"]:
            today, week, complete = data["stats"]
            totals += f"    ·    今日 {today} 条    ·    近七日 {week} 条黄金记录" + ("" if complete else "（部分）")
        self.summary_base = totals
        self.update_summary()
        mode = ttk.Combobox(self.actions, values=("全部品种", "已发现", "未发现"),
                            width=9, state="readonly", font=font(self.actions))
        mode.set(self.golden_filter)
        mode.pack(side="left", padx=px(4))
        label(self.actions, "搜索", 13, palette.SUB).pack(side="left", padx=px(6))
        keyword = tk.StringVar(self.actions, self.golden_text)
        field = ttk.Entry(self.actions, textvariable=keyword, width=13, font=font(self.actions))
        field.pack(side="left")
        share = self.button("分享黄金作物", self.share_golden, True, side="right", enabled=False)
        self.button("黄金记录", lambda: self.filter_logs("golden"), side="right")
        self.button("返回仓库", lambda: self.go("inventory"), side="right")
        alerts = self.app.messaging.alerts
        enabled = tk.BooleanVar(self.bottom, alerts.settings["golden"])
        switch = toggle_switch(self.bottom, enabled, "黄金收获提醒")
        switch.pack(side="right")

        def change():
            try:
                alerts.configure(dict(alerts.settings, golden=enabled.get()))
            except CheckinError as exc:
                enabled.set(alerts.settings["golden"])
                self.tip.set(str(exc))

        switch.configure(command=change)
        label(self.bottom, "黄金收藏不参与出售或订单抵扣。概率以站点规则为准。", 13, palette.SUB).pack(side="left")
        inset = tk.Frame(self.content, bg=palette.BG, width=px(254), highlightthickness=1,
                         highlightbackground="#d6af52")
        inset.pack(side="right", fill="y", padx=(px(12), 0))
        inset.pack_propagate(False)
        detail = label(inset, "选择作物查看详情", 15, palette.INK, True, bg=palette.BG,
                       justify="center", compound="top", pady=px(4))
        detail.configure(anchor="center")
        detail.pack(fill="both", expand=True)
        dates = label(inset, size=13, color=palette.SUB, bg=palette.BG, justify="left")
        dates.pack(side="bottom", pady=(0, px(10)))
        self.listing([("name", "作物", 120), ("count", "累计获得", 95), ("chance", "黄金概率", 90),
                      ("last", "最近获得 · 北京时间", 163)], [])
        tree = self.tree
        tree.tag_configure("golden", foreground="#ffcf79" if palette.dark else "#905c0b")
        tree.tag_configure("unknown", foreground=palette.SUB)
        tree.configure(show="tree headings")
        size = px(34)
        tree.column("#0", width=px(52), stretch=False)
        tree.photos = {}

        def select(_=None):
            if not tree.selection():
                return
            row = self.records[tree.selection()[0]]
            share.allowed = row["count"] > 0
            self.update_buttons()
            detail.photo = ImageTk.PhotoImage(thumbnail(CROPS.get(row["code"]), px(110), px(76)), master=tree)
            status = f"累计 {row['count']} 个" if row["count"] else "尚未发现"
            description = row["crop"].get("description") or "收获对应作物时有机会发现黄金作物。"
            detail.configure(image=detail.photo, text=f"{row['name']}   ·   {status}")
            dates.configure(text=f"首次    {date_text(row['firstUtc'])}\n最近    {date_text(row['lastUtc'])}")
            self.tip.set(data["warning"] or description)

        def render(*_):
            self.golden_filter, self.golden_text = mode.get(), keyword.get()
            search = self.golden_text.strip().casefold()
            tree.delete(*tree.get_children())
            self.records.clear()
            for r in rows:
                if (mode.current() == 1 and not r["count"]) or (mode.current() == 2 and r["count"]):
                    continue
                if search not in (r["name"] + " " + r["code"]).casefold():
                    continue
                code = r["code"]
                if code not in tree.photos:
                    tree.photos[code] = ImageTk.PhotoImage(thumbnail(CROPS.get(code), size, size), master=tree)
                self.records[code] = r
                chance = "—" if r["chance"] is None else f"{r['chance']}%"
                tree.insert("", "end", iid=code, image=tree.photos[code], tags=("golden" if r["count"] else "unknown",),
                            values=(("★ " if r["count"] else "") + r["name"], r["count"] or "未发现", chance,
                                    date_text(r["lastUtc"])))
            if self.records:
                tree.selection_set(next(iter(self.records)))
                select()
            else:
                detail.configure(text="没有符合条件的品种。", image="")
                dates.configure(text="")
                share.allowed = False
                share.state(["disabled"])
                self.tip.set(data["warning"] or "更改筛选或清空搜索框即可查看其他品种。")

        tree.bind("<<TreeviewSelect>>", select)
        mode.bind("<<ComboboxSelected>>", render)
        keyword.trace_add("write", render)
        field.keyword = keyword
        render()

    def golden_log_tools(self, items):
        self.button("黄金收藏", self.open_goldens, side="right")
        self.button("分享对应作物", self.share_golden, side="right")
        rows = collection(self.s)
        matched = [match_crop(row["text"], rows) for row in items]
        crop_icons(self.tree, [[r["code"]] if r else [] for r in matched])
