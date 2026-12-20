"""按需打开当前账号的作物图鉴、勋章和渔场榜单。"""

from functools import partial
import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from core.guides import ACTIONS, MODULES, QUALITIES, SOURCES, read_guide
from core.leaderboards import PERIODS
from core.settings import CheckinError, identity_key, token_for
from ui.account_card import avatar_art
from ui.atlas_art import CROPS, thumbnail
from ui.dpi import font, on_scale, px, work_area
from ui.fishing_art import fish_icon
from ui.theme import Action, label, palette, table


def combo(parent, choices, change, width=10):
    field = ttk.Combobox(parent, values=choices, width=width, state="readonly", font=font(parent))
    field.current(0)
    field.bind("<<ComboboxSelected>>", lambda _: change())
    field.pack(side="left", padx=(0, px(10)))
    return field


def quantity(value):
    return "—" if value is None else f"{value:,}"


class GuideWindow(tk.Toplevel):
    """窗口只保留当前账号的读取结果。旧 Future 即使无法取消也不能覆盖新数据。"""

    def __init__(self, app, title, view):
        super().__init__(app.root)
        self.app, self.origin = app, app.origin
        self.account = self.current_account()
        self.view = view
        self.future = self.data = self.tree = None
        self.rows, self.images = [], []
        self.title("Hola · " + title)
        self.transient(app.root)
        self.bind("<Escape>", lambda _: self.destroy())
        self.configure(bg=palette.PAPER)
        w, h = work_area(app.root)
        width, height = min(px(900), w-px(24)), min(px(624), h-px(52))
        self.geometry(f"{width}x{height}")
        self.minsize(min(px(780), width), min(px(455), height))
        self.body = tk.Frame(self, bg=palette.PAPER)
        self.body.pack(fill="both", expand=True, padx=px(20), pady=px(16))
        head = tk.Frame(self.body, bg=palette.PAPER)
        head.pack(fill="x")
        label(head, title, 22, palette.INK, True).pack(side="left")
        self.refresh_button = Action(head, "刷新", self.refresh)
        self.refresh_button.pack(side="right")
        self.summary = label(self.body, size=14, color=palette.GREEN, bold=True)
        self.summary.pack(fill="x", pady=(px(5), px(12)))
        self.controls = tk.Frame(self.body, bg=palette.PAPER)
        self.controls.pack(fill="x", pady=(0, px(12)))
        self.footer = tk.Frame(self.body, bg=palette.PAPER)
        self.footer.pack(side="bottom", fill="x")
        self.detail = label(self.body, size=13, color=palette.SUB, bg=palette.BG, justify="left",
                            wraplength=px(708), padx=px(12), pady=px(8))
        self.detail.pack(side="bottom", fill="x", pady=(px(10), 0))
        self.detail.bind("<Configure>", lambda e: self.detail.configure(
            wraplength=max(1, e.width-px(137 if self.view == "atlas" else 28))))
        self.content = tk.Frame(self.body, bg=palette.PAPER)
        self.content.pack(fill="both", expand=True)
        self.empty = label(self.content, size=15, color=palette.SUB, justify="center", wraplength=px(560))
        self.empty.configure(anchor="center")
        self.build()
        self.refresh()

    def current_account(self):
        token = token_for(self.app.origin) if self.app.origin else ""
        return identity_key(self.app.origin, token) if token else ""

    def clear_table(self):
        self.rows, self.images = [], []
        self.detail.configure(image="")
        self.preview = None
        self.empty.place_forget()
        if self.tree is not None:
            self.tree.master.destroy()
            self.tree = None

    def show_empty(self, message, error=False):
        self.empty.configure(text=message, fg=palette.RED if error else palette.SUB)
        self.empty.place(relx=.5, rely=.48, anchor="center")
        self.empty.lift()

    def fetch(self, **query):
        if self.future:
            self.future.cancel()
            self.future = None
        self.clear_table()
        self.data = None
        self.summary.configure(text="正在同步站点数据…")
        self.detail.configure(text="只读查询，不改变账号状态。")
        if not self.account:
            self.summary.configure(text="尚未连接站点")
            self.show_empty(f"请先设置站点和具备 {MODULES[self.view]} 读取权限的个人令牌。", True)
            return
        self.refresh_button.state(["disabled"])
        self.future = self.app.read_async(read_guide, self.finish, origin=self.origin, account=self.account,
                                          view=self.view, **query)

    def finish(self, future):
        if future is not self.future or not self.winfo_exists():
            return
        self.future = None
        if self.app.origin != self.origin or self.current_account() != self.account:
            self.destroy()
            return
        self.refresh_button.state(["!disabled"])
        try:
            self.data = future.result()
        except (CheckinError, ValueError, OSError) as exc:
            self.summary.configure(text="读取失败，可刷新重试")
            self.detail.configure(text=f"此页面单独使用 {MODULES[self.view]} 读取权限。")
            self.show_empty(str(exc), True)
            return
        self.loaded()

    def loaded(self):
        self.draw()

    def display(self, columns, rows, values, empty, image=None):
        self.clear_table()
        self.rows = rows
        tree = self.tree = table(self.content, columns, height=7)
        tree.tag_configure("mine", background=palette.MINT, foreground=palette.GREEN)
        tree.tag_configure("podium", foreground=palette.GOLD)
        for i, row in enumerate(rows):
            style = "mine" if row.get("mine") else "podium" if row.get("rank") in (1, 2, 3) else ""
            tree.insert("", "end", iid=str(i), values=values(row), tags=(style or ("stripe" if i%2 else ""),))
        if image:
            tree.configure(show="tree headings")
            def paint():
                tree.column("#0", width=px(64), stretch=False)
                self.images = [image(tree, row) for row in rows]
                for index, icon in enumerate(self.images):
                    tree.item(str(index), image=icon)
            on_scale(tree.master, paint)
        if not rows:
            self.show_empty(empty)
            return
        tree.bind("<<TreeviewSelect>>", self.select)
        tree.selection_set("0")
        tree.focus("0")
        self.select()

    def selected(self):
        if self.tree is not None and self.tree.selection():
            return self.rows[int(self.tree.selection()[0])]

    def select(self, event=None):
        row = self.selected()
        if row:
            self.detail.configure(text=self.describe(row))

    def destroy(self):
        if self.future:
            self.future.cancel()
            self.future = None
        self.data = None
        self.preview = None
        self.rows, self.images = [], []
        super().destroy()


class AtlasWindow(GuideWindow):
    def __init__(self, app):
        super().__init__(app, "作物图鉴", "atlas")

    def build(self):
        self.state_filter = combo(self.controls, ("全部状态", "未收获", "已收获"), self.draw)
        self.source = combo(self.controls, ("全部来源", *SOURCES.values()), self.draw)
        label(self.controls, "搜索作物", 13, palette.SUB).pack(side="left", padx=(px(8), px(6)))
        self.keyword = tk.StringVar(self)
        self.search = ttk.Entry(self.controls, textvariable=self.keyword, font=font(self), width=15)
        self.search.pack(side="left")
        self.keyword.trace_add("write", lambda *_: self.draw())
        self.progress = ttk.Progressbar(self.controls, length=px(138))
        self.progress.pack(side="right")
        Action(self.footer, "黄金作物", self.goldens).pack(side="right", padx=px(6))
        label(self.footer, "种子按包计价，参考售价按个计价。出售请以仓库各批次的实际单价为准。",
              13, palette.SUB).pack(fill="x", pady=(px(8), 0))

    def goldens(self):
        self.destroy()
        self.app.farm.open_goldens()

    def refresh(self):
        self.progress.configure(value=0)
        self.fetch(farm_account=(self.app.farm.data or {}).get("account"))

    def draw(self):
        if self.data is None:
            return
        entries = self.data["items"]
        state, source = self.state_filter.current(), self.source.current()
        word = self.keyword.get().strip().casefold()
        rows = [row for row in entries
                if (not state or row["harvested"] == (state == 2))
                and (not source or row["source"] == tuple(SOURCES)[source-1])
                and word in (row["name"]+" "+row["code"]).casefold()]
        self.progress.configure(maximum=max(1, len(entries)), value=self.data["harvested"])
        self.summary.configure(text=f"已点亮 {self.data['harvested']} / {len(entries)} 种    ·    当前显示 {len(rows)} 种")
        self.detail.configure(text="只有在自家农场实际收获才会点亮。邻居采摘和铲除不计入。")
        self.display([("crop", "作物", 115), ("state", "收获状态", 96), ("source", "种子来源", 104),
                      ("level", "所需等级", 88), ("seed", "种子购入价", 110), ("price", "参考售价", 100),
                      ("yield", "基础产量", 88)], rows,
                     lambda r: (r["name"], "已收获" if r["harvested"] else "未收获",
                                SOURCES.get(r["source"], r["source"]), quantity(r["level"]), quantity(r["seed"]),
                                quantity(r["reference"]), quantity(r["quantity"])),
                     "没有符合条件的作物", self.crop_image)

    @staticmethod
    def crop_image(tree, row):
        return ImageTk.PhotoImage(thumbnail(CROPS.get(row["code"]), px(43), px(37)), master=tree)

    def select(self, event=None):
        super().select(event)
        row = self.selected()
        if row:
            art = thumbnail(CROPS.get(row["code"]), px(92), px(70))
            self.preview = ImageTk.PhotoImage(art, master=self)
            self.detail.configure(image=self.preview, compound="left")

    def describe(self, row):
        time = row["minutes"]
        growth = f"    ·    生长 {time//60} 小时 {time%60} 分钟" if time is not None else ""
        hint = "已在自家农场收获" if row["harvested"] else "需在自家农场收获，邻居采摘不计入"
        return f"{row['name']}{growth}    ·    {hint}\n{row['description'] or '暂无品种说明'}"


def title_of(tier):
    return f"{QUALITIES.get(tier['quality'], tier['quality'])} · {tier['name']}" if tier else "—"


class BadgeWindow(GuideWindow):
    def __init__(self, app):
        super().__init__(app, "我的勋章", "badges")

    def build(self):
        self.mode = combo(self.controls, ("全部系列", "已获得", "未获得", "主页展示", "近期记录"), self.draw, 13)
        self.hint = label(self.controls, size=13, color=palette.SUB)
        self.hint.pack(side="left")
        self.progress = ttk.Progressbar(self.controls, length=px(144))
        self.progress.pack(side="right")

    def refresh(self):
        self.progress.configure(value=0)
        self.fetch()

    def draw(self):
        if self.data is None:
            return
        data, mode = self.data, self.mode.current()
        self.summary.configure(text=f"已获得 {data['owned']} / {len(data['items'])} 个系列    ·    "
                                    f"主页展示 {len(data['featured'])} / {data['limit']}    ·    "
                                    f"近期记录 {len(data['history'])} 条")
        self.progress.configure(value=data["owned"], maximum=max(1, len(data["items"])))
        self.detail.configure(text="勋章授予和进度均以站点为准。")
        if mode == 4:
            self.hint.configure(text="最近的勋章变更，按北京时间显示")
            self.display([("time", "北京时间", 170), ("series", "勋章系列", 174),
                          ("action", "变更", 104), ("quality", "品质", 101), ("tier", "称号", 180)],
                         data["history"], lambda r: (r["at"], r["name"], ACTIONS.get(r["action"], r["action"]),
                         QUALITIES.get(r["quality"], r["quality"]), r["tier"]), "尚无勋章变更记录")
            return
        self.hint.configure(text="按主页展示顺序排列" if mode == 3 else "选中系列查看各级门槛和获得条件")
        rows = data["featured"] if mode == 3 else [
            row for row in data["items"] if mode == 0 or bool(row["current"]) == (mode == 1)]
        self.display([("series", "勋章系列", 157), ("current", "当前最高称号", 173), ("progress", "当前进度", 88),
                      ("goal", "下一级门槛", 110), ("feature", "主页展示称号", 182)], rows,
                     lambda r: (r["name"], title_of(r["current"]) if r["current"] else
                                ("已撤销" if r["revoked"] else "未获得"),
                                quantity(r["progress"]) if r["progress"] is not None else "未公开",
                                quantity(r["next"]["target"]) if r["next"] else ("最高级" if r["current"] else "—"),
                                title_of(r["display"])), "暂无符合条件的勋章")

    def describe(self, row):
        if "action" in row:
            return f"{row['name']} · {row['tier']}    {row['at']}\n{row['reason'] or '站点未提供变更说明'}"
        levels = "    ".join(f"{t['name']} {t['target']:,}" for t in row["tiers"])
        acquired = f"    ·    首次获得 {row['acquired']}" if row["acquired"] else ""
        return f"{row['description']}{acquired}\n{levels}"


class FishingBoards(GuideWindow):
    def __init__(self, app, view="catches"):
        self.album = self.fish = None
        self.page = 1
        super().__init__(app, "渔场榜单", view)

    def build(self):
        self.modes = {}
        for key, title in (("catches", "渔获数量"), ("species", "鱼王榜")):
            button = ttk.Button(self.controls, text=title, command=partial(self.switch, key))
            button.pack(side="left", padx=(0, px(8)))
            self.modes[key] = button
        self.period = combo(self.controls, ("月榜", "周榜", "总榜"), self.change, 7)
        self.metric = combo(self.controls, ("按重量", "按长度"), self.change, 9)
        self.picker = combo(self.controls, ("全部鱼种",), self.choose, 16)
        self.prev = Action(self.footer, "上一页", lambda: self.go(self.page-1))
        self.next = Action(self.footer, "下一页", lambda: self.go(self.page+1))
        self.page_label = label(self.footer, size=13, color=palette.SUB)
        self.stamp = label(self.footer, size=13, color=palette.SUB)
        self.stamp.pack(side="left", pady=(px(8), 0))
        self.next.pack(side="right", pady=(px(8), 0))
        self.page_label.pack(side="right", padx=px(10), pady=(px(8), 0))
        self.prev.pack(side="right", pady=(px(8), 0))
        self.configure_mode()

    def configure_mode(self):
        kings = self.view != "catches"
        for key, button in self.modes.items():
            button.configure(style="Picked.TButton" if (key == "species") == kings else "TButton")
        self.periods = ("week", "all") if kings else ("month", "week", "all")
        self.period.configure(values=tuple(PERIODS[key] for key in self.periods))
        self.period.current(0)
        for field in (self.metric, self.picker):
            if kings:
                field.pack(side="left", padx=(0, px(10)))
            else:
                field.pack_forget()

    def switch(self, view):
        if view == self.view:
            return
        if view == "species" and self.view == "king":
            self.picker.current(0)
            self.choose()
            return
        self.view = view
        self.configure_mode()
        self.change()

    def change(self):
        self.album = self.fish = None
        if self.view != "catches":
            self.view = "species"
            self.picker.configure(values=("全部鱼种",))
            self.picker.current(0)
        self.go(1)

    def destroy(self):
        self.album = self.fish = None
        super().destroy()

    def refresh(self):
        self.go(self.page)

    def go(self, page):
        self.page = page
        self.page_label.configure(text="")
        self.stamp.configure(text="")
        self.prev.state(["disabled"])
        self.next.state(["disabled"])
        if self.view == "species":
            self.picker.configure(state="disabled")
        self.fetch(period=self.periods[self.period.current()], metric=("weight", "length")[self.metric.current()],
                   fish=self.fish["code"] if self.fish else None, page=page)

    def loaded(self):
        if self.view == "species":
            self.album = self.data
            self.picker.configure(values=("全部鱼种", *(row["name"] for row in self.album["items"])), state="readonly")
            self.picker.current(0)
        self.draw()

    def choose(self):
        if not self.album:
            return
        index = self.picker.current()
        if index <= 0:
            if self.future:
                self.future.cancel()
                self.future = None
            self.view, self.fish, self.page, self.data = "species", None, 1, self.album
            self.refresh_button.state(["!disabled"])
            self.draw()
        else:
            self.fish = self.album["items"][index-1]
            self.view = "king"
            self.go(1)

    def drill(self, event):
        if event.num == 1 and not self.tree.identify_row(event.y):
            return
        if self.tree.selection():
            self.picker.current(int(self.tree.selection()[0])+1)
            self.choose()

    def place_name(self, record):
        if not record or not self.album:
            return "—"
        region = record["region"]
        spot = record["spot"]
        return self.album["regions"].get(region, region) + " · " + self.album["spots"].get((region, spot), spot)

    def draw(self):
        data, mode = self.data, self.view
        self.stamp.configure(text=f"{data['updated']} 更新    ·    北京时间")
        if mode == "species":
            self.prev.state(["disabled"])
            self.next.state(["disabled"])
            self.page_label.configure(text="")
            count = sum(row["champion"] is not None for row in data["items"])
            self.summary.configure(text=f"已有纪录 {count} / {len(data['items'])} 种    ·    双击鱼种或按回车查看完整排名")
            self.detail.configure(text="选择鱼种查看单尾纪录。")
            self.display([("fish", "鱼种", 112), ("region", "所属水域", 105), ("player", "榜首玩家", 155),
                          ("score", "最佳纪录", 101), ("joint", "榜首人数", 93), ("spot", "纪录钓点", 146)],
                         data["items"], self.champion_values, "当前暂无可查询的鱼种",
                         lambda tree, row: fish_icon(tree, row, scale=.86))
            self.tree.bind("<Double-1>", self.drill)
            self.tree.bind("<Return>", self.drill)
            return
        me = data["me"]
        rank = f"第 {me['rank']} 名" if me["rank"] else ("暂未上榜" if data["eligible"] else "不参与排名")
        name = self.fish["name"] if self.fish else "渔获数量"
        self.summary.configure(text=f"{name}    ·    我的成绩 {me['score']}    ·    {rank}    ·    共 {data['total']:,} 人上榜")
        self.prev.state(["!disabled" if self.page > 1 else "disabled"])
        self.next.state(["!disabled" if self.page < data["pages"] else "disabled"])
        self.page_label.configure(text=f"{self.page} / {data['pages']}")
        columns = [("rank", "名次", 70), ("player", "玩家", 154),
                   ("score", "渔获数量" if mode == "catches" else "最佳纪录", 105)]
        if mode == "king":
            columns.extend([("spot", "钓获地点", 161), ("time", "钓获时间（北京）", 166)])
        self.detail.configure(text="本周期尚无纪录。可切换周期或鱼种。")
        self.display(columns, data["items"], self.player_values, "暂无纪录",
                     lambda tree, row: ImageTk.PhotoImage(avatar_art(px(31), row["avatar"]), master=tree))

    def champion_values(self, row):
        top = row["champion"]
        fish = row["name"] + ("" if row["enabled"] else "（停用）")
        region = self.album["regions"].get(row["region"], row["region"])
        if not top:
            return fish, region, "暂无纪录", "—", "—", "—"
        tied = f"并列 {row['tied']} 人" if row["tied"] > 1 else "1 人"
        return fish, region, top["name"], top["score"], tied, self.place_name(top["record"])

    def player_values(self, row):
        cells = (row["rank"], ("我 · " if row["mine"] else "")+row["name"], row["score"])
        if self.view == "king":
            record = row["record"]
            cells += (self.place_name(record), record["at"] if record else "—")
        return cells

    def describe(self, row):
        if self.view == "catches":
            return f"{row['name']}    ·    第 {row['rank']} 名    ·    正式渔获 {row['score']}\n已出售的鱼仍计入，练习不计入。"
        player = row["champion"] if self.view == "species" else row
        if not player:
            return f"{row['name']}    ·    本周期暂无纪录。可双击查看个人排名。"
        tip = "并列榜首，列表展示最早钓获者。    " if row.get("tied", 0) > 1 else ""
        record = player["record"]
        if not record:
            return f"{tip}{player['name']}    ·    {player['score']}    ·    暂无单尾详情"
        return (f"{tip}{player['name']}    ·    体长 {record['length']}    ·    体重 {record['weight']}\n"
                f"{self.place_name(record)}    ·    {record['at']}（北京时间）")
