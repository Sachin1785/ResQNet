@echo off
REM Starts the simulation streaming server (resqnet-visualizer) using module2's environment.
REM Paths are relative to this script, so the repo can live anywhere.
setlocal
set PYTHONIOENCODING=utf-8
set ROOT=%~dp0..
cd /d "%ROOT%\resqnet-visualizer\backend"
if exist "%ROOT%\resqnet-module2\.venv\Scripts\python.exe" (
    "%ROOT%\resqnet-module2\.venv\Scripts\python.exe" run_server.py
) else (
    python run_server.py
)
