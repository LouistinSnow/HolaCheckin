"""在隐藏 Tk 窗口内验证所有页面，不接触真实凭据或服务。"""

from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
import tkinter as tk

from ui import desktop as d
from ui import updates
from core.checkin import Checkin
from core.storage import open_db
from core.settings import BEIJING
from tests.test_farm import example


class DesktopTests(TestCase):
    def setUp(self):
        """输入无。初始化隔离窗口，禁止网络和偏好写入，无返回值。"""
        for name, result in (
            ("load_time_windows", {}),
            ("load_cost_limit", 5),
            ("origin_setting", ""),
            ("token_for", ""),
            ("acknowledge_install", False),
            ("save_time_window", None),
            ("save_cost_limit", None),
        ):
            self.enterContext(patch.object(d, name, return_value=result))
        self.enterContext(patch.object(d.Desktop, "refresh"))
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
                    picker.parts[2].invoke()
                    picker.grid.grid_slaves(row=1, column=7)[0].invoke()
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
                    self.assertEqual(opened[-1], ("选择" + d.SLOT_NAME[slot] + "时间段", kind == "makeup"))
                    self.assertIn((kind, slot), app.remembered_windows)
        self.assertEqual(len(opened), 4)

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
        panel.checking_manual = True
        future = Mock()
        future.result.side_effect = d.CheckinError("连接超时")
        panel.finish(future)
        self.assertEqual(panel.check_error.get(), "连接超时")
        self.assertEqual(self.app.notice.get(), "连接超时")
        self.assertIsNone(panel.check)
