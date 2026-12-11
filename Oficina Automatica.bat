@echo off
setlocal
title Oficina Automatica
cd /d "%~dp0"

if not exist ".env" if exist ".env.example" (
    copy /Y ".env.example" ".env" >nul
)

if not exist ".venv\Scripts\python.exe" (
    echo Preparando Oficina Automatica por primera vez...
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 (
        echo No se encontro Python 3 instalado en el sistema.
        echo Descargalo desde https://www.python.org/downloads/ y vuelve a hacer doble clic.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, webview" >nul 2>&1
if errorlevel 1 (
    echo Instalando componentes necesarios (solo la primera vez)...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Error al instalar dependencias. Revisa tu conexion a internet.
        pause
        exit /b 1
    )
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" lanzar.py
) else (
    ".venv\Scripts\python.exe" lanzar.py
)
