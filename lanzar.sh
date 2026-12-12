#!/usr/bin/env bash
# Lanzador de Oficina Automática para Linux y macOS (auto-configura .venv y .env en el primer uso)
set -euo pipefail
RAIZ="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$RAIZ"

bash "$RAIZ/instalar.sh" --solo-si-falta

exec ".venv/bin/python" lanzar.py "$@"
