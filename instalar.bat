@echo off
setlocal enabledelayedexpansion
title Instalador de Oficina Automatica
cd /d "%~dp0"

set "REINSTALAR=0"
set "SOLO_SI_FALTA=0"
for %%A in (%*) do (
    if /I "%%~A"=="--reinstalar" set "REINSTALAR=1"
    if /I "%%~A"=="--solo-si-falta" set "SOLO_SI_FALTA=1"
)

if not exist ".env" if exist ".env.example" (
    copy /Y ".env.example" ".env" >nul
)

for %%D in ("entrada" "procesados\facturas" "procesados\tickets" "procesados\documentos" "procesados\revisar" "salida\resumenes") do (
    if not exist %%D mkdir %%D
)

set "PYTHON_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if %errorlevel%==0 (
    set "PYTHON_CMD=py -3"
) else (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        echo %%P | findstr /I "WindowsApps" >nul
        if errorlevel 1 (
            "%%P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
            if !errorlevel!==0 if not defined PYTHON_CMD set "PYTHON_CMD=%%P"
        )
    )
)

if not defined PYTHON_CMD (
    echo Error: no se encontro Python 3.10 o superior instalado.
    echo Descargalo desde https://www.python.org/downloads/ y marca "Add Python to PATH".
    if "%SOLO_SI_FALTA%"=="0" pause
    exit /b 1
)

if "%REINSTALAR%"=="1" if exist ".venv" (
    echo Eliminando entorno virtual previo...
    rmdir /S /Q ".venv"
)

for /f "delims=" %%H in ('%PYTHON_CMD% -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest())"') do set "HASH_ACTUAL=%%H"

if "%SOLO_SI_FALTA%"=="1" if exist ".venv\Scripts\python.exe" if exist ".venv\.deps_hash" (
    set /p HASH_PREV=<".venv\.deps_hash"
    if "!HASH_PREV!"=="%HASH_ACTUAL%" (
        ".venv\Scripts\python.exe" -c "import fastapi, uvicorn, pdfplumber, fitz, openpyxl, dotenv" >nul 2>&1
        if !errorlevel!==0 exit /b 0
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Creando entorno virtual limpio ^(.venv^)...
    %PYTHON_CMD% -m venv .venv
    if errorlevel 1 (
        if exist ".venv" rmdir /S /Q ".venv"
        echo Error al crear .venv. Verifica tu instalacion de Python.
        if "%SOLO_SI_FALTA%"=="0" pause
        exit /b 1
    )
)

echo Instalando dependencias de Oficina Automatica...
".venv\Scripts\python.exe" -m pip install --upgrade pip setuptools wheel
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Error al instalar dependencias. Revisa tu conexion a internet.
    if "%SOLO_SI_FALTA%"=="0" pause
    exit /b 1
)

>".venv\.deps_hash" <nul set /p="%HASH_ACTUAL%"
echo Instalacion limpia completada correctamente.
exit /b 0
