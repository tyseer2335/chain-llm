@echo off
rem Starts prima control. The first run makes a Python environment in app\.venv and
rem installs what the app needs (needs Python 3.12 or 3.13 from python.org).
rem   run.bat           the app
rem   run.bat --demo    with simulated devices, to try it without any
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Setting up prima control for the first time...
    py -3.12 -m venv .venv 2>nul || py -3.13 -m venv .venv || (echo Python 3.12 or 3.13 is needed: https://www.python.org/downloads/ & pause & exit /b 1)
    ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || (echo Installing the requirements failed. & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m prima_control %*
if errorlevel 1 pause
