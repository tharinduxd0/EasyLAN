@echo off
setlocal
cd /d "%~dp0"

echo Building EasyLAN v1.2.0...
python -m pip install --upgrade pyinstaller
if errorlevel 1 (
  echo Failed to install PyInstaller.
  exit /b 1
)

if exist build rmdir /s /q build

python -m PyInstaller --clean --noconfirm --onefile --noconsole ^
  --name EasyLAN-v1.2.0-Windows-x64 ^
  --hidden-import=tkinter ^
  easylan.py
if errorlevel 1 (
  echo Build failed.
  exit /b 1
)

echo.
echo Build complete: dist\EasyLAN-v1.2.0-Windows-x64.exe
exit /b 0
