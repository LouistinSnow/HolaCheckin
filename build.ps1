# 在项目目录内用当前 Python 构建 Windows 单文件程序和正式发布 ZIP。
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    $guide = Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter "HolaCheckin-*.txt" | Select-Object -First 1
    python -B -m unittest discover -s tests
    if ($LASTEXITCODE) { throw "Offline tests failed." }
    python -B -m PyInstaller --noconfirm --clean --onefile --windowed --name HolaCheckin --icon "$PSScriptRoot\Hola.ico" --add-data "$PSScriptRoot\Hola.ico:." --add-data "$($guide.FullName):." --collect-data customtkinter --workpath ".stage/build" --specpath ".stage" hola_checkin.py
    if ($LASTEXITCODE) { throw "PyInstaller failed." }
    $exe = Join-Path $PSScriptRoot 'dist\HolaCheckin.exe'
    $check = Start-Process -FilePath $exe -ArgumentList '--self-test' -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode) { throw "Packaged application self-test failed." }
    Compress-Archive -LiteralPath $exe -DestinationPath 'dist\HolaCheckin-Windows.zip' -CompressionLevel Optimal -Force
    Get-FileHash -Algorithm SHA256 -LiteralPath 'dist\HolaCheckin-Windows.zip'
} finally {
    Pop-Location
}
