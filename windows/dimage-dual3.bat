@echo off
rem Runs dimage-dual3 from the local environment. Example:
rem   windows\dimage-dual3.bat scan --frame 1 -m color16 -o bild-{frame}.tif
setlocal
set "ROOT=%~dp0.."
set "PYTHONPATH=%ROOT%"
"%ROOT%\.venv\Scripts\python.exe" -m dimage_dual3 %*
