@echo off
cd /d "%~dp0"
python -m pip install pyinstaller
if errorlevel 1 (
  echo Failed to install PyInstaller.
  pause
  exit /b 1
)
python -m PyInstaller --onefile --noconsole --name EasyLAN easylan.py
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)
echo.
echo Done. Your EXE is in the "dist" folder. Copy it to both PCs.
pause
