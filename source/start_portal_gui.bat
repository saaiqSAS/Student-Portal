@echo off
setlocal
set "APP_HOME=%~dp0"
set "GUI_EXE=%APP_HOME%runtime\StudentPortalControlPanel.exe"
if exist "%GUI_EXE%" goto launch
for %%I in ("%APP_HOME%..") do set "PARENT_HOME=%%~fI"
if exist "%PARENT_HOME%\runtime\StudentPortalControlPanel.exe" set "APP_HOME=%PARENT_HOME%\"
set "GUI_EXE=%APP_HOME%\runtime\StudentPortalControlPanel.exe"
:launch
if not exist "%GUI_EXE%" (
  echo Student Portal control panel was not found:
  echo "%GUI_EXE%"
  echo.
  echo Run source\tools\build_portable.bat to build the bundled GUI runtime.
  pause
  exit /b 1
)
start "Student Portal Control Panel" "%GUI_EXE%"
exit /b 0
