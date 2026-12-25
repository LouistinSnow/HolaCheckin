"""在隐藏 Tk 窗口内验证所有页面，不接触真实凭据或服务。"""

from concurrent.futures import Future
from datetime import datetime
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import tkinter as tk

from ui import desktop as d
from ui import updates
from core.checkin import Checkin
from core.notifications import DEFAULTS as NOTIFICATION_DEFAULTS
from core.storage import open_db
from core.settings import BEIJING
from tests.test_farm import example, breeding_example
from tests.test_fishing import example as fishing_example


class DesktopTests(TestCase):
    def setUp(self):
        """输入无。初始化隔离窗口，禁止网络和偏好写入，无返回值。"""
        for name, result in (
            ("load_time_windows", {}),
            ("load_cost_limit", 5),
            ("get_option", "morning,evening"),
            ("set_option", None),
            ("origin_setting", ""),
            ("token_for", ""),
            ("acknowledge_install", False),
            ("save_time_window", None),
            ("save_cost_limit", None),
        ):
            self.enterContext(patch.object(d, name, return_value=result))
        self.enterContext(patch.object(d.Desktop, "refresh"))
        self.enterContext(patch("core.notifications.get_option", return_value="{}"))
        self.enterContext(
            patch.object(updates.releases, "options", return_value=(False, False, False, False))
        )
        self.root = tk.Tk()
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda typ, err, tb: self.errors.append(err)
        self.app = d.Desktop(self.root)
        self.app.dialog = Mock()
        self.app.invoke = Mock()
        self.root.update_idletasks()
        self.addCleanup(self.app.close)

    def bistro_setup(self):
        from tests.test_bistro import KEY, Site
        from core.bistro import Bistro
        from core.bistro_store import Ledger, SCHEMA
        import sqlite3

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        self.enterContext(patch("core.bistro.binding", return_value=KEY))
        bound = self.enterContext(patch("ui.bistro.binding", return_value=KEY))
        navigate = self.enterContext(patch.object(self.app.messaging, "navigate"))
        shop = Bistro(Site(), Ledger(db, KEY))
        shop.read()
        p = self.app.bistro
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.app.tabs.select(7)
        self.root.update()
        self.app.invoke.reset_mock()
        p.render("bistro-view", shop.view())
        self.root.update_idletasks()
        return p, shop, bound, navigate

    def test_bistro_stove_tracks_inputs_and_waits_for_manual_serving(self):
        from tests.test_bistro import cooking
        from ui.bistro_hearth import level
        from ui.bistro_stove import Stove

        p, _, _, _ = self.bistro_setup()
        ticket = cooking(p.home)
        with patch("ui.bistro_stove.time", return_value=p.server_time()) as now, \
                patch("ui.bistro_stove.save_heat") as save, patch.object(p, "perform") as submit:
            stove = Stove(p, ticket)
            stove.offset = 0

            def tick(delta):
                now.return_value = stove.model.start + delta
                if stove.timer:
                    stove.win.after_cancel(stove.timer)
                stove.step()

            tick(-.5)
            self.assertIn("预热", stove.countdown.cget("text"))
            self.assertGreater(level(0), level(1000))
            tick(.07)
            low = stove.meter.strength
            stove.space(None)
            tick(.22)
            self.assertGreater(stove.meter.strength, low)
            stove.set_input("mouse", True)
            stove.release(None)
            self.root.update_idletasks()
            self.assertEqual(stove.held, {"mouse"})
            stove.set_input("mouse", False)
            self.assertEqual(save.call_args.args[-1], [1, 4])
            self.app.appearance.set("dark")
            self.app.change_theme(save=False)
            tick(.43)
            self.assertEqual(stove.model.changes, [1, 4])
            self.assertEqual(stove.progress.cget("bg_color"), d.palette.PAPER)
            tick(7.2)
            self.assertTrue(stove.serve.winfo_manager())
            self.assertFalse(stove.press.winfo_manager())
            self.assertIn("趁热", stove.countdown.cget("text"))
            self.assertEqual(stove.meter.itemcget(stove.meter.layers["pin"], "state"), "hidden")
            tick(16)
            self.assertIsNone(stove.timer)
            self.root.update_idletasks()
            self.assertFalse(self.errors)
            submit.assert_not_called()
            stove.finish()
            submit.assert_called_once_with("Serve", ticket, changes=[1, 4])

    def test_bistro_sections_survive_table_switch_without_resizing(self):
        from tests.test_bistro import KEY
        p, shop, bound, navigate = self.bistro_setup()
        for name in ("today", "recipes", "stock", "album", "stats", "history", "today"):
            p.switch(name)
            self.root.update_idletasks()
            self.assertFalse(self.errors)
            self.assertTrue(all(b.winfo_width() > 1 for b in p.buttons), name)
        p.share_day()
        share = navigate.call_args.args[0]["gameShare"]
        self.assertEqual(share["kind"], "bistro.report")
        self.assertTrue(share["image"].startswith("data:image/png;base64,"))
        self.assertNotIn(KEY, str(share))
        self.app.invoke.assert_not_called()
        self.assertFalse(shop.api.posts)
        bound.return_value = "different"
        p.render("bistro-view", shop.view())
        self.assertIsNone(p.data)

    def test_bistro_settings_explain_switches_and_preserve_drafts(self):
        from ui.bistro_settings import STRATEGY_HELP, SWITCHES, MAIN_HINT, STOCK_HINT
        from core.bistro_rules import STRATEGIES
        p, shop, _, _ = self.bistro_setup()
        p.switch("recipes")
        editor = p.settings()
        self.root.update_idletasks()
        self.assertEqual(editor.description.cget("text"), STRATEGY_HELP[editor.config["strategy"]])
        self.assertCountEqual(editor.strategy.buttons, STRATEGIES)
        for key, button in editor.strategy.buttons.items():
            button.invoke()
            self.assertGreater(button.cget("corner_radius"), 0)
            self.assertEqual(editor.description.cget("text"), STRATEGY_HELP[key])
        editor.values["cap"].set("37")
        self.assertCountEqual(editor.switches, SWITCHES)
        for stock in (False, True):
            editor.tabs.buttons[editor.tabs.items[int(stock)]].invoke()
            self.app.appearance.set("light" if stock else "dark")
            self.app.change_theme(save=False)
            self.root.update()
            for key, switch in editor.switches.items():
                if (key == "exclude") != stock:
                    continue
                self.assertTrue(switch.winfo_ismapped(), key)
                switch.event_generate("<Enter>")
                self.assertEqual(editor.hint.cget("text"), SWITCHES[key][1])
                switch.event_generate("<Leave>")
                self.assertEqual(editor.hint.cget("text"), (STOCK_HINT if stock else MAIN_HINT)[1])
        editor.tree.selection_set("wheat")
        self.root.update()
        editor.values["exclude"].set(True)
        editor.qty.set("3")
        editor.apply()
        editor.tabs.step(-1)
        self.assertEqual(editor.values["cap"].get(), "37")
        self.assertEqual(editor.strategy.value, STRATEGIES[-1])
        self.assertFalse(shop.cfg["keep"])
        self.app.invoke.assert_not_called()
        editor.save(False)
        command = self.app.invoke.call_args
        self.assertEqual(command.args, ("bistro-settings",))
        self.assertFalse(command.kwargs["enable"])
        cfg = command.kwargs["config"]
        self.assertEqual((cfg["cap"], cfg["keep"], cfg["exclude"]), (37, {"wheat": 3}, ["wheat"]))
        self.assertFalse(self.errors)

    def test_bistro_manual_switch_preview_and_rounded_details(self):
        from ui.notices import show_details
        from ui.theme import Action
        p, shop, _, _ = self.bistro_setup()
        p.home["openingGift"] = False
        p.prepare(p.home["tickets"][0])
        self.root.update()
        controls = p.window.winfo_children()
        switch = next(w for w in controls if isinstance(w, tk.Checkbutton))
        quote = next(w for w in controls if isinstance(w, tk.Label) and "预计净收益" in w.cget("text"))
        before = quote.cget("text")
        switch.event_generate("<Enter>")
        self.assertTrue(any("关闭后改为进货" in w.cget("text") for w in controls if isinstance(w, tk.Label)))
        switch.invoke()
        self.assertNotEqual(quote.cget("text"), before)
        p.close_dialog()
        editor = p.settings(stock=True)
        self.assertIs(editor.page, editor.stock)
        p.close_dialog()
        details = show_details(self.root, "营业详情", "只读内容")
        buttons = [b for w in details.winfo_children() for b in w.winfo_children() if isinstance(b, Action)]
        self.assertCountEqual([b.cget("text") for b in buttons], ["复制全文", "关闭"])
        self.assertTrue(all(b.cget("corner_radius") > 0 for b in buttons))
        details.destroy()
        self.app.invoke.assert_not_called()
        self.assertFalse(shop.api.posts)
        self.assertFalse(self.errors)

    def guide_setup(self):
        self.app.origin = "https://example.invalid"
        self.addCleanup(setattr, self.app, "origin", "")
        token = self.enterContext(patch("ui.guides.token_for", return_value="current"))
        requests = self.enterContext(patch.object(self.app, "read_async", side_effect=lambda *a, **kw: Future()))
        return token, requests

    def answer_guide(self, window, data):
        future = window.future
        future.set_result(data)
        window.finish(future)
        self.root.update_idletasks()
        self.assertFalse(self.errors)

    def test_atlas_and_badge_filters_are_local_and_clear_on_account_change(self):
        from tests.test_guides import g, crops, badge_page
        _, requests = self.guide_setup()
        requests.assert_not_called()
        win = self.app.open_guide("atlas")
        self.assertEqual(requests.call_args.kwargs["view"], "atlas")
        self.answer_guide(win, g.atlas(crops()))
        win.state_filter.current(1)
        win.draw()
        self.assertEqual(len(win.rows), 2)
        win.source.current(3)
        win.draw()
        self.assertEqual(win.rows[0]["name"], "星露果")
        self.assertTrue(win.detail.cget("image"))
        win.keyword.set("小麦")
        self.assertFalse(win.rows)
        self.assertFalse(win.detail.cget("image"))
        self.assertIs(self.app.open_guide("atlas"), win)
        self.assertEqual(requests.call_count, 1)
        medals = self.app.open_guide("badges")
        self.answer_guide(medals, g.badges(badge_page()))
        self.assertIn("未公开", medals.tree.item("4","values"))
        medals.mode.current(3)
        medals.draw()
        self.assertEqual([r["name"] for r in medals.rows], ["初遇","日复一日"])
        medals.mode.current(4)
        medals.draw()
        self.assertIn("累计签到", medals.detail.cget("text"))
        self.assertEqual(requests.call_count, 2)
        self.app.reset_account()
        self.assertFalse(win.winfo_exists())
        self.assertFalse(medals.winfo_exists())
        self.assertFalse(self.app.guides)
        self.assertFalse(self.errors)

    def test_fish_boards_drop_late_reads_and_drill_down(self):
        from tests.test_guides import g, board, kings
        token, requests = self.guide_setup()
        win = self.app.open_guide("catches")
        self.assertEqual(requests.call_args.kwargs["period"], "month")
        old = win.future
        old.set_running_or_notify_cancel()
        win.switch("species")
        self.assertEqual(win.periods, ("week", "all"))
        win.finish(old)
        self.assertIsNone(win.data)
        self.answer_guide(win, g.species(kings(), "week", "weight"))
        self.assertIn("并列 2 人", win.tree.item("0","values"))
        self.assertIn("暂无纪录", win.tree.item("1","values"))
        win.picker.current(1)
        win.choose()
        self.assertEqual(requests.call_args.kwargs["fish"], "crucian")
        self.answer_guide(win, g.fishing_board(board(), "king", "week", "weight", "crucian", 1))
        self.assertIn("暂未上榜", win.summary.cget("text"))
        self.assertIn("青草岸", win.detail.cget("text"))
        win.next.invoke()
        self.assertEqual(requests.call_args.kwargs["page"], 2)
        later = win.future
        win.picker.current(0)
        win.choose()
        self.assertTrue(later.cancelled())
        self.assertEqual(win.view, "species")
        self.assertEqual(len(win.rows), 2)
        win.switch("catches")
        token.return_value = "switched"
        win.finish(win.future)
        self.assertFalse(win.winfo_exists())
        self.assertFalse(self.errors)

    def test_switch_from_king_to_catches_clears_species_and_uses_month(self):
        from tests.test_guides import g, board, kings
        _, requests = self.guide_setup()
        win = self.app.open_guide("species")
        self.answer_guide(win, g.species(kings(), "week", "weight"))
        win.picker.current(1)
        win.choose()
        king = win.future
        self.assertIs(self.app.open_guide("catches"), win)
        self.assertTrue(king.cancelled())
        self.assertIsNone(requests.call_args.kwargs["fish"])
        self.assertEqual(requests.call_args.kwargs["period"], "month")
        self.assertIsNone(win.album)
        self.answer_guide(win, g.fishing_board(board("catches", period="month"),
                                              "catches", "month", "weight", None, 1))
        self.assertIn("渔获数量", win.summary.cget("text"))
        self.assertNotIn("银鲫", win.summary.cget("text"))
        self.assertIn("156 尾", win.tree.item("0", "values"))

    def test_guide_missing_permission_does_not_block_another_window(self):
        from tests.test_guides import g, crops
        _, requests = self.guide_setup()
        win = self.app.open_guide("badges")
        win.future.set_exception(g.CheckinError("badges 权限不足"))
        win.finish(win.future)
        self.assertIn("badges", win.empty.cget("text"))
        self.assertEqual(win.refresh_button.cget("state"), "normal")
        farm = self.app.open_guide("atlas")
        self.answer_guide(farm, g.atlas(crops()))
        self.assertEqual(len(farm.rows), 4)
        self.assertEqual(requests.call_count, 2)

    def test_site_history_pages_select_and_ignore_late_account_change(self):
        from core.api import history_page
        from tests.test_checkin_history import history_item, page
        with patch("ui.checkin_history.token_for", return_value="A") as token, patch.object(self.app, "read_async") as read:
            self.app.origin = "https://example.invalid"
            d.token_for.return_value = "A"
            self.app.open_site_history()
            win = self.app.site_history
            self.assertEqual(read.call_args.kwargs["page"], 1)
            items = [history_item(), history_item("second", "refunded")]
            items.extend(history_item(str(i)) for i in range(3, 6))
            win.finish(Mock(result=lambda: history_page(page(*items, total=6))))
            self.root.update_idletasks()
            self.assertEqual(len(win.tree.get_children()), 5)
            win.tree.selection_set(win.tree.get_children()[1])
            win.select()
            self.assertIn("second", win.detail.cget("text"))
            self.assertEqual(win.previous.cget("state"), "disabled")
            win.entry.delete(0, "end")
            win.entry.insert(0, "9")
            win.jump()
            self.assertEqual(read.call_count, 1)
            win.entry.delete(0, "end")
            win.entry.insert(0, "2")
            win.jump()
            self.assertEqual(read.call_args.kwargs["page"], 2)
            win.finish(Mock(result=lambda: history_page(page(history_item("last"), current=2, total=6))))
            self.assertEqual(win.next_page.cget("state"), "disabled")
            win.load(1)
            token.return_value = "B"
            late = Mock()
            win.finish(late)
            late.result.assert_not_called()
            self.assertFalse(win.winfo_exists())
            self.assertFalse(self.errors)
            self.app.origin = ""

    def test_receipt_and_retry_are_separate_commands(self):
        app = self.app
        row = dict(id="test", kind="normal", state="pending", order_id=None)
        with patch.object(app, "checked_rows", return_value=[row]), patch.object(app.messaging,"check_receipt") as find:
            app.retry()
            find.assert_called_once_with(row)
            app.invoke.assert_not_called()
            row["order_id"] = "batch"
            app.retry()
            app.invoke.assert_called_once_with("poll-makeup", order_ids=["batch"])
            app.dialog.askyesno.assert_not_called()

    def test_theme_switch_recolors_live_widgets_preserving_input_and_chat(self):
        app = self.app
        original = app.makeup_fields["morning"][0]
        original.set("08:42:18")
        with patch.object(app.messaging, "post") as post:
            app.appearance.set("dark")
            app.change_theme()
            self.root.update_idletasks()
            self.assertTrue(d.palette.dark)
            self.assertEqual(app.balance_badge.cget("bg_color"), d.palette.PAPER)
            self.assertEqual(str(app.trees["normal"].tag_configure("stripe", "background")), d.palette.STRIPE)
            self.assertEqual(d.ttk.Style(self.root).lookup("Treeview", "background"), d.palette.PAPER)
            self.assertEqual(app.tabs.buttons[0][1].cget("bg"), d.palette.GREEN)
            d.set_option.assert_called_with("Appearance", "dark")
            post.assert_called_once_with(dark=True)
            with patch("ui.palette.system_dark", return_value=False):
                app.appearance.set("system")
                app.change_theme()
                self.root.update_idletasks()
                self.assertFalse(d.palette.dark)
                post.assert_called_with(dark=False)
            self.assertEqual(original.get(), "08:42:18")
        self.assertFalse(self.errors)

    def test_today_is_selectable_on_makeup_calendar(self):
        now = datetime(2027, 1, 1, 8, 1, tzinfo=BEIJING)
        with (patch.object(d, "beijing_now", return_value=now), patch.object(d,"CalendarDialog") as picker,
              patch.object(self.root, "wait_window")):
            picker.return_value.result = [now.date()]
            self.app.pick_dates("makeup")
            self.assertEqual(picker.call_args.args[4].isoformat(), "2026-12-01")
            self.assertEqual(picker.call_args.args[5], now.date())
            self.assertEqual(self.app.makeup_fields["dates"], [now.date()])

    def test_breeding_preview_job_and_logs(self):
        farm, data = self.app.farm, breeding_example()
        farm.target = ("breeding", 1, None)
        farm.render("farm-view", data)
        self.root.update_idletasks()
        farm.start_breeding()
        self.assertEqual(self.app.invoke.call_args.kwargs["jobs"][0]["preview"]["fields"], {"itemId":"batch"})
        seed = data["seeds"][0]
        data["snapshot"]["breedingRoom"]["job"] = dict(
            id="job", startedUtc="2026-12-12T07:44:00Z", readyUtc="2026-12-12T07:45:30Z",
            crop=seed["crop"], quote=seed["breeding"])
        farm.render("farm-view", data)
        self.assertFalse(farm.collect.allowed)
        farm.received -= 31
        farm.breeding_progress()
        self.assertTrue(farm.collect.allowed)
        farm.collect.invoke()
        self.assertEqual(self.app.invoke.call_args.kwargs["jobs"][0]["preview"]["fields"], {"itemId":"job"})
        farm.target = ("breeding_logs", 1, None)
        data["page"] = dict(page=1, total=2, items=[
            dict(kind=kind, text=kind, createdUtc="2026-12-12T07:00:00Z") for kind in ("StartBreeding", "Harvest")])
        farm.render("farm-view", data)
        self.assertEqual(len(farm.tree.get_children()), 1)
        # 上面的多次渲染已销毁旧 CTk 按钮，外观切换只能重绘仍存活的控件。
        self.app.appearance.set("dark")
        self.app.change_theme()
        self.root.update_idletasks()
        self.assertEqual(farm.nav.cget("bg"), d.palette.PAPER)
        self.assertFalse(self.errors)

    def test_rank_tab_filter_and_old_account_response(self):
        from tests.test_leaderboards import sample
        from core.leaderboards import read_board
        page = self.app.rankings
        self.app.origin = "https://example.invalid"
        old, live = Mock(), Mock()
        with (patch("ui.leaderboards.token_for", return_value="dummy"),
              patch.object(self.app,"read_async", side_effect=[old,live]), patch("core.leaderboards.HolaApi") as api):
            self.app.tabs.select(6)
            page.change_period("month")
            page.finish(old)
            old.result.assert_not_called()
            api.return_value.request.return_value = 200, sample()
            live.result.return_value = read_board(self.app.origin, "2048", "month", 1)
            page.finish(live)
            self.assertEqual(page.tree.get_children(), ("0","1","2"))
            self.assertTrue(page.tree.tag_has("self","1"))
            self.assertIn("第 1 名", page.personal.cget("text"))
            self.assertEqual(page.next.cget("state"),"normal")
            page.clear()
            page.finish(live)
            self.assertFalse(page.tree.get_children())
        page.choice.current(9)
        self.app.origin = ""
        page.select_board()
        self.assertEqual(page.period, "all")
        self.assertIn("disabled", page.options["month"].state())
        self.assertFalse(self.errors)

    def test_all_sections(self):
        """覆盖导航、地块、订单、历史、种子及邻居的界面渲染。无输入，无返回值。"""
        app, root = self.app, self.root
        for i in (1, 3, 0, 2):
            app.tabs.select(i)
            root.update_idletasks()
        farm = app.farm
        size = len(app.action_buttons)
        for section in (
            "plots",
            "orders",
            "history",
            "inventory",
            "shop",
            "plant",
            "neighbors",
            "visit",
            "logs",
            "plots",
        ):
            data = example()
            items = []
            if section == "neighbors":
                items = [dict(name="邻居", userId="neighbor", level=1, plotCount=4, matureCount=1)]
            if section == "history":
                items = data["board"]["items"]
            if section == "logs":
                items = [dict(createdUtc="2026-12-12T07:00:00Z", kind="Harvest", text="收获")]
            data["page"] = dict(page=1, total=1, items=items)
            farm.target = (
                "neighbors" if section == "visit" else section,
                1,
                "neighbor" if section == "visit" else None,
            )
            farm.render("farm-view", data)
            root.update_idletasks()
            if section == "orders":
                farm.tree.selection_set("0")
                farm.order("DeliverOrder")
                self.assertEqual(app.invoke.call_args.kwargs["jobs"][0]["preview"]["action"], "DeliverOrder")
            if section == "shop":
                farm.tree.selection_set("0")
                with patch("ui.farm.simpledialog.askinteger", return_value=2):
                    farm.buy()
                self.assertEqual(app.invoke.call_args.kwargs["jobs"][0]["preview"]["fields"]["quantity"], 2)
        self.assertFalse(self.errors)
        self.assertLess(len(app.action_buttons), size + 25)
        self.assertEqual(app.balance_text.get(), "1,280 果果")
        farm.clear()
        self.assertIsNone(farm.data)

    def test_account_stays_left_of_balance_with_long_amount(self):
        from ui import dpi

        app, root = self.app, self.root
        root.attributes("-alpha", 0)
        root.deiconify()
        root.update()
        account, underline = app.tabs.buttons[3]
        balance = app.balance_badge
        self.assertIs(account.master.master, balance.master)
        self.assertEqual([item.cget("text") for item in app.tabs.features],
                         ["定时签到", "历史补签", "果果农场", "果果渔场", "果果小馆", "消息中心", "排行榜"])
        for ratio, width, amount in ((1, 940, 123456789), (1.25, 940, 16255), (1.5, 1100, 9999)):
            with patch.object(dpi, "window_scale", return_value=ratio):
                dpi.set_scale(root, ratio)
                root.geometry(f"{dpi.px(width)}x{dpi.px(640)}")
                app.show_balance(amount)
                account.invoke()
                root.update_idletasks()
                self.assertEqual(app.active_kind(), "fruit")
                self.assertEqual(underline.cget("bg"), d.palette.GREEN)
                self.assertLessEqual(account.winfo_rootx()+account.winfo_width(), balance.winfo_rootx())
                self.assertLess(balance.winfo_rootx()-account.winfo_rootx()-account.winfo_width(), dpi.px(20))
                for button in app.tabs.features:
                    self.assertEqual(button.winfo_width(), button.winfo_reqwidth(),
                                     (ratio, width, root.winfo_geometry(), app.tabs.header.winfo_width(), button.cget("text")))
                    self.assertLess(button.winfo_rootx()+button.winfo_width(), account.winfo_rootx())
                app.tabs.buttons[4][0].invoke()
                self.assertEqual(app.active_kind(), "fishing")
                self.assertEqual(underline.cget("bg"), d.palette.PAPER)
        self.assertFalse(self.errors)

    def test_navigation_adapts_to_measured_tab_width_and_restores_names(self):
        from ui.dpi import px
        root = self.root
        root.attributes("-alpha", 0)
        root.deiconify()
        host = tk.Frame(root)
        host.pack_propagate(False)
        names = ["定时签到", "历史补签", "果果农场", "果果渔场"]
        tabs = d.Navigation(host, tk.Frame(root), names, lambda: None)
        for width in (285, 240, 600):
            host.place(x=0, y=0, width=px(width), height=px(56))
            root.update()
            for i in (0, 3):
                tabs.select(i)
                root.update_idletasks()
                for button in tabs.features:
                    self.assertTrue(button.winfo_ismapped())
                    self.assertEqual(button.winfo_width(), button.winfo_reqwidth())
        self.assertEqual([b.cget("text") for b in tabs.features], names)
        self.assertFalse(self.errors)

    def test_illustrations_and_farm_controls_survive_refresh(self):
        from ui.scenery import PageBanner, SCENES

        app = self.app
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()  # Windows 要先派发窗口映射事件，画布才能取得真实尺寸。
        for i, key in enumerate(("normal", "makeup", "farm", "cultivation", "fishing")):
            app.tabs.select(i)
            self.root.update_idletasks()
            if key == "cultivation":
                scene = app.cultivate_button.master.master.master
            elif key == "fishing":
                scene = app.fishing.lake
            else:
                scene = next(child for child in app.tabs.pages[i].winfo_children() if isinstance(child, PageBanner))
            self.assertEqual(scene.filename, SCENES[key][0])
            self.assertEqual(scene.photo.width(), scene.winfo_width())
            self.assertEqual(scene.photo.height(), scene.winfo_height())
        app.tabs.select(2)
        for _ in range(2):
            app.farm.target = ("plots", 1, None)
            app.farm.render("farm-view", example())
            self.root.update_idletasks()
            self.assertTrue(app.farm.badge.winfo_ismapped())
            refresh = [b for b in app.farm.toolbar.winfo_children() if b.cget("text") == "刷新"]
            self.assertEqual(len(refresh), 1)
            refresh[0].invoke()
            self.assertEqual(app.invoke.call_args.args[0], "farm-view")
        self.assertFalse(self.errors)

    def test_farm_navigation_and_sharing_during_automation(self):
        farm, data = self.app.farm, example()
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.app.tabs.select(2)
        data["active"] = True
        farm.target = ("plots", 1, None)
        farm.render("farm-view", data)
        self.root.update()

        nav = {b.cget("text"): b for b in farm.nav.pack_slaves()}
        actions = {b.cget("text"): b for b in farm.actions.pack_slaves()}
        self.assertEqual(list(nav).index("作物图鉴"), list(nav).index("仓库") + 1)
        start = list(actions).index("一键收获")
        self.assertEqual(list(actions)[start:start + 3], ["一键收获", "分享农场", "分享地块"])
        self.assertEqual(actions["一键收获"].cget("state"), "disabled")
        for button in farm.toolbar.pack_slaves() + farm.badge.master.pack_slaves():
            self.assertNotIn(button.cget("text"), ("作物图鉴", "巡查详情", "黄金作物", "分享农场", "分享地块"))
        with patch("ui.farm.PatrolDetails") as details:
            farm.badge.event_generate("<Button-1>")
            details.assert_called_once_with(farm)
        with patch.object(self.app, "open_guide") as guide:
            nav["作物图鉴"].invoke()
            guide.assert_called_once_with("atlas")
        with patch.object(self.app.messaging, "navigate") as share:
            actions["分享农场"].invoke()
            self.assertEqual(share.call_args.args[0]["gameShare"]["data"], {})
            farm.selected = {2}
            actions["分享地块"].invoke()
            self.assertEqual(share.call_args.args[0]["gameShare"]["data"], {"seasonId": "2"})
        nav["仓库"].invoke()
        farm.render("farm-view", data)
        next(b for b in farm.actions.pack_slaves() if b.cget("text") == "黄金收藏").invoke()
        self.assertEqual(self.app.invoke.call_args.kwargs["section"], "goldens")
        self.assertFalse(self.errors)

    def test_fishing_selection_and_start(self):
        app, page = self.app, self.app.fishing
        app.tabs.select(4)
        self.assertEqual(app.active_kind(), "fishing")
        self.assertEqual(page.primary.cget("text"), "设置站点")
        page.render("fishing-view", fishing_example())
        self.assertEqual(len(page.tree.get_children()), 5)
        self.assertIn("鲜虾饵", page.bait.get())
        self.assertFalse(page.sell.get())
        self.assertEqual(page.budget.get(), "0")
        self.assertEqual(page.spot.get(), "白鹭礁")
        page.target.current(1)
        page.change_target()
        self.assertIn("甜玉米", page.bait.get())
        page.practice.invoke()
        self.assertEqual(app.invoke.call_args.args[0], "fishing-practice")
        app.invoke.reset_mock()
        page.sell_button.invoke()
        app.dialog.askyesno.return_value = False
        page.primary.invoke()
        app.invoke.assert_not_called()
        app.dialog.askyesno.return_value = True
        page.primary.invoke()
        self.assertEqual(app.invoke.call_args.args[0], "fishing-start")
        self.assertEqual(app.invoke.call_args.kwargs["config"]["target"], "gold")
        self.assertTrue(app.invoke.call_args.kwargs["config"]["sell"])
        with patch("ui.fishing.fishing_status", return_value=dict(active=True, totals={}, status="已开启")):
            page.render("fishing-start", {"status": "已开启"})
        self.assertEqual(page.primary.cget("text"), "暂停托管")
        self.assertEqual(page.data["totals"]["casts"], 0)
        page.primary.invoke()
        app.invoke.assert_called_with("fishing-pause", account="mock")
        page.render("fishing-view", fishing_example("history", True))
        self.assertIn("鱼脱钩", page.tree.item("2", "text"))
        self.assertEqual(page.practice.cget("state"), "disabled")
        self.assertFalse(self.errors)

    def test_fishing_meter_appears_during_fight_and_clears(self):
        app, page = self.app, self.app.fishing
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        app.tabs.select(4)
        page.render("fishing-view", fishing_example())
        self.root.update()

        def labels():
            return [page.lake.itemcget(i, "text") for i in page.lake.find_all() if page.lake.type(i) == "text"]

        future = Mock()
        future.done.return_value = False
        app.updates.put("已咬钩，正在按预估张力收放鱼线。")
        with patch.object(self.root, "after"):
            for level, held, action in [(39, True, "收线"), (75, False, "松线卸力"), (90, False, "保持松线")]:
                app.updates.put(dict(tension=level, held=held, surge=False))
                app.finish(future, "fishing-practice")
                self.assertIn(f"预估张力   {level}%", labels())
                self.assertIn(action, labels())
                self.assertIn("已咬钩", app.notice.get())
            app.updates.put("免费练习完成")
            app.finish(future, "fishing-practice")
            self.assertTrue(any("耐心" in label for label in labels()))
        self.assertFalse(self.errors)

    def test_rod_confirmation_and_cancel(self):
        app, page = self.app, self.app.fishing
        app.tabs.select(4)
        data = fishing_example()
        page.render("fishing-view",data)
        self.assertEqual(page.upgrade.cget("state"), "disabled")
        self.assertGreater(page.upgrade.cget("corner_radius"), 0)
        data["snapshot"]["rules"]["rods"] = [dict(level=3,name="青竹竿",control=8),
                                             dict(level=4,name="翠玉竿",control=16,price=200,requiredLevel=8)]
        page.render("fishing-view",data)
        page.upgrade.invoke()
        self.assertEqual(page.rod_dialog.offer["price"],200)
        page.rod_dialog.close()
        app.invoke.assert_not_called()
        page.show_upgrade().confirm.invoke()
        self.assertEqual(app.invoke.call_args.args[0],"fishing-upgrade")
        self.assertEqual(app.invoke.call_args.kwargs["config"]["target"],4)
        data["snapshot"]["balance"]=100
        page.render("fishing-view",data)
        self.assertEqual(page.show_upgrade().confirm.cget("state"),"disabled")
        page.clear()
        self.assertIsNone(page.rod_dialog)

    def test_message_tab_is_lazy_and_isolated_on_reset(self):
        app, panel = self.app, self.app.messaging
        with patch("ui.messaging.View") as engine, patch("ui.messaging.token_for",return_value=""):
            app.tabs.select(5)
            self.assertEqual(app.active_kind(),"messaging")
            self.assertEqual(panel.start.cget("text"),"设置站点")
            engine.assert_not_called()
            panel.count(127)
            self.assertIsNotNone(panel.badge)
            panel.view=engine.return_value
            panel.ready=True
            panel.me={"userId":"old"}
            app.tabs.select(1)
            panel.view.send.assert_any_call("show", visible=False)
            app.reset_account()
            engine.return_value.close.assert_called_once()
            self.assertIsNone(panel.view)
            self.assertIsNone(panel.me)
            self.assertEqual(panel.unread,0)

    def test_notification_preferences_stay_on_local_bridge(self):
        panel = self.app.messaging
        panel.view = Mock()
        values = dict(NOTIFICATION_DEFAULTS, desktop=True, quiet=True, volume=72)
        with (patch.object(self.app, "read_async") as read, patch("core.notifications.set_option") as save):
            panel.dispatch(dict(id="1", action="notificationSettings", args={"values": values}))
            save.assert_called_once()
            panel.dispatch(dict(id="2", action="notificationSettings"))
            panel.view.send.assert_called_with("post", value={"id":"2", "data":values})
            panel.dispatch(dict(id="3", action="testSound", args={"volume": -10}))
            self.assertIn("音量", panel.view.send.call_args.kwargs["value"]["error"])
            read.assert_not_called()
            panel.dispatch(dict(id="4", action="testSound", args={"volume": 72}))
            read.assert_called_once()
            self.assertEqual(read.call_args.kwargs, {"volume":72})
            with patch("core.notifications.set_option", side_effect=OSError):
                panel.dispatch(dict(id="5", action="notificationSettings", args={"values":NOTIFICATION_DEFAULTS}))
            self.assertIn("保存", panel.view.send.call_args.kwargs["value"]["error"])
            self.assertEqual(panel.alerts.settings, values)

    def test_channel_changes_require_foreground_and_never_write_local_settings(self):
        panel = self.app.messaging
        panel.view = Mock()
        event = dict(id="a", action="channelMute", args={"channel":"farm", "body":{"muted":True}})
        with patch.object(panel, "submit") as submit, patch("core.notifications.set_option") as save:
            panel.active = False
            panel.dispatch(event)
            submit.assert_not_called()
            self.assertIn("前台", panel.view.send.call_args.kwargs["value"]["error"])
            panel.active = True
            panel.dispatch(event)
            submit.assert_called_once_with(panel.account,"channelMute",event["args"],"a")
            save.assert_not_called()

    def test_late_inbox_cannot_replay_alert_and_reset_drops_pending(self):
        app, panel = self.app, self.app.messaging
        callbacks = []
        app.origin = "https://example.invalid"
        def finish(index, unread):
            job = Future()
            job.set_result(dict(unread=unread, unreadNotifications=0,
                                conversations=[dict(id="a", unread=unread, name="测试")]))
            callbacks[index](job)

        with (patch.object(app, "read_async", side_effect=lambda _, done, **kw: callbacks.append(done)),
              patch("ui.messaging.token_for", return_value="token")):
            panel.tick()
            self.assertIsNone(panel.view)
            panel.submit("account","inbox",{},"1")
            finish(1,2)
            finish(0,12)
            self.assertEqual(panel.unread,2)
            self.assertFalse(panel.alerts.pending)
            panel.submit("account","inbox",{},"2")
            finish(2,4)
            self.assertEqual(panel.alerts.pending["a"].count,2)
            panel.submit("account","inbox",{},"3")
            panel.clear()
            finish(3,10)
            self.assertIsNone(panel.alerts.timer)
            self.assertFalse(panel.alerts.pending)
            self.assertIsNone(panel.badge)
            self.assertEqual(panel.unread,0)

    def test_background_idle_poll_only_fetches_details_after_count_grows(self):
        app, panel = self.app, self.app.messaging
        app.origin = "https://example.invalid"
        responses = iter([dict(unread=0, conversations=[]), 0, 1,
                          dict(unread=1, conversations=[dict(id="a", unread=1)])])
        def reply(_, done, **kwargs):
            job = Future()
            job.set_result(next(responses))
            done(job)

        with (patch.object(app, "read_async", side_effect=reply) as read,
              patch("ui.messaging.token_for", return_value="token")):
            for _ in range(3):
                panel.next_poll = 0
                panel.tick()
            self.assertEqual([c.kwargs["op"] for c in read.call_args_list], ["inbox","unread","unread","inbox"])
            self.assertFalse(panel.polling)
            self.assertEqual(panel.alerts.pending["a"].count,1)
            self.assertIsNone(panel.view)

    @skipUnless(d.os.name == "nt", "Windows 托盘")
    def test_close_button_menu_saves_choice_and_explicit_exit_still_quits(self):
        app = self.app
        self.assertEqual(app.close_action.get(), "tray")
        with (patch.object(tk.Menu, "tk_popup", autospec=True) as popup,
              patch.object(app, "close") as quit_app):
            app.settings_menu()
            menu = popup.call_args.args[0]
            actions = menu.nametowidget(menu.entrycget("关闭按钮", "menu"))
            actions.invoke("退出程序")
            d.set_option.assert_called_with("CloseAction", "exit")
            self.root.tk.call(self.root.protocol("WM_DELETE_WINDOW"))
            quit_app.assert_called_once_with()
            actions.invoke("最小化到托盘")
            d.set_option.assert_called_with("CloseAction", "tray")
            quit_app.reset_mock()
            menu.invoke("退出 Hola")
            quit_app.assert_called_once_with()

    @skipUnless(d.os.name == "nt", "Windows 托盘")
    def test_close_to_tray_keeps_polling_and_balloon_restores_target(self):
        app, panel = self.app, self.app.messaging
        app.origin = "https://example.invalid"
        panel.view, panel.ready = Mock(), True
        panel.alerts.settings.update(desktop=True, sound=False)
        panel.alerts.update(dict(conversations=[]))
        responses = iter([1, dict(unread=1, conversations=[dict(id="inbox-1", name="小满", unread=1)])])

        def reply(_, done, **kwargs):
            job = Future()
            job.set_result(next(responses))
            done(job)

        self.assertEqual(app.close_action.get(), "tray")
        with (patch("ui.windows_notifications._notify") as shell,
              patch("ui.messaging.windows.foreground", return_value=True) as front,
              patch("ui.messaging.windows.activate") as activate,
              patch("ui.messaging.token_for", return_value="token"),
              patch.object(app, "read_async", side_effect=reply)):
            app.tabs.select(5)
            self.assertTrue(panel.active)
            front.return_value = False
            self.root.tk.call(self.root.protocol("WM_DELETE_WINDOW"))
            self.assertTrue(app.tray.hidden)
            self.assertFalse(panel.active)
            panel.tick()
            self.root.after_cancel(panel.alerts.timer)
            panel.alerts.deliver()
            self.assertEqual(panel.unread,1)
            self.assertIsNone(panel.alerts.popup)
            self.assertEqual(app.tray.icon.data.title, "小满")
            self.assertEqual([call.args[0] for call in shell.call_args_list].count(0),1)
            front.return_value = True
            app.tray.icon.clicked()
            activate.assert_called_once_with(self.root)
            self.assertFalse(app.tray.hidden)
            self.assertTrue(panel.active)
            panel.view.send.assert_called_with("post", value={"openMessage":{
                "chat":"inbox-1", "at":"", "mention":False}})
            self.assertFalse(app.tray.icon.registered)

    def test_popup_opens_lazy_webview_then_focuses_message_and_pauses_reads_in_background(self):
        app, panel = self.app, self.app.messaging
        app.origin = "https://example.invalid"
        alerts = panel.alerts
        alerts.settings["sound"] = False
        alerts.update(dict(conversations=[]))
        alerts.update(dict(conversations=[dict(id="one", name="小满", preview="新消息", unread=1,
                                               updatedAt="2026-12-18T11:34:20Z")]))
        self.root.after_cancel(alerts.timer)
        with (patch("ui.messaging.windows.foreground", return_value=True) as front,
              patch("ui.messaging.windows.activate"), patch("ui.messaging.token_for", return_value="fake"),
              patch("ui.messaging.View") as view, patch.object(panel, "pump")):
            alerts.deliver()
            self.assertTrue(alerts.popup.winfo_exists())
            self.assertIsNotNone(alerts.expiry)
            alerts.open()
            self.assertIsNone(alerts.popup)
            self.assertEqual(app.active_kind(),"messaging")
            view.assert_called_once()
            self.assertEqual(panel.destination["chat"], "one")
            panel.ready = True
            panel.set_visible(True)
            view.return_value.send.assert_called_with("post", value={"openMessage":{
                "chat":"one", "at":"2026-12-18T11:34:20Z", "mention":False}})
            self.assertIsNone(panel.destination)
            front.return_value = False
            panel.sync_activity()
            self.assertFalse(panel.active)
            with patch.object(panel,"submit") as submit:
                panel.dispatch(dict(id="r",action="read"))
                panel.dispatch(dict(id="m",action="mention"))
                submit.assert_not_called()
        self.assertFalse(self.errors)

    def test_fishing_manual_sale_select_filter_and_confirm(self):
        app, panel = self.app, self.app.fishing
        app.tabs.select(4)
        panel.render("fishing-view", fishing_example())
        panel.tree.focus("0")
        panel.click_catch(Mock(type=tk.EventType.KeyPress))
        self.assertEqual(panel.checked_fish, {"catch0"})
        self.assertIn("168", panel.sale_button.cget("text"))
        panel.toggle_all()
        self.assertEqual(panel.checked_fish, {"catch0", "catch2", "catch3"})
        panel.toggle_all()
        self.assertEqual(panel.sale_button.cget("state"), "disabled")
        panel.inventory_filter.set("普通")
        panel.refilter()
        panel.toggle_all()
        self.assertEqual(panel.checked_fish, {"catch2", "catch3"})
        app.dialog.askyesno.return_value = False
        panel.sale_button.invoke()
        app.invoke.assert_not_called()
        app.dialog.askyesno.return_value = True
        panel.sale_button.invoke()
        self.assertEqual(app.invoke.call_args.args[0], "fishing-sell")
        self.assertEqual([c["id"] for c in app.invoke.call_args.kwargs["selected"]], ["catch2", "catch3"])
        panel.render("fishing-view", fishing_example(active=True))
        self.assertFalse(panel.checked_fish)
        self.assertEqual(panel.all_button.cget("state"), "disabled")
        self.assertFalse(self.errors)

    def test_fishing_lock_buttons_follow_filtered_row_and_preserve_other_checks(self):
        app, panel = self.app, self.app.fishing
        app.tabs.select(4)
        data = fishing_example()
        data["page"].update(page=2, total=29)
        panel.render("fishing-view", data)
        panel.inventory_filter.set("普通")
        panel.refilter()
        panel.toggle_all()
        self.assertEqual(set(panel.lock_buttons), {"2", "3", "4"})
        self.assertTrue(all(b.cget("corner_radius") > 0 for b in panel.lock_buttons.values()))
        self.assertEqual(panel.lock_buttons["4"].cget("text"), "解锁")
        panel.lock_buttons["2"].invoke()
        app.invoke.assert_called_once_with("fishing-lock", account="mock", page=2, catch_id="catch2", locked=True)
        with patch.object(panel, "sync_status"), patch.object(panel, "refresh") as refresh:
            panel.render("fishing-lock", dict(account="mock", catch_id="catch2", locked=True))
            refresh.assert_called_once_with(page=2)
            self.assertEqual(panel.checked_fish, {"catch3"})
            self.assertEqual(panel.tree.set("2", "state"), "已锁定")
            self.assertEqual(panel.lock_buttons["2"].cget("text"), "解锁")
            self.assertEqual(data["page"]["sellableValue"], 258)
            panel.lock_buttons["2"].invoke()
            app.invoke.assert_called_with("fishing-lock", account="mock", page=2, catch_id="catch2", locked=False)
            panel.render("fishing-lock", dict(account="mock", catch_id="catch2", locked=False))
            self.assertEqual(panel.tree.set("2", "state"), "可出售")
            self.assertEqual(panel.checked_fish, {"catch3"})
            self.assertEqual(data["page"]["sellableValue"], 374)
        panel.render("fishing-view", fishing_example(active=True))
        self.assertTrue(all(b.cget("state") == "disabled" for b in panel.lock_buttons.values()))
        panel.render("fishing-view", fishing_example("history"))
        self.assertFalse(panel.lock_buttons)
        self.assertFalse(self.errors)

    def test_fishing_lock_buttons_stay_in_visible_rows_on_resize_and_scroll(self):
        from ui import dpi

        root, panel = self.root, self.app.fishing
        root.attributes("-alpha", 0)
        root.deiconify()
        self.app.tabs.select(4)
        panel.render("fishing-view", fishing_example())
        tree = panel.tree
        for ratio, width in ((1, 1100), (1, 940), (1.5, 1100), (1.5, 940)):
            with patch.object(dpi, "window_scale", return_value=ratio):
                dpi.set_scale(root, ratio)
                root.geometry(f"{dpi.px(width)}x{dpi.px(640)}")
                for position in (0, 1):
                    tree.yview_moveto(position)
                    root.update()
                    self.assertTrue(any(b.winfo_ismapped() for b in panel.lock_buttons.values()))
                    for key, button in panel.lock_buttons.items():
                        bounds = tree.bbox(key, "lock")
                        visible = bool(bounds and bounds[1] + bounds[3] <= tree.winfo_height())
                        self.assertEqual(bool(button.winfo_ismapped()), visible)
                        if visible:
                            x, y, w, h = bounds
                            self.assertAlmostEqual(button.winfo_x() + button.winfo_width()/2, x + w/2, delta=1)
                            self.assertAlmostEqual(button.winfo_y() + button.winfo_height()/2, y + h/2, delta=1)
        self.assertFalse(self.errors)

    def test_fishing_collection_and_spot_views(self):
        panel = self.app.fishing
        self.app.tabs.select(4)
        panel.render("fishing-view", fishing_example("collection"))
        self.assertIn("4 / 5", panel.hint.cget("text"))
        panel.search.set("虹")
        self.assertEqual(panel.tree.get_children(), ("0",))
        with patch.object(tk.Toplevel, "grab_set"):
            card = panel.show_species(panel.log_rows["0"])
            card.destroy()
        panel.place_filter.current(1)
        panel.refilter()
        self.assertFalse(panel.tree.get_children())
        panel.search.set("")
        panel.found_filter.current(2)
        panel.refilter()
        self.assertEqual(panel.tree.get_children(), ("2",))
        data = fishing_example("spots")
        data["page"] = {}
        area = data["snapshot"]["regions"][0]
        area.update(open=False, nextChangeUtc="2026-12-13T14:00:00Z")
        area["region"].update(windows=[dict(startMinute=1320, endMinute=1560)])
        panel.render("fishing-view", data)
        self.assertEqual(len(panel.log_rows), 2)
        self.assertIn("次日", panel.tree.set("0", "info"))
        self.assertEqual(panel.tree.set("0", "value"), "休渔中")
        self.assertIn(":", panel.tree.set("0", "state"))
        self.assertFalse(self.errors)

    def test_fishing_plans_and_protection_apply_only_on_save(self):
        from ui.fishing_dialogs import ProtectionDialog
        panel = self.app.fishing
        self.app.tabs.select(4)
        panel.render("fishing-view", fishing_example())
        with patch.object(tk.Toplevel, "grab_set"), patch("ui.fishing.save_options") as save:
            dialog = panel.show_plans()
            editor = dialog.edit()
            self.assertNotIn("虹鳟", " ".join(editor.target.cget("values")))
            editor.spot.current(1)
            editor.change_place()
            editor.target.current(1)
            editor.clocks[0][0].set("22")
            editor.clocks[1][0].set("02")
            editor.accept()
            self.assertEqual(dialog.rules[0]["target"], "rainbow")
            self.assertEqual(dialog.rules[0]["end"], 120)
            dialog.edit().accept()
            dialog.move(-1)
            dialog.toggle()
            self.assertFalse(dialog.rules[0]["enabled"])
            self.assertFalse(panel.options["plans"])
            dialog.modes["outside"].current(1)
            dialog.accept()
            self.assertEqual(len(panel.settings()["plans"]), 2)
            self.assertEqual(panel.settings()["outside"], "pause")
            protection = ProtectionDialog(panel)
            protection.checks["稀有"].set(False)
            protection.accept()
            self.assertEqual(panel.settings()["protected"], ["珍稀"])
            self.assertEqual(save.call_count, 2)
            panel.render("fishing-view", fishing_example("history"))
            self.assertEqual(len(panel.options["plans"]), 2)
            self.assertFalse(self.errors)

    def test_manual_bait_survives_target_change_and_refresh_and_can_return_to_auto(self):
        app, page = self.app, self.app.fishing
        app.tabs.select(4)
        page.render("fishing-view", fishing_example())
        self.assertIsNone(page.settings()["bait"])
        self.assertIn("自动匹配", page.bait.get())
        page.bait.current(page.bait_codes.index("corn"))
        page.bait.event_generate("<<ComboboxSelected>>")
        self.assertIn("性情不匹配", page.match.cget("text"))
        page.practice.invoke()
        self.assertEqual(app.invoke.call_args.kwargs["config"]["bait"], "corn")
        page.target.current(1)
        page.change_target()
        page.spot.current(1)
        page.change_spot()
        page.render("fishing-view", fishing_example("history"))
        self.assertEqual(page.spot.get(), "白鹭礁")
        self.assertIn("手动", page.bait.get())
        self.assertIn("性情匹配", page.match.cget("text"))
        app.dialog.askyesno.return_value = True
        page.primary.invoke()
        self.assertEqual(app.invoke.call_args.kwargs["config"]["bait"], "corn")
        self.assertIn("手动选饵", app.dialog.askyesno.call_args.args[1])
        page.bait.current(0)
        page.change_bait()
        self.assertIsNone(page.settings()["bait"])
        page.target.current(0)
        page.change_target()
        self.assertIn("鲜虾饵", page.bait.get())
        self.assertFalse(self.errors)

    def test_saved_bait_and_gift_depletion_disable_start_until_reselected(self):
        app, page = self.app, self.app.fishing
        app.tabs.select(4)
        data = fishing_example(active=True)
        h = data["snapshot"]
        h["specialBait"] = dict(h["rules"]["baits"][0], name="星涟饵", code="star")
        h["giftStock"]["star"] = 2
        data["config"]["bait"] = "star"
        page.render("fishing-view", data)
        self.assertIn("星涟饵", page.bait.get())
        self.assertTrue(page.bait.instate(["disabled"]))
        page.render("fishing-view", dict(data, active=False))
        h["giftStock"]["star"] = 0
        page.render("fishing-view", dict(data, active=False))
        self.assertIn("不可用", page.bait.get())
        self.assertTrue(page.bait.instate(["readonly"]))
        self.assertEqual(page.practice.cget("state"), "disabled")
        self.assertEqual(page.primary.cget("state"), "disabled")
        page.bait.current(0)
        page.change_bait()
        self.assertEqual(page.practice.cget("state"), "normal")
        self.assertEqual(page.primary.cget("state"), "normal")
        self.assertFalse(self.errors)

    def test_fishing_discards_stale_view_and_pauses_offline(self):
        app, page = self.app, self.app.fishing
        with patch("ui.fishing.token_for", return_value="dummy"), patch.object(app, "read_async") as read:
            app.origin = "https://hola.invalid"
            app.tabs.select(4)
            old = read.return_value
            page.clear()
            page.receive(old)
            old.result.assert_not_called()
            self.assertIsNone(page.data)
            with patch("ui.fishing.current_account", return_value="mock"), patch(
                "ui.fishing.fishing_status", return_value=dict(active=True)
            ):
                page.failed("fishing-view", "网络不可用")
            page.primary.invoke()
            app.invoke.assert_called_with("fishing-pause", account="mock")
            self.assertFalse(self.errors)

    def test_cancel_edit(self):
        """编辑中的原计划被取消，界面应自动退出编辑。无输入，无返回值。"""
        db = open_db(":memory:")
        self.addCleanup(db.close)
        app = self.app
        svc = Checkin(db, clock=lambda: datetime(2026, 12, 12, 8, tzinfo=BEIJING), origin="", account_key="")
        item = svc.save_normal(["2026-12-12"], "08:30", "10:00", 5)[0]
        app.draw_rows(svc.listing(), item["id"])
        app.edit()
        self.assertEqual(app.edit_id, item["id"])
        svc.cancel_selected([item["id"]])
        app.draw_rows(svc.listing(), None)
        self.assertIsNone(app.edit_id)
        self.assertEqual(app.normal_fields["dates"], [])
        self.assertFalse(self.errors)

    def test_update_and_wallet(self):
        """模拟新版通知及交易后的余额同步。无输入，无返回值。"""
        app = self.app
        future = Mock()
        future.result.return_value = dict(tag="v1.2.2", order=1, notes="更新", asset=None)
        app.updater.details()
        app.updater.finish(future)
        self.root.update_idletasks()
        self.assertFalse(self.errors)
        self.assertIn("1.2.2", app.updater.message.get())
        app.updater.later()
        self.assertIn("1.2.2", app.updater.status.get())
        app.finish_fruit("wallet", dict(balance=1280))
        app.show_balance(1275)
        self.assertEqual(app.balance_text.get(), "1,275 果果")
        self.assertFalse(self.errors)

    def test_clock_buttons(self):
        """从签到和补签的四个真实按钮打开选择器，操作秒数再确认。无输入，无返回值。"""
        app = self.app
        picker_type = d.TimeWindowDialog
        opened = []

        def open_picker(*args):
            """输入 args 为窗口、控件模块、时段和北京时间起止值等参数。返回真实选择器。"""
            picker = picker_type(*args)
            opened.append((picker.window.title(), picker.makeup))

            def choose_seconds():
                """在隐藏的真实选择器上完成一次秒值修改。无输入，无返回值。"""
                try:
                    self.assertEqual([len(row) for row in picker.wheels], [3, 3])
                    picker.wheels[0][2].step(17)
                    picker.wheels[1][1].step(1)
                    picker.wheels[1][2].step(-1)
                    picker.accept()
                finally:
                    if picker.window.winfo_exists():
                        picker.window.destroy()

            self.root.after_idle(choose_seconds)
            return picker

        with (
            patch.object(tk.Toplevel, "wait_visibility"),
            patch.object(tk.Toplevel, "grab_set"),
            patch.object(d, "TimeWindowDialog", side_effect=open_picker),
        ):
            for i, kind in enumerate(("normal", "makeup")):
                app.tabs.select(i)
                entries = getattr(app, kind + "_time_entries")
                fields = getattr(app, kind + "_fields")
                for slot in ("morning", "evening"):
                    entries[slot][-1].invoke()
                    self.assertFalse(self.errors)
                    self.assertTrue(fields[slot][0].get().endswith(":17"))
                    self.assertTrue(fields[slot][1].get().endswith(":01:59"))
                    self.assertEqual(opened[-1], ("选择" + d.SLOT_NAME[slot] + "时间段", kind == "makeup"))
                    self.assertIn((kind, slot), app.remembered_windows)
        self.assertEqual(len(opened), 4)

    def test_draft_slots_remember_selection_and_restore_after_edit(self):
        app = self.app
        app.normal_fields["dates"] = [datetime(2026, 12, 15).date()]
        app.normal_switches["morning"].invoke()
        app.save()
        self.assertEqual(app.invoke.call_args.kwargs["slot"], "evening")
        self.assertNotIn("evening_start", app.invoke.call_args.kwargs)
        app.normal_switches["evening"].invoke()
        self.assertEqual(app.save_button.cget("state"), "disabled")
        app.normal_switches["morning"].invoke()
        self.root.after_cancel(app.preference_timers["DraftSlots"][0])
        app.flush("DraftSlots")
        d.set_option.assert_called_once_with("DraftSlots", "morning")
        db = open_db(":memory:")
        self.addCleanup(db.close)
        svc = Checkin(db, clock=lambda: datetime(2026, 12, 12, 8, tzinfo=BEIJING), origin="", account_key="")
        row = svc.save_normal(["2026-12-15"], "19:00", "21:00", 5)[0]
        app.draw_rows(svc.listing(), row["id"])
        app.edit()
        self.assertEqual(app.normal_switches["evening"].cget("state"), "disabled")
        self.assertTrue(app.normal_slots["evening"].get())
        app.new_plan()
        self.assertTrue(app.normal_slots["morning"].get())
        self.assertFalse(app.normal_slots["evening"].get())
        self.assertTrue(app.normal_time_entries["evening"][-1].instate(["disabled"]))
        self.assertTrue(app.makeup_slots["evening"].get())
        self.assertFalse(self.errors)

    def test_makeup_switches_and_preview(self):
        app = self.app
        app.tabs.select(1)
        app.makeup_fields["dates"] = [datetime(2026, 12, 5).date()]
        app.makeup_switches["morning"].toggle()
        for item in app.makeup_time_entries["morning"]:
            self.assertTrue(item.instate(["disabled"]))
        app.preview()
        self.assertEqual(app.invoke.call_args.kwargs["slot"], "evening")
        app.makeup_switches["evening"].toggle()
        self.assertEqual(app.preview_button.cget("state"), "disabled")
        app.makeup_switches["morning"].toggle()
        self.assertEqual(app.makeup_fields["morning"][0].get(), "08:30")
        self.assertEqual(app.preview_button.cget("state"), "normal")
        self.assertFalse(self.errors)

    def test_time_wheel_limits_and_cancel(self):
        from datetime import time
        with patch.object(tk.Toplevel, "wait_visibility"), patch.object(tk.Toplevel, "grab_set"):
            picker = d.TimeWindowDialog(self.root, tk, d.ttk, "早签", time(8), time(9), True)
        picker.wheels[0][0].step(-1)
        self.assertEqual(picker.wheels[0][0].value, 22)
        self.assertTrue(picker.confirm.instate(["disabled"]))
        picker.accept()
        self.assertIsNone(picker.result)
        picker.wheels[0][0].step(2)
        self.assertFalse(picker.confirm.instate(["disabled"]))
        picker.cancel()
        self.assertIsNone(picker.result)

    def test_notice_keeps_full_text(self):
        app = self.app
        message = "订单完成\n" + "长通知与英文 mixed " * 70 + "最后一条"
        app.notice.set(message)
        self.root.update_idletasks()
        bar = app.notice_bar
        self.assertEqual(bar.more.winfo_manager(), "place")
        self.assertLessEqual(len(bar.summary.cget("text").splitlines()), 2)
        with patch("ui.notices.show_details") as details:
            bar.more.invoke()
            self.assertEqual(details.call_args.args[-1], message)
        app.tabs.select(2)
        app.notice.set(message)
        data = example()
        data["status"] = "后台自动刷新"
        app.farm.target = ("plots", 1, None)
        app.farm.render("farm-view", data)
        self.assertEqual(app.notice.get(), message)
        self.assertFalse(self.errors)

    def test_refresh_account_beside_cultivation(self):
        app = self.app
        refresh = app.refresh_account_button
        self.assertIs(refresh.master, app.cultivate_button.master)
        self.assertEqual(refresh.cget("border_width"), 0)
        self.assertFalse(app.account_card.winfo_children())
        with patch.object(app, "load_profile") as load:
            refresh.invoke()
            load.assert_called_once_with(force=True)
            app.invoke.assert_called_once_with("wallet", origin=app.origin)
        self.assertFalse(self.errors)

    def test_profile_load_race_and_card_redraw(self):
        app = self.app
        app.origin = "https://example.invalid"
        with patch.object(app, "read_async") as read:
            app.tabs.select(3)
            future = read.return_value
            future.result.return_value = dict(displayName="小林", userName="lin", avatarKey="owl",
                                              cardKey="night", cardName="夜色", avatarName="猫头鹰")
            app.finish_profile(future)
            card = app.account_card
            with patch.object(card, "winfo_width", return_value=680):
                card.render()
                self.assertEqual(card.art_key[-2:], ("night", "owl"))
                self.assertIn("@lin", [card.itemcget(i, "text") for i in card.find_all() if card.type(i) == "text"])
                app.load_profile(force=True)
                app.clear_fruit_view()
                app.finish_profile(future)
                self.assertFalse(card.profile)
                self.assertEqual(card.art_key[-2:], ("", ""))
        self.assertFalse(self.errors)

    def test_farm_details_tabs_are_local_and_clear_on_account_reset(self):
        from collections import Counter
        from time import time
        from core.farm import order_plan
        from core.farm_journal import day_of
        from tests.test_farm_journal import observed
        farm, data = self.app.farm, example()
        farm.target = ("orders", 1, None)
        data["allocation"] = order_plan(data["snapshot"], data["board"], {})
        farm.render("farm-view", data)
        stats = Counter(GET=8, POST=2, 出售收入=20, 购种支出=2, 订单货款=7)
        record = dict(at=time(), rows=[observed(), observed(own=True, owner="自家")], reads=2, writes=0,
                      kind="定时巡查", plan=None, status="完成", id=3)
        sample = dict(day=day_of(time()), fields={}, rounds=[record], stats=stats, error="", more=False)
        self.app.invoke.reset_mock()
        with patch("ui.farm_details.journal_data", return_value=sample), \
                patch("ui.farm_details.load_farm_settings", return_value=dict(active=None, accounts={})):
            patrol = farm.show_run_status()
            self.assertIs(farm.show_run_status(), patrol)
            self.assertFalse(patrol.tree.get_children())
            patrol.switch("runs")
            self.assertEqual(len(patrol.tree.get_children()), 2)
            patrol.filter.current(2)
            patrol.select_run()
            self.assertEqual(len(patrol.tree.get_children()), 1)
            self.assertIn("小禾", patrol.note.cget("text"))
            patrol.switch("stats")
            self.assertIn("+25 果果", patrol.summary.cget("text"))
            self.assertIn("10 次", patrol.summary.cget("text"))
            patrol.reload()
            plan = farm.open_allocation()
            self.assertEqual(len(plan.tree.get_children()), len(data["snapshot"]["plots"]))
            self.root.update_idletasks()
            self.app.invoke.assert_not_called()
            farm.clear()
            self.assertFalse(patrol.winfo_exists())
            self.assertFalse(plan.winfo_exists())
            self.assertFalse(self.errors)

    def test_neighbor_and_log_filters_keep_pagination_separate_from_automation(self):
        farm = self.app.farm
        data = example()
        data["page"] = dict(page=1, total=0, items=[])
        farm.target = ("neighbors", 1, None)
        farm.render("farm-view", data)
        farm.search.set("  小田 ")
        farm.toggle_following()
        self.app.invoke.assert_called_with("farm-view", section="neighbors", search="小田",
                                           page=1, owner=None, following=True)
        farm.go("neighbors", 2)
        self.assertTrue(self.app.invoke.call_args.kwargs["following"])
        farm.go("neighbors", 2, "another")
        self.assertNotIn("following", self.app.invoke.call_args.kwargs)
        farm.filter_logs("guard")
        self.assertEqual(self.app.invoke.call_args.kwargs["category"], "guard")
        self.assertNotIn("following", self.app.invoke.call_args.kwargs)
        farm.go("logs", 2)
        self.assertEqual(self.app.invoke.call_args.kwargs["category"], "guard")
        farm.go("breeding_logs")
        self.assertNotIn("category", self.app.invoke.call_args.kwargs)
        self.assertFalse(data["config"]["steal"])
        farm.clear()
        self.assertFalse(farm.following)
        self.assertEqual(farm.log_category, "all")

    def test_golden_collection_and_native_game_sharing(self):
        from core.goldens import collection
        farm, data = self.app.farm, example()
        snapshot = data["snapshot"]
        crop = snapshot["rules"]["crops"][1]
        snapshot["goldens"] = [dict(code="tomato", crop=crop, count=5, firstUtc=snapshot["serverUtc"],
                                    lastUtc=snapshot["serverUtc"])]
        data["golden"] = dict(rows=collection(snapshot), stats=(1, 2, True), warning="")
        farm.target = ("goldens", 1, None)
        farm.render("farm-view", data)
        self.root.update_idletasks()
        self.assertIn("累计 5 个", farm.summary.get())
        self.assertTrue(farm.tree.item("tomato", "image"))
        self.assertFalse(any("出售" in b.cget("text") for b in farm.buttons))
        with patch.object(self.app.messaging, "navigate") as show:
            farm.tree.selection_set("corn")
            farm.share_golden()
            show.assert_not_called()
            farm.tree.selection_set("tomato")
            farm.share_golden()
            self.assertEqual(show.call_args.args[0]["gameShare"]["data"], {"goldenCode": "tomato"})
            farm.share_farm()
            self.assertEqual(show.call_args.args[0]["gameShare"]["data"], {})
            farm.selected = {2}
            farm.share_plot()
            self.assertEqual(show.call_args.args[0]["gameShare"]["data"], {"seasonId": "2"})
            farm.filter_logs("golden")
            self.assertEqual(self.app.invoke.call_args.kwargs["category"], "golden")
            self.assertFalse(self.errors)

    def test_fishing_share_excludes_practice_and_uses_catch_id(self):
        panel = self.app.fishing
        with patch.object(self.app.messaging, "navigate") as show:
            for section in ("inventory", "history"):
                data = fishing_example(section)
                panel.render("fishing-view", data)
                panel.tree.selection_set("0")
                panel.share_catch()
                share = show.call_args.args[0]["gameShare"]
                self.assertEqual(share["kind"], "fishing.catch")
                item = data["page"]["items"][0]
                self.assertEqual(share["data"], {"id": item.get("catch", item)["id"]})
            panel.tree.selection_set("2")
            panel.share_catch()
            self.assertEqual(show.call_count, 2)
            self.assertFalse(self.errors)

    def test_farm_original_images_keep_rows_and_selection(self):
        data = breeding_example()
        farm = self.app.farm
        data["page"] = dict(page=1, total=1, items=data["board"]["items"])
        for item in (*data["produce"], *data["seeds"], *data["board"]["items"][0]["items"]):
            item["crop"] = data["snapshot"]["rules"]["crops"][1]
        for section in ("plant", "inventory", "shop", "orders", "history", "breeding"):
            farm.target = (section, 1, None)
            farm.render("farm-view", data)
            self.assertTrue(farm.tree.item("0", "image"))
            self.assertIn("0", farm.tree.photos)
            farm.tree.selection_set("0")
            self.assertIs(farm.pick(), farm.records["0"])
        self.assertFalse(self.errors)

    def test_farm_settings_fill_requires_crop(self):
        farm = self.app.farm
        farm.target = ("plots", 1, None)
        farm.render("farm-view", example())
        with patch.object(tk.Toplevel, "grab_set"):
            win = farm.settings()
        try:
            body = win.winfo_children()[0]
            mode, crop = [w for w in body.winfo_children() if isinstance(w, d.ttk.Combobox)]
            fill = next(w for w in body.winfo_children() if isinstance(w, tk.Checkbutton))
            mode.set("订单交付")
            self.assertFalse(crop.winfo_manager())
            fill.invoke()
            self.assertEqual(crop.winfo_manager(), "grid")
            save = body.grid_slaves(row=9)[0].winfo_children()[0]
            save.invoke()
            self.app.dialog.showinfo.assert_called_once()
            crop.current(1)
            save.invoke()
            settings = self.app.invoke.call_args.kwargs["config"]
            self.assertEqual((settings["mode"], settings["crop"], settings["spareCrop"]), ("orders", "", "tomato"))
            self.assertFalse(self.errors)
        finally:
            if win.winfo_exists():
                win.destroy()

    def test_farm_modes_explain_each_choice_and_persist_independent_sale_switches(self):
        from core.settings import FARM_MODES
        farm, data = self.app.farm, breeding_example()
        farm.target = ("plots", 1, None)
        farm.render("farm-view", data)
        with patch.object(tk.Toplevel, "grab_set"):
            win = farm.settings()
        self.addCleanup(lambda: win.destroy() if win.winfo_exists() else None)
        for mode, keyword in (("off", "保留空地"), ("crop", "指定作物"), ("orders", "订单缺口")):
            win.mode.set(FARM_MODES[mode])
            self.assertIn(keyword, win.note.cget("text"))
            self.assertIn("不自动出售", win.sale_note.cget("text"))
            win.sell.invoke()
            self.assertIn("旧库存", win.sale_note.cget("text"))
            self.assertTrue(win.sale_config()["sell"])
        win.mode.set(FARM_MODES["crop"])
        win.sell.invoke()
        win.mode.set(FARM_MODES["off"])
        self.assertTrue(win.sale_config()["sell"])
        self.app.dialog.askyesno.return_value = False
        win.confirm()
        self.app.invoke.assert_not_called()
        self.app.dialog.askyesno.return_value = True
        win.confirm()
        args = self.app.invoke.call_args
        self.assertEqual(args.args, ("farm-settings",))
        self.assertTrue(args.kwargs["config"]["sell"])
        self.assertEqual(args.kwargs["config"]["sellModes"], dict(off=True, orders=True, crop=False))
        self.assertFalse(self.errors)

    def test_breeding_settings_quote_validation_and_pause(self):
        farm, data = self.app.farm, breeding_example()
        farm.target = ("breeding", 1, None)
        farm.render("farm-view", data)
        with patch.object(tk.Toplevel, "grab_set"):
            win = farm.settings()
        self.addCleanup(lambda: win.destroy() if win.winfo_exists() else None)
        b = win.breed
        b.toggle.invoke()
        self.assertIn("不扣育种费", b.note.cget("text"))
        self.assertFalse(b.paid.winfo_manager())
        self.assertEqual(b.value(), dict(mode="collect", enabled=True))
        b.mode.set("连续育种")
        self.assertIn("继续", b.note.cget("text"))
        self.assertIn("5 果果", b.quote.cget("text"))
        self.assertEqual(b.entries["feeLimit"].get(), "5")
        self.assertFalse(b.fields["target"].winfo_manager())
        b.mode.set("目标数量育种")
        self.assertIn("库存下降", b.note.cget("text"))
        self.assertTrue(b.fields["target"].winfo_manager())
        b.entries["budget"].delete(0, "end")
        win.confirm()
        self.app.invoke.assert_not_called()
        self.assertIn("预算", self.app.dialog.showinfo.call_args.args[1])
        b.entries["budget"].insert(0, "99")
        win.confirm()
        cfg = self.app.invoke.call_args.kwargs["config"]
        self.assertIn("99 果果", self.app.dialog.askyesno.call_args.args[1])
        self.assertEqual(cfg["breeding"]["target"], 20)
        self.assertTrue(cfg["breeding"]["keepSeed"])
        data.update(config=cfg, active=True, breedingDaily=dict(starts=2, collects=1, extra=0, spent=10))
        farm.render("farm-view", data)
        self.assertIn("今日预算剩余 89 果果", farm.breeding_info.cget("text"))
        next(btn for btn in farm.buttons if btn.cget("text") == "暂停育种").invoke()
        self.app.invoke.assert_called_with("farm-pause-breeding", account=data["account"])
        self.assertFalse(self.errors)

    def test_dpi_keeps_tiles_and_clicks_aligned(self):
        from ui import dpi
        from ui.plots import PlotGrid

        selected = set()
        grid = PlotGrid(self.root, example()["snapshot"], selected, Mock())
        for ratio in (1, 1.25, 1.5, 1.75, 2, 1):
            dpi.set_scale(self.root, ratio)
            self.root.update_idletasks()
            with patch.object(grid, "winfo_width", return_value=dpi.px(930)):
                grid.draw()
                self.assertEqual(grid.cols, 3)
                icons = grid.icons.copy()
                self.assertEqual(len(icons), 6)
                for photo in icons.values():
                    self.assertEqual((photo.width(), photo.height()), (dpi.px(96), dpi.px(90)))
                selected.clear()
                grid.click(Mock(x=dpi.px(400), y=dpi.px(184)))
                self.assertEqual(selected, {5})
                self.assertEqual(grid.icons, icons)
                self.assertEqual(int(d.ttk.Style(self.root).lookup("Treeview", "rowheight")), dpi.px(43))
                self.assertEqual(self.app.normal_time_entries["morning"][-1].image.width(), dpi.px(18))
        self.assertFalse(self.errors)

    def test_neighbor_after_filter(self):
        """过滤列表后以原始地块和种植季提交确认，不能按可见行号定位。无输入，无返回值。"""
        panel = self.app.farm
        data = example()
        n = data["neighbor"]
        n["plots"][0].update(slot=12, seasonId="season-327")
        panel.target = ("neighbors", 1, "neighbor")
        panel.render("farm-view", data)
        panel.filter_visits()
        panel.tree.selection_set("0")
        panel.visit("Steal")
        job = self.app.invoke.call_args.kwargs["jobs"][0]
        self.assertEqual(job["preview"]["fields"]["itemId"], "season-327")
        self.assertEqual(job["preview"]["fields"]["slots"], [12])
        self.assertEqual(job["preview"]["fields"]["targetUserId"], "neighbor")
        self.assertFalse(self.errors)

    def test_update_failure_description(self):
        """手动检查失败时将网络原因显示在更新窗口。无输入，无返回值。"""
        panel = self.app.updater
        panel.details()
        previous = Mock()
        previous.result.return_value = dict(tag="v2.0.0", order=1, notes="测试新版", asset=None)
        panel.finish(previous)
        panel.checking_manual = True
        future = Mock()
        future.result.side_effect = d.CheckinError("连接超时")
        panel.finish(future)
        self.assertEqual(panel.check_error.get(), "连接超时")
        self.assertEqual(self.app.notice.get(), "连接超时")
        self.assertIsNone(panel.check)
        self.assertIsNone(panel.info)
        self.assertFalse(panel.bar.winfo_manager())
        frame = panel.detail_win.winfo_children()[0]
        self.assertTrue(any(isinstance(w, tk.Label) and w.cget("text") == "连接超时" for w in frame.winfo_children()))
