"""离线验证消息差量、静音策略以及前后台通知。不会弹出系统通知或播放声音。"""

from array import array
import ctypes
from datetime import datetime
from io import BytesIO
import json
import os
import tkinter as tk
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import wave

from core import notifications as n
from core.settings import CheckinError
from ui import windows_notifications as windows
from ui.message_alerts import MessageAlerts


def chat(key, unread, minute=0, **kwargs):
    return dict(id=key, name="会话" + key, preview="聊天正文", unread=str(unread),
                updatedAt=f"2026-12-18T10:{minute:02}:00Z", **kwargs)


def inbox(*rows, notices=0):
    count = sum(int(row.get("unreadMentions", 0) if row.get("muted") else row["unread"]) for row in rows)
    latest = dict(title="系统消息", excerpt="站内通知正文", createdAt="2026-12-18T10:01:00Z") if notices else None
    return dict(conversations=list(rows), unread=notices+count, unreadNotifications=str(notices),
                latestNotification=latest)


class NotificationTests(TestCase):
    def test_preferences_are_local_typed_and_round_trip(self):
        self.assertFalse(n.DEFAULTS["desktop"])
        prefs = dict(n.DEFAULTS, desktop=True, preview=False, volume=23, start="07:10")
        with patch.object(n, "set_option") as write:
            n.save_settings(prefs)
            name, payload = write.call_args.args
            self.assertEqual(json.loads(payload), prefs)
            with patch.object(n, "get_option", return_value=payload) as read:
                self.assertEqual(n.load_settings(), prefs)
                read.assert_called_once_with(name, "{}")
            for bad in (dict(volume=True), dict(volume=-1), dict(volume=101), dict(start="25:00"),
                        dict(end="01:60"), dict(enabled=1), dict(desktop="yes"), dict(token="secret")):
                with self.assertRaises(CheckinError):
                    n.save_settings({**prefs, **bad})
            write.assert_called_once()
        for invalid in ("[1,2]", "{", '{"desktop":1,"volume":1000}', None):
            with patch.object(n, "get_option", return_value=invalid):
                self.assertEqual(n.load_settings(), n.DEFAULTS)

    def test_quiet_hours_include_start_exclude_end_and_support_full_day(self):
        settings = dict(n.DEFAULTS, quiet=True)
        for start, end, hours in (("22:00", "08:00", [*range(8), 22, 23]),
                                  ("09:00", "12:00", [9, 10, 11]), ("00:00", "00:00", list(range(24)))):
            settings.update(start=start, end=end)
            self.assertEqual([h for h in range(24) if n.silenced(settings, datetime(2026, 12, 18, h))], hours)
        settings["quiet"] = False
        self.assertFalse(n.silenced(settings))
        settings["enabled"] = False
        self.assertTrue(n.silenced(settings))

    def test_first_sync_history_refresh_and_read_are_silent_even_with_same_total(self):
        tracker = n.InboxChanges()
        initial = inbox(chat("a", 2), notices=1)
        self.assertEqual(tracker.update(initial), [])
        self.assertEqual(tracker.update(initial), [])
        changed = inbox(chat("a", 0), chat("b", 2, 3), notices=1)
        self.assertEqual(changed["unread"], initial["unread"])
        arrival, = tracker.update(changed)
        self.assertEqual((arrival.chat, arrival.count), ("b", 2))
        self.assertEqual(arrival.content(2, True), ("2 条新消息 · 会话b", "聊天正文"))
        self.assertEqual(tracker.update(changed), [])
        self.assertEqual(tracker.update(inbox()), [])
        notice, = tracker.update(inbox(notices=3))
        self.assertIsNone(notice.destination()["chat"])
        self.assertEqual(notice.content(3, False), ("Hola · 消息中心", "你有 3 条新消息"))

    def test_muted_messages_and_unmuting_do_not_replay_history(self):
        tracker = n.InboxChanges()
        tracker.update(inbox())
        self.assertEqual(tracker.update(inbox(chat("c", 5, muted=True))), [])
        self.assertEqual(tracker.update(inbox(chat("c", 5, muted=False))), [])
        item, = tracker.update(inbox(chat("c", 7, muted=True, unreadMentions="1")))
        self.assertTrue(item.mention)
        self.assertEqual(item.count, 1)
        self.assertNotIn("聊天正文", item.body)

    def test_channels_ignore_muted_history_and_compare_latest_ids(self):
        def data(name, muted=False, ident="a"):
            return dict(id=name, muted=muted, unread="2", latest=dict(id=ident, read=False, title=name))
        tracker = n.InboxChanges()
        tracker.update(dict(inbox(), notificationChannels=[data("wallet", True), data("farm")]))
        latest = dict(inbox(), notificationChannels=[data("wallet", True, "b"), data("farm", False, "c")])
        notice, = tracker.update(latest)
        self.assertEqual((notice.channel, notice.count, notice.destination()["noticeId"]), ("farm", 1, "c"))
        self.assertEqual(notice.destination()["channel"], "farm")
        latest["notificationChannels"][0]["muted"] = False
        self.assertEqual(tracker.update(latest), [])
        self.assertEqual(tracker.update(dict(inbox(), notificationChannels=[])), [])

    def test_unmute_does_not_replay_unobserved_muted_history(self):
        tracker = n.InboxChanges()
        def state(muted, count):
            channel = dict(id="farm", muted=muted, unread=count, latest=dict(id=str(count), read=False))
            return dict(inbox(), notificationChannels=[channel])
        tracker.update(state(True, 1))
        self.assertEqual(tracker.unread[("channel", "farm")], 0)
        self.assertEqual(tracker.update(state(False, 5)), [])
        self.assertEqual(tracker.unread[("channel", "farm")], 5)
        arrival, = tracker.update(state(False, 6))
        self.assertEqual(arrival.count, 1)
        self.assertEqual(arrival.destination()["channel"], "farm")

    def test_replaced_chat_unread_with_same_count(self):
        tracker = n.InboxChanges()
        tracker.update(inbox(chat("a", 1, lastUnreadSequence="9")))
        row, = tracker.update(inbox(chat("a", 1, lastUnreadSequence="10")))
        self.assertEqual(row.count, 1)

    def test_volume_changes_sample_amplitude_without_changing_duration(self):
        def peak(volume):
            with wave.open(BytesIO(windows.chime(volume))) as sound:
                self.assertAlmostEqual(sound.getnframes()/sound.getframerate(), .42, places=3)
                return max(array("h", sound.readframes(sound.getnframes())))

        self.assertEqual(peak(0), 0)
        self.assertGreater(peak(50), 0)
        self.assertAlmostEqual(peak(100), peak(50)*2, delta=1)


class DeliveryTests(TestCase):
    def setUp(self):
        self.app = Mock(closing=False)
        self.navigate = Mock()
        with patch.object(n, "load_settings", return_value=n.DEFAULTS.copy()):
            self.alerts = MessageAlerts(self.app, self.navigate)
        self.alerts.desktop = Mock()
        self.alerts.show_popup = Mock()
        self.foreground = self.enterContext(patch.object(windows, "foreground", return_value=True))
        self.alerts.update(inbox())

    def test_muting_a_channel_clears_pending_desktop_and_sound(self):
        farm = dict(id="farm", unread=1, muted=False, latest=dict(id="origin", read=False))
        data = dict(inbox(), notificationChannels=[farm])
        self.alerts.update(data)
        self.assertIn(("channel", "farm"), self.alerts.pending)
        self.alerts.update(dict(inbox(), notificationChannels=[dict(farm, muted=True)]))
        self.alerts.deliver()
        self.alerts.show_popup.assert_not_called()
        self.alerts.desktop.show.assert_not_called()
        self.app.read_async.assert_not_called()

    def test_burst_is_merged_and_click_goes_to_latest(self):
        alerts = self.alerts
        alerts.update(inbox(chat("a", 1)))
        alerts.update(inbox(chat("a", 2), chat("b", 1, 2), notices=2))
        self.app.root.after.assert_called_once()
        alerts.deliver()
        alerts.show_popup.assert_called_once_with("5 条新消息 · 会话b", "聊天正文")
        self.app.read_async.assert_called_once()
        self.assertEqual(self.app.read_async.call_args.kwargs, {"volume": 50})
        alerts.desktop.show.assert_not_called()
        alerts.open()
        self.navigate.assert_called_once_with(dict(chat="b", at="2026-12-18T10:02:00Z", mention=False))
        alerts.open()
        self.navigate.assert_called_once()

    def test_background_opt_in_preview_and_sound_are_independent(self):
        alerts = self.alerts
        self.foreground.return_value = False
        alerts.settings["sound"] = False
        alerts.update(inbox(chat("c", 1)))
        alerts.deliver()
        alerts.desktop.show.assert_not_called()
        alerts.settings.update(desktop=True, preview=False)
        alerts.update(inbox(chat("c", 2, 3)))
        alerts.deliver()
        alerts.desktop.show.assert_called_once_with("Hola · 消息中心", "你有 1 条新消息", alerts.open)
        alerts.show_popup.assert_not_called()
        self.app.read_async.assert_not_called()
        alerts.desktop.show.call_args.args[2]()
        self.assertEqual(self.navigate.call_args.args[0]["chat"], "c")

    def test_read_before_delivery_reset_and_quiet_hours_clear_pending(self):
        alerts = self.alerts
        alerts.update(inbox(chat("c", 1)))
        alerts.update(inbox())
        alerts.deliver()
        alerts.update(inbox(chat("c", 1)))
        alerts.reset()
        alerts.update(inbox(chat("other", 15)))
        self.assertFalse(alerts.pending)
        alerts.settings.update(quiet=True, start="08:00", end="08:00")
        alerts.update(inbox(chat("other", 16)))
        alerts.settings.update(quiet=False)
        alerts.update(inbox(chat("other", 16)))
        self.assertFalse(alerts.pending)
        self.app.read_async.assert_not_called()
        alerts.show_popup.assert_not_called()

    def test_rejected_desktop_notification_falls_back_once_without_replaying_sound(self):
        alerts = self.alerts
        alerts.settings.update(desktop=True, preview=False)
        alerts.desktop.show.return_value = False
        self.foreground.return_value = False
        alerts.update(inbox(chat("a", 1)))
        alerts.deliver()
        alerts.resume()
        alerts.show_popup.assert_not_called()
        self.foreground.return_value = True
        alerts.resume()
        alerts.resume()
        alerts.show_popup.assert_called_once_with("Hola · 消息中心", "你有 1 条新消息")
        self.app.read_async.assert_called_once()
        self.foreground.return_value = False
        alerts.update(inbox(chat("a", 2)))
        alerts.deliver()
        alerts.update(inbox())
        self.foreground.return_value = True
        alerts.resume()
        alerts.show_popup.assert_called_once()

    @skipUnless(os.name == "nt", "Windows 通知回调")
    def test_shell_callback_uses_current_icon_and_ignores_late_clicks(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        shell = self.enterContext(patch.object(windows, "_notify"))
        notification = windows.TrayIcon(root, Mock(), Mock(), Mock())
        self.addCleanup(notification.close)
        notification.register("Hola")
        notification.show("💚"*45, "测试", self.navigate)
        data = notification.data
        self.assertEqual(len(data.title), 31)
        self.assertTrue(data.info_flags & 0x10)  # 系统通知静音，应用根据偏好播放提示音。
        self.assertEqual([c.args[0] for c in shell.call_args_list], [0, 4, 1])
        def post_click(uid):
            self.assertTrue(ctypes.windll.user32.PostMessageW(ctypes.c_void_p(data.hwnd), notification.MESSAGE,
                                                             0, uid << 16 | notification.BALLOON_CLICK))
            root.after(180, root.quit)
            root.mainloop()

        post_click(data.uid + 1)
        self.navigate.assert_not_called()
        post_click(data.uid)
        self.navigate.assert_called_once()
        notification.dismiss()
        self.assertTrue(notification.registered)
        self.assertEqual(data.body, "")
        post_click(data.uid)
        self.navigate.assert_called_once()
        notification.close()
        self.assertEqual(shell.call_args.args[0], notification.NIM_DELETE)
