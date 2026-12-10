"""Utilidades seguras de manipulación de archivos (nunca borrar, nunca sobrescribir)."""

from __future__ import annotations

import shutil
from pathlib import Path


def ruta_disponible(carpeta_destino: Path, nombre_archivo: str) -> Path:
    """Calcula una ruta libre en `carpeta_destino` añadiendo sufijo numérico si hay colisión."""
    carpeta_destino.mkdir(parents=True, exist_ok=True)
    candidato = carpeta_destino / nombre_archivo
    if not candidato.exists():
        return candidato

    origen = Path(nombre_archivo)
    contador = 1
    while True:
        candidato = carpeta_destino / f"{origen.stem}_{contador}{origen.suffix}"
        if not candidato.exists():
            return candidato
        contador += 1


def mover_sin_sobrescribir(origen: Path, carpeta_destino: Path) -> Path:
    """Mueve un archivo a `carpeta_destino` garantizando que no se borre ni sobrescriba nada."""
    destino = ruta_disponible(carpeta_destino, origen.name)
    shutil.move(str(origen), str(destino))
    return destino
