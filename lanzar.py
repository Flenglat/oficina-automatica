"""Lanzador de escritorio para Oficina Automática.

Arranca el servidor FastAPI en un hilo en segundo plano y abre una ventana nativa
con pywebview. Al cerrar la ventana, el servidor se detiene limpiamente.
Compatible con ejecución directa en Python y con ejecutables empaquetados (PyInstaller).
"""

from __future__ import annotations

import sys
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn
import webview

PUERTO = 8765
HOST = "127.0.0.1"
URL = f"http://localhost:{PUERTO}"

if getattr(sys, "frozen", False):
    RAIZ = Path(sys.executable).resolve().parent
else:
    RAIZ = Path(__file__).resolve().parent

if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from escritorio.servidor import app as fastapi_app  # noqa: E402


def _esperar_servidor(url: str, intentos: int = 40, intervalo: float = 0.25) -> bool:
    for _ in range(intentos):
        try:
            urllib.request.urlopen(url + "/api/estado", timeout=2)
            return True
        except Exception:
            time.sleep(intervalo)
    return False


def main() -> int:
    print("Iniciando Oficina Automática...")

    config_uvicorn = uvicorn.Config(
        fastapi_app,
        host=HOST,
        port=PUERTO,
        log_level="warning",
    )
    servidor = uvicorn.Server(config_uvicorn)
    hilo_servidor = threading.Thread(target=servidor.run, daemon=True)
    hilo_servidor.start()

    print("Esperando que el servidor esté listo...")
    if not _esperar_servidor(URL):
        print("Error: el servidor no respondió. Revisa la configuración en .env.")
        servidor.should_exit = True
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

    def _al_cerrar() -> None:
        servidor.should_exit = True

    ventana.events.closing += _al_cerrar
    webview.start()
    servidor.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
