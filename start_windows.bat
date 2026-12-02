@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv
  if errorlevel 1 (
    echo Python 3 is required. Install Python and try again.
    pause
    exit /b 1
  )
)
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (
  echo Dependency installation failed.
  pause
  exit /b 1
)
if not exist .env if not defined WASHTIME_EMAIL_MODE set WASHTIME_EMAIL_MODE=console
echo.
echo Open http://127.0.0.1:8000 in your browser.
echo To stop server press Ctrl+C.
.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
pause
