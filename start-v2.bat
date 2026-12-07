@echo off
rem Upstream job-finder v2.0.0 dashboard (AkhilBaja3005/job-finder, pinned) - guest mode, no login. Double-click to run.
rem First run installs everything into the v2 folder (a few minutes). Nothing is auto-submitted unless YOU turn that on.
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "SRC=%~dp0v2\job-finder"
set "VENV=%~dp0v2\.venv"
set "DATA=%~dp0v2\data"
set "PIN=04d4f46"

where git >nul 2>nul
if errorlevel 1 ( echo Git is needed: https://git-scm.com/download/win - install it, then double-click start-v2.bat again. & pause & exit /b 1 )

set "PY="
py -3.13 -c "import sys" >nul 2>nul && set "PY=py -3.13"
if not defined PY py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
if not defined PY py -3.11 -c "import sys" >nul 2>nul && set "PY=py -3.11"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul && set "PY=python"
if not defined PY ( echo Python 3.11 or newer is needed: https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^). & pause & exit /b 1 )

if not exist "%SRC%\backend\main.py" (
  echo Downloading job-finder v2 ...
  git clone https://github.com/AkhilBaja3005/job-finder "%SRC%"
  if errorlevel 1 ( echo Download failed - check your internet connection. & pause & exit /b 1 )
  git -C "%SRC%" checkout %PIN%
  if errorlevel 1 ( echo Could not check out the pinned version. & pause & exit /b 1 )
)

if not exist "%VENV%\.ready" (
  echo First-time setup: installing Python packages. This takes several minutes, once only...
  %PY% -m venv "%VENV%"
  if errorlevel 1 ( echo Could not create the Python environment. & pause & exit /b 1 )
  "%VENV%\Scripts\python.exe" -m pip install --upgrade pip
  "%VENV%\Scripts\python.exe" -m pip install -r "%SRC%\backend\requirements.txt"
  if errorlevel 1 ( echo Install failed - scroll up for the reason, then send it to Claude. & pause & exit /b 1 )
  "%VENV%\Scripts\python.exe" -m playwright install chromium
  echo Getting the LaTeX engine ^(Tectonic^) for PDF CVs ...
  "%VENV%\Scripts\python.exe" "%SRC%\macapp\fetch_tectonic.py" --no-warm
  xcopy /E /I /Y /Q "%~dp0v2\frontend-dist" "%SRC%\backend\static_frontend" >nul
  echo ok> "%VENV%\.ready"
)

if not exist "%DATA%" mkdir "%DATA%"
if exist "%~dp0.env" if not exist "%DATA%\.env" copy "%~dp0.env" "%DATA%\.env" >nul
set "JOB_FINDER_ROOT=%DATA%"
set "ENV=local"
if exist "%SRC%\macapp\vendor\tectonic\tectonic.exe" set "TECTONIC_PATH=%SRC%\macapp\vendor\tectonic\tectonic.exe"

echo.
echo Job Finder v2 starting at http://127.0.0.1:8010  ^(close this window to stop^)
echo Use "Platform" then "Try Demo Workspace" / guest. Nothing is submitted to any employer unless you enable auto-submit.
start "" cmd /c "timeout /t 8 >nul & start http://127.0.0.1:8010"
cd /d "%SRC%\backend"
"%VENV%\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8010
pause
