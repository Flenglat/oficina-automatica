#!/usr/bin/env bash
# Lanzador de Oficina Automática para Linux y macOS
set -e
cd "$(dirname "$0")"
.venv/bin/python lanzar.py
