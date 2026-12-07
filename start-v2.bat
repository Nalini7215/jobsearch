@echo off
rem If this window closes by itself, open PowerShell in this folder and run  .\start-v2.bat  to keep it open.
rem Upstream job-finder v2.0.0 dashboard (AkhilBaja3005/job-finder, pinned) - guest mode, no login. Double-click to run.
rem First run installs everything into the v2 folder (a few minutes). Nothing is auto-submitted unless YOU turn that on.
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "SRC=%~dp0v2\job-finder"
set "VENV=%~dp0v2\.venv"
set "DATA=%~dp0v2\data"
set "PIN=04d4f46d1989652b1bc6dbd6a189039f7b5aa26d"

set "PY="
py -3.13 -c "import sys" >nul 2>nul && set "PY=py -3.13"
if not defined PY py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
if not defined PY py -3.11 -c "import sys" >nul 2>nul && set "PY=py -3.11"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" >nul 2>nul && set "PY=python"
if not defined PY ( echo PYTHON PROBLEM - Python 3.11 or newer is needed: https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^). & pause & exit /b 1 )

if not exist "%SRC%\backend\main.py" (
  echo Downloading job-finder v2 ^(about 30 MB^) ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; New-Item -ItemType Directory -Force '%~dp0v2' | Out-Null; if (Test-Path '%~dp0v2\tmp') { Remove-Item '%~dp0v2\tmp' -Recurse -Force }; Invoke-WebRequest -UseBasicParsing 'https://github.com/AkhilBaja3005/job-finder/archive/%PIN%.zip' -OutFile '%~dp0v2\src.zip'; Expand-Archive -Force '%~dp0v2\src.zip' '%~dp0v2\tmp'; $d=(Get-ChildItem '%~dp0v2\tmp' -Directory | Select-Object -First 1).FullName; Move-Item $d '%~dp0v2\job-finder'; Remove-Item '%~dp0v2\tmp','%~dp0v2\src.zip' -Recurse -Force"
  if errorlevel 1 ( echo. & echo DOWNLOAD FAILED - read the red text above. Check your internet connection and try again. & pause & exit /b 1 )
)

if not exist "%VENV%\.ready" (
  echo First-time setup: installing Python packages. This takes several minutes, once only...
  %PY% -m venv "%VENV%"
  if errorlevel 1 ( echo Could not create the Python environment. & pause & exit /b 1 )
  "%VENV%\Scripts\python.exe" -m pip install --upgrade pip
  "%VENV%\Scripts\python.exe" -m pip install -r "%SRC%\backend\requirements.txt"
  if errorlevel 1 ( echo. & echo INSTALL FAILED - the reason is in the lines above. Copy them and send them to Claude. & pause & exit /b 1 )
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
