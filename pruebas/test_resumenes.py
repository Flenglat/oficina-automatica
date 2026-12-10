"""Pruebas del módulo 3: Generador de resúmenes y 5 preguntas."""

import shutil
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from pruebas.conftest import FakeClienteIA
from src.modulos.resumenes import generar_resumen
from src.modulos.resumenes.generador_resumenes import (
    MAX_CARACTERES_BLOQUE,
    _dividir_en_bloques,
    _normalizar_preguntas,
    _normalizar_texto_resumen,
)
from src.pipeline import ConfiguracionOficina
from src.servicios.ia import ErrorServicioIA, LimiteGastoExcedidoError

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


def _respuesta_resumen_valida(*_: object) -> dict[str, Any]:
    return {
        "titulo": "Guía de Arquitectura Hexagonal",
        "resumen": [f"Línea de resumen {i}." for i in range(1, 11)],
        "preguntas": [
            {"pregunta": f"Pregunta {i}", "respuesta": f"Respuesta {i}"}
            for i in range(1, 6)
        ],
    }


def _crear_pdf_escaneado_multipagina(ruta_pdf: Path, paginas: int = 4) -> None:
    """Crea un PDF basado únicamente en imágenes (sin capa de texto) de N páginas."""
    doc = pymupdf.open()
    for idx in range(paginas):
        pagina = doc.new_page(width=200, height=200)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
        pix.set_rect(pix.irect, (200 + idx * 10, 210, 220))
        pagina.insert_image(pymupdf.Rect(20, 20, 180, 180), pixmap=pix)
    doc.save(str(ruta_pdf))
    doc.close()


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


def test_dividir_en_bloques_solapamiento_y_limites() -> None:
    assert _dividir_en_bloques("   \n  ") == []
    assert _dividir_en_bloques("Texto corto", max_chars=100, solapamiento=20) == ["Texto corto"]

    texto = "A" * 50 + "B" * 50 + "C" * 30
    bloques = _dividir_en_bloques(texto, max_chars=60, solapamiento=10)
    assert len(bloques) == 3
    assert bloques[0] == texto[0:60]
    assert bloques[1] == texto[50:110]
    assert bloques[2] == texto[100:130]
    assert bloques[0][-10:] == bloques[1][:10]

    with pytest.raises(ValueError):
        _dividir_en_bloques("abc", max_chars=0, solapamiento=0)
    with pytest.raises(ValueError):
        _dividir_en_bloques("abc", max_chars=10, solapamiento=-1)
    with pytest.raises(ValueError):
        _dividir_en_bloques("abc", max_chars=10, solapamiento=10)


def test_generar_resumen_reduccion_jerarquica_documento_muy_largo(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    doc = entorno_oficina.dir_procesados / "documentos" / "gigante.txt"
    # 5 bloques iniciales, y cada sub-resumen devuelve 1500 chars (> 4000 en total)
    doc.write_text(("Contenido técnico relevante. " * 700).strip(), encoding="utf-8")

    ia = FakeClienteIA(
        manejador_texto=lambda prompt, *_: (
            "Punto resumido compacto." if "Consolida" in prompt else ("Detalle clave. " * 100).strip()
        ),
        manejador_json=_respuesta_resumen_valida,
    )
    res = generar_resumen(
        doc,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "ok"
    llamadas_json = [c for c in ia.llamadas if c["metodo"] == "extraer_json"]
    assert len(llamadas_json) == 1
    assert len(llamadas_json[0]["prompt"]) < MAX_CARACTERES_BLOQUE + 1000
    assert any("Consolida" in c["prompt"] for c in ia.llamadas if c["metodo"] == "generar_texto")


def test_generar_resumen_no_sobrescribe_salida_existente(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    existente = entorno_oficina.dir_resumenes / "apunte_resumen.md"
    existente.write_text("# Resumen previo protegido\n", encoding="utf-8")

    doc = entorno_oficina.dir_procesados / "documentos" / "apunte.txt"
    doc.write_text("Este es un documento válido con suficiente texto para resumir.", encoding="utf-8")

    ia = FakeClienteIA(manejador_json=_respuesta_resumen_valida)
    res = generar_resumen(
        doc,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "ok"
    ruta_nueva = Path(res.datos["ruta_salida"])
    assert ruta_nueva.name == "apunte_resumen_1.md"
    assert ruta_nueva.exists()
    assert existente.read_text(encoding="utf-8") == "# Resumen previo protegido\n"


def test_normalizacion_resumen_y_preguntas_valores_inesperados() -> None:
    assert _normalizar_texto_resumen(None) == ""
    assert _normalizar_texto_resumen(123) == ""
    assert _normalizar_texto_resumen({"resumen": "x"}) == ""
    assert _normalizar_texto_resumen(True) == ""

    lista_mixta = ["L1\nL2", None, "   ", {"mal": 1}] + [f"L{i}" for i in range(3, 15)]
    normalizado = _normalizar_texto_resumen(lista_mixta)
    assert len(normalizado.splitlines()) == 10
    assert "None" not in normalizado

    preguntas = _normalizar_preguntas(
        [
            {"pregunta": None, "respuesta": "R1"},
            {"pregunta": "P2", "respuesta": None},
            "no-es-dict",
            {"pregunta": "P3", "respuesta": "R3"},
            {"pregunta": "P4", "respuesta": "R4"},
            {"pregunta": "P5", "respuesta": "R5"},
            {"pregunta": "P6", "respuesta": "R6"},
        ]
    )
    assert len(preguntas) == 4  # [:5] incluye "no-es-dict" y lo descarta
    assert preguntas[0].pregunta == ""
    assert preguntas[1].respuesta == ""
    assert _normalizar_preguntas("invalido") == []


def test_generar_resumen_json_con_nulos_o_tipo_inesperado_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    doc1 = entorno_oficina.dir_procesados / "documentos" / "nulos.txt"
    doc1.write_text("Documento con contenido suficiente para probar nulos en JSON.", encoding="utf-8")

    ia_nulos = FakeClienteIA(
        manejador_json=lambda *_: {
            "titulo": None,
            "resumen": ["Línea 1"],
            "preguntas": [{"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)],
        }
    )
    res1 = generar_resumen(
        doc1,
        entorno_oficina.dir_resumenes,
        ia_nulos,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res1.estado == "revisar"
    assert (entorno_oficina.dir_revisar / "nulos.txt").exists()

    doc2 = entorno_oficina.dir_procesados / "documentos" / "no_dict.txt"
    doc2.write_text("Documento con contenido suficiente para probar respuesta no dict.", encoding="utf-8")

    ia_lista = FakeClienteIA(manejador_json=lambda *_: ["inesperado"])  # type: ignore[return-value]
    res2 = generar_resumen(
        doc2,
        entorno_oficina.dir_resumenes,
        ia_lista,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res2.estado == "revisar"
    assert (entorno_oficina.dir_revisar / "no_dict.txt").exists()


def test_generar_resumen_pdf_escaneado_limita_ocr_a_dos_paginas(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    pdf = entorno_oficina.dir_procesados / "documentos" / "escaneado_4p.pdf"
    _crear_pdf_escaneado_multipagina(pdf, paginas=4)

    ia = FakeClienteIA(
        manejador_imagen=lambda ruta_img, *_: f"Texto OCR legible extraído de {ruta_img.name}.",
        manejador_json=_respuesta_resumen_valida,
    )
    res = generar_resumen(
        pdf,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "ok"
    llamadas_img = [c for c in ia.llamadas if c["metodo"] == "analizar_imagen"]
    assert len(llamadas_img) == 2


def test_generar_resumen_ocr_sin_texto_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    pdf = entorno_oficina.dir_procesados / "documentos" / "ilegible.pdf"
    _crear_pdf_escaneado_multipagina(pdf, paginas=1)

    ia = FakeClienteIA(manejador_imagen=lambda *_: "   ")
    res = generar_resumen(
        pdf,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "revisar"
    assert (entorno_oficina.dir_revisar / "ilegible.pdf").exists()


def test_generar_resumen_archivo_inexistente_y_errores_ia(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    inexistente = entorno_oficina.dir_procesados / "documentos" / "no_existe.txt"
    ia = FakeClienteIA()
    res_missing = generar_resumen(inexistente, entorno_oficina.dir_resumenes, ia)
    assert res_missing.estado == "error"

    doc = entorno_oficina.dir_procesados / "documentos" / "limite.txt"
    doc.write_text("Texto suficientemente largo para disparar llamada a la IA.", encoding="utf-8")

    def fallar_limite(*_: object) -> dict[str, Any]:
        raise LimiteGastoExcedidoError("Límite de llamadas alcanzado")

    res_limite = generar_resumen(
        doc,
        entorno_oficina.dir_resumenes,
        FakeClienteIA(manejador_json=fallar_limite),
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res_limite.estado == "error"
    assert (entorno_oficina.dir_revisar / "limite.txt").exists()

    doc_err = entorno_oficina.dir_procesados / "documentos" / "error_servicio.txt"
    doc_err.write_text("Otro texto suficientemente largo para probar ErrorServicioIA.", encoding="utf-8")

    def fallar_servicio(*_: object) -> dict[str, Any]:
        raise ErrorServicioIA("Timeout")

    res_err = generar_resumen(
        doc_err,
        entorno_oficina.dir_resumenes,
        FakeClienteIA(manejador_json=fallar_servicio),
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res_err.estado == "error"
    assert (entorno_oficina.dir_revisar / "error_servicio.txt").exists()


def test_generar_resumen_archivo_corrupto_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    corrupto = entorno_oficina.dir_procesados / "documentos" / "corrupto.pdf"
    corrupto.write_bytes(b"%PDF-corrupto-sin-estructura")

    ia = FakeClienteIA()
    res = generar_resumen(
        corrupto,
        entorno_oficina.dir_resumenes,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )

    assert res.estado == "revisar"
    assert (entorno_oficina.dir_revisar / "corrupto.pdf").exists()
