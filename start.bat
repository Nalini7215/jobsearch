@echo off
rem One double-click start for Windows: first run installs everything, every run opens the job board.
cd /d "%~dp0"
set PYTHONUTF8=1
set JOB_FINDER_ROOT=%~dp0
set JOB_FINDER_NO_UPDATE_CHECK=1

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ is not installed. Get it from https://www.python.org/downloads/ - tick "Add python.exe to PATH" - then double-click start.bat again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\job-finder.exe" (
  echo First-time setup: this takes a few minutes, once only...
  if not exist ".venv\Scripts\python.exe" python -m venv .venv
  if errorlevel 1 ( echo Could not create the environment. & pause & exit /b 1 )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -e job-finder-src
  if errorlevel 1 ( echo Install failed - scroll up for the reason. & pause & exit /b 1 )
  ".venv\Scripts\python.exe" -m playwright install chromium
)

echo.
echo Job board starting. A browser tab opens at http://127.0.0.1:8765  (close this window to stop it)
".venv\Scripts\job-finder.exe" web
pause
