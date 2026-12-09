@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Opening download page...
  echo Install it, tick "Add python.exe to PATH", then run this file again.
  start https://www.python.org/downloads/windows/
  pause
  exit /b
)
start "" pythonw easylan.py
