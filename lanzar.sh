#!/usr/bin/env bash
# Lanzador de Oficina Automática para Linux y macOS (auto-configura .venv y .env en el primer uso)
set -e
cd "$(dirname "$0")"

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
    cp ".env.example" ".env"
fi

if [ ! -x ".venv/bin/python" ]; then
    if ! command -v python3 >/dev/null 2>&1; then
        echo "Error: Python 3 no está instalado en el sistema."
        exit 1
    fi
    echo "Preparando Oficina Automática por primera vez..."
    if [ "$(uname -s)" = "Linux" ]; then
        python3 -m venv --system-site-packages .venv
    else
        python3 -m venv .venv
    fi
fi

if ! .venv/bin/python -c "import fastapi, uvicorn, webview" >/dev/null 2>&1; then
    echo "Instalando dependencias (solo la primera vez)..."
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
fi

exec .venv/bin/python lanzar.py
