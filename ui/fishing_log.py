"""渔场右侧的鱼篓、钓点、图鉴和垂钓记录。"""

from collections import Counter
from datetime import datetime
import tkinter as tk
from tkinter import ttk

from core.angling import fish_spots, timestamp
from core.api import page_info
from core.fishing import can_lock_catch, sale_offer
from core.fishing_plans import hours, open_state, rarities, spot_options
from core.settings import BEIJING
from ui.dpi import font, on_scale, px
from ui.fishing_art import fish_icon
from ui.notices import fit, show_details
from ui.theme import Action, label, row_hover, palette


def countdown(seconds):
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    return (f"{days}天 " if days else "") + f"{rest // 3600:02d}:{rest // 60 % 60:02d}:{rest % 60:02d}"


def stamp(value):
    return datetime.fromtimestamp(timestamp(value), BEIJING).strftime("%Y-%m-%d  %H:%M:%S")


class FishingLog:
    HEADINGS = {
        "inventory": ("鱼种", "稀有度 / 重量", "估值", "状态", "操作"),
        "spots": ("钓点 / 水域", "开放时间", "当前状态", "距切换"),
        "collection": ("鱼种", "稀有度", "基础售价", "累计入篓"),
        "history": ("渔获 / 结果", "垂钓时间", "类型", "钓点"),
    }

    def make_log(self, box):
        box.columnconfigure(0, weight=1)
        box.rowconfigure(2, weight=1)
        head = tk.Frame(box, bg=palette.PAPER)
        head.grid(row=0, column=0, sticky="ew")
        self.tabs = {}
        for key, title in (("inventory", "我的鱼篓"), ("spots", "钓点开放"),
                           ("collection", "鱼类图鉴"), ("history", "垂钓记录")):
            button = self.app.button(head, title, lambda k=key: self.refresh(k, 1))
            button.configure(border_width=0, width=80)
            button.pack(side="left", padx=(0, 3))
            self.tabs[key] = button
        self.boards_button = Action(head, "渔场榜单", lambda: self.app.open_guide("catches"), width=80)
        self.boards_button.pack(side="left", padx=(0, 3))
        self.reload = self.app.button(head, "刷新", self.refresh)
        self.reload.pack(side="right")

        tools = tk.Frame(box, bg=palette.PAPER)
        tools.grid(row=1, column=0, sticky="ew", pady=px(9))
        self.summary = label(tools, size=13, color=palette.SUB, width=1)
        self.inventory_filter = self.filter_box(tools, 11)
        self.filters = tk.Frame(tools, bg=palette.PAPER)
        self.filters.columnconfigure((0, 1, 2, 3), weight=1, uniform="filter")
        self.search = tk.StringVar(box)
        self.search_entry = ttk.Entry(self.filters, textvariable=self.search, font=font(box, 13), width=1)
        self.placeholder = label(self.search_entry, "搜索鱼名", 13, palette.SUB)
        self.placeholder.bind("<Button-1>", lambda _: self.search_entry.focus_set())
        self.search_entry.bind("<FocusIn>", lambda _: self.placeholder.place_forget())
        self.search_entry.bind("<FocusOut>", self.search_prompt)
        self.search_entry.bind("<Escape>", self.clear_search)
        self.search.trace_add("write", self.search_changed)
        self.place_filter = self.filter_box(self.filters)
        self.rarity_filter = self.filter_box(self.filters)
        self.found_filter = self.filter_box(self.filters)
        self.found_filter.configure(values=("全部状态", "已发现", "未发现"))
        self.found_filter.current(0)
        for index, control in enumerate((self.search_entry, self.place_filter, self.rarity_filter, self.found_filter)):
            control.grid(row=0, column=index, sticky="ew", padx=(px(6) if index else 0, 0))

        table = tk.Frame(box, bg=palette.PAPER)
        table.grid(row=2, column=0, sticky="nsew")
        self.lock_buttons = {}
        self.tree = ttk.Treeview(table, columns=("info", "value", "state", "lock"), height=1, style="Fish.Treeview",
                                 selectmode="browse")
        self.tree.tag_configure("kept", foreground=palette.GREEN)
        self.tree.tag_configure("dim", foreground=palette.SUB)
        self.tree.tag_configure("stripe", background=palette.STRIPE)
        self.tree.tag_configure("marked", background=palette.MINT, foreground=palette.GREEN)
        row_hover(self.tree)
        scroll = ttk.Scrollbar(table, command=self.tree.yview)

        def scrolled(first, last):
            scroll.set(first, last)
            self.place_lock_buttons()

        self.tree.configure(yscrollcommand=scrolled)
        for event in ("<Configure>", "<Map>", "<ButtonRelease-1>"):
            self.tree.bind(event, self.place_lock_buttons, add="+")
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self.row_info)
        self.tree.bind("<Return>", self.row_info)
        self.tree.bind("<Button-1>", self.click_catch)
        self.tree.bind("<space>", self.click_catch)
        self.empty = label(self.tree, "鱼篓还空着", 14, palette.SUB)
        self.empty.configure(anchor="center")

        footer = tk.Frame(box, bg=palette.PAPER)
        footer.grid(row=3, column=0, sticky="ew", pady=(px(9), 0))
        self.page_label = label(footer, size=13, color=palette.SUB)
        self.next = self.app.button(footer, "下页", lambda: self.refresh(page=self.page + 1))
        self.prev = self.app.button(footer, "上页", lambda: self.refresh(page=self.page - 1))
        self.all_button = self.app.button(footer, "全选本页", self.toggle_all)
        self.sale_button = self.app.button(footer, "出售所选", self.sell_selected, True)
        self.share_button = self.app.button(footer, "分享渔获", self.share_catch)
        self.hint = label(footer, size=13, color=palette.SUB, width=1)
        self.spot_button = self.app.button(footer, "添加计划", self.plan_at_spot)
        self.progress = ttk.Progressbar(footer, mode="determinate", style="Guide.Horizontal.TProgressbar")
        self.checked_fish = set()
        self.log_rows = {}
        self.spot_choices = []
        self.icons = {}

        def scale():
            style = ttk.Style(box)
            style.configure("Fish.Treeview", rowheight=px(51), indent=0)
            style.configure("Guide.Horizontal.TProgressbar", background=palette.GREEN, troughcolor=palette.BG,
                            borderwidth=0, thickness=px(7), lightcolor=palette.GREEN, darkcolor=palette.GREEN)
            self.progress.configure(length=px(104))
            if getattr(self, "data", None):
                self.draw_log()

        on_scale(self.tree, scale)

    def filter_box(self, parent, width=1):
        combo = ttk.Combobox(parent, width=width, font=font(parent, 13), state="readonly")
        combo.bind("<<ComboboxSelected>>", self.refilter)
        return combo

    def clear_search(self, event=None):
        self.search.set("")

    def search_prompt(self, event=None):
        if self.search.get():
            self.placeholder.place_forget()
        elif str(self.root.tk.call("focus")) != str(self.search_entry):
            self.placeholder.place(x=px(6), rely=.5, anchor="w")

    def search_changed(self, *_):
        if self.section == "collection" and self.data:
            self.refilter()

    def refilter(self, event=None):
        self.checked_fish.clear()
        self.draw_log()
        self.tree.yview_moveto(0)

    def log_controls(self, home):
        def choices(combo, values):
            old = combo.get()
            combo.configure(values=values)
            combo.current(values.index(old) if old in values else 0)

        section = self.section
        for widget in (self.summary, self.inventory_filter, self.filters, self.page_label, self.prev, self.next,
                       self.all_button, self.sale_button, self.share_button, self.hint, self.spot_button, self.progress):
            widget.pack_forget()
        if section in ("history", "inventory"):
            self.next.pack(side="right")
            self.page_label.pack(side="right", padx=px(8))
            self.prev.pack(side="right")
            self.share_button.pack(side="left", padx=(0, px(5)))
        if section == "inventory":
            choices(self.inventory_filter, ["全部稀有度", *rarities(home)] if home else ["全部稀有度"])
            self.inventory_filter.pack(side="right")
            self.all_button.pack(side="left")
            self.sale_button.pack(side="left", padx=px(7))
        if section == "collection":
            self.spot_choices = list(spot_options(home).values())
            choices(self.place_filter, ["全部钓点"] + [
                f"{s['name']} · {a['region']['name']}" for a, s, _ in self.spot_choices])
            choices(self.rarity_filter, ["全部稀有度"] + rarities(home))
            self.filters.pack(fill="x")
            self.search_prompt()
            self.progress.pack(side="right")
        else:
            self.summary.pack(side="left", fill="x", expand=True)
        if section == "spots":
            self.spot_button.pack(side="right")
            self.hint.configure(text="双击查看完整时段和鱼种，暂停后可添加计划" if self.data["active"]
                                else "选中钓点可添加计划，双击查看完整时段和鱼种")
        if section != "inventory":
            self.hint.pack(side="left", fill="x", expand=True)

    def matches_fish(self, item):
        fish = item["fish"]
        if self.section == "inventory":
            return self.inventory_filter.current() <= 0 or fish.get("rarity") == self.inventory_filter.get()
        if self.search.get().strip().casefold() not in fish["name"].casefold():
            return False
        if self.rarity_filter.current() > 0 and fish.get("rarity") != self.rarity_filter.get():
            return False
        if self.found_filter.current() > 0 and (self.found_filter.current() == 1) != (int(item["count"]) > 0):
            return False
        if self.place_filter.current() > 0:
            area, spot, _ = self.spot_choices[self.place_filter.current() - 1]
            region = area["region"]
            if region["code"] != fish["region"] or spot not in fish_spots(region, fish["code"]):
                return False
        return True

    def draw_log(self):
        section = self.section
        position = self.tree.yview()[0]
        for button in self.lock_buttons.values():
            button.destroy()
        self.lock_buttons.clear()
        for key, button in self.tabs.items():
            button.configure(fg_color=palette.MINT if key == section else palette.PAPER, text_color=palette.GREEN if key == section else palette.SUB)
        widths = {"spots": (115, 168, 84, 88), "inventory": (164, 118, 78, 65, 65)}.get(section, (158, 119, 83, 86))
        columns = ("info", "value", "state", "lock")[:len(widths) - 1]
        self.tree.configure(displaycolumns=columns)
        for col, title, width in zip(("#0", *columns), self.HEADINGS[section], widths):
            self.tree.heading(col, text=title, anchor="center" if col == "lock" else "w")
            self.tree.column(col, width=px(width), minwidth=px(50), stretch=True)
        self.tree.delete(*self.tree.get_children())
        self.log_rows, self.icons = {}, {}
        from core.bistro_store import inventory_plan
        self.bistro_items = inventory_plan("鱼篓")[0] if section == "inventory" else {}
        data = self.data["page"] if self.data else {}
        home = self.data["snapshot"] if self.data else None
        self.log_controls(home)
        items = data.get("items", [])
        self.page, self.pages, total = page_info(data, 24 if section == "inventory" else 20, self.page)
        self.page_label.configure(text=f"{self.page} / {self.pages}")
        if not home:
            self.summary.configure(text="连接渔场可查看渔获和钓点")
        elif section == "spots":
            self.log_rows = {str(i): row for i, row in enumerate(spot_options(home).values())}
            self.draw_spots()
        else:
            if section == "inventory":
                self.summary.configure(text=f"共 {total} 尾   ·   可售 {data['sellableCount']} 尾   ·   "
                                            f"估值 {int(data['sellableValue']):,} 果果")
            elif section == "history":
                self.summary.configure(text=f"共 {total} 竿   ·   包含正式垂钓与免费练习")
                self.hint.configure(text="双击查看垂钓详情")
            spots = {(a["region"]["code"], s["code"]): s["name"]
                     for a in home["regions"] for s in a["region"]["spots"]}
            for i, item in enumerate(items):
                if section != "history" and not self.matches_fish(item):
                    continue
                key = str(i)
                self.log_rows[key] = item
                tags = ["stripe"] if len(self.log_rows) % 2 == 0 else []
                if section == "inventory":
                    if can_lock_catch(item):
                        locked = item["locked"]
                        button = Action(self.tree, "解锁" if locked else "锁定", lambda c=item: self.toggle_lock(c),
                                        primary=locked, width=54)
                        button.configure(height=29, corner_radius=11, border_width=0, text_color=palette.GREEN,
                                         fg_color=palette.MINT if locked else palette.NEUTRAL,
                                         hover_color=palette.MINT_HOVER)
                        button.bind("<MouseWheel>", lambda e: self.tree.yview_scroll(-int(e.delta / 120) * 3, "units"))
                        self.lock_buttons[key] = button
                    self.draw_catch(key)
                    continue
                if section == "collection":
                    fish = item["fish"]
                    count = int(item["count"])
                    values = (fish.get("rarity", "—"), f"{fish['basePrice']} 果果" if "basePrice" in fish else "—",
                              f"{count} 尾" if count else "未发现")
                    tags.append("kept" if count else "dim")
                else:
                    fish = (item.get("catch") or {}).get("fish")
                    when = datetime.fromtimestamp(timestamp(item["createdUtc"]), BEIJING)
                    values = (when.strftime("%m-%d  %H:%M"), "练习" if item["practice"] else "正式",
                              spots.get((item["region"], item["spot"]), item["spot"]))
                    if not fish:
                        tags.append("dim")
                title = fish["name"] if fish else item["message"] or item["status"]
                icon = self.icon(fish) if fish else ""
                self.tree.insert("", "end", iid=key, text="  " + title, image=icon, values=values, tags=tags)
            if section == "collection":
                count = int(data["discovered"])
                self.progress.configure(maximum=max(1, len(items)), value=count)
                matches = f"筛选出 {len(self.log_rows)} 种" if len(self.log_rows) != len(items) else "双击查看详情"
                self.hint.configure(text=f"已发现 {count} / {len(items)} 种   ·   累计 {data['totalCaught']} 尾   ·   {matches}")
        if self.log_rows:
            self.empty.place_forget()
        else:
            empty = {"inventory": "本页没有符合条件的渔获" if items else "鱼篓还空着",
                     "history": "暂无垂钓记录", "spots": "暂无钓点", "collection": "没有符合条件的鱼种"}
            self.empty.configure(text=empty[section] if home else "连接渔场后，渔获会显示在这里")
            self.empty.place(relx=.5, rely=.56, anchor="center")
        if section == "inventory":
            self.tree.yview_moveto(position)
            self.place_lock_buttons()
        self.update_sales()

    def icon(self, fish, checked=None):
        key = fish["code"], checked
        if key not in self.icons:
            self.icons[key] = fish_icon(self.tree, fish, checked)
        return self.icons[key]

    def draw_catch(self, key):
        item = self.log_rows[key]
        fish = item["fish"]
        selectable = bool(sale_offer(item))
        checked = selectable and item["id"] in self.checked_fish
        state = "已选中" if checked else "可出售" if selectable else "已锁定" if item.get("locked") else "不可售"
        if fish.get("code") in self.bistro_items:
            state += " · 小馆"
        values = (f"{fish.get('rarity') or '未知'}  ·  {item['weightGrams']} g", f"{item['price']} 果果", state)
        tags = ["marked"] if checked else ["stripe"] if int(key) % 2 else []
        if key in self.lock_buttons:
            self.lock_buttons[key].configure(bg_color=palette.MINT if checked else palette.STRIPE if tags else palette.PAPER)
        if not selectable:
            tags.append("dim")
        icon = self.icon(fish, checked if selectable else None)
        if self.tree.exists(key):
            self.tree.item(key, image=icon, values=values, tags=tags)
        else:
            self.tree.insert("", "end", iid=key, text="  " + fish["name"], image=icon, values=values, tags=tags)

    def place_lock_buttons(self, event=None):
        """操作按钮随对应行滚动，筛选后仍使用原始渔获编号。"""
        if event is not None:
            # 窗口缩放时，Treeview 要在 Configure 回调结束后才会重新分配列宽。
            self.tree.after_idle(self.place_lock_buttons)
            return
        bottom = self.tree.winfo_height()
        for key, button in self.lock_buttons.items():
            bounds = self.tree.bbox(key, "lock")
            # Treeview 可能返回末尾未绘制的半行坐标。
            if not bounds or bounds[1] + bounds[3] > bottom:
                button.place_forget()
                continue
            x, y, width, height = bounds
            size = min(px(54), width - px(6))
            # bbox 已按当前显示器换算，直接按 Treeview 的像素定位。
            tk.Place.place_configure(button, x=x + (width - size) // 2, y=y + (height - px(29)) // 2,
                                     width=size, height=px(29))

    def toggle_lock(self, catch):
        if self.can_manage_inventory() and can_lock_catch(catch):
            self.app.invoke("fishing-lock", account=self.data["account"], page=self.page,
                            catch_id=catch["id"], locked=not catch["locked"])

    def apply_lock(self, catch_id, locked):
        """收到确认后立即更新本页。若后续刷新失败，已锁定的鱼也不会留在出售选择内。"""
        page = self.data["page"]
        for item in page["items"]:
            if item.get("id") == catch_id and item["locked"] != locked:
                item["locked"] = locked
                delta = -1 if locked else 1
                page["sellableCount"] = int(page["sellableCount"]) + delta
                page["sellableValue"] = int(page["sellableValue"]) + delta * int(item["price"])
                break
        self.draw_log()

    def draw_spots(self):
        now = self.server_now()
        home = self.data["snapshot"]
        opened_count = 0
        for key, (area, spot, _) in self.log_rows.items():
            region = area["region"]
            opened, delay = open_state(area, now)
            required = int(region["requiredLevel"])
            if not home["rules"]["enabled"] or not region.get("enabled", True):
                state, delay, opened = "已停用", None, False
            else:
                state = "开放中" if opened else "休渔中"
                if required > int(home["level"]):
                    state += f"\nLv. {required} 解锁"
            opened_count += int(opened)
            tags = ["kept" if opened else "dim"]
            if int(key) % 2:
                tags.append("stripe")
            schedule = hours(region)
            if "  /  " in schedule:
                schedule = schedule.replace("  /  ", "\n", 1)
            elif "  " in schedule:
                schedule = schedule.replace("  ", "\n", 1)
            text = "\n".join(fit(part, font(self.tree), px(158)) for part in schedule.splitlines())
            values = (text, state, countdown(delay) if delay is not None else "—")
            if self.tree.exists(key):
                self.tree.item(key, values=values, tags=tags)
            else:
                self.tree.insert("", "end", iid=key, text=f"{spot['name']}\n{region['name']}", values=values, tags=tags)
        self.summary.configure(text=f"当前开放 {opened_count} / {len(self.log_rows)} 个钓点    ·    北京时间 {now:%H:%M:%S}")

    def can_manage_inventory(self):
        return (self.section == "inventory" and self.data and not self.data["active"] and not self.data.get("pending")
                and not self.app.busy and not self.future)

    def update_sales(self):
        if self.section != "inventory":
            return
        available = {c["id"] for c in self.log_rows.values() if sale_offer(c)}
        self.checked_fish.intersection_update(available)
        selected = [c for c in self.log_rows.values() if c.get("id") in self.checked_fish]
        self.all_button.configure(text="取消全选" if selected and self.checked_fish == available else "全选本页")
        amount = sum(int(c["price"]) for c in selected)
        title = f"出售 {len(selected)} 尾 · {amount:,} 果果" if selected else "出售所选"
        if self.data and self.data["active"]:
            title = "暂停后可管理"
        self.sale_button.configure(text=title)
        editable = self.can_manage_inventory()
        for button in self.lock_buttons.values():
            button.state(["!disabled" if editable else "disabled"])
        self.sale_button.state(["!disabled" if editable and selected else "disabled"])
        self.all_button.state(["!disabled" if editable and available else "disabled"])

    def click_catch(self, event):
        if not self.can_manage_inventory():
            return
        if event.type == tk.EventType.KeyPress:
            key = self.tree.focus()
        else:
            if event.x > px(53):
                return
            key = self.tree.identify_row(event.y)
        if key in self.log_rows and sale_offer(self.log_rows[key]):
            self.tree.focus(key)
            self.tree.focus_set()
            self.checked_fish.symmetric_difference_update([self.log_rows[key]["id"]])
            self.draw_catch(key)
            self.update_sales()
            return "break"

    def toggle_all(self):
        if self.can_manage_inventory():
            ids = {c["id"] for c in self.log_rows.values() if sale_offer(c)}
            self.checked_fish = set() if self.checked_fish == ids else ids
            for key in self.log_rows:
                self.draw_catch(key)
            self.update_sales()

    def sell_selected(self):
        if not self.can_manage_inventory() or not self.checked_fish:
            return
        selected = [c for c in self.log_rows.values() if c.get("id") in self.checked_fish and sale_offer(c)]
        if not selected:
            return
        counts = Counter(f"{c['fish']['name']}（{c['fish'].get('rarity') or '未知'}）" for c in selected)
        names = "、".join(f"{name} × {count}" for name, count in counts.items())
        amount = sum(int(c["price"]) for c in selected)
        prompt = f"出售所选 {len(selected)} 尾，预计获得 {amount:,} 果果？\n\n{names}\n\n手动出售不受稀有度保护，售出后无法撤销。"
        if any(c["fish"].get("code") in self.bistro_items for c in selected):
            prompt += "\n小馆待客需要其中的渔获，手动出售会减少可用食材。"
        account, page = self.data["account"], self.page
        if self.app.dialog.askyesno("确认出售渔获", prompt, parent=self.root):
            self.app.invoke("fishing-sell", account=account, page=page, selected=[sale_offer(c) for c in selected])

    def plan_at_spot(self):
        selection = self.tree.selection()
        selected = self.log_rows[selection[0]] if selection else None
        if selected and not selected[2]:
            self.app.notice.set("该钓点当前没有可选的鱼种。")
            return
        self.show_plans(selected, add=True)

    def share_catch(self):
        key = self.tree.selection()
        row = self.log_rows.get(key[0]) if key else None
        catch = row if self.section == "inventory" else (row or {}).get("catch")
        if not catch or not catch.get("id") or row.get("practice"):
            self.app.notice.set("请先选中一尾正式垂钓的渔获。")
            return
        fish = catch["fish"]
        preview = dict(fishName=fish["name"], fishCode=fish["code"], rarity=fish.get("rarity"),
                       lengthMm=catch["lengthMm"], weightGrams=catch["weightGrams"])
        self.app.messaging.navigate({"gameShare": dict(kind="fishing.catch", title="分享我的渔获",
                                                        data={"id": catch["id"]}, preview=preview)})

    def row_info(self, event):
        if not self.data or not self.tree.selection():
            return
        item = self.log_rows[self.tree.selection()[0]]
        if self.section == "spots":
            area, spot, fish = item
            region = area["region"]
            lines = [f"{region['name']}  /  {spot['name']}    ·    Lv. {region['requiredLevel']} 解锁",
                     "北京时间    " + hours(region), region.get("description"), spot.get("description"),
                     "可遇到    " + ("、".join(f["name"] for f in fish) or "暂无可用鱼种")]
            show_details(self.root, "钓点详情", "\n\n".join(filter(None, lines)))
            return
        if self.section == "collection":
            self.show_species(item)
            return
        catch = item if self.section == "inventory" else item.get("catch")
        lines = [item["message"]] if item.get("message") else []
        if catch:
            fish = catch["fish"]
            lines.extend([f"{fish['name']}    {fish.get('rarity') or '未知'}    {fish['temperament']}",
                          f"体长 {int(catch['lengthMm']) / 10:g} 厘米    重量 {catch['weightGrams']} 克",
                          f"估值 {catch['price']} 果果", stamp(catch["caughtUtc"])])
        show_details(self.root, "垂钓详情", "\n".join(lines) or item.get("status", ""))

    def show_species(self, item):
        fish = item["fish"]
        home = self.data["snapshot"]
        region = next((a["region"] for a in home["regions"] if a["region"]["code"] == fish["region"]), None)
        win = tk.Toplevel(self.root, bg=palette.PAPER)
        win.title("鱼类图鉴")
        win.transient(self.root)
        win.resizable(False, False)
        win.bind("<Escape>", lambda _: win.destroy())
        body = tk.Frame(win, bg=palette.PAPER, padx=px(20), pady=px(18))
        body.pack(fill="both", expand=True)
        header = tk.Frame(body, bg=palette.PAPER)
        header.pack(fill="x")
        win.icon = fish_icon(win, fish, scale=3)
        label(header, image=win.icon).pack(side="left", padx=(0, px(14)))
        label(header, fish["name"], 21, palette.INK, True).pack(anchor="w", pady=(px(6), px(3)))
        label(header, f"{fish.get('rarity') or '未知'}   ·   {fish['temperament']}", 14, palette.GREEN).pack(anchor="w")
        stats = tk.Frame(body, bg=palette.BG, padx=px(12), pady=px(11))
        stats.pack(fill="x", pady=px(14))
        for i, (title, value) in enumerate((
            ("基础售价", f"{fish['basePrice']} 果果" if "basePrice" in fish else "—"),
            ("基准体长", f"{int(fish['lengthMm']) / 10:g} cm" if "lengthMm" in fish else "—"),
            ("基准体重", f"{fish['weightGrams']} g" if "weightGrams" in fish else "—"),
        )):
            stats.columnconfigure(i, weight=1, minsize=px(115))
            label(stats, title, 13, palette.SUB, bg=palette.BG).grid(row=0, column=i, sticky="w")
            label(stats, value, 16, palette.GREEN, True, bg=palette.BG).grid(row=1, column=i, sticky="w")
        if region:
            names = "、".join(s["name"] for s in fish_spots(region, fish["code"]))
            label(body, f"{region['name']}   /   {names}", 15, palette.INK, True, wraplength=px(370),
                  justify="left").pack(anchor="w")
            label(body, "北京时间    " + hours(region), 13, palette.SUB, wraplength=px(370),
                  justify="left").pack(anchor="w", pady=(px(3), px(12)))
        preferred = [b["name"] for b in home["rules"]["baits"]
                     if b["preference"].strip().casefold() == fish["temperament"].strip().casefold()]
        if preferred:
            label(body, "性情匹配    " + "、".join(preferred), 13, palette.GREEN, wraplength=px(370),
                  justify="left").pack(anchor="w", pady=(0, px(10)))
        if int(item["count"]):
            label(body, f"累计 {item['count']} 尾    ·    最长 {int(item['maxLengthMm']) / 10:g} cm    ·    "
                  f"最重 {item['maxWeightGrams']} g", 14, palette.INK, True).pack(anchor="w")
            if item.get("firstCaughtUtc"):
                label(body, "首次发现    " + stamp(item["firstCaughtUtc"]), 13, palette.SUB).pack(anchor="w")
        else:
            label(body, "尚未发现", 14, palette.SUB).pack(anchor="w")
        Action(body, "关闭", win.destroy).pack(anchor="e", pady=(px(12), 0))
        return win
