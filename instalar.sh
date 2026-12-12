#!/usr/bin/env bash
# Instalador limpio de Oficina Automática para Linux y macOS.
set -euo pipefail

RAIZ="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$RAIZ"

REINSTALAR=0
SOLO_SI_FALTA=0
MODO_CLOUD=0
CREAR_ACCESO=0

for arg in "$@"; do
    case "$arg" in
        --reinstalar) REINSTALAR=1 ;;
        --solo-si-falta) SOLO_SI_FALTA=1 ;;
        --sin-gui|--cloud) MODO_CLOUD=1 ;;
        --acceso-directo) CREAR_ACCESO=1 ;;
        --ayuda|-h)
            cat <<'EOF'
Uso: ./instalar.sh [opciones]
  --reinstalar      Elimina .venv y reinstala dependencias desde cero.
  --sin-gui         Instala sin pywebview (modo navegador/servidor).
  --acceso-directo  Instala el acceso directo en el menú de Linux (~/.local/share/applications).
  --solo-si-falta   Solo instala si falta .venv o cambió requirements.txt.
EOF
            exit 0
            ;;
        *)
            echo "Opción desconocida: $arg" >&2
            exit 1
            ;;
    esac
done

SO="$(uname -s)"

# 1. Validar Python >= 3.10
PYTHON_BIN=""
for candidato in python3 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$candidato" >/dev/null 2>&1; then
        if "$candidato" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
            PYTHON_BIN="$candidato"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    echo "Error: se requiere Python 3.10 o superior." >&2
    if [ "$SO" = "Darwin" ]; then
        echo "Instálalo con Homebrew: brew install python" >&2
    else
        echo "Instálalo con tu gestor de paquetes (ej. sudo apt install python3 python3-venv python3-pip)." >&2
    fi
    exit 1
fi

# 2. Preparar .env y estructura de carpetas persistentes
if [ ! -f ".env" ] && [ -f ".env.example" ]; then
    cp ".env.example" ".env"
    echo "Archivo .env creado desde .env.example."
fi

mkdir -p entrada procesados/facturas procesados/tickets procesados/documentos procesados/revisar salida/resumenes

# 3. Calcular huella de dependencias
REQ_FILE="requirements.txt"
if [ "$MODO_CLOUD" -eq 1 ] && [ -f "requirements-cloud.txt" ]; then
    REQ_FILE="requirements-cloud.txt"
fi
HASH_ACTUAL="$("$PYTHON_BIN" -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('$REQ_FILE').read_bytes()).hexdigest())")"
MARCA_HASH=".venv/.deps_hash"

if [ "$REINSTALAR" -eq 1 ] && [ -d ".venv" ]; then
    echo "Eliminando entorno virtual previo..."
    rm -rf ".venv"
fi

if [ "$SOLO_SI_FALTA" -eq 1 ] && [ -x ".venv/bin/python" ] && [ -f "$MARCA_HASH" ]; then
    if [ "$(cat "$MARCA_HASH")" = "$HASH_ACTUAL" ]; then
        if .venv/bin/python -c "import fastapi, uvicorn, pdfplumber, fitz, openpyxl, dotenv" >/dev/null 2>&1; then
            exit 0
        fi
    fi
fi

# 4. Crear entorno virtual limpio (verificando soporte de venv/ensurepip)
if [ ! -x ".venv/bin/python" ] || [ ! -x ".venv/bin/pip" ]; then
    rm -rf ".venv"
    if ! "$PYTHON_BIN" -m venv --help >/dev/null 2>&1; then
        echo "Error: el módulo 'venv' de Python no está disponible." >&2
        if [ "$SO" = "Linux" ]; then
            echo "En Ubuntu/Debian ejecuta: sudo apt update && sudo apt install -y python3-venv" >&2
        fi
        exit 1
    fi
    echo "Creando entorno virtual limpio (.venv) con $PYTHON_BIN..."
    if [ "$SO" = "Linux" ]; then
        if ! "$PYTHON_BIN" -m venv --system-site-packages .venv; then
            rm -rf ".venv"
            echo "Error al crear .venv. En Ubuntu/Debian instala python3-venv." >&2
            exit 1
        fi
    else
        if ! "$PYTHON_BIN" -m venv .venv; then
            rm -rf ".venv"
            exit 1
        fi
    fi
fi

# 5. Instalar dependencias con respaldo si pywebview falla en Linux sin cabeceras GTK
echo "Instalando dependencias desde $REQ_FILE..."
.venv/bin/python -m pip install --upgrade pip setuptools wheel

if ! .venv/bin/python -m pip install -r "$REQ_FILE"; then
    if [ "$SO" = "Linux" ] && [ "$REQ_FILE" = "requirements.txt" ] && [ -f "requirements-cloud.txt" ]; then
        echo "Aviso: no se pudo compilar pywebview en este entorno; instalando dependencias base para modo navegador..." >&2
        .venv/bin/python -m pip install -r requirements-cloud.txt watchdog pytest
    else
        echo "Error al instalar dependencias de $REQ_FILE." >&2
        exit 1
    fi
fi

printf '%s' "$HASH_ACTUAL" > "$MARCA_HASH"
chmod +x "$RAIZ/lanzar.sh" "$RAIZ/instalar.sh" "$RAIZ/Oficina Automatica.command" 2>/dev/null || true

if [ "$CREAR_ACCESO" -eq 1 ] && [ "$SO" = "Linux" ]; then
    APP_DIR="${HOME}/.local/share/applications"
    mkdir -p "$APP_DIR"
    sed "s|^Exec=.*|Exec=bash \"$RAIZ/lanzar.sh\"|" "$RAIZ/Oficina Automatica.desktop" > "$APP_DIR/oficina-automatica.desktop"
    chmod +x "$APP_DIR/oficina-automatica.desktop"
    echo "Acceso directo instalado en $APP_DIR/oficina-automatica.desktop"
fi

echo "Instalación limpia completada en $RAIZ."
