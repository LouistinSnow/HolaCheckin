# HolaCheckin 项目偏好

## Windows 打包与临时目录

**发布验收优先使用普通用户目录中解压的 ZIP 副本。** 在交互式 Windows 桌面上，使用当前用户的默认临时目录，在项目和构建沙箱之外新建独立目录。保留原有安装、目录权限和系统 `TEMP`、`TMP` 设置。

### 启动时提示 `Could not create temporary directory!`

PyInstaller 单文件程序启动时需要先解包。此工作区的 `dist`、`.stage` 下的 EXE 可能继承 Windows 低完整性标签，无法在默认临时目录创建解包目录，程序可能在进入 Python 自检前就退出。托盘图标注册也可能受限。

1. 用 `icacls.exe .\dist\HolaCheckin.exe` 查看实际构建文件的标签。若有 `Low Mandatory Level`（低强制级别），先在普通用户环境中重新解压同一份 ZIP。仅切换工作目录仍会运行带原标签的 EXE。
2. 比对解压前后两份 EXE 的 SHA-256。摘要不同先核对发布包来源和版本。摘要相同再从新目录依次运行启动、消息中心和托盘自检，三项退出码均应为 `0`。托盘自检会发送一条无声测试通知。
3. 若新目录下仍报错，检查当前用户的 `TEMP`、`TMP` 指向的目录是否存在、能否创建子目录以及磁盘剩余空间。记录出错路径、完整性标签和退出码，避免通过提升权限或放宽目录权限掩盖问题。

在普通用户的 PowerShell 中进入项目根目录。下例使用 `build.ps1` 默认输出目录，若产物按版本存放，将 `$out` 改为对应目录，例如 `.\dist\v1.7.1`。

```powershell
$out = '.\dist'
icacls.exe (Join-Path $out 'HolaCheckin.exe')
$work = Join-Path $env:TEMP ("HolaCheckin-" + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath (Join-Path $out 'HolaCheckin-Windows.zip') -DestinationPath $work -ErrorAction Stop
$exe = Join-Path $work 'HolaCheckin.exe'
$built = Get-FileHash -LiteralPath (Join-Path $out 'HolaCheckin.exe') -Algorithm SHA256 -ErrorAction Stop
$copy = Get-FileHash -LiteralPath $exe -Algorithm SHA256 -ErrorAction Stop
if ($built.Hash -ne $copy.Hash) { throw 'EXE SHA-256 mismatch' }
icacls.exe $exe
foreach ($options in '--self-test', '--self-test --messages', '--self-test --tray') {
    $process = Start-Process -FilePath $exe -WorkingDirectory $work -ArgumentList $options -WindowStyle Hidden -PassThru -Wait -ErrorAction Stop
    Write-Output "$options -> $($process.ExitCode)"
    if ($process.ExitCode -ne 0) { throw "Failed $options" }
}
```

临时副本仅用于验证。日常使用时将 ZIP 解压到普通用户可写的长期目录。手动升级先从托盘退出旧版，再替换原路径下的 EXE，以保留计划任务的启动路径。
