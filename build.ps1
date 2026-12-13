# 在项目目录内用当前 Python 构建 Windows 单文件程序和正式发布 ZIP。
param([string]$OutputDirectory = 'dist')
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    $guide = Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter "HolaCheckin-*.txt" | Select-Object -First 1
    python -B -m unittest discover -s tests
    if ($LASTEXITCODE) { throw "Offline tests failed." }
    python -B -m PyInstaller --noconfirm --clean --onefile --windowed --name HolaCheckin --manifest "$PSScriptRoot\HolaCheckin.manifest" --icon "$PSScriptRoot\Hola.ico" --add-data "$PSScriptRoot\Hola.ico:." --add-data "$($guide.FullName):." --add-data "$PSScriptRoot\ui\fishing_lake.png:ui" --add-data "$PSScriptRoot\ui\scenes:ui/scenes" --collect-data customtkinter --workpath ".stage/build" --specpath ".stage" --distpath $OutputDirectory hola_checkin.py
    if ($LASTEXITCODE) { throw "PyInstaller failed." }
    $exe = (Resolve-Path -LiteralPath (Join-Path $OutputDirectory 'HolaCheckin.exe')).Path
    $zip = Join-Path $OutputDirectory 'HolaCheckin-Windows.zip'
    # 直接启动自检，不依赖桌面 Shell 或后台子进程的生命周期。
    $start = [System.Diagnostics.ProcessStartInfo]::new($exe, '--self-test')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    $check = [System.Diagnostics.Process]::Start($start)
    try {
        if (-not $check.WaitForExit(90000)) { throw "Packaged application self-test timed out." }
        if ($check.ExitCode) { throw "Packaged application self-test failed." }
    } finally {
        $check.Dispose()
    }
    Compress-Archive -LiteralPath $exe -DestinationPath $zip -CompressionLevel Optimal -Force
    Get-FileHash -Algorithm SHA256 -LiteralPath $zip
} finally {
    Pop-Location
}
