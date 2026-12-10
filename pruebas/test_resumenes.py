"""Pruebas del módulo 3: Generador de resúmenes y 5 preguntas."""

import shutil
from pathlib import Path

from pruebas.conftest import FakeClienteIA
from src.modulos.resumenes import generar_resumen
from src.pipeline import ConfiguracionOficina

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


def _respuesta_resumen_valida(*_: object) -> dict:
    return {
        "titulo": "Guía de Arquitectura Hexagonal",
        "resumen": [f"Línea de resumen {i}." for i in range(1, 11)],
        "preguntas": [
            {"pregunta": f"Pregunta {i}", "respuesta": f"Respuesta {i}"}
            for i in range(1, 6)
        ],
    }


def test_generar_resumen_documento_largo_divide_en_bloques(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    doc = entorno_oficina.dir_procesados / "documentos" / "apuntes_arquitectura_largo.txt"
    shutil.copy2(DIR_MUESTRAS / "apuntes_arquitectura_largo.txt", doc)

    ia = FakeClienteIA(manejador_json=_respuesta_resumen_valida)
    res = generar_resumen(
        doc,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "ok"
    assert res.datos["bloques_procesados"] >= 2
    llamadas_texto = [c for c in ia.llamadas if c["metodo"] == "generar_texto"]
    assert len(llamadas_texto) >= 2

    ruta_salida = Path(res.datos["ruta_salida"])
    assert ruta_salida.exists()
    contenido_md = ruta_salida.read_text(encoding="utf-8")
    assert "# Guía de Arquitectura Hexagonal" in contenido_md
    assert "Pregunta 5" in contenido_md


def test_generar_resumen_documento_vacio_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    doc = entorno_oficina.dir_procesados / "documentos" / "vacio.txt"
    doc.write_text("Hola", encoding="utf-8")  # Muy corto (<20 chars)

    ia = FakeClienteIA()
    res = generar_resumen(
        doc,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "revisar"
    assert (entorno_oficina.dir_revisar / "vacio.txt").exists()
    assert len(ia.llamadas) == 0
