# 在项目目录内用当前 Python 构建 Windows 单文件程序和正式发布 ZIP。
param([string]$OutputDirectory = 'dist')
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    $guide = Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter "HolaCheckin-*.txt" | Select-Object -First 1
    python -B -m unittest discover -s tests
    if ($LASTEXITCODE) { throw "Offline tests failed." }
    $version = python -B -c "from core.settings import APP_VERSION; print(APP_VERSION)"
    if ($LASTEXITCODE -or $version -notmatch '^\d+\.\d+\.\d+$') { throw "Invalid APP_VERSION." }
    $numbers = $version.Replace('.', ',') + ',0'
    python -B -m ui.webhost
    if ($LASTEXITCODE) { throw "WebView2 host compilation failed." }
    New-Item -ItemType Directory -Force -Path '.stage' | Out-Null
    $versionFile = Join-Path $PSScriptRoot '.stage\version.txt'
    @"
VSVersionInfo(ffi=FixedFileInfo(filevers=($numbers), prodvers=($numbers), fileType=1), kids=[
    StringFileInfo([StringTable('080404B0', [
        StringStruct('FileDescription', 'HolaCheckin'), StringStruct('FileVersion', '$version'),
        StringStruct('ProductName', 'HolaCheckin'), StringStruct('ProductVersion', '$version'),
        StringStruct('OriginalFilename', 'HolaCheckin.exe')
    ])]), VarFileInfo([VarStruct('Translation', [2052, 1200])])
])
"@ | Set-Content -LiteralPath $versionFile -Encoding ASCII
    # PyNaCl 的原生扩展在运行时加载 CFFI 后端，PyInstaller 静态分析无法识别它。
    python -B -m PyInstaller --noconfirm --clean --onefile --windowed --name HolaCheckin --version-file $versionFile --manifest "$PSScriptRoot\HolaCheckin.manifest" --icon "$PSScriptRoot\Hola.ico" --add-data "$PSScriptRoot\Hola.ico:." --add-data "$($guide.FullName):." --add-data "$PSScriptRoot\ui\fishing_lake.png:ui" --add-data "$PSScriptRoot\ui\atlas:ui/atlas" --add-data "$PSScriptRoot\ui\scenes:ui/scenes" --add-data "$PSScriptRoot\ui\messages:ui/messages" --add-data "$PSScriptRoot\.stage\host:ui/host" --hidden-import _cffi_backend --collect-data customtkinter --workpath ".stage/build" --specpath ".stage" --distpath $OutputDirectory hola_checkin.py
    if ($LASTEXITCODE) { throw "PyInstaller failed." }
    $exe = (Resolve-Path -LiteralPath (Join-Path $OutputDirectory 'HolaCheckin.exe')).Path
    $metadata = (Get-Item -LiteralPath $exe).VersionInfo
    if ($metadata.FileVersion -ne $version -or $metadata.ProductVersion -ne $version) { throw "EXE version mismatch." }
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
