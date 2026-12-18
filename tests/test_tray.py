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
        self.app = SimpleNamespace(root=self.root, minimize_to_tray=tk.BooleanVar(self.root, True),
                                   messaging=Mock(ready=True), tabs=Mock(), close=Mock(),
                                   notice=tk.StringVar(self.root))
        self.tray = SystemTray(self.app)
        self.icon = self.tray.icon
        self.addCleanup(self.tray.close)
        self.root.update()

    def minimize(self):
        self.root.iconify()
        self.root.update()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertTrue(self.tray.hidden)
        self.assertTrue(self.icon.registered)

    def dispatch(self, event, point=0):
        data = self.icon.data
        ctypes.windll.user32.SendMessageW(ctypes.c_void_p(data.hwnd), self.icon.MESSAGE, point,
                                          (data.uid << 16) | event)
        self.root.update()

    def test_one_icon_across_minimize_notifications_read_and_restore(self):
        self.minimize()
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
        self.minimize()
        with patch.object(self.icon, "choose", side_effect=lambda x, y, actions: actions[1][1]) as choose:
            self.dispatch(self.icon.CONTEXT_MENU, (81 << 16) | 0xfff0)
            self.assertEqual(choose.call_args.args[:2], (-16, 81))
        self.app.tabs.select.assert_called_once_with(5)
        self.assertEqual(self.root.state(), "zoomed")
        self.minimize()
        with patch.object(self.icon, "choose", side_effect=lambda x, y, actions: actions[-1][1]):
            self.dispatch(self.icon.CONTEXT_MENU)
        self.app.close.assert_called_once()

    def test_disabled_or_failed_registration_retains_taskbar_button(self):
        self.app.minimize_to_tray.set(False)
        self.root.iconify()
        self.root.update()
        self.send.assert_not_called()
        self.assertEqual(self.root.state(), "iconic")
        self.app.minimize_to_tray.set(True)
        self.send.side_effect = ctypes.WinError(5)
        self.tray.minimize()
        self.assertIn("错误 5", self.app.notice.get())
        self.assertIsNone(self.icon.data)
        self.assertFalse(self.tray.hidden)
        self.assertEqual(self.root.state(), "iconic")

    def test_taskbar_recreated_reregisters_or_restores_window(self):
        self.minimize()
        old = self.icon.data
        message = ctypes.windll.user32.RegisterWindowMessageW("TaskbarCreated")
        ctypes.windll.user32.SendMessageW(ctypes.c_void_p(old.hwnd), message, 0, 0)
        self.root.update()
        self.assertTrue(self.tray.hidden)
        self.assertTrue(self.icon.registered)
        self.assertNotEqual(self.icon.data.uid, old.uid)
        self.send.side_effect = ctypes.WinError(5)
        self.tray.restart()
        self.assertFalse(self.tray.hidden)
        self.assertEqual(self.root.state(), "normal")

    def test_lost_icon_retry_does_not_duplicate_notification(self):
        self.minimize()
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
            self.minimize()
            self.tray.show("Hola", "125%", Mock())
            metrics.update({11:48, 12:48})
            self.tray.show("Hola", "150%", Mock())
            self.assertEqual([call.args[3:5] for call in load.call_args_list], [(20,20), (40,40), (48,48)])
            self.assertIsNone(self.icon.data.balloon_icon)

    def test_rejected_balloon_size_falls_back_without_removing_tray_icon(self):
        self.minimize()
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
