"""Punto de entrada CLI de Oficina Automática (pasada única o vigilancia con watchdog)."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from src.pipeline import (
    ConfiguracionOficina,
    _es_archivo_procesable,
    procesar_archivo,
    procesar_entrada,
)
from src.servicios.ia import ClienteIA, crear_cliente_ia
from src.servicios.webhooks import crear_cliente_webhooks


def _imprimir_resultado(res: dict[str, Any]) -> None:
    icono = {"ok": "[OK]", "revisar": "[REVISAR]", "error": "[ERROR]"}.get(
        res["estado"], "[INFO]"
    )
    print(f"  {icono} {res['archivo']} ({res['categoria']}) -> {res['mensaje']}")
    enr = res.get("enrutamiento")
    datos = getattr(enr, "datos", None)
    if isinstance(datos, dict) and datos.get("webhook_enviado"):
        print(f"    Webhook: enviado a {datos.get('webhook_url', '')} (HTTP {datos.get('webhook_status', 0)})")


def _imprimir_resumen_lote(resultados: list[dict[str, Any]], ia: ClienteIA) -> None:
    if not resultados:
        print("No se encontraron archivos nuevos en entrada/.")
        return

    print(f"Procesados {len(resultados)} archivo(s):")
    for res in resultados:
        _imprimir_resultado(res)

    llamadas = getattr(ia, "llamadas_realizadas", len(getattr(ia, "llamadas", [])))
    gasto = float(getattr(ia, "gasto_estimado_usd", 0.0))
    print(
        f"Resumen IA: {llamadas} llamada(s) | "
        f"Gasto estimado: ${gasto:.4f} USD"
    )


class _ManejadorEntrada(FileSystemEventHandler):
    """Escucha archivos nuevos en `entrada/` y ejecuta el pipeline de forma serializada."""

    def __init__(
        self,
        config: ConfiguracionOficina,
        ia: ClienteIA,
        webhooks=None,
        espera_estabilizacion: float = 0.5,
    ) -> None:
        self.config = config
        self.ia = ia
        self.webhooks = webhooks
        self._espera_estabilizacion = max(0.0, float(espera_estabilizacion))
        self._lock = threading.Lock()

    def _procesar_ruta(self, ruta_raw: str | bytes) -> None:
        ruta = Path(os.fsdecode(ruta_raw))
        if not _es_archivo_procesable(ruta):
            return
        if self._espera_estabilizacion > 0:
            time.sleep(self._espera_estabilizacion)
        with self._lock:
            if not _es_archivo_procesable(ruta):
                return
            print(f"\nNuevo archivo detectado: {ruta.name}")
            try:
                resultado = procesar_archivo(ruta, config=self.config, ia=self.ia, webhooks=self.webhooks)
                _imprimir_resultado(resultado)
            except Exception as exc:
                print(f"  [ERROR] {ruta.name} (revisar) -> Error inesperado en vigilancia: {exc}")

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._procesar_ruta(event.src_path)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory and hasattr(event, "dest_path"):
            self._procesar_ruta(event.dest_path)


def vigilar_entrada(config: ConfiguracionOficina, ia: ClienteIA, webhooks=None) -> None:
    """Procesa archivos existentes y mantiene vigilancia en vivo sobre `entrada/`."""
    config.asegurar_directorios()
    print("Procesando archivos iniciales en entrada/...")
    _imprimir_resumen_lote(procesar_entrada(config=config, ia=ia, webhooks=webhooks), ia=ia)

    manejador = _ManejadorEntrada(config=config, ia=ia, webhooks=webhooks)
    observador = Observer()
    observador.schedule(manejador, str(config.dir_entrada), recursive=False)
    observador.start()
    print(f"\nVigilando '{config.dir_entrada}' en vivo (Ctrl+C para detener)...")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nDeteniendo Oficina Automática...")
    finally:
        observador.stop()
        observador.join()


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oficina-automatica",
        description="Automatiza clasificación de archivos, lectura de facturas y resúmenes de estudio.",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Vigila la carpeta entrada/ continuamente usando watchdog.",
    )
    parser.add_argument(
        "--raiz",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Carpeta raíz del proyecto (por defecto el directorio del repositorio).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = construir_parser()
    args = parser.parse_args(argv)

    raiz = args.raiz.resolve()
    if raiz.exists() and not raiz.is_dir():
        print(f"Error: la ruta --raiz no es un directorio: {raiz}", file=sys.stderr)
        return 1

    config = ConfiguracionOficina(raiz=raiz)
    config.asegurar_directorios()
    ia = crear_cliente_ia(env_path=raiz / ".env")
    webhooks = crear_cliente_webhooks(env_path=raiz / ".env", config_json_path=config.ruta_config_webhooks)

    print(
        f"Oficina Automática | Proveedor IA: {ia.config.proveedor} | "
        f"Límite: ${ia.config.limite_gasto_usd:.2f} USD / {ia.config.max_llamadas} llamadas"
    )
    resumen_webhooks = webhooks.config.resumen_seguro()
    print("Webhooks: " + ("activo" if resumen_webhooks["activo"] else "desactivado"))

    if args.watch:
        vigilar_entrada(config=config, ia=ia, webhooks=webhooks)
        return 0

    resultados = procesar_entrada(config=config, ia=ia, webhooks=webhooks)
    _imprimir_resumen_lote(resultados, ia=ia)
    return 1 if any(r.get("estado") == "error" for r in resultados) else 0


if __name__ == "__main__":
    sys.exit(main())
