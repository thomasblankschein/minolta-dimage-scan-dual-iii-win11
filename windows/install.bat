@echo off
rem Installs dimage-dual3 into a local Python environment (.venv).
setlocal
cd /d "%~dp0.."
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3 is missing. Please install it from https://www.python.org/downloads/windows/
  echo and tick "Add python.exe to PATH" during setup.
  pause
  exit /b 1
)
py -3 -m venv .venv || goto :error
.venv\Scripts\python -m pip install --upgrade pip || goto :error
.venv\Scripts\python -m pip install -r requirements.txt || goto :error
echo.
echo Done. Test without scanner:  windows\dimage-dual3.bat --simulate info
pause
exit /b 0
:error
echo Installation failed.
pause
exit /b 1
