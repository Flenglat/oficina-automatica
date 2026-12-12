"""Lanzador multiplataforma para Oficina Automática (escritorio nativo o navegador).

Arranca el servidor FastAPI en un hilo en segundo plano y abre una ventana nativa
con pywebview. Si pywebview no está disponible o se indica `--web`, abre el navegador
predeterminado del sistema. Compatible con Windows, macOS, Linux y PyInstaller.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from src.servicios.persistencia import resolver_directorio_codigo, resolver_directorio_datos

PUERTO_DEFECTO = 8765
HOST_DEFECTO = "127.0.0.1"

RAIZ_CODIGO = resolver_directorio_codigo()
if str(RAIZ_CODIGO) not in sys.path:
    sys.path.insert(0, str(RAIZ_CODIGO))


def _buscar_puerto_libre(host: str, puerto_inicial: int, intentos: int = 20) -> int:
    """Devuelve `puerto_inicial` si está libre o busca el siguiente puerto disponible."""
    for desplazamiento in range(intentos):
        candidato = puerto_inicial + desplazamiento
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidato))
                return candidato
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _esperar_servidor(url: str, intentos: int = 50, intervalo: float = 0.2) -> bool:
    for _ in range(intentos):
        try:
            with urllib.request.urlopen(url + "/api/salud", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(intervalo)
    return False


def _registrar_error_log(ruta_datos: Path, mensaje: str) -> None:
    try:
        ruta_log = ruta_datos / "salida" / "arranque.log"
        ruta_log.parent.mkdir(parents=True, exist_ok=True)
        with ruta_log.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {mensaje}\n")
    except OSError:
        pass


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oficina-escritorio",
        description="Lanza la interfaz web/escritorio de Oficina Automática.",
    )
    parser.add_argument(
        "--web",
        "--navegador",
        action="store_true",
        help="Abre la interfaz en el navegador del sistema en lugar de pywebview.",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("OFICINA_HOST", HOST_DEFECTO),
        help="Dirección de escucha (por defecto 127.0.0.1).",
    )
    parser.add_argument(
        "--puerto",
        "--port",
        type=int,
        default=int(os.getenv("PORT") or os.getenv("OFICINA_PUERTO") or PUERTO_DEFECTO),
        help="Puerto preferido para el servidor local (por defecto 8765).",
    )
    parser.add_argument(
        "--raiz",
        type=Path,
        default=None,
        help="Carpeta raíz persistente de datos (entrada/, procesados/, salida/).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = construir_parser()
    args = parser.parse_args(argv)

    if args.raiz is not None:
        os.environ["OFICINA_DATA_DIR"] = str(args.raiz.expanduser().resolve())

    ruta_datos = resolver_directorio_datos(raiz_codigo=RAIZ_CODIGO)
    try:
        from escritorio.servidor import app as fastapi_app
    except Exception:
        detalle = traceback.format_exc()
        _registrar_error_log(ruta_datos, detalle)
        print(f"Error al cargar la aplicación:\n{detalle}", file=sys.stderr)
        return 1

    host = args.host
    host_cliente = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    puerto = _buscar_puerto_libre(host_cliente, args.puerto)
    url = f"http://{host_cliente}:{puerto}"

    print("Iniciando Oficina Automática...")
    config_uvicorn = uvicorn.Config(
        fastapi_app,
        host=host,
        port=puerto,
        log_level="warning",
    )
    servidor = uvicorn.Server(config_uvicorn)
    hilo_servidor = threading.Thread(target=servidor.run, daemon=True)
    hilo_servidor.start()

    print("Esperando que el servidor esté listo...")
    if not _esperar_servidor(url):
        msg = "Error: el servidor no respondió. Revisa la configuración en .env o salida/arranque.log."
        _registrar_error_log(ruta_datos, msg)
        print(msg, file=sys.stderr)
        servidor.should_exit = True
        return 1

    print(f"Servidor activo en {url}")

    if not args.web:
        try:
            import webview

            ventana = webview.create_window(
                title="Oficina Automática",
                url=url,
                width=1280,
                height=820,
                min_size=(360, 560),
                resizable=True,
            )

            def _al_cerrar() -> None:
                servidor.should_exit = True

            ventana.events.closing += _al_cerrar
            webview.start()
            servidor.should_exit = True
            return 0
        except Exception as exc:
            _registrar_error_log(ruta_datos, f"pywebview no disponible ({exc}); abriendo navegador.")
            print(f"Ventana nativa no disponible ({exc}); abriendo en navegador predeterminado...")

    webbrowser.open(url)
    print(f"Abre {url} en tu navegador (Ctrl+C para detener).")
    try:
        while hilo_servidor.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nDeteniendo Oficina Automática...")
    finally:
        servidor.should_exit = True
        hilo_servidor.join(timeout=3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
