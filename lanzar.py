"""Lanzador de escritorio para Oficina Automática.

Arranca Streamlit en segundo plano, espera a que el puerto esté listo
y abre automáticamente el navegador en http://localhost:8501.
Cierra el servidor cuando el usuario cierra la ventana del terminal.
"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

PUERTO = 8501
URL = f"http://localhost:{PUERTO}"
RAIZ = Path(__file__).resolve().parent
PYTHON = RAIZ / ".venv" / "Scripts" / "python.exe"


def _esperar_servidor(url: str, intentos: int = 30, intervalo: float = 1.0) -> bool:
    for _ in range(intentos):
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:
            time.sleep(intervalo)
    return False


def main() -> int:
    print("=" * 50)
    print("  Oficina Automática")
    print("=" * 50)
    print(f"  Iniciando servidor en {URL} ...")

    proceso = subprocess.Popen(
        [
            str(PYTHON),
            "-m", "streamlit", "run", str(RAIZ / "app.py"),
            "--server.port", str(PUERTO),
            "--server.headless", "true",
            "--browser.gatherUsageStats", "false",
        ],
        cwd=str(RAIZ),
    )

    if _esperar_servidor(URL):
        print(f"  Listo. Abriendo {URL} en el navegador...")
        webbrowser.open(URL)
    else:
        print("  El servidor tardó demasiado. Abre manualmente:", URL)

    print("  Presiona Ctrl+C para detener.\n")
    try:
        proceso.wait()
    except KeyboardInterrupt:
        print("\n  Cerrando Oficina Automática...")
        proceso.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
