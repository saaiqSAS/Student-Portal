@echo off
setlocal
set "SOURCE_HOME=%~dp0.."
for %%I in ("%~dp0..\..") do set "APP_HOME=%%~fI"
cd /d "%SOURCE_HOME%"
if not exist ".venv\Scripts\python.exe" (
  echo Run tools\setup_windows.bat first.
  pause
  exit /b 1
)
copy /y "imgs\icon-32.png" "portal\static\portal\icon-32.png" >nul
copy /y "imgs\icon-512.png" "portal\static\portal\icon-512.png" >nul
copy /y "imgs\icon-32.ico" "portal\static\portal\favicon.ico" >nul
if errorlevel 1 (
  echo Could not copy the app icons from imgs into portal\static\portal.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt
".venv\Scripts\python.exe" manage.py makemigrations portal --noinput
".venv\Scripts\python.exe" manage.py migrate --run-syncdb
if exist build rmdir /s /q build
set "PORTAL_STATIC_DIR=static_build"
".venv\Scripts\python.exe" manage.py collectstatic --noinput --clear
if errorlevel 1 (
  echo Source preparation failed. See the error above.
  pause
  exit /b 1
)
if exist "%APP_HOME%\runtime\StudentPortalServer" rmdir /s /q "%APP_HOME%\runtime\StudentPortalServer"
if not exist "%APP_HOME%\runtime" mkdir "%APP_HOME%\runtime"
if not exist "%APP_HOME%\tools" mkdir "%APP_HOME%\tools"
mkdir build\specs 2>nul
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onedir --name StudentPortalServer --icon "%SOURCE_HOME%\imgs\icon-512.png" --distpath "%APP_HOME%\runtime" --workpath build\server --specpath build\specs --collect-submodules portal --collect-submodules config --collect-submodules whitenoise --collect-data whitenoise --add-data "%SOURCE_HOME%\portal\templates;portal\templates" --add-data "%SOURCE_HOME%\portal\static;portal\static" --add-data "%SOURCE_HOME%\portal\data;portal\data" --add-data "%SOURCE_HOME%\%PORTAL_STATIC_DIR%;bundled_static" --exclude-module PIL --exclude-module pystray --exclude-module six serve_portal.py
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed --name StudentPortalManagerPackage --icon "%SOURCE_HOME%\imgs\icon-512.png" --add-data "%SOURCE_HOME%\imgs;imgs" --distpath build\manager_package --workpath build\manager --specpath build\specs --collect-submodules pystray --hidden-import service_control manager.py
if errorlevel 1 goto failed
if not exist build\launcher_package mkdir build\launcher_package
if not exist build\service_package mkdir build\service_package
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo .NET Framework C# compiler was not found. Install the .NET Framework 4.x developer tools to build the small launcher.
  goto failed
)
"%CSC%" /nologo /target:winexe "/win32icon:%SOURCE_HOME%\imgs\icon-512.ico" /out:build\launcher_package\StudentPortalManager.exe launcher.cs
if errorlevel 1 goto failed
"%CSC%" /nologo /target:exe "/win32icon:%SOURCE_HOME%\imgs\icon-512.ico" /out:build\service_package\StudentPortalService.exe /reference:System.ServiceProcess.dll service\StudentPortalService.cs
if errorlevel 1 goto failed
"%CSC%" /nologo /target:winexe "/win32icon:%SOURCE_HOME%\imgs\icon-512.ico" /out:build\service_package\StudentPortalServiceSetup.exe service\StudentPortalServiceSetup.cs
if errorlevel 1 goto failed
copy /y build\manager_package\StudentPortalManagerPackage.exe "%APP_HOME%\runtime\StudentPortalControlPanel.exe" >nul
if errorlevel 1 goto failed
copy /y build\launcher_package\StudentPortalManager.exe "%APP_HOME%\StudentPortalManager.exe" >nul
if errorlevel 1 goto failed
copy /y build\service_package\StudentPortalService.exe "%APP_HOME%\runtime\StudentPortalService.exe" >nul
if errorlevel 1 goto failed
copy /y build\service_package\StudentPortalServiceSetup.exe "%APP_HOME%\runtime\StudentPortalServiceSetup.exe" >nul
if errorlevel 1 goto failed
copy /y start_portal_gui.bat "%APP_HOME%\start_portal_gui.bat" >nul
if errorlevel 1 goto failed
copy /y tools\factory_reset.bat "%APP_HOME%\tools\factory_reset.bat" >nul
if errorlevel 1 goto failed
echo Built the small root launcher, readable batch handoff, GUI/service runtime, and server runtime.
pause
exit /b 0
:failed
echo Packaging failed. See the error above.
pause
exit /b 1
