@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Run tools\setup_windows.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" manage.py create_portal_admin
pause
