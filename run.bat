@echo off
cd /d "%~dp0"
set PY=.venv\Scripts\python.exe

rem A .venv copied from another computer does not work, and a failed first install leaves it empty: check, then repair.
"%PY%" -c "import flask, requests, pandas, numpy" >nul 2>&1
if not errorlevel 1 goto start

set BASE=python
%BASE% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 set BASE=py -3
%BASE% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
  echo Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" in its installer, then run this file again.
  pause
  exit /b 1
)

echo Setting up for this computer. This needs internet and takes a few minutes...
%BASE% -m venv --clear .venv
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo Setup failed: see the messages above. Check the internet connection and run this file again.
  pause
  exit /b 1
)

:start
start "" http://localhost:5050
"%PY%" app.py
pause
