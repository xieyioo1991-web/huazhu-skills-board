$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8='1'
$env:PYINSTALLER_CONFIG_DIR=Join-Path $PSScriptRoot 'buildcache'
if (!(Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) {throw 'Python venv creation failed'}
}
$python=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $python -m pip install --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) {throw 'Dependency installation failed'}
$env:HZS_DATA=Join-Path $PSScriptRoot 'build\test-profile'
& $python -B -m pytest -q test_board.py test_ui.py test_worktrees.py
if ($LASTEXITCODE -ne 0) {throw 'Tests failed'}
& $python -B -c "from dashboard import *;a=create();assert mark().pixmap(128,128).save('board.ico','ICO')"
if ($LASTEXITCODE -ne 0) {throw 'Icon build failed'}
& $python -B -m PyInstaller --noconfirm --noupx --clean --onefile --windowed --name HuazhuSkills --icon board.ico --version-file win_version.txt --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.QtTest --exclude-module PySide6.QtOpenGL --exclude-module pytest dashboard.py
if ($LASTEXITCODE -ne 0) {throw 'Packaging failed'}
Get-FileHash -Algorithm SHA256 -LiteralPath 'dist\HuazhuSkills.exe'
