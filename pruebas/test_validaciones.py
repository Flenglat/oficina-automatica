"""Pruebas de reglas puras de validación en `src/core/validaciones.py`."""

import math

import pytest

from src.core.modelos import Factura, PreguntaRespuesta, Resumen
from src.core.validaciones import validar_factura, validar_resumen


def test_validar_factura_cuadre_exacto() -> None:
    factura = Factura(
        fecha="2026-12-01",
        proveedor="Papelería El Sol",
        subtotal=100.0,
        impuestos=16.0,
        total=116.0,
        archivo_origen="f1.pdf",
    )
    ok, _ = validar_factura(factura)
    assert ok is True


def test_validar_factura_dentro_tolerancia_un_centavo() -> None:
    factura = Factura(
        fecha="2026-12-01",
        proveedor="Café Central",
        subtotal=86.21,
        impuestos=13.79,
        total=100.01,
        archivo_origen="t1.png",
    )
    ok, _ = validar_factura(factura, tolerancia=0.01)
    assert ok is True


def test_validar_factura_fuera_de_tolerancia() -> None:
    factura = Factura(
        fecha="2026-12-01",
        proveedor="Proveedor X",
        subtotal=100.0,
        impuestos=16.0,
        total=120.0,
        archivo_origen="f2.pdf",
    )
    ok, msg = validar_factura(factura, tolerancia=0.01)
    assert ok is False
    assert "no cuadra" in msg.lower()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fecha": "", "proveedor": "A", "subtotal": 10.0, "impuestos": 0.0, "total": 10.0},
        {"fecha": "YYYY-MM-DD", "proveedor": "A", "subtotal": 10.0, "impuestos": 0.0, "total": 10.0},
        {"fecha": "2026-02-30", "proveedor": "A", "subtotal": 10.0, "impuestos": 0.0, "total": 10.0},
        {"fecha": "10/12/2026", "proveedor": "A", "subtotal": 10.0, "impuestos": 0.0, "total": 10.0},
        {"fecha": "2026-12-01", "proveedor": " ", "subtotal": 10.0, "impuestos": 0.0, "total": 10.0},
        {"fecha": "2026-12-01", "proveedor": "A", "subtotal": -1.0, "impuestos": 2.0, "total": 1.0},
        {"fecha": "2026-12-01", "proveedor": "A", "subtotal": 10.0, "impuestos": -1.0, "total": 9.0},
        {"fecha": "2026-12-01", "proveedor": "A", "subtotal": 0.0, "impuestos": 0.0, "total": 0.0},
        {"fecha": "2026-12-01", "proveedor": "A", "subtotal": math.nan, "impuestos": 0.0, "total": 1.0},
    ],
)
def test_validar_factura_campos_invalidos(kwargs: dict) -> None:
    factura = Factura(**kwargs)
    ok, _ = validar_factura(factura)
    assert ok is False


def test_validar_resumen_valido() -> None:
    preguntas = [PreguntaRespuesta(f"P{i}", f"R{i}") for i in range(1, 6)]
    resumen = Resumen(
        titulo="Apuntes",
        resumen="\n".join(f"Línea {i}" for i in range(1, 11)),
        preguntas=preguntas,
        archivo_origen="apuntes.txt",
    )
    ok, _ = validar_resumen(resumen)
    assert ok is True


def test_validar_resumen_preguntas_incompletas() -> None:
    preguntas = [PreguntaRespuesta(f"P{i}", f"R{i}") for i in range(1, 4)]
    resumen = Resumen(titulo="Apuntes", resumen="Línea 1", preguntas=preguntas)
    ok, msg = validar_resumen(resumen)
    assert ok is False
    assert "5" in msg
