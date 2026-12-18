"""使用实际的隐藏窗口和 Win32 消息，只替换 Shell 投递，测试过程不触发真实通知。"""

import ctypes
import os
from types import SimpleNamespace
import tkinter as tk
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from ui import windows_notifications as windows
from ui.tray import SystemTray


@skipUnless(os.name == "nt", "Windows 托盘")
class TrayTests(TestCase):
    def setUp(self):
        self.send = self.enterContext(patch.object(windows, "_notify"))
        self.root = tk.Tk()
        self.root.attributes("-alpha", 0)
        self.addCleanup(self.root.destroy)
        self.app = SimpleNamespace(root=self.root, close_action=tk.StringVar(self.root, "tray"),
                                   messaging=Mock(ready=True), tabs=Mock(), close=Mock(),
                                   notice=tk.StringVar(self.root))
        self.tray = SystemTray(self.app)
        self.root.protocol("WM_DELETE_WINDOW", self.tray.window_close)
        self.icon = self.tray.icon
        self.addCleanup(self.tray.close)
        self.root.update()

    def click_close(self):
        self.post(windows.window_handle(self.root).value, 0x0010, 0, 0)  # WM_CLOSE

    def hide_in_tray(self):
        self.click_close()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertTrue(self.tray.hidden)
        self.assertTrue(self.icon.registered)

    def dispatch(self, event, point=0):
        data = self.icon.data
        self.post(data.hwnd, self.icon.MESSAGE, point, (data.uid << 16) | event)

    def post(self, hwnd, message, wp, lp):
        # SendMessageW 和 update() 无法覆盖 Tk 主循环中异步接收 Shell 事件的崩溃。
        self.assertTrue(ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), message, wp, lp))
        self.root.after(180, self.root.quit)
        self.root.mainloop()

    def test_repeated_async_clicks_restore_and_leave_mainloop_alive(self):
        for event in (self.icon.SELECT, self.icon.KEY_SELECT, self.icon.SELECT):
            self.hide_in_tray()
            self.dispatch(event)
            self.assertTrue(self.root.winfo_viewable())
            self.assertEqual(self.root.state(), "normal")
            self.assertFalse(self.tray.hidden)
            self.assertFalse(self.icon.registered)
            self.assertIsNone(self.icon._timer)

    def test_replaced_icon_drops_pending_click(self):
        self.hide_in_tray()
        old = self.icon.data
        ctypes.windll.user32.SendMessageW(ctypes.c_void_p(old.hwnd), self.icon.MESSAGE, 0,
                                          (old.uid << 16) | self.icon.SELECT)
        self.tray.restart()
        self.dispatch(self.icon.BALLOON_SHOW)
        self.assertTrue(self.tray.hidden)
        self.assertTrue(self.icon.shown)
        self.dispatch(self.icon.SELECT)
        self.assertTrue(self.root.winfo_viewable())

    def test_one_icon_across_close_notifications_read_and_restore(self):
        self.hide_in_tray()
        self.app.messaging.sync_activity.assert_called_once()
        self.tray.count(17)
        self.assertIn("17", self.icon.data.tip)
        opened = Mock()
        self.assertTrue(self.tray.show("测试", "新消息", opened))
        self.dispatch(self.icon.BALLOON_SHOW)
        self.assertTrue(self.icon.shown)
        self.dispatch(self.icon.BALLOON_CLICK)
        opened.assert_called_once()
        self.tray.dismiss()
        self.tray.count(0)
        self.assertTrue(self.icon.registered)
        self.assertEqual(self.icon.data.body, "")
        self.assertNotIn("17", self.icon.data.tip)
        self.assertEqual([x.args[0] for x in self.send.call_args_list].count(self.icon.NIM_ADD), 1)
        self.dispatch(self.icon.SELECT)
        self.assertFalse(self.tray.hidden)
        self.assertEqual(self.root.state(), "normal")
        self.assertFalse(self.icon.registered)

    def test_right_click_actions_and_zoomed_restore(self):
        self.root.state("zoomed")
        self.root.update()
        self.hide_in_tray()
        with patch.object(self.icon, "choose", side_effect=lambda x, y, actions: actions[1][1]) as choose:
            self.dispatch(self.icon.CONTEXT_MENU, (81 << 16) | 0xfff0)
            self.assertEqual(choose.call_args.args[:2], (-16, 81))
        self.app.tabs.select.assert_called_once_with(5)
        self.assertEqual(self.root.state(), "zoomed")
        self.hide_in_tray()
        with patch.object(self.icon, "choose", side_effect=lambda x, y, actions: actions[-1][1]):
            self.dispatch(self.icon.CONTEXT_MENU)
        self.app.close.assert_called_once()

    def test_minimize_stays_on_taskbar_for_both_close_actions(self):
        for action in ("tray", "exit"):
            self.app.close_action.set(action)
            self.root.iconify()
            self.root.update()
            self.send.assert_not_called()
            self.app.close.assert_not_called()
            self.assertFalse(self.tray.hidden)
            self.assertEqual(self.root.state(), "iconic")
            self.root.deiconify()
            self.root.update()
        self.assertEqual(self.app.messaging.sync_activity.call_count, 2)

    def test_exit_action_bypasses_tray(self):
        self.app.close_action.set("exit")
        self.click_close()
        self.app.close.assert_called_once_with()
        self.send.assert_not_called()
        self.assertFalse(self.tray.hidden)

    def test_failed_registration_retains_taskbar_button(self):
        self.send.side_effect = ctypes.WinError(5)
        self.click_close()
        self.assertIn("错误 5", self.app.notice.get())
        self.assertIsNone(self.icon.data)
        self.assertFalse(self.tray.hidden)
        self.assertEqual(self.root.state(), "iconic")

    def test_taskbar_recreated_reregisters_or_restores_window(self):
        self.hide_in_tray()
        old = self.icon.data
        message = ctypes.windll.user32.RegisterWindowMessageW("TaskbarCreated")
        self.post(old.hwnd, message, 0, 0)
        self.assertTrue(self.tray.hidden)
        self.assertTrue(self.icon.registered)
        self.assertNotEqual(self.icon.data.uid, old.uid)
        self.send.side_effect = ctypes.WinError(5)
        self.tray.restart()
        self.assertFalse(self.tray.hidden)
        self.assertEqual(self.root.state(), "normal")

    def test_lost_icon_retry_does_not_duplicate_notification(self):
        self.hide_in_tray()
        self.send.reset_mock()
        self.send.side_effect = [ctypes.WinError(2), None, None, None, None]
        self.assertTrue(self.tray.show("Hola", "内容", Mock()))
        self.assertEqual([c.args[0] for c in self.send.call_args_list], [1, 2, 0, 4, 1])
        self.send.side_effect = None
        self.assertTrue(self.icon.registered)
        self.assertTrue(self.tray.hidden)

    def test_sizes_follow_windows_metrics_even_when_scale_changes_in_tray(self):
        user = ctypes.windll.user32
        user.LoadImageW.restype = ctypes.c_void_p
        metrics = {49:20, 50:20, 11:40, 12:40}
        with (patch.object(user, "GetSystemMetrics", side_effect=metrics.__getitem__),
              patch.object(user, "LoadImageW", wraps=user.LoadImageW) as load):
            self.hide_in_tray()
            self.tray.show("Hola", "125%", Mock())
            metrics.update({11:48, 12:48})
            self.tray.show("Hola", "150%", Mock())
            self.assertEqual([call.args[3:5] for call in load.call_args_list], [(20,20), (40,40), (48,48)])
            self.assertIsNone(self.icon.data.balloon_icon)

    def test_rejected_balloon_size_falls_back_without_removing_tray_icon(self):
        self.hide_in_tray()
        attempts = []
        def send(op, data):
            attempts.append((op, data.info_flags, bool(data.balloon_icon)))
            if len(attempts)==1:
                raise ctypes.WinError(1462)
        self.send.side_effect = send
        self.assertTrue(self.tray.show("Hola", "系统图标", Mock()))
        self.assertEqual(attempts, [(1,0xb4,True), (1,0x91,False)])
        self.assertTrue(self.tray.hidden)
        self.assertTrue(self.icon.registered)
