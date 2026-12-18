"""Windows 原生通知、窗口前后台判断和独立音量的短提示音。"""

from array import array
from collections import deque
import ctypes as ct
from ctypes import wintypes as wt
from io import BytesIO
from math import exp, pi, sin
import os
import wave

from core.settings import ICON_PATH


def window_handle(root):
    user = ct.windll.user32
    user.GetAncestor.restype = wt.HWND
    return wt.HWND(user.GetAncestor(wt.HWND(root.winfo_id()), 2))  # GA_ROOT


def foreground(root):
    if root.state() in ("iconic", "withdrawn"):
        return False
    if os.name != "nt":
        return root.focus_displayof() is not None
    # 焦点落在嵌入的 WebView2 进程时，Tk 的 focus_get 可能为空。
    user = ct.windll.user32
    user.GetForegroundWindow.restype = wt.HWND
    main = window_handle(root)
    return main.value == user.GetAncestor(wt.HWND(user.GetForegroundWindow()), 3)  # GA_ROOTOWNER


def activate(root):
    if root.state() in ("iconic", "withdrawn"):
        root.deiconify()
    root.lift()
    if os.name == "nt":
        ct.windll.user32.SetForegroundWindow(window_handle(root))


def chime(volume):
    """在内存中生成两个衰减的音符，不改动系统混音器，也不依赖外部音频文件。"""
    rate = 22050
    samples = array("h")
    for i in range(int(rate * .42)):
        t = i / rate
        sample = 0
        for start, hz in ((0, 783.99), (.09, 1046.5)):
            x = t - start
            if x > 0:
                sample += min(1, x * 180) * exp(-14*x) * sin(2*pi*hz*x)
        samples.append(round(sample * volume * 165))
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(samples.tobytes())
    return buffer.getvalue()


def play_sound(volume):
    # SND_MEMORY 只能同步播放，由后台线程调用。
    if volume and os.name == "nt":
        import winsound

        winsound.PlaySound(chime(volume), winsound.SND_MEMORY | winsound.SND_NODEFAULT)


class _NotifyIconData(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("hwnd", wt.HWND), ("uid", wt.UINT), ("flags", wt.UINT),
        ("callback", wt.UINT), ("icon", wt.HICON), ("tip", wt.WCHAR * 128),
        ("state", wt.DWORD), ("mask", wt.DWORD), ("body", wt.WCHAR * 256),
        ("version", wt.UINT), ("title", wt.WCHAR * 64), ("info_flags", wt.DWORD),
        ("guid", ct.c_byte * 16), ("balloon_icon", wt.HICON),
    ]


def _truncate(text, units):
    # Windows 的长度单位为 UTF-16 码元，截断时保留完整表情。
    return text.encode("utf-16-le")[:2*units].decode("utf-16-le", errors="ignore")


if os.name == "nt":
    _shell_notify = ct.WinDLL("shell32", use_last_error=True).Shell_NotifyIconW
    _shell_notify.argtypes = (wt.DWORD, ct.POINTER(_NotifyIconData))
    _shell_notify.restype = wt.BOOL


def _notify(operation, data):
    # 使用线程私有的 last_error，避免错误码被随后释放图标的调用覆盖。
    ct.set_last_error(0)
    if not _shell_notify(operation, ct.byref(data)):
        raise ct.WinError(ct.get_last_error())


def _load_icon(large):
    # NIIF_LARGE_ICON 要求 SM_CXICON × SM_CYICON。托盘使用 SM_CXSMICON × SM_CYSMICON。
    user = ct.windll.user32
    user.LoadImageW.restype = wt.HICON
    metric = 11 if large else 49
    return user.LoadImageW(None, str(ICON_PATH), 1, user.GetSystemMetrics(metric),
                           user.GetSystemMetrics(metric + 1), 0x10)


class TrayIcon:
    """一个窗口、一个任务栏图标。通知更新不影响最小化后的恢复入口。"""

    MESSAGE = 0x8001  # WM_APP + 1
    NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
    SELECT, KEY_SELECT, BALLOON_SHOW, BALLOON_CLICK = 0x400, 0x401, 0x402, 0x405
    CONTEXT_MENU = 0x7b  # WM_CONTEXTMENU

    def __init__(self, root, restore, menu, restart):
        self.root, self.restore, self.menu, self.restart = root, restore, menu, restart
        self.data = self.proc = self.clicked = None
        self.registered = self.shown = False
        self.serial = 0
        self._timer = None

    def register(self, tooltip):
        if self.registered:
            return
        try:
            self._register(tooltip)
        except Exception:
            self.close()
            raise

    def _register(self, tooltip):
        user, controls = ct.windll.user32, ct.windll.comctl32
        # TaskbarCreated 广播只发给顶层窗口。这个隐藏窗口独立于主窗和消息页。
        created = user.RegisterWindowMessageW("TaskbarCreated")
        user.CreateWindowExW.restype = wt.HWND
        hwnd = user.CreateWindowExW(0, "STATIC", "Hola", 0x80000000, 0, 0, 0, 0,
                                    None, None, None, None)  # WS_POPUP，不可见
        if not hwnd:
            raise ct.WinError()
        self.serial = self.serial % 65535 + 1
        self.data = data = _NotifyIconData(size=ct.sizeof(_NotifyIconData), hwnd=hwnd, uid=self.serial,
                                            callback=self.MESSAGE, version=4, tip=tooltip)
        controls.DefSubclassProc.restype = wt.LPARAM
        data.icon = _load_icon(large=False)
        if not data.icon:
            raise ct.WinError()

        # Windows 可在 Tcl 正在处理消息时调用此窗口过程。这里连 after_idle 也不能调用，
        # 否则重入 _tkinter 会丢失线程状态。每次注册独立排队，由 Tk 主循环取走操作。
        pending = deque()
        enqueue = pending.append

        @ct.WINFUNCTYPE(wt.LPARAM, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.WPARAM, wt.WPARAM)
        def procedure(hwnd, msg, wp, lp, _subclass, _ref):
            if created and msg == created:
                enqueue(self.restart)
                return 0
            if msg == self.MESSAGE:
                uid, event = (lp >> 16) & 0xffff, lp & 0xffff
                if uid != data.uid:
                    return 0
                if event in (self.SELECT, self.KEY_SELECT):
                    enqueue(self.restore)
                elif event == self.CONTEXT_MENU:
                    x, y = ct.c_short(wp).value, ct.c_short(wp >> 16).value
                    enqueue(lambda: self.menu(x, y))
                elif event == self.BALLOON_SHOW:
                    self.shown = True
                elif event == self.BALLOON_CLICK and self.clicked:
                    clicked = self.clicked
                    enqueue(lambda: clicked() if self.clicked is clicked else None)
                return 0
            return controls.DefSubclassProc(wt.HWND(hwnd), msg, wt.WPARAM(wp), wt.LPARAM(lp))

        if not controls.SetWindowSubclass(wt.HWND(hwnd), procedure, 1, 0):
            raise ct.WinError()
        self.proc = procedure
        data.flags = 0x01 | 0x02 | 0x04 | 0x80  # MESSAGE | ICON | TIP | SHOWTIP
        _notify(self.NIM_ADD, data)
        self.registered = True
        _notify(self.NIM_SETVERSION, data)
        self._timer = self.root.after(50, self._dispatch, data, pending)

    def _dispatch(self, data, pending):
        self._timer = None
        try:
            while self.data is data and pending:
                callback = pending.popleft()
                callback()
        finally:
            # 恢复、退出或重建任务栏可能在回调中注销旧图标。
            if self.data is data:
                self._timer = self.root.after(50, self._dispatch, data, pending)

    def tooltip(self, text):
        self.data.flags = 0x04 | 0x80  # TIP | SHOWTIP
        self.data.tip = text
        _notify(self.NIM_MODIFY, self.data)

    def show(self, title, body, clicked):
        data = self.data
        data.flags = 0x10  # NIF_INFO
        data.title, data.body = _truncate(title, 63), _truncate(body, 255)
        self.clicked, self.shown = clicked, False
        data.info_flags = 0x10 | 0x80  # NOSOUND | RESPECT_QUIET_TIME
        # 窗口最小化期间也可能切换屏幕缩放，每次通知重新取尺寸。
        if body:
            data.balloon_icon = _load_icon(large=True)
            if data.balloon_icon:
                try:
                    data.info_flags |= 0x04 | 0x20  # USER | LARGE_ICON
                    _notify(self.NIM_MODIFY, data)
                    return
                except OSError as exc:
                    if getattr(exc, "winerror", None) != 1462:  # ERROR_INCORRECT_SIZE
                        raise
                finally:
                    ct.windll.user32.DestroyIcon(wt.HICON(data.balloon_icon))
                    data.balloon_icon = None
            # 图标加载失败或发送时系统尺寸已改变，仍可使用 Windows 信息图标。
            data.info_flags = 0x01 | 0x10 | 0x80
        _notify(self.NIM_MODIFY, data)

    def dismiss(self):
        if self.registered and self.clicked:
            self.show("", "", None)

    def choose(self, x, y, entries):
        """在托盘位置打开原生菜单，返回选中的命令，取消时返回 None。"""
        user = ct.windll.user32
        user.CreatePopupMenu.restype = wt.HMENU
        menu = wt.HMENU(user.CreatePopupMenu())
        hwnd = wt.HWND(self.data.hwnd)
        try:
            for index, (name, _) in enumerate(entries, 1):
                user.AppendMenuW(menu, 0 if name else 0x800, wt.WPARAM(index), name)
            user.SetForegroundWindow(hwnd)
            # TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_RIGHTALIGN | TPM_BOTTOMALIGN
            selected = user.TrackPopupMenuEx(menu, 0x12a, x, y, hwnd, None)
            user.PostMessageW(hwnd, 0, 0, 0)
            return entries[selected-1][1] if selected else None
        finally:
            user.DestroyMenu(menu)

    def close(self):
        if self.data is None:
            return
        data, self.data = self.data, None
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        if self.registered:
            try:
                _notify(self.NIM_DELETE, data)
            except OSError:
                pass  # 资源管理器已重启，原图标已不存在。
        self.registered = self.shown = False
        if self.proc:
            ct.windll.comctl32.RemoveWindowSubclass(wt.HWND(data.hwnd), self.proc, 1)
        ct.windll.user32.DestroyWindow(wt.HWND(data.hwnd))
        if data.icon:
            ct.windll.user32.DestroyIcon(wt.HICON(data.icon))
        self.clicked = self.proc = None
