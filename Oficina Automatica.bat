@echo off
setlocal
title Oficina Automatica
cd /d "%~dp0"

call "%~dp0instalar.bat" --solo-si-falta
if errorlevel 1 (
    pause
    exit /b 1
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" lanzar.py %*
) else (
    ".venv\Scripts\python.exe" lanzar.py %*
    if errorlevel 1 pause
)
