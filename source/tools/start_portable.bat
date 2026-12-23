@echo off
setlocal
cd /d "%~dp0.."
if not exist "StudentPortalManager.exe" (
  echo Put this script in the tools folder beside StudentPortalManager.exe one level up.
  pause
  exit /b 1
)
start "Student Portal Manager" "%~dp0..\StudentPortalManager.exe"
