"""Pruebas del módulo 2: Lector de facturas (texto, imagen/escaneo, Excel y duplicados)."""

import math
import shutil
from pathlib import Path

import pytest

from pruebas.conftest import FakeClienteIA
from src.modulos.facturas import procesar_factura
from src.modulos.facturas.lector_facturas import _limpiar_monto
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen import leer_facturas_excel
from src.servicios.ia import ErrorServicioIA, LimiteGastoExcedidoError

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


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        (100, 100.0),
        (0, 0.0),
        (86.21, 86.21),
        ("$1,000.00", 1000.0),
        ("MXN 1,234,567.89", 1234567.89),
        ("€ 1.234,56", 1234.56),
        ("12,50", 12.5),
        ("12,5", 12.5),
        ("1,000", 1000.0),
        ("0,125", 0.125),
        ("1.234.567", 1234567.0),
        ("1,000,50", 1000.5),
        ("-50.25", -50.25),
        ("-$50.25", -50.25),
        ("$ 1 234.50", 1234.5),
    ],
)
def test_limpiar_monto_formatos_validos(valor: object, esperado: float) -> None:
    assert _limpiar_monto(valor) == pytest.approx(esperado)


@pytest.mark.parametrize(
    "valor",
    [
        True,
        False,
        None,
        "",
        "   ",
        float("nan"),
        float("inf"),
        float("-inf"),
        "NaN",
        "inf",
        "-Infinity",
        "-",
        ".",
        ",",
        "12-34",
        "1.2.3",
        "100,",
        "N/A",
        [100],
        {"total": 100},
    ],
)
def test_limpiar_monto_valores_invalidos(valor: object) -> None:
    with pytest.raises(ValueError):
        _limpiar_monto(valor)


@pytest.mark.parametrize("impuestos_raw", [None, "", "   "])
def test_procesar_ticket_sin_impuestos_desglosados(
    entorno_oficina: ConfiguracionOficina,
    impuestos_raw: object,
) -> None:
    destino_img = entorno_oficina.dir_procesados / "tickets" / "ticket_cafe_real.png"
    shutil.copy2(DIR_MUESTRAS / "ticket_cafe_real.png", destino_img)

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "fecha": "2026-12-04",
            "proveedor": "Cafe Express",
            "subtotal": "85.00",
            "impuestos": impuestos_raw,
            "total": "85.00",
        }
    )

    res = procesar_factura(
        destino_img,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "ok"
    filas = leer_facturas_excel(entorno_oficina.ruta_excel)
    assert len(filas) == 1
    assert filas[0]["impuestos"] == 0.0
    assert filas[0]["total"] == 85.0


@pytest.mark.parametrize(
    ("total", "estado_esperado"),
    [
        (100.01, "ok"),
        (99.99, "ok"),
        (100.02, "revisar"),
        (99.98, "revisar"),
    ],
)
def test_procesar_factura_tolerancia_un_centavo(
    entorno_oficina: ConfiguracionOficina,
    total: float,
    estado_esperado: str,
) -> None:
    destino_pdf = entorno_oficina.dir_procesados / "facturas" / "factura_texto_real.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", destino_pdf)

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "fecha": "2026-12-05",
            "proveedor": "Papeleria El Sol",
            "subtotal": 86.21,
            "impuestos": 13.79,
            "total": total,
        }
    )

    res = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == estado_esperado


def test_duplicado_por_hash_con_distinto_nombre_archivo(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    pdf_a = entorno_oficina.dir_procesados / "facturas" / "factura_a.pdf"
    pdf_b = entorno_oficina.dir_procesados / "facturas" / "factura_b.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", pdf_a)
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", pdf_b)

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "fecha": "2026-12-01",
            "proveedor": "Papeleria El Sol S.A. de C.V.",
            "subtotal": 1000.0,
            "impuestos": 160.0,
            "total": 1160.0,
        }
    )

    res1 = procesar_factura(pdf_a, entorno_oficina.ruta_excel, ia, entorno_oficina.dir_revisar)
    res2 = procesar_factura(pdf_b, entorno_oficina.ruta_excel, ia, entorno_oficina.dir_revisar)

    assert res1.estado == "ok" and res1.datos["registrado"] is True
    assert res2.estado == "ok" and res2.datos["registrado"] is False
    assert len(leer_facturas_excel(entorno_oficina.ruta_excel)) == 1


def test_factura_inexistente_retorna_error(entorno_oficina: ConfiguracionOficina) -> None:
    inexistente = entorno_oficina.dir_procesados / "facturas" / "no_existe.pdf"
    res = procesar_factura(
        inexistente,
        entorno_oficina.ruta_excel,
        FakeClienteIA(),
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "error"
    assert res.datos is None


def test_factura_texto_vacio_va_a_revisar_sin_llamar_ia(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    ticket_vacio = entorno_oficina.dir_procesados / "tickets" / "vacio.txt"
    ticket_vacio.write_text("   \n  ", encoding="utf-8")
    ia = FakeClienteIA()

    res = procesar_factura(
        ticket_vacio,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "revisar"
    assert len(ia.llamadas) == 0
    assert not ticket_vacio.exists()
    assert (entorno_oficina.dir_revisar / "vacio.txt").exists()


def test_factura_corrupta_o_no_soportada_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    pdf_corrupto = entorno_oficina.dir_procesados / "facturas" / "corrupta.pdf"
    pdf_corrupto.write_bytes(b"no es un pdf real")

    res = procesar_factura(
        pdf_corrupto,
        entorno_oficina.ruta_excel,
        FakeClienteIA(),
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "revisar"
    assert not pdf_corrupto.exists()
    assert (entorno_oficina.dir_revisar / "corrupta.pdf").exists()


@pytest.mark.parametrize(
    "error_ia",
    [
        ErrorServicioIA("Timeout en Ollama"),
        LimiteGastoExcedidoError("Límite de llamadas excedido"),
    ],
)
def test_error_ia_resguarda_archivo_en_revisar(
    entorno_oficina: ConfiguracionOficina,
    error_ia: Exception,
) -> None:
    destino_pdf = entorno_oficina.dir_procesados / "facturas" / "factura_texto_real.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", destino_pdf)

    def fallar(*_: object) -> dict:
        raise error_ia

    ia = FakeClienteIA(manejador_json=fallar)
    res = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "error"
    assert not destino_pdf.exists()
    assert (entorno_oficina.dir_revisar / "factura_texto_real.pdf").exists()


@pytest.mark.parametrize(
    "respuesta_rara",
    [
        ["no", "es", "dict"],
        None,
        {
            "fecha": None,
            "proveedor": "Papeleria",
            "subtotal": 100.0,
            "impuestos": 0.0,
            "total": 100.0,
        },
        {
            "fecha": "2026-12-01",
            "proveedor": None,
            "subtotal": 100.0,
            "impuestos": 0.0,
            "total": 100.0,
        },
        {
            "fecha": True,
            "proveedor": "Papeleria",
            "subtotal": 100.0,
            "impuestos": 0.0,
            "total": 100.0,
        },
        {
            "fecha": "2026-12-01",
            "proveedor": "Papeleria",
            "subtotal": [100.0],
            "impuestos": 0.0,
            "total": 100.0,
        },
        {
            "fecha": "2026-12-01",
            "proveedor": "Papeleria",
            "subtotal": 100.0,
            "impuestos": 0.0,
            "total": math.nan,
        },
        {
            "fecha": "2026-12-01",
            "proveedor": "Papeleria",
            "subtotal": 100.0,
            "impuestos": False,
            "total": 100.0,
        },
    ],
)
def test_tipos_inesperados_json_ia_van_a_revisar(
    entorno_oficina: ConfiguracionOficina,
    respuesta_rara: object,
) -> None:
    destino_pdf = entorno_oficina.dir_procesados / "facturas" / "factura_texto_real.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", destino_pdf)

    ia = FakeClienteIA(manejador_json=lambda *_: respuesta_rara)  # type: ignore[arg-type, return-value]
    res = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "revisar"
    assert not destino_pdf.exists()
    assert (entorno_oficina.dir_revisar / "factura_texto_real.pdf").exists()
    assert not entorno_oficina.ruta_excel.exists()


def test_error_excel_corrupto_resguarda_en_revisar_sin_sobrescribir(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    entorno_oficina.ruta_excel.parent.mkdir(parents=True, exist_ok=True)
    entorno_oficina.ruta_excel.write_bytes(b"archivo excel corrupto")

    # Pre-poblar colisión en revisar/ para validar Regla #5
    (entorno_oficina.dir_revisar / "factura_texto_real.pdf").write_bytes(b"previo")

    destino_pdf = entorno_oficina.dir_procesados / "facturas" / "factura_texto_real.pdf"
    shutil.copy2(DIR_MUESTRAS / "factura_texto_real.pdf", destino_pdf)

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "fecha": "2026-12-01",
            "proveedor": "Papeleria El Sol",
            "subtotal": 100.0,
            "impuestos": 16.0,
            "total": 116.0,
        }
    )

    res = procesar_factura(
        destino_pdf,
        entorno_oficina.ruta_excel,
        ia,
        dir_revisar=entorno_oficina.dir_revisar,
    )
    assert res.estado == "error"
    assert not destino_pdf.exists()
    assert (entorno_oficina.dir_revisar / "factura_texto_real.pdf").read_bytes() == b"previo"
    assert (entorno_oficina.dir_revisar / "factura_texto_real_1.pdf").exists()
