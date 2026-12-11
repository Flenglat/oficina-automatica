"""Lanzador de escritorio para Oficina Automática.

Arranca el servidor FastAPI en segundo plano y abre una ventana nativa
con pywebview. Al cerrar la ventana, el servidor se detiene.
"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import webview

PUERTO = 8765
URL = f"http://localhost:{PUERTO}"
RAIZ = Path(__file__).resolve().parent

# Compatible con Windows, Linux y macOS
if sys.platform == "win32":
    PYTHON = RAIZ / ".venv" / "Scripts" / "python.exe"
else:
    PYTHON = RAIZ / ".venv" / "bin" / "python"
SERVIDOR = RAIZ / "escritorio" / "servidor.py"


def _esperar_servidor(url: str, intentos: int = 40, intervalo: float = 0.5) -> bool:
    for _ in range(intentos):
        try:
            urllib.request.urlopen(url + "/api/estado", timeout=2)
            return True
        except Exception:
            time.sleep(intervalo)
    return False


def main() -> int:
    print("Iniciando Oficina Automática...")

    proceso = subprocess.Popen(
        [
            str(PYTHON), "-m", "uvicorn",
            "escritorio.servidor:app",
            "--host", "127.0.0.1",
            "--port", str(PUERTO),
            "--log-level", "warning",
        ],
        cwd=str(RAIZ),
    )

    print("Esperando que el servidor esté listo...")
    if not _esperar_servidor(URL):
        print("Error: el servidor no respondió. Revisa que el .env tenga la API key.")
        proceso.terminate()
        return 1

    print(f"Servidor activo en {URL}. Abriendo ventana...")

    ventana = webview.create_window(
        title="Oficina Automática",
        url=URL,
        width=1300,
        height=840,
        min_size=(900, 600),
        resizable=True,
    )

    def _al_cerrar():
        proceso.terminate()

    ventana.events.closing += _al_cerrar
    webview.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
