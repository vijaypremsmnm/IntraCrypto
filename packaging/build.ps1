# Builds installer\IntraCrypto-Setup.exe. Needs .venv (run.bat makes it) and Inno Setup 6.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
$py = ".venv\Scripts\python.exe"
& $py -m pip install --quiet "pyinstaller>=6.10"
& $py packaging\make_icon.py
& $py -m PyInstaller --noconfirm --clean --windowed --log-level WARN --name IntraCrypto --icon "$PWD\packaging\app.ico" --specpath build --workpath build\work --distpath dist `
    --add-data "$PWD\templates;templates" --add-data "$PWD\static;static" --add-data "$PWD\build\seed\candles.db;seed" --exclude-module pytest --exclude-module tkinter desktop.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 is not installed" }
& $iscc /Qp packaging\IntraCrypto.iss
if ($LASTEXITCODE) { throw "Inno Setup failed" }
Get-Item installer\IntraCrypto-Setup.exe | Select-Object FullName, Length
