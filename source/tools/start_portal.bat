@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Run tools\setup_windows.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" serve_portal.py
