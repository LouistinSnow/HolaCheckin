"""农场与育种共用一份设置草稿。切换模式只更新面板，确认后才交给后台。"""

import tkinter as tk
from tkinter import ttk

from core import breeding
from core.farm import sale_scope
from core.manual import duration_text
from core.settings import CheckinError, FARM_MODES
from ui.dpi import font, px, work_area
from ui.theme import Action, label, palette, toggle_switch


FARM_HELP = {
    "off": "按成熟时间浇水、收菜。收完保留空地，不播种、不购种，也不处理订单。",
    "orders": "自动浇水、收菜，按订单缺口播种并交付。优先用库存种子，不足时购买可购种子。",
    "crop": "自动浇水、收菜，空地种指定作物。优先用库存种子，不足时购买可购种子。",
}
SALE_HELP = {
    "": "新收成留在仓库，不自动出售。",
    "off": "只出售自家托管新收获的可售果实。",
    "crop": "只出售指定作物的新收成，其他品种入库。",
    "orders": "先交付订单，再出售自家新收成中可售的余量。",
    "spare": "沿用原设置，仅出售补种的新收成。关闭再开启可出售交单后的全部新收成余量。",
}
BREED_HELP = {
    "collect": "任务到期后自动领取并归还原种。不开始新任务，不扣育种费。",
    "continuous": "到期自动领取，再培育所选品种。即使本轮没有新增种子，也会按预算继续。",
    "target": "可育种库存达到目标后停止付费，库存下降后恢复。已有任务到期仍会领取。",
}


def sale_description(config):
    scope = sale_scope(config)
    text = SALE_HELP[scope]
    if scope:
        text += "保留旧库存、邻居收成和订单、小馆预留。"
    elif config["mode"] == "orders":
        text += "仍会使用库存交付订单。"
    return text


def breeding_summary(options):
    if not options:
        return "育种托管已关闭"
    text = breeding.MODES[options["mode"]]
    if options["mode"] != "collect":
        text += " · " + (options.get("name") or options["crop"])
        if options["mode"] == "target":
            text += f" · 目标 {options['target']} 颗"
    return text


def hint(parent):
    return label(parent, size=13, color=palette.GREEN, bg=palette.SOFT, justify="left",
                 wraplength=px(302), padx=px(10), pady=px(8), width=1)


class BreedingSettings(tk.Frame):
    def __init__(self, parent, data, compact):
        super().__init__(parent, bg=palette.PAPER)
        self.columnconfigure(0, weight=1, minsize=px(326))
        self.original = options = data["config"].get("breeding") or {}
        self.room = room = data["snapshot"].get("breedingRoom") or {}
        self.seeds = data.get("seeds", [])
        self.version = data["snapshot"]["version"]
        self.enabled = tk.BooleanVar(self, bool(options.get("enabled")))
        self.keep = tk.BooleanVar(self, options.get("keepSeed", True))
        self.toggle = toggle_switch(self, self.enabled, "启用育种托管")
        self.toggle.grid(row=0, column=0, sticky="w", pady=(0, px(5)))
        self.mode_value = tk.StringVar(self)
        self.mode = ttk.Combobox(self, state="readonly", values=tuple(breeding.MODES.values()),
                                 textvariable=self.mode_value, font=font(self), width=26)
        self.mode.set(breeding.MODES[options.get("mode", "collect")])
        self.mode.grid(row=1, column=0, sticky="ew")
        self.note = hint(self)
        self.note.grid(row=2, column=0, sticky="ew", pady=px(8))
        self.paid = tk.Frame(self, bg=palette.PAPER)
        self.paid.grid(row=3, column=0, sticky="ew")
        self.paid.columnconfigure((0, 1), weight=1, uniform="field")
        self.job = room.get("job")
        self.names = {b["crop"]["code"]: b["crop"]["name"] for b in self.seeds
                      if b.get("id") and b.get("breeding") and not b["tutorial"] and int(b["quantity"]) > 0}
        if self.job:
            self.names[self.job["crop"]["code"]] = self.job["crop"]["name"]
        if options.get("crop"):
            self.names.setdefault(options["crop"], options.get("name") or options["crop"])
        self.crops = {f"{name} · {code}": code for code, name in self.names.items()}
        label(self.paid, "育种品种", 13, bold=True).grid(row=0, column=0, sticky="w")
        self.selection = tk.StringVar(self)
        self.picker = ttk.Combobox(self.paid, state="readonly", values=tuple(self.crops), font=font(self),
                                   textvariable=self.selection, width=26)
        self.picker.grid(row=1, column=0, columnspan=2, sticky="ew", pady=px(4))
        if self.crops:
            self.picker.set(next((k for k, v in self.crops.items() if v == options.get("crop")), next(iter(self.crops))))
        self.quote = label(self.paid, size=13, color=palette.SUB, wraplength=px(322), justify="left", width=1)
        self.quote.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, px(4)))
        self.fields, self.entries = {}, {}
        for i, (key, title, default) in enumerate((("feeLimit", "单次上限（果果）", ""),
                ("budget", "每日预算（果果）", 200), ("minBalance", "保留余额（果果）", 500),
                ("target", "目标库存（颗）", 20))):
            cell = self.fields[key] = tk.Frame(self.paid, bg=palette.PAPER)
            cell.grid(row=3 + i // 2, column=i % 2, sticky="ew", pady=px(1 if compact else 4),
                      padx=(px(6) if i % 2 else 0, 0 if i % 2 else px(6)))
            label(cell, title, 13, bold=True).pack(anchor="w", pady=(0, px(3)))
            entry = self.entries[key] = ttk.Entry(cell, width=10, font=font(self))
            entry.insert(0, str(options.get(key, default)))
            entry.pack(fill="x")
        toggle_switch(self.paid, self.keep, "为育种保留最后一颗原种").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(px(7), 0))
        self.detail = label(self, size=13, color=palette.SUB, wraplength=px(320), justify="left", width=1)
        self.detail.grid(row=4, column=0, sticky="ew", pady=(px(9), 0))
        if not room.get("unlocked"):
            self.enabled.set(False)
            self.toggle.configure(state="disabled")
        self.mode_value.trace_add("write", self.update_fields)
        self.enabled.trace_add("write", self.update_fields)
        self.update_quote()
        self.selection.trace_add("write", self.update_quote)
        self.update_fields()

    def mode_key(self):
        return next(k for k, v in breeding.MODES.items() if v == self.mode_value.get())

    def update_fields(self, *_):
        enabled, key = self.enabled.get(), self.mode_key()
        self.mode.configure(state="readonly" if enabled else "disabled")
        self.note.configure(text=BREED_HELP[key] if enabled else "关闭时不会自动领取或开始育种。已有任务会继续培育。")
        if enabled and key != "collect":
            self.paid.grid()
        else:
            self.paid.grid_remove()
        if key == "target":
            self.fields["target"].grid()
        else:
            self.fields["target"].grid_remove()
        text = "预算在北京时间零点重置。不购原种，不自动解锁。"
        if not self.room:
            text = "当前站点未提供育种室。"
        elif not self.room.get("unlocked"):
            text = "请先暂停全部托管，在育种室手动确认永久解锁费用。"
        elif self.job:
            text = f"开启后先领取{self.job['crop']['name']}。预算在北京时间零点重置。"
        self.detail.configure(text=text)

    def update_quote(self, *changes):
        code = self.crops.get(self.selection.get())
        rows = breeding.batches(self.seeds, code)
        seed = breeding.cheapest(rows, self.version)
        quote = seed["breeding"] if seed else None
        if not quote and self.job and self.job["crop"]["code"] == code:
            quote = self.job["quote"]
        text = "暂无可培育的种子，请在原种入库后再设置。"
        if quote:
            n = sum(int(b["quantity"]) for b in rows)
            source = "最低报价" if seed else "在育任务报价"
            text = (f"可用 {n} 颗  ·  {source} {quote['fee']} 果果\n"
                    f"耗时 {duration_text(quote['durationSeconds'])}  ·  成功率 {quote['successPercent']}%")
        elif code:
            text = "暂无有效报价，等待可育种批次入库或报价更新。"
        self.quote.configure(text=text)
        entry = self.entries["feeLimit"]
        if changes or not entry.get():
            entry.delete(0, "end")
            if quote:
                entry.insert(0, str(quote["fee"]))

    def value(self):
        if not self.enabled.get():
            return dict(self.original, enabled=False) if self.original else {}
        key = self.mode_key()
        options = dict(enabled=True, mode=key)
        if key != "collect":
            code = self.crops.get(self.picker.get())
            if not code:
                raise CheckinError("请先选择有可用原种的育种品种。")
            options.update(crop=code, name=self.names[code], keepSeed=self.keep.get())
            for name, entry in self.entries.items():
                if name == "target" and key != "target":
                    continue
                raw = entry.get().strip()
                options[name] = int(raw) if raw.isdecimal() and len(raw) <= 16 else None
        breeding.validate(options, self.room)
        return options


class FarmSettings(tk.Toplevel):
    def __init__(self, panel, data):
        super().__init__(panel.root, bg=palette.PAPER)
        self.panel, self.data = panel, data
        self.title("果果农场 · 自动托管设置")
        self.transient(panel.root)
        self.bind("<Escape>", lambda _: self.destroy())
        self.resizable(False, False)
        compact = work_area(panel.root)[1] < px(650)
        margin = px(9 if compact else 18)
        body = ttk.Frame(self, padding=margin)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, minsize=px(326))
        body.rowconfigure(8, weight=1)
        cfg, snapshot = data["config"], data["snapshot"]
        self.crops = {f"{c['name']} · {c['code']}": c["code"] for c in snapshot["rules"]["crops"]
                      if c["enabled"] and int(c["requiredLevel"]) <= int(snapshot["level"])}
        self.choices = {key: tk.StringVar(self, next((k for k, v in self.crops.items() if v == cfg.get(key)), ""))
                        for key in ("crop", "spareCrop")}
        self.mode = tk.StringVar(self, FARM_MODES[cfg["mode"]])
        self.fill = tk.BooleanVar(self, bool(cfg.get("spareCrop")))
        self.feed, self.steal = tk.BooleanVar(self, cfg["feed"]), tk.BooleanVar(self, cfg["steal"])
        self.sales = {k: tk.BooleanVar(self, cfg.get("sellModes", {}).get(k, False)) for k in FARM_MODES}
        self.sales[cfg["mode"]].set(bool(sale_scope(cfg)))
        self.legacy_spare = sale_scope(cfg) == "spare"
        label(body, "种植模式", 15, bold=True).grid(row=0, column=0, sticky="w", pady=(0, px(7)))
        ttk.Combobox(body, textvariable=self.mode, values=tuple(FARM_MODES.values()), font=font(self),
                     state="readonly", width=26).grid(row=1, column=0, sticky="ew")
        self.note = hint(body)
        self.note.grid(row=2, column=0, sticky="ew", pady=px(8))
        self.toggle = toggle_switch(body, self.fill, "剩余空地自动种植")
        self.toggle.grid(row=3, column=0, sticky="w", pady=px(4))
        self.caption = label(body, size=13, bold=True)
        self.caption.grid(row=4, column=0, sticky="w", pady=px(4))
        self.picker = ttk.Combobox(body, values=tuple(self.crops), state="readonly", width=26, font=font(self))
        self.picker.grid(row=5, column=0, sticky="ew")
        self.sell = toggle_switch(body, self.sales[cfg["mode"]], "自动出售果实")
        self.sell.grid(row=6, column=0, sticky="w", pady=(px(13), px(6)))
        self.sale_note = label(body, size=13, color=palette.SUB, wraplength=px(320), justify="left", width=1)
        self.sale_note.grid(row=7, column=0, sticky="ew")
        extra = tk.Frame(body, bg=palette.PAPER)
        extra.grid(row=8, column=0, sticky="new", pady=(px(14), 0))
        ttk.Separator(extra).pack(fill="x", pady=(0, px(12)))
        toggle_switch(extra, self.feed, "自动喂狗").pack(side="left")
        toggle_switch(extra, self.steal, "邻居采摘").pack(side="right", padx=px(16))
        ttk.Separator(body, orient="vertical").grid(row=0, column=1, rowspan=9, sticky="ns", padx=px(20))
        self.breed = BreedingSettings(body, data, compact)
        self.breed.grid(row=0, column=2, rowspan=9, sticky="new")
        actions = tk.Frame(body, bg=palette.PAPER)
        actions.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(margin, 0))
        Action(actions, "保存并启用", self.confirm, True).pack(side="right")
        Action(actions, "取消", self.destroy).pack(side="right", padx=px(8))
        label(actions, "暂停全部可停止所有农场托管，保留设置。", 13, palette.SUB).pack(side="left")
        self.mode.trace_add("write", self.update_fields)
        self.fill.trace_add("write", self.change_fill)
        for var in self.sales.values():
            var.trace_add("write", self.change_sale)
        self.update_fields()
        self.grab_set()

    def selected_mode(self):
        return next(k for k, v in FARM_MODES.items() if v == self.mode.get())

    def change_fill(self, *_):
        if self.legacy_spare and not self.fill.get():
            self.sales["orders"].set(False)
        self.update_fields()

    def change_sale(self, *_):
        if self.selected_mode() == "orders":
            self.legacy_spare = False
        self.update_fields()

    def sale_config(self):
        mode = self.selected_mode()
        if mode == "orders" and self.legacy_spare:
            return dict(mode=mode, spareCrop=self.data["config"]["spareCrop"])
        return dict(mode=mode, sell=self.sales[mode].get())

    def update_fields(self, *_):
        mode = self.selected_mode()
        orders = mode == "orders"
        spare = orders and self.fill.get()
        self.note.configure(text=FARM_HELP[mode] + ("为下一批三单预留空地，多余地块再补种。" if spare else ""))
        self.sell.configure(variable=self.sales[mode])
        self.sale_note.configure(text=sale_description(self.sale_config()))
        if orders:
            self.toggle.grid()
        else:
            self.toggle.grid_remove()
        if mode == "crop" or spare:
            self.caption.configure(text="空地种植作物" if spare else "指定作物")
            self.picker.configure(textvariable=self.choices["spareCrop" if spare else "crop"])
            self.caption.grid()
            self.picker.grid()
        else:
            self.caption.grid_remove()
            self.picker.grid_remove()

    def confirm(self):
        mode = self.selected_mode()
        spare = mode == "orders" and self.fill.get()
        selected = self.crops.get(self.choices["spareCrop" if spare else "crop"].get(), "")
        if (mode == "crop" or spare) and not selected:
            self.panel.app.dialog.showinfo("种植设置", "请选择已解锁的作物。", parent=self)
            return
        try:
            options = self.breed.value()
        except CheckinError as exc:
            self.panel.app.dialog.showinfo("育种设置", str(exc), parent=self)
            return
        config = self.sale_config()
        config.update(crop=selected if mode == "crop" else "", spareCrop=selected if spare else "",
                      sellModes={k: v.get() and not (k == "orders" and self.legacy_spare)
                                 for k, v in self.sales.items()},
                      feed=self.feed.get(), steal=self.steal.get(), breeding=options)
        if self.panel.save_config(config, self):
            self.destroy()
