@echo off
rem Installs dimage-dual3 into a local Python environment (.venv).
setlocal
cd /d "%~dp0.."

rem Find a working Python 3.9+: the py launcher, then python, then python3.
rem Each candidate is actually run, so the Microsoft Store alias
rem (python.exe that only opens the Store) is skipped.
set "PY="
for %%C in ("py -3" "python" "python3") do (
  if not defined PY (
    %%~C -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=%%~C"
  )
)
if not defined PY (
  echo No working Python 3.9 or newer found.
  echo Tried: py -3, python, python3
  echo Install Python from https://www.python.org/downloads/windows/
  echo and tick "Add python.exe to PATH" during setup. If "python" opens the
  echo Microsoft Store, turn off the "App execution aliases" for python.exe
  echo and python3.exe in Windows Settings.
  pause
  exit /b 1
)
echo Using: %PY%
%PY% --version

%PY% -m venv .venv || goto :error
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
