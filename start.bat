@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not defined FRAME_GPU set "FRAME_GPU=0"
if exist ".venv\Scripts\pythonw.exe" goto deps
py -3.12 -m venv .venv || py -3.11 -m venv .venv || python -m venv .venv || goto fail
:deps
if exist ".venv\desktop-installed-v1" goto run
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
echo ok > ".venv\desktop-installed-v1"
:run
start "" "%~dp0.venv\Scripts\pythonw.exe" -B "%~dp0src\app.py"
exit /b 0
:fail
echo Install 64-bit Python 3.12 from python.org and check the error above.
pause
