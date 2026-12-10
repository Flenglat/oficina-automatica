"""Pruebas del módulo 2: Lector de facturas (texto, imagen/escaneo, Excel y duplicados)."""

import shutil
from pathlib import Path

from pruebas.conftest import FakeClienteIA
from src.modulos.facturas import procesar_factura
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen import leer_facturas_excel

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


def test_procesar_factura_pdf_texto_y_evitar_duplicados(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    destino_pdf = entorno_oficina.dir_procesados / "facturas" / "factura_texto_real.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", destino_pdf)

    ia = FakeClienteIA(
        manejador_json=lambda prompt, ruta_img, _: {
            "fecha": "2026-12-01",
            "proveedor": "Papeleria El Sol S.A. de C.V.",
            "subtotal": "$1,000.00",
            "impuestos": "$160.00",
            "total": "$1,160.00",
        }
    )

    res1 = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res1.estado == "ok"
    assert res1.datos["registrado"] is True
    assert ia.llamadas[0]["ruta_imagen"] is None  # PDF de texto directo, no visión

    # Segunda ejecución del mismo archivo: no debe duplicar fila en gastos.xlsx
    res2 = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res2.estado == "ok"
    assert res2.datos["registrado"] is False
    filas = leer_facturas_excel(entorno_oficina.ruta_excel)
    assert len(filas) == 1
    assert filas[0]["total"] == 1160.0


def test_procesar_factura_escaneada_usa_vision(entorno_oficina: ConfiguracionOficina) -> None:
    destino_pdf = entorno_oficina.dir_procesados / "facturas" / "factura_escaneada_real.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_escaneada_real.pdf", destino_pdf)

    ia = FakeClienteIA(
        manejador_json=lambda prompt, ruta_img, _: {
            "fecha": "2026-12-02",
            "proveedor": "Ferreteria Norte",
            "subtotal": 500.0,
            "impuestos": 80.0,
            "total": 580.0,
        }
    )

    res = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "ok"
    assert ia.llamadas[0]["ruta_imagen"] is not None  # PyMuPDF renderizó el escaneo a imagen
    filas = leer_facturas_excel(entorno_oficina.ruta_excel)
    assert len(filas) == 1
    assert filas[0]["proveedor"] == "Ferreteria Norte"


def test_procesar_factura_descuadrada_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    destino_img = entorno_oficina.dir_procesados / "tickets" / "ticket_cafe_real.png"
    shutil.copy2(DIR_MUESTRAS / "ticket_cafe_real.png", destino_img)

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "fecha": "2026-12-03",
            "proveedor": "Cafe Central",
            "subtotal": 86.21,
            "impuestos": 13.79,
            "total": 150.00,  # Descuadre intencional
        }
    )

    res = procesar_factura(
        destino_img,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "revisar"
    assert not destino_img.exists()
    assert (entorno_oficina.dir_revisar / "ticket_cafe_real.png").exists()
    assert not entorno_oficina.ruta_excel.exists()
