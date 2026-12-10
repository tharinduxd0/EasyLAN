@echo off
setlocal
cd /d "%~dp0"

echo Building EasyLAN v1.0.0...
python -m pip install --upgrade pyinstaller
if errorlevel 1 (
  echo Failed to install PyInstaller.
  exit /b 1
)

if exist dist rmdir /s /q dist
if exist build rmdir /s /q build

python -m PyInstaller --clean --noconfirm --onefile --noconsole ^
  --name EasyLAN ^
  --hidden-import=tkinter ^
  easylan.py
if errorlevel 1 (
  echo Build failed.
  exit /b 1
)

echo.
echo Build complete: dist\EasyLAN.exe
exit /b 0
