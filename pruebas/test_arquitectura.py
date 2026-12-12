"""Pruebas de cumplimiento de las Reglas de Oro de arquitectura."""

import ast
import importlib
from pathlib import Path

RAIZ_PROYECTO = Path(__file__).resolve().parent.parent
RAIZ_SRC = RAIZ_PROYECTO / "src"


def _resolver_modulo_relativo(ruta_py: Path, modulo: str | None, nivel: int) -> str:
    rel = ruta_py.relative_to(RAIZ_PROYECTO)
    partes_paquete = list(rel.parent.parts)
    if nivel > 1:
        partes_paquete = partes_paquete[: max(0, len(partes_paquete) - (nivel - 1))]
    if modulo:
        partes_paquete.extend(modulo.split("."))
    return ".".join(partes_paquete)


def _obtener_imports(ruta_py: Path) -> list[str]:
    arbol = ast.parse(ruta_py.read_text(encoding="utf-8"), filename=str(ruta_py))
    imports: list[str] = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                imports.append(alias.name)
        elif isinstance(nodo, ast.ImportFrom):
            if nodo.level > 0:
                resuelto = _resolver_modulo_relativo(ruta_py, nodo.module, nodo.level)
                if resuelto:
                    imports.append(resuelto)
                    for alias in nodo.names:
                        imports.append(f"{resuelto}.{alias.name}")
            elif nodo.module:
                imports.append(nodo.module)
    return imports


def test_regla_oro_1_core_no_importa_servicios_ni_modulos() -> None:
    for archivo in (RAIZ_SRC / "core").rglob("*.py"):
        for mod in _obtener_imports(archivo):
            assert not mod.startswith("src.servicios"), f"{archivo.name} importa {mod}"
            assert not mod.startswith("src.modulos"), f"{archivo.name} importa {mod}"


def test_regla_oro_2_modulos_no_se_importan_entre_si() -> None:
    dir_modulos = RAIZ_SRC / "modulos"
    subpaquetes = [p.name for p in dir_modulos.iterdir() if p.is_dir() and not p.name.startswith("__")]

    for sub in subpaquetes:
        otros = [o for o in subpaquetes if o != sub]
        for archivo in (dir_modulos / sub).rglob("*.py"):
            for mod in _obtener_imports(archivo):
                for otro in otros:
                    assert not mod.startswith(f"src.modulos.{otro}"), (
                        f"Módulo '{sub}' ({archivo.name}) viola Regla #2 importando '{mod}'"
                    )


def test_regla_oro_3_solo_ia_py_usa_http_para_ia() -> None:
    prohibidos = (
        "urllib",
        "urllib.request",
        "http.client",
        "requests",
        "httpx",
        "aiohttp",
        "openai",
        "dashscope",
        "ollama",
        "anthropic",
    )
    for archivo in RAIZ_SRC.rglob("*.py"):
        if archivo == RAIZ_SRC / "servicios" / "ia.py":
            continue
        imports = _obtener_imports(archivo)
        for mod in imports:
            if archivo in (
                RAIZ_SRC / "servicios" / "webhooks.py",
                RAIZ_SRC / "servicios" / "almacen_supabase.py",
            ) and mod in ("urllib", "urllib.request", "urllib.error", "urllib.parse"):
                continue
            for prohibido in prohibidos:
                assert mod != prohibido and not mod.startswith(f"{prohibido}."), (
                    f"{archivo} importa {mod} fuera de ia.py"
                )


def test_regla_oro_4_modulos_exponen_unica_funcion_de_entrada() -> None:
    esperados = {
        "organizador": "organizar_archivo",
        "facturas": "procesar_factura",
        "resumenes": "generar_resumen",
        "enrutador": "enrutar_comprobante",
    }
    for subpaquete, nombre_funcion in esperados.items():
        modulo = importlib.import_module(f"src.modulos.{subpaquete}")
        exportados = getattr(modulo, "__all__", [])
        assert exportados == [nombre_funcion]
        assert callable(getattr(modulo, nombre_funcion))
