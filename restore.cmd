@echo off
rem Puts Deckwrite back to one of its backups. Close the app first.
title Deckwrite: restore a backup
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Follow Setup in README.md first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" manage.py restore_backup
echo.
pause
