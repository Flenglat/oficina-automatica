"""Servicio de lectura de documentos e imágenes.

Estrategia de 3 pasos para PDFs:
1. Intentar extraer texto directo con `pdfplumber`.
2. Si no hay texto suficiente (PDF escaneado o foto), renderizar a PNG con `PyMuPDF`.
3. Validar imágenes de entrada con `Pillow`.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pdfplumber
import pymupdf
from PIL import Image

EXTENSIONES_IMAGEN = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}
EXTENSIONES_TEXTO = {".txt", ".md", ".csv", ".log"}


@dataclass
class ContenidoDocumento:
    """Resultado de extracción de un archivo listo para enviarse a texto o visión."""

    tipo: Literal["texto", "imagen"]
    texto: str = ""
    rutas_imagenes: list[Path] = field(default_factory=list)
    paginas_totales: int = 0
    _temp_dir: tempfile.TemporaryDirectory[str] | None = field(
        default=None, repr=False, compare=False
    )

    def limpiar(self) -> None:
        """Elimina imágenes temporales generadas durante la rasterización de PDFs."""
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def __enter__(self) -> ContenidoDocumento:
        return self

    def __exit__(self, *_: object) -> None:
        self.limpiar()


def _leer_texto_plano(ruta_archivo: Path) -> str:
    try:
        return ruta_archivo.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ruta_archivo.read_text(encoding="latin-1")


def _extraer_texto_pdfplumber(ruta_pdf: Path) -> tuple[str, int]:
    textos: list[str] = []
    with pdfplumber.open(ruta_pdf) as pdf:
        total_paginas = len(pdf.pages)
        for pagina in pdf.pages:
            texto_pagina = pagina.extract_text() or ""
            if texto_pagina.strip():
                textos.append(texto_pagina.strip())
    return "\n\n".join(textos).strip(), total_paginas


def _renderizar_pdf_a_imagenes(
    ruta_pdf: Path,
    max_paginas: int = 3,
    dpi: int = 180,
) -> tuple[list[Path], int, tempfile.TemporaryDirectory[str]]:
    temp_dir = tempfile.TemporaryDirectory(prefix="oficina_pdf_")
    rutas: list[Path] = []
    try:
        with pymupdf.open(ruta_pdf) as doc:
            total_paginas = len(doc)
            limite = min(total_paginas, max_paginas)
            zoom = dpi / 72.0
            matriz = pymupdf.Matrix(zoom, zoom)
            for indice in range(limite):
                pagina = doc[indice]
                pix = pagina.get_pixmap(matrix=matriz)
                salida = Path(temp_dir.name) / f"{ruta_pdf.stem}_p{indice + 1}.png"
                pix.save(str(salida))
                rutas.append(salida)
    except Exception:
        temp_dir.cleanup()
        raise
    return rutas, total_paginas, temp_dir


def extraer_contenido(
    ruta_archivo: Path,
    min_caracteres_texto: int = 30,
    max_paginas_imagen: int = 3,
) -> ContenidoDocumento:
    """Extrae texto directo o genera imágenes de un documento para análisis con IA."""
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        raise FileNotFoundError(f"El archivo no existe: {ruta_archivo}")

    ext = ruta_archivo.suffix.lower()

    if ext in EXTENSIONES_TEXTO:
        texto = _leer_texto_plano(ruta_archivo)
        return ContenidoDocumento(tipo="texto", texto=texto, paginas_totales=1)

    if ext in EXTENSIONES_IMAGEN:
        with Image.open(ruta_archivo) as img:
            img.verify()
        return ContenidoDocumento(
            tipo="imagen",
            rutas_imagenes=[ruta_archivo],
            paginas_totales=1,
        )

    if ext == ".pdf":
        texto, total_paginas = _extraer_texto_pdfplumber(ruta_pdf=ruta_archivo)
        if len(texto.strip()) >= min_caracteres_texto:
            return ContenidoDocumento(
                tipo="texto",
                texto=texto,
                paginas_totales=total_paginas,
            )

        rutas, total_paginas, temp_dir = _renderizar_pdf_a_imagenes(
            ruta_pdf=ruta_archivo,
            max_paginas=max_paginas_imagen,
        )
        return ContenidoDocumento(
            tipo="imagen",
            rutas_imagenes=rutas,
            paginas_totales=total_paginas,
            _temp_dir=temp_dir,
        )

    raise ValueError(f"Formato de archivo no soportado para lectura: {ext or '(sin extensión)'}")


def leer_vista_previa(ruta_archivo: Path, max_caracteres: int = 1000) -> ContenidoDocumento:
    """Obtiene una vista previa rápida (texto recortado o primera imagen) para clasificación."""
    contenido = extraer_contenido(ruta_archivo, min_caracteres_texto=15, max_paginas_imagen=1)
    if contenido.tipo == "texto" and len(contenido.texto) > max_caracteres:
        contenido.texto = contenido.texto[:max_caracteres]
    return contenido
