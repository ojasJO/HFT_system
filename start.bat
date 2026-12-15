@echo off
rem double click to start the whole simulation (creates the venv on first run)
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo setting up python env, first time only...
    py -3.11 -m venv .venv || py -m venv .venv
    if errorlevel 1 exit /b 1
)
.venv\Scripts\python -m pip install --disable-pip-version-check -r requirements.txt || exit /b 1
.venv\Scripts\python run.py %*
pause
