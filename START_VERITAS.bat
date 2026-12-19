@echo off
setlocal
title Veritas - Candidate Verification
cd /d "%~dp0"

if not exist "app\main.py" (
    echo.
    echo  START_VERITAS.bat must sit inside the veritas folder,
    echo  next to the "app" folder and requirements.txt.
    echo  Move it there and double-click it again.
    echo.
    pause
    exit /b 1
)

rem If Veritas is already running, just open it.
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8000' | Out-Null; exit 0 } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 (
    echo Veritas is already running. Opening it in your browser...
    start "" "http://127.0.0.1:8000"
    exit /b 0
)

rem Find Python: prefer the py launcher, fall back to python.
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo.
    echo  Python was not found on this computer.
    echo  Install Python from https://www.python.org/downloads/
    echo  and tick "Add python.exe to PATH", then run this again.
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Setting up Veritas for the first time...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo.
        echo  Could not create the virtual environment.
        pause
        exit /b 1
    )
)

echo Checking Veritas components...
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo.
    echo  Component installation failed. Check your internet
    echo  connection and run START_VERITAS.bat again.
    echo.
    pause
    exit /b 1
)

rem Open the browser as soon as the server answers.
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "for ($i = 0; $i -lt 60; $i++) { try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8000' | Out-Null; Start-Process 'http://127.0.0.1:8000'; break } catch { Start-Sleep -Seconds 1 } }"

echo.
echo  Veritas is starting at http://127.0.0.1:8000
echo  Your browser will open by itself in a few seconds.
echo  Keep this window open while you use Veritas.
echo  Press Ctrl+C here when you want to stop it.
echo.

".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000

echo.
echo  Veritas has stopped.
pause
endlocal
