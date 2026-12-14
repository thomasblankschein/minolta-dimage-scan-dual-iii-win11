@echo off
rem Installs dimage-dual3 into a local Python environment (.venv).
setlocal
cd /d "%~dp0.."
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3 fehlt. Bitte von https://www.python.org/downloads/windows/ installieren
  echo und beim Setup "Add python.exe to PATH" ankreuzen.
  pause
  exit /b 1
)
py -3 -m venv .venv || goto :error
.venv\Scripts\python -m pip install --upgrade pip || goto :error
.venv\Scripts\python -m pip install -r requirements.txt || goto :error
echo.
echo Fertig. Test ohne Scanner:  windows\dimage-dual3.bat --simulate info
pause
exit /b 0
:error
echo Installation fehlgeschlagen.
pause
exit /b 1
