"""Pipeline principal que conecta los 3 módulos independientes (Regla de oro #2)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.core.modelos import Resultado
from src.modulos.facturas import procesar_factura
from src.modulos.organizador import organizar_archivo
from src.modulos.resumenes import generar_resumen
from src.servicios.ia import ClienteIA


@dataclass
class ConfiguracionOficina:
    """Rutas de trabajo de la oficina automática."""

    raiz: Path

    @property
    def dir_entrada(self) -> Path:
        return self.raiz / "entrada"

    @property
    def dir_procesados(self) -> Path:
        return self.raiz / "procesados"

    @property
    def dir_revisar(self) -> Path:
        return self.dir_procesados / "revisar"

    @property
    def ruta_excel(self) -> Path:
        return self.raiz / "salida" / "gastos.xlsx"

    @property
    def dir_resumenes(self) -> Path:
        return self.raiz / "salida" / "resumenes"

    def asegurar_directorios(self) -> None:
        """Garantiza que toda la estructura de carpetas exista antes de ejecutar."""
        for carpeta in (
            self.dir_entrada,
            self.dir_procesados / "facturas",
            self.dir_procesados / "tickets",
            self.dir_procesados / "documentos",
            self.dir_revisar,
            self.dir_resumenes,
        ):
            carpeta.mkdir(parents=True, exist_ok=True)


def _es_archivo_procesable(ruta: Path) -> bool:
    if not ruta.is_file():
        return False
    nombre = ruta.name
    if nombre.startswith(".") or nombre.startswith("~$") or nombre.endswith(".tmp"):
        return False
    return True


def procesar_archivo(
    ruta_archivo: Path,
    config: ConfiguracionOficina,
    ia: ClienteIA,
) -> dict[str, Any]:
    """Ejecuta el flujo completo para un archivo individual de `entrada/`."""
    config.asegurar_directorios()
    nombre_original = ruta_archivo.name

    res_org = organizar_archivo(
        ruta_archivo=ruta_archivo,
        dir_procesados=config.dir_procesados,
        ia=ia,
    )
    if res_org.estado != "ok":
        return {
            "archivo": nombre_original,
            "estado": res_org.estado,
            "categoria": "revisar",
            "organizacion": res_org,
            "procesamiento": None,
            "mensaje": res_org.mensaje,
        }

    categoria = res_org.datos["categoria"]
    ruta_clasificada = Path(res_org.datos["ruta_destino"])
    res_proc: Resultado | None = None

    if categoria in ("facturas", "tickets"):
        res_proc = procesar_factura(
            ruta_archivo=ruta_clasificada,
            ruta_excel=config.ruta_excel,
            ia=ia,
            dir_revisar=config.dir_revisar,
        )
    elif categoria == "documentos":
        res_proc = generar_resumen(
            ruta_archivo=ruta_clasificada,
            dir_salida=config.dir_resumenes,
            ia=ia,
            dir_revisar=config.dir_revisar,
        )

    estado_final = res_proc.estado if res_proc is not None else res_org.estado
    mensaje_final = res_proc.mensaje if res_proc is not None else res_org.mensaje

    return {
        "archivo": nombre_original,
        "estado": estado_final,
        "categoria": categoria,
        "organizacion": res_org,
        "procesamiento": res_proc,
        "mensaje": mensaje_final,
    }


def procesar_entrada(
    config: ConfiguracionOficina,
    ia: ClienteIA,
) -> list[dict[str, Any]]:
    """Procesa en lote todos los archivos pendientes dentro de `entrada/`."""
    config.asegurar_directorios()
    archivos = sorted(
        (p for p in config.dir_entrada.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )
    return [procesar_archivo(archivo, config=config, ia=ia) for archivo in archivos]
