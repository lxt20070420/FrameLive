@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not defined FRAME_GPU set "FRAME_GPU=0"
if exist ".venv\Scripts\pythonw.exe" goto deps
py -3.12 -m venv .venv || py -3.11 -m venv .venv || python -m venv .venv || goto fail
:deps
".venv\Scripts\python.exe" -B src\maintenance.py start || goto fail
:run
start "" "%~dp0.venv\Scripts\pythonw.exe" -B "%~dp0src\app.py"
exit /b 0
:fail
echo Check Python 3.12 x64 and the error above. See .framelive\maintenance.log
pause
