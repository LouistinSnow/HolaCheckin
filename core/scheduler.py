"""在当前 Windows 登录会话中注册一次性签到及农场、渔场后台任务。"""

import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone
from math import ceil

from core.settings import CheckinError, SECOND, FARM_TASK, FISHING_TASK, FROZEN, SCRIPT


@contextmanager
def task_lock(name, title, wait_ms=0):
    """后台任务和桌面共用一个按用户与业务区分的 Windows 互斥锁。"""
    from ctypes import WinDLL, WinError, get_last_error, wintypes

    system = WinDLL("kernel32", use_last_error=True)
    system.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    system.CreateMutexW.restype = wintypes.HANDLE
    system.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    system.WaitForSingleObject.restype = wintypes.DWORD
    system.ReleaseMutex.argtypes = system.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = system.CreateMutexW(None, False, "Global\\" + name)
    if not handle:
        raise WinError(get_last_error())
    try:
        result = system.WaitForSingleObject(handle, wait_ms)
        if result == 258:
            raise CheckinError(f"{title}正在处理上一轮操作，请稍后再试。")
        if result not in (0, 128):  # 上一进程异常退出后，接管互斥锁并核对请求。
            raise WinError(get_last_error())
        try:
            yield
        finally:
            system.ReleaseMutex(handle)
    finally:
        system.CloseHandle(handle)


def ps_literal(value):
    """引用一个标量 PowerShell 字符串 value，返回无单位的单引号字面量。"""
    return "'" + str(value).replace("'", "''") + "'"


class WindowsScheduler:
    """登记和清理当前用户的 Windows 任务。"""

    def run_ps(self, script, items=None):
        """运行标量 PowerShell 命令串 script。items 为可选 N 项任务信息，均无单位。成功时无返回值。"""
        setup = "$ErrorActionPreference='Stop'\n$ProgressPreference='SilentlyContinue'\n[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"
        command = (
            setup
            + "try {\n"
            + script
            + "\n} catch {\n[Console]::Error.WriteLine($_.Exception.Message)\nexit 1\n}"
        )
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            result = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                input=json.dumps(items, ensure_ascii=True) if items else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CheckinError(f"无法操作 Windows 任务计划程序（{type(exc).__name__}）。") from None
        if result.returncode:
            detail = " ".join(result.stderr.split())[:300]
            raise CheckinError(f"Windows 任务计划程序操作失败。{detail}")

    def task_action(self, worker):
        """生成任务动作。worker 为 N 个无量纲命令参数，返回一段 PowerShell 动作定义。"""
        executable = Path(sys.executable)
        if FROZEN:
            working_directory = executable.parent
        else:
            pythonw = executable.with_name("pythonw.exe")
            if pythonw.is_file():
                executable = pythonw
            working_directory = SCRIPT.parent
            worker = ["-B", str(SCRIPT), *worker]
        arguments = subprocess.list2cmdline(worker)
        return f"$action = New-ScheduledTaskAction -Execute {ps_literal(executable)} -Argument {ps_literal(arguments)} -WorkingDirectory {ps_literal(working_directory)}"

    def register(self, row, revision, run_at):
        """登记一条计划。row 为记录，revision 为整数版本（无单位），run_at 为 UTC+8 时间，精度秒。无返回值。"""
        self.register_many([(row, revision, run_at)])

    def register_many(self, tasks):
        """批量登记。输入 tasks 为 N 组计划记录、无单位版本和 UTC+8 触发时刻（秒）。无返回值。"""
        items = []
        for row, revision, run_at in tasks:
            end = datetime.fromisoformat(row["window_end"]) + SECOND
            items.append(
                {
                    "id": row["id"],
                    "revision": revision,
                    "at": run_at.isoformat(timespec="seconds"),
                    "end": end.isoformat(timespec="seconds"),
                }
            )
        # JSON 从标准输入传递，避免多日排程受 Windows 命令行长度限制。
        action = self.task_action(["_run"])
        self.run_ps(
            f"""
$items = [Console]::In.ReadToEnd() | ConvertFrom-Json
{action}
$base = $action.Arguments
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -DeleteExpiredTaskAfter (New-TimeSpan -Days 1)
foreach ($item in $items) {{
    $trigger = New-ScheduledTaskTrigger -Once -At ([DateTimeOffset]::Parse($item.at).LocalDateTime)
    $trigger.StartBoundary = $item.at
    $trigger.EndBoundary = $item.end
    $action.Arguments = "$base $($item.id) $($item.revision)"
    Register-ScheduledTask -TaskName "HolaCheckin-$($item.id)-$($item.revision)" -Trigger $trigger -Action $action -Principal $principal -Settings $settings -Force | Out-Null
}}
""",
            items,
        )

    def remove(self, row):
        """移除一条计划 row 所属版本的一次性任务。成功时无返回值。"""
        name = f"HolaCheckin-{row['id']}-{row['revision']}"
        self.remove_task(name)

    def remove_task(self, name):
        """移除任务 name。name 为无量纲标量任务名称，无返回值。"""
        self.run_ps(
            f"""
$task = Get-ScheduledTask -TaskName {ps_literal(name)} -ErrorAction SilentlyContinue
if ($task) {{ $task | Unregister-ScheduledTask -Confirm:$false }}
"""
        )

    def remove_many(self, rows):
        """一次移除 N 条计划 rows 的系统任务，编号与版本无单位。无返回值。"""
        names = [f"HolaCheckin-{row['id']}-{row['revision']}" for row in rows]
        if names:
            self.run_ps(
                """
$names = [Console]::In.ReadToEnd() | ConvertFrom-Json
$tasks = @(Get-ScheduledTask -TaskName @($names) -ErrorAction SilentlyContinue)
if ($tasks.Count) { $tasks | Unregister-ScheduledTask -Confirm:$false }
""",
                names,
            )

    def register_farm(self, run_at):
        """到点启动一次。登录时补查错过的任务，未到期只读本机计划。"""
        at = datetime.fromtimestamp(ceil(run_at), timezone.utc).isoformat(timespec="seconds")
        self.run_ps(
            f"""
{self.task_action(["_farm-run"])}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$at = [DateTimeOffset]::Parse({ps_literal(at)})
$minimum = [DateTimeOffset]::Now.AddSeconds(3)
if ($at -lt $minimum) {{ $at = $minimum }}
$once = New-ScheduledTaskTrigger -Once -At $at.LocalDateTime
$once.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:sszzz")
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances Queue -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName {ps_literal(FARM_TASK)} -Trigger @($once, $logon) -Action $action -Principal $principal -Settings $settings -Force | Out-Null
"""
        )

    def register_fishing(self):
        """渔场有独立的任务名，暂停钓鱼不影响种植。"""
        self.register_recurring(FISHING_TASK, "_fishing-run")

    def register_recurring(self, name, worker):
        action = self.task_action([worker])
        self.run_ps(
            f"""
{action}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$interval = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddSeconds(8)) -RepetitionInterval (New-TimeSpan -Minutes 1)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName {ps_literal(name)} -Trigger @($interval, $logon) -Action $action -Principal $principal -Settings $settings -Force | Out-Null
"""
        )
