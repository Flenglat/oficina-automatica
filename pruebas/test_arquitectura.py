"""Pruebas de cumplimiento de las Reglas de Oro de arquitectura."""

import ast
from pathlib import Path

RAIZ_SRC = Path(__file__).resolve().parent.parent / "src"


def _obtener_imports(ruta_py: Path) -> list[str]:
    arbol = ast.parse(ruta_py.read_text(encoding="utf-8"), filename=str(ruta_py))
    imports: list[str] = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                imports.append(alias.name)
        elif isinstance(nodo, ast.ImportFrom) and nodo.module:
            imports.append(nodo.module)
    return imports


def test_regla_oro_1_core_no_importa_servicios_ni_modulos() -> None:
    for archivo in (RAIZ_SRC / "core").glob("*.py"):
        for mod in _obtener_imports(archivo):
            assert not mod.startswith("src.servicios"), f"{archivo.name} importa {mod}"
            assert not mod.startswith("src.modulos"), f"{archivo.name} importa {mod}"


def test_regla_oro_2_modulos_no_se_importan_entre_si() -> None:
    dir_modulos = RAIZ_SRC / "modulos"
    subpaquetes = [p.name for p in dir_modulos.iterdir() if p.is_dir() and not p.name.startswith("__")]

    for sub in subpaquetes:
        otros = [o for o in subpaquetes if o != sub]
        for archivo in (dir_modulos / sub).glob("*.py"):
            for mod in _obtener_imports(archivo):
                for otro in otros:
                    assert not mod.startswith(f"src.modulos.{otro}"), (
                        f"Módulo '{sub}' ({archivo.name}) viola Regla #2 importando '{mod}'"
                    )


def test_regla_oro_3_solo_ia_py_usa_http_para_ia() -> None:
    for archivo in RAIZ_SRC.rglob("*.py"):
        if archivo == RAIZ_SRC / "servicios" / "ia.py":
            continue
        imports = _obtener_imports(archivo)
        for prohibido in ("urllib.request", "requests", "httpx", "openai", "dashscope", "ollama"):
            assert prohibido not in imports, f"{archivo} importa {prohibido} fuera de ia.py"
