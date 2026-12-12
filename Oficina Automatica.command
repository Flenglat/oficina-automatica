#!/usr/bin/env bash
# Lanzador de doble clic para macOS (Finder)
set -uo pipefail
RAIZ="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$RAIZ"

if ! bash "$RAIZ/lanzar.sh" "$@"; then
    echo ""
    echo "Oficina Automática finalizó con errores. Presiona Enter para cerrar..."
    read -r _
    exit 1
fi
