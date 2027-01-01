@echo off
rem Starts Deckwrite and opens it in the browser. Optional: run.cmd PORT
setlocal
title Deckwrite
cd /d "%~dp0"
set "PORT=%~1"
if not defined PORT set "PORT=8000"
set "URL=http://localhost:%PORT%"

if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Follow Setup in README.md first.
    pause
    exit /b 1
)

curl.exe -s -f -o nul --max-time 5 "%URL%/login/"
if not errorlevel 1 (
    echo Already running. Opening %URL%
    start "" "%URL%"
    exit /b 0
)

rem Bring the database up to date with the app's code (does nothing when it already is).
".venv\Scripts\python.exe" manage.py migrate --verbosity 0
if errorlevel 1 (
    echo Could not update the database. Is PostgreSQL running?
    pause
    exit /b 1
)

rem Open the browser once the app answers, while the server runs in this window.
start "" /b cmd /c "curl.exe -s -f -o nul --retry 30 --retry-delay 1 --retry-connrefused %URL%/login/ && start %URL%"
".venv\Scripts\python.exe" manage.py serve --port %PORT%
echo.
echo The app has stopped.
pause
