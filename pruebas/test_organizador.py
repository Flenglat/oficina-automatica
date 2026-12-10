"""Pruebas del módulo 1: Organizador."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from pruebas.conftest import FakeClienteIA
from src.modulos.organizador import organizar_archivo
from src.pipeline import ConfiguracionOficina
from src.servicios.ia import ErrorServicioIA, LimiteGastoExcedidoError

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


def test_organizar_clasifica_y_mueve_sin_borrar(entorno_oficina: ConfiguracionOficina) -> None:
    archivo = entorno_oficina.dir_entrada / "nota_clase.txt"
    archivo.write_text("Apuntes de historia contemporánea sobre la revolución industrial.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "categoria": "documento",
            "confianza": 0.94,
            "razon": "Texto académico",
        }
    )

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "ok"
    assert res.datos["categoria"] == "documentos"
    destino = Path(res.datos["ruta_destino"])
    assert destino.exists()
    assert destino.parent.name == "documentos"
    assert not archivo.exists()


def test_organizar_extension_desconocida_va_a_revisar(entorno_oficina: ConfiguracionOficina) -> None:
    archivo = entorno_oficina.dir_entrada / "raro.xyz"
    archivo.write_bytes(b"1234")
    ia = FakeClienteIA()

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    assert Path(res.datos["ruta_destino"]).parent.name == "revisar"
    assert len(ia.llamadas) == 0


def test_organizar_baja_confianza_va_a_revisar(entorno_oficina: ConfiguracionOficina) -> None:
    archivo = entorno_oficina.dir_entrada / "dudoso.txt"
    archivo.write_text("Texto ambiguo con montos pero sin contexto claro.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda *_: {"categoria": "factura", "confianza": 0.40, "razon": "Dudoso"}
    )

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    assert Path(res.datos["ruta_destino"]).parent.name == "revisar"


def test_organizar_evita_sobrescribir_colision_de_nombres(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    existente = entorno_oficina.dir_procesados / "facturas" / "recibo.txt"
    existente.write_text("anterior", encoding="utf-8")

    nuevo = entorno_oficina.dir_entrada / "recibo.txt"
    nuevo.write_text("Factura 2026 subtotal 100 iva 16 total 116", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda *_: {"categoria": "factura", "confianza": 0.99, "razon": "Factura"}
    )

    res = organizar_archivo(nuevo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "ok"
    destino = Path(res.datos["ruta_destino"])
    assert destino.name == "recibo_1.txt"
    assert existente.read_text(encoding="utf-8") == "anterior"


def test_organizar_error_ia_resguarda_archivo_en_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "apunte.txt"
    archivo.write_text("Contenido válido", encoding="utf-8")

    def fallar(*_: object) -> dict:
        raise LimiteGastoExcedidoError("Sin presupuesto")

    ia = FakeClienteIA(manejador_json=fallar)
    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)

    assert res.estado == "error"
    assert Path(res.datos["ruta_destino"]).parent.name == "revisar"
    assert Path(res.datos["ruta_destino"]).exists()


def test_organizar_archivo_inexistente_y_directorio_retornan_error(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    ia = FakeClienteIA()
    faltante = entorno_oficina.dir_entrada / "no_existe.txt"
    res_faltante = organizar_archivo(faltante, entorno_oficina.dir_procesados, ia)
    assert res_faltante.estado == "error"
    assert res_faltante.datos is None

    carpeta = entorno_oficina.dir_entrada / "subcarpeta"
    carpeta.mkdir()
    res_dir = organizar_archivo(carpeta, entorno_oficina.dir_procesados, ia)
    assert res_dir.estado == "error"
    assert res_dir.datos is None
    assert carpeta.exists()
    assert len(ia.llamadas) == 0


def test_organizar_sin_extension_va_a_revisar(entorno_oficina: ConfiguracionOficina) -> None:
    archivo = entorno_oficina.dir_entrada / "README"
    archivo.write_text("Archivo sin extensión", encoding="utf-8")
    ia = FakeClienteIA()

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    destino = Path(res.datos["ruta_destino"])
    assert destino.parent.name == "revisar"
    assert destino.exists()
    assert len(ia.llamadas) == 0


def test_organizar_texto_vacio_o_espacios_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "vacio.txt"
    archivo.write_text("   \n\t  ", encoding="utf-8")
    ia = FakeClienteIA()

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    assert Path(res.datos["ruta_destino"]).parent.name == "revisar"
    assert len(ia.llamadas) == 0


def test_organizar_imagen_corrupta_va_a_revisar(entorno_oficina: ConfiguracionOficina) -> None:
    archivo = entorno_oficina.dir_entrada / "corrupta.png"
    archivo.write_bytes(b"esto no es una imagen png")
    ia = FakeClienteIA()

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    destino = Path(res.datos["ruta_destino"])
    assert destino.parent.name == "revisar"
    assert destino.exists()
    assert len(ia.llamadas) == 0


def test_organizar_pdf_escaneado_usa_vision(entorno_oficina: ConfiguracionOficina) -> None:
    origen = DIR_MUESTRAS / "factura_escaneada_real.pdf"
    archivo = entorno_oficina.dir_entrada / "escaneada.pdf"
    shutil.copy2(origen, archivo)

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "categoria": "factura",
            "confianza": 0.92,
            "razon": "Factura escaneada",
        }
    )
    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "ok"
    assert len(ia.llamadas) == 1
    assert ia.llamadas[0]["ruta_imagen"] is not None
    assert Path(res.datos["ruta_destino"]).parent.name == "facturas"


@pytest.mark.parametrize(
    ("raw_categoria", "esperada"),
    [
        ("  APUNTES ", "documentos"),
        ("Ticket", "tickets"),
        ("FACTURAS", "facturas"),
        ("desconocido", "revisar"),
        ("inventada", "revisar"),
        (123, "revisar"),
        (None, "revisar"),
    ],
)
def test_organizar_normaliza_categorias(
    entorno_oficina: ConfiguracionOficina,
    raw_categoria: Any,
    esperada: str,
) -> None:
    archivo = entorno_oficina.dir_entrada / "muestra.txt"
    archivo.write_text("Contenido administrativo suficiente para clasificar.", encoding="utf-8")
    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "categoria": raw_categoria,
            "confianza": 0.90,
            "razon": "Prueba",
        }
    )

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.datos["categoria"] == esperada
    assert res.estado == ("revisar" if esperada == "revisar" else "ok")
    assert Path(res.datos["ruta_destino"]).parent.name == esperada


def test_organizar_umbral_confianza_limite(entorno_oficina: ConfiguracionOficina) -> None:
    f_ok = entorno_oficina.dir_entrada / "limite_ok.txt"
    f_ok.write_text("Factura con datos completos.", encoding="utf-8")
    ia_ok = FakeClienteIA(
        manejador_json=lambda *_: {"categoria": "factura", "confianza": 0.60, "razon": "Exacto"}
    )
    res_ok = organizar_archivo(f_ok, entorno_oficina.dir_procesados, ia_ok)
    assert res_ok.estado == "ok"
    assert res_ok.datos["categoria"] == "facturas"

    f_rev = entorno_oficina.dir_entrada / "limite_rev.txt"
    f_rev.write_text("Factura con datos completos.", encoding="utf-8")
    ia_rev = FakeClienteIA(
        manejador_json=lambda *_: {"categoria": "factura", "confianza": 0.59, "razon": "Bajo"}
    )
    res_rev = organizar_archivo(f_rev, entorno_oficina.dir_procesados, ia_rev)
    assert res_rev.estado == "revisar"
    assert res_rev.datos["categoria"] == "revisar"


@pytest.mark.parametrize(
    "confianza_invalida",
    [
        float("nan"),
        "nan",
        float("inf"),
        float("-inf"),
        True,
        False,
        -0.1,
        1.01,
        95,
        None,
        "alta",
        ["0.9"],
    ],
)
def test_organizar_confianza_invalida_va_a_revisar(
    entorno_oficina: ConfiguracionOficina,
    confianza_invalida: Any,
) -> None:
    archivo = entorno_oficina.dir_entrada / "confianza_rara.txt"
    archivo.write_text("Factura subtotal 100 iva 16 total 116.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda *_: {
            "categoria": "factura",
            "confianza": confianza_invalida,
            "razon": "Prueba confianza inválida",
        }
    )

    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    assert res.datos["categoria"] == "revisar"
    assert res.datos["confianza"] == 0.0
    assert Path(res.datos["ruta_destino"]).parent.name == "revisar"
    assert not archivo.exists()


def test_organizar_confianza_ausente_va_a_revisar(entorno_oficina: ConfiguracionOficina) -> None:
    archivo = entorno_oficina.dir_entrada / "sin_confianza.txt"
    archivo.write_text("Factura sin clave confianza en JSON.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda *_: {"categoria": "factura", "razon": None}
    )
    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)
    assert res.estado == "revisar"
    assert res.datos["categoria"] == "revisar"
    assert res.datos["confianza"] == 0.0
    assert res.datos["razon"] == ""
    assert Path(res.datos["ruta_destino"]).parent.name == "revisar"


def test_organizar_json_no_diccionario_resguarda_en_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "json_lista.txt"
    archivo.write_text("Contenido válido para probar respuesta no dict.", encoding="utf-8")

    ia = FakeClienteIA(manejador_json=lambda *_: ["factura"])  # type: ignore[return-value]
    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)

    assert res.estado == "error"
    destino = Path(res.datos["ruta_destino"])
    assert destino.parent.name == "revisar"
    assert destino.exists()
    assert not archivo.exists()


def test_organizar_error_servicio_ia_resguarda_en_revisar(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "fallo_http.txt"
    archivo.write_text("Contenido válido.", encoding="utf-8")

    def fallar(*_: object) -> dict:
        raise ErrorServicioIA("Timeout HTTP")

    ia = FakeClienteIA(manejador_json=fallar)
    res = organizar_archivo(archivo, entorno_oficina.dir_procesados, ia)

    assert res.estado == "error"
    destino = Path(res.datos["ruta_destino"])
    assert destino.parent.name == "revisar"
    assert destino.exists()


def test_organizar_colision_multiple_en_revisar_no_sobrescribe(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    (entorno_oficina.dir_revisar / "dup.xyz").write_bytes(b"v0")
    (entorno_oficina.dir_revisar / "dup_1.xyz").write_bytes(b"v1")

    nuevo = entorno_oficina.dir_entrada / "dup.xyz"
    nuevo.write_bytes(b"v2")

    res = organizar_archivo(nuevo, entorno_oficina.dir_procesados, FakeClienteIA())
    assert res.estado == "revisar"
    destino = Path(res.datos["ruta_destino"])
    assert destino.name == "dup_2.xyz"
    assert destino.read_bytes() == b"v2"
    assert (entorno_oficina.dir_revisar / "dup.xyz").read_bytes() == b"v0"
    assert (entorno_oficina.dir_revisar / "dup_1.xyz").read_bytes() == b"v1"
