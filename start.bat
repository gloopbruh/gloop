@echo off
title Gloop
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (
  echo First run: setting up Python. This takes a few minutes...
  py -3.12 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
if not exist .env (
  .venv\Scripts\python setup_keys.py
)
call .venv\Scripts\activate.bat
:loop
python updater.py
if %errorlevel%==3 (
  echo Gloop is already running. This window will close.
  timeout /t 5 >nul
  exit /b
)
echo Updater stopped. Restarting in 10 seconds (close this window to quit)...
timeout /t 10 >nul
goto loop
