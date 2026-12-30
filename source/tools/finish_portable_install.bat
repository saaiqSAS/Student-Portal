@echo off
setlocal
for %%I in ("%~dp0..\..") do set "APP_HOME=%%~fI"
set "BUILD=%APP_HOME%\source\build"
copy /y "%BUILD%\service_package\StudentPortalService.exe" "%APP_HOME%\runtime\StudentPortalService.exe" >nul || goto failed
copy /y "%BUILD%\service_package\StudentPortalServiceSetup.exe" "%APP_HOME%\runtime\StudentPortalServiceSetup.exe" >nul || goto failed
copy /y "%BUILD%\manager_package\StudentPortalManagerPackage.exe" "%APP_HOME%\runtime\StudentPortalControlPanel.exe" >nul || goto failed
copy /y "%BUILD%\launcher_package\StudentPortalManager.exe" "%APP_HOME%\StudentPortalManager.exe" >nul || goto failed
copy /y "%APP_HOME%\source\start_portal_gui.bat" "%APP_HOME%\start_portal_gui.bat" >nul || goto failed
echo Portable components installed.
pause
exit /b 0
:failed
echo Installation failed. Stop the portal service and exit the control panel from the system tray, then run this script as administrator.
pause
exit /b 1
