@echo off
setlocal
cd /d "%~dp0.."
if exist "%USERPROFILE%\AppData\Local\Programs\Python\Python315\python.exe" goto use_installed_python
where py >nul 2>&1
if not errorlevel 1 goto use_launcher
set "PYTHON_CMD=python"
set "PYTHON_PREFIX="
goto selected_python
:use_launcher
set "PYTHON_CMD=py"
set "PYTHON_PREFIX=-3"
goto selected_python
:use_installed_python
set "PYTHON_CMD=%USERPROFILE%\AppData\Local\Programs\Python\Python315\python.exe"
set "PYTHON_PREFIX="
:selected_python
"%PYTHON_CMD%" %PYTHON_PREFIX% -c "import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
if errorlevel 1 (
  echo Python 3.12 or newer is required. Install 64-bit Python, then reopen this window.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" "%PYTHON_CMD%" %PYTHON_PREFIX% -m venv .venv
call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python manage.py makemigrations portal --noinput
python manage.py migrate --run-syncdb
python manage.py collectstatic --noinput
if errorlevel 1 (
  echo Setup stopped because one of the steps failed.
  pause
  exit /b 1
)
echo Setup complete. Start manager.py from the project folder.
pause
