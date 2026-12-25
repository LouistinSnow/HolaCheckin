"""农场留地和巡查详情。窗口只消费本机已经取得的数据。"""

from datetime import datetime
from functools import partial
from math import ceil
from time import time
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk

from core.farm import farm_time, load_farm_settings
from core.farm_journal import day_of, journal_data, timeline
from core.settings import BEIJING
from ui.atlas_art import CROPS, thumbnail
from ui.dpi import font, on_scale, px, work_area
from ui.notices import show_details
from ui.theme import Action, label, palette, table


def stamp(value):
    return datetime.fromtimestamp(value, BEIJING).strftime("%m-%d %H:%M:%S") if value else "—"


def interval(seconds):
    h, rest = divmod(max(0, ceil(seconds)), 3600)
    return f"{h:02d}:{rest // 60:02d}:{rest % 60:02d}"


def crop_icons(tree, groups):
    """一行订单可含多种作物。按站点编号逐个显示，适应 DPI 和不同表格的宽度。"""
    count = min(3, max(map(len, groups), default=0))
    if not count:
        return
    tree.configure(show="tree headings")

    def paint():
        size = px(35 if count == 1 else 30)
        tree.column("#0", width=size*count+px(26), stretch=False)
        tree.photos = {}
        for key, codes in zip(tree.get_children(), groups):
            image = Image.new("RGBA", (size*count, size))
            for index, code in enumerate(codes[:count]):
                image.paste(thumbnail(CROPS.get(code), size, size), (size*index, 0))
            tree.photos[key] = ImageTk.PhotoImage(image, master=tree)
            tree.item(key, image=tree.photos[key])

    on_scale(tree.master, paint)


def allocation_text(plan, compact=False):
    if not plan.get("ready", True):
        return "订单板待更新，暂停补种"
    if plan["missing"]:
        return f"当前订单仍缺 {sum(plan['missing'].values())} 个，优先满足已接订单"
    parts = [f"三单需 {plan['expected']}", f"在种抵扣 {plan['growing']}", f"预留 {plan['reserved']}",
             f"可补种 {len(plan['slots'])}"]
    if not compact:
        parts.insert(2, f"空地 {plan['free']}")
    return "   ·   ".join(parts) + " 块"


class DetailWindow(tk.Toplevel):
    def __init__(self, root, name):
        super().__init__(root, bg=palette.PAPER)
        self.title("Hola · " + name)
        self.transient(root)
        self.bind("<Escape>", lambda _: self.destroy())
        w, h = work_area(root)
        w, h = min(px(968), w-px(24)), min(px(626), h-px(54))
        self.geometry(f"{w}x{h}")
        self.minsize(min(px(810), w), min(px(476), h))
        self.body = tk.Frame(self, bg=palette.PAPER)
        self.body.pack(fill="both", expand=True, padx=px(20), pady=px(16))
        self.heading = tk.Frame(self.body, bg=palette.PAPER)
        self.heading.pack(fill="x")
        label(self.heading, name, 22, palette.INK, True).pack(side="left")
        self.summary = label(self.body, size=14, bold=True, color=palette.GREEN, justify="left")
        self.summary.pack(fill="x", pady=(px(8), px(13)))
        self.note = label(self.body, size=13, color=palette.SUB, bg=palette.BG, justify="left",
                          padx=px(12), pady=px(10), wraplength=px(740))
        self.note.pack(side="bottom", fill="x", pady=(px(10), 0))
        self.note.bind("<Configure>", lambda e: self.note.configure(wraplength=max(1, e.width-px(28))))
        self.content = tk.Frame(self.body, bg=palette.PAPER)
        self.content.pack(fill="both", expand=True)

    def fill(self, columns, values, empty=""):
        self.tree = table(self.content, columns)
        for i, cells in enumerate(values):
            self.tree.insert("", "end", iid=str(i), values=cells, tags=("stripe",) if i%2 else ())
        if empty and not self.tree.get_children():
            label(self.tree, empty, 15, palette.SUB).place(relx=.5, rely=.55, anchor="center")


class OrderDetails(DetailWindow):
    def __init__(self, root, plan, config):
        super().__init__(root, "订单留地明细")
        self.summary.configure(text=allocation_text(plan))
        rows = plan["rows"]
        sizes = " + ".join(map(str, plan.get("sizes", []))) or str(plan["expected"])
        text = f"下一批三单按规则估算用地 {sizes} = {plan['expected']} 块。已接订单先扣共享库存，再分配在田净产量。"
        if config["mode"] != "orders" or not config.get("spareCrop"):
            text += " 当前未启用订单补种，结果仅供参考。"
        self.note.configure(text=text + "\n“品种需求”是该作物扣库存后的总需求，同品种多行请勿相加。补种季次可供交单，不抵扣下批留地。")
        self.fill([("slot", "地块", 65), ("crop", "作物", 95), ("need", "品种需求", 84),
                   ("net", "预计净产", 83), ("used", "本地块抵扣量", 111), ("end", "预计成熟（北京）", 154),
                   ("reason", "留地判断", 175)],
                  [(f"{p['slot']} 号", p["name"], p["need"] if p["code"] else "—",
                    p["net"] if p["net"] is not None else "—", p["used"] or "—", stamp(farm_time(p["mature"])),
                    p["reason"]) for p in rows], "暂无地块")
        crop_icons(self.tree, [[p["code"]] for p in rows])


class PatrolDetails(DetailWindow):
    def __init__(self, farm):
        super().__init__(farm.root, "巡查详情")
        self.farm, self.account = farm, farm.data["account"]
        self.mode, self.cursor, self.trail, self.timer = "schedule", None, [], None
        self.tabs = {}
        self.scope = 0
        Action(self.heading, "刷新本机记录", self.reload).pack(side="right")
        self.clock = label(self.heading, size=15, color=palette.GREEN, bold=True)
        self.clock.pack(side="right", padx=px(16))
        nav = tk.Frame(self.body, bg=palette.PAPER)
        nav.pack(before=self.content, fill="x", pady=(0, px(12)))
        for key, name in (("schedule", "调度时间轴"), ("runs", "七日巡查"), ("stats", "今日统计")):
            btn = ttk.Button(nav, text=name, command=partial(self.switch, key))
            btn.pack(side="left", padx=(0, px(6)))
            self.tabs[key] = btn
        Action(nav, "托管状态全文", self.status).pack(side="right")
        self.reload()
        self.tick()

    def reload(self):
        data = self.farm.data
        if not data or data["account"] != self.account:
            self.destroy()
            return
        self.local = journal_data(self.account, before=self.cursor)
        try:
            settings = load_farm_settings()
            self.schedule_state = settings["accounts"].get(self.account, data)
            self.active = settings["active"] == self.account if self.account in settings["accounts"] else data["active"]
        except (OSError, KeyError, ValueError):
            self.schedule_state, self.active = data, data["active"]
            self.local["error"] = "无法读取最新托管设置，暂用上次快照。"
        self.draw()

    def tick(self):
        now = time()
        if day_of(now) != self.local["day"]:
            self.reload()
        due = self.schedule_state.get("nextRun", 0) if self.active else 0
        text = ("距下次检查 " + interval(due-now) if due > now else
                "检查已逾期" if due and now > due+90 else "等待执行" if self.active else "托管已暂停")
        self.clock.configure(text=text)
        self.timer = self.after(1000, self.tick)

    def destroy(self):
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None
        super().destroy()

    def switch(self, mode):
        self.mode = mode
        self.draw()

    def draw(self):
        for child in self.content.winfo_children():
            child.destroy()
        for key, btn in self.tabs.items():
            btn.configure(style="Picked.TButton" if key == self.mode else "TButton")
        {"schedule": self.schedule, "runs": self.runs, "stats": self.stats}[self.mode]()
        if self.local["error"]:
            self.note.configure(text=self.local["error"])

    def status(self):
        s, c = self.schedule_state, self.schedule_state.get("config", {})
        lines = [("自动托管中" if self.active else "托管已暂停") + "   ·   " + self.farm.mode_title()
                 + ("   ·   自动喂狗" if c.get("feed") else "") + ("   ·   邻居采摘" if c.get("steal") else ""),
                 "上次检查  " + stamp(s.get("lastRun"))]
        if self.active:
            lines += ["预计最早成熟  " + stamp(s.get("maturesAt")), "下次检查  " + stamp(s.get("nextRun")),
                      "触发原因  " + s.get("nextReason", "—")]
            if s.get("nextRun") and time() > s["nextRun"] + 90:
                lines.append("已逾期。可点「立即检查」，或重新保存托管设置以更新 Windows 任务。")
        if s.get("lastProbe") and s.get("lastProbe") == s.get("lastRun"):
            lines.append("上次仅复查了成熟时间，下方为最近一轮完整记录。")
        show_details(self, "托管状态", "\n".join([*lines, "", s.get("status") or "暂无记录"]))

    def schedule(self):
        events = timeline(self.schedule_state, self.local["fields"], time()) if self.active else []
        self.summary.configure(text=self.farm.mode_title() + "   ·   上次检查 " + stamp(self.schedule_state.get("lastRun"))
                               + "   ·   北京时间")
        self.fill([("at", "计划时间", 168), ("type", "事项", 166), ("why", "地块与触发原因", 461)],
                  [(stamp(at), kind, why) for at, kind, why in events],
                  "当前没有待执行的农场任务" if not self.active else "等待后台登记下一次任务")
        if events:
            self.tree.tag_configure("next", background=palette.MINT, foreground=palette.GREEN)
            self.tree.item("0", tags=("next",))
        self.note.configure(text="下一次执行以本机任务计划为准，后续时刻会随浇水、育种、保护期和额度调整。到点后会重新核对采摘资格。"
                            "\n本窗口只读取本机数据，刷新和倒计时不会查询站点。")

    def runs(self):
        rows = self.local["rounds"]
        self.summary.configure(text="最近 7 天   ·   每轮保留自家和实际访问的邻居地块   ·   北京时间")
        bar = tk.Frame(self.content, bg=palette.PAPER)
        bar.pack(fill="x", pady=(0, px(10)))
        self.picker = ttk.Combobox(bar, state="readonly", width=29, font=font(self),
                                   values=[stamp(r["at"]) + "   " + r["kind"] +
                                           (" · 黄金收获" if "黄金收获" in r["status"] else "") for r in rows])
        self.picker.pack(side="left", padx=(0, px(8)))
        self.filter = ttk.Combobox(bar, state="readonly", width=10, font=font(self),
                                   values=("全部地块", "仅自家", "仅邻居"))
        self.filter.pack(side="left")
        self.filter.current(self.scope)
        for widget in (self.picker, self.filter):
            widget.bind("<<ComboboxSelected>>", self.select_run)
        for name, command, enabled in (("更早", self.older, self.local["more"]), ("较新", self.newer, self.trail),
                                       ("本轮全文", self.full_round, rows)):
            btn = Action(bar, name, command)
            btn.pack(side="right", padx=px(3))
            if not enabled:
                btn.state(["disabled"])
        if rows:
            self.picker.current(0)
        self.select_run()

    def older(self):
        self.trail.append(self.cursor)
        self.cursor = self.local["rounds"][-1]["id"]
        self.reload()

    def newer(self):
        self.cursor = self.trail.pop()
        self.reload()

    def full_round(self):
        selected = self.local["rounds"][self.picker.current()]
        plan = selected["plan"]
        text = selected["status"] or "本轮没有交易。"
        if plan:
            text += "\n\n" + allocation_text(plan)
            text += "".join(f"\n{r['slot']} 号地  {r['name']}   ·   {r['reason']}" for r in plan["rows"])
        show_details(self, "本轮巡查记录", text)

    def select_run(self, event=None):
        for child in self.content.winfo_children()[1:]:
            child.destroy()
        self.scope = self.filter.current()
        record = self.local["rounds"][self.picker.current()] if self.local["rounds"] else None
        rows = [p for p in record["rows"] if not self.scope or p["own"] == (self.scope == 1)] if record else []
        self.fill([("owner", "农场与地块", 143), ("crop", "作物", 89), ("old", "上次预计成熟", 139),
                   ("latest", "本轮成熟时间", 139), ("advance", "还可提前", 91), ("state", "结果或跳过原因", 196)],
                  [(f"{p['owner']} · {p['slot']} 号", p["name"], stamp(p.get("previous")), stamp(p["mature"]),
                    interval(p["advance"]), ("已换季 · " if p.get("changed") else "") + p["reason"]) for p in rows],
                  "这轮没有符合条件的地块" if record else "暂无本机记录，完成首次托管检查后会显示在这里")
        if not record:
            self.note.configure(text="历史从 v1.5.9 首次巡查起记录。暂停托管后仍可查看本机记录。")
            return
        info = f"本轮查询 {record['reads']} 次 · 提交 {record['writes']} 次"
        golden = next((line for line in record["status"].splitlines() if line.startswith("黄金收获")), "")
        if golden:
            info += "    " + golden
        breed = next((line for line in record["status"].splitlines() if "育种" in line), "")
        if breed:
            info += "    " + breed[:70]
        if not rows:
            self.note.configure(text=info + "    " + record["status"][:160])
            return
        def select(_=None):
            if not self.tree.selection():
                return
            p = rows[int(self.tree.selection()[0])]
            checks = "、".join(map(stamp, p["checks"])) or "无"
            self.note.configure(text=f"{info}    ·    {p['owner']} {p['slot']} 号地    ·    {p['reason']}\n"
                                f"复查 {checks}    ·    保护结束 {stamp(p['protected'])}    ·    "
                                f"预计可处理 {stamp(p['available'])}")
        self.tree.bind("<<TreeviewSelect>>", select)
        self.tree.selection_set("0")
        select()

    def stats(self):
        s = self.local["stats"]
        cash = s["出售收入"] + s["订单货款"] + s["订单加奖"] - s["购种支出"]
        rate = f"{s['新增种子'] / s['育种领取']:.1%}" if s["育种领取"] else "—"
        self.summary.configure(text=f"{self.local['day']}   ·   今日巡查 {s['巡查']} 轮   ·   "
                               f"种植与订单收支 {cash:+,} 果果   ·   农场请求 {s['GET'] + s['POST']:,} 次")
        self.fill([("kind", "统计项", 144), ("first", "数量", 206), ("second", "金额或状态", 230),
                   ("third", "补充", 205)], [
            ("收获与出售", f"收获 {s['收获']:,} 个", f"出售收入 {s['出售收入']:,} 果果", f"售出 {s['售出']:,} 个"),
            ("订单交付", f"交付 {s['交付']} 单", f"货款 {s['订单货款']:,} 果果", f"加奖 {s['订单加奖']:,} 果果"),
            ("种子", f"奖励 {s['奖励种子']} 次", f"购种支出 {s['购种支出']:,} 果果", "奖励不折现"),
            ("育种室", f"开始 {s['开始育种']} 次，领取 {s['育种领取']} 次",
             f"育种支出 {s['育种支出']:,} 果果", f"新增 {s['新增种子']} 颗，成功率 {rate}"),
            ("邻居采摘", f"成功 {s['采摘成功']} 次，共 {s['采摘数量']} 个",
             f"拦截 {s['拦截']} 次", f"其他失败 {s['采摘失败']} 次"),
            ("巡查所见", f"保护中 {s['保护中']} 块", f"已被摘 {s['已被摘']} 块", f"本季已尝试 {s['已尝试']} 块"),
            ("农场接口", f"查询 {s['GET']:,} 次", f"提交 {s['POST']:,} 次", "含手动浏览和重试"),
        ])
        self.note.configure(text="按北京时间统计本机托管回执，操作编号去重。收支为出售收入、订单货款和加奖减购种支出，"
                            "育种支出单列，不含手动交易、喂狗和罚款。\n育种成功率按今日领取计算。巡查所见按地块和季次分项去重，各项可重叠。")
