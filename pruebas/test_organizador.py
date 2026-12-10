"""Pruebas del módulo 1: Organizador."""

from pathlib import Path

from pruebas.conftest import FakeClienteIA
from src.modulos.organizador import organizar_archivo
from src.pipeline import ConfiguracionOficina
from src.servicios.ia import LimiteGastoExcedidoError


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
