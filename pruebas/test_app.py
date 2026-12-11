"""Pruebas unitarias y de humo (AppTest) para `app.py`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook
from streamlit.testing.v1 import AppTest

import app as app_modulo
from pruebas.conftest import FakeClienteIA
from src.core.modelos import Factura
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen import guardar_factura_excel


@dataclass
class _ArchivoSubidoFalso:
    name: str
    contenido: bytes

    def getbuffer(self) -> memoryview:
        return memoryview(self.contenido)


def test_sanitizar_nombre_archivo_rutas_y_rechazos() -> None:
    assert app_modulo._sanitizar_nombre_archivo("factura.pdf") == "factura.pdf"
    assert app_modulo._sanitizar_nombre_archivo("../../etc/passwd.txt") == "passwd.txt"
    assert app_modulo._sanitizar_nombre_archivo(r"C:\fakepath\ticket_01.png") == "ticket_01.png"

    for invalido in ("", "   ", ".", "..", ".oculto", "~$temporal.docx", "borrador.tmp"):
        with pytest.raises(ValueError):
            app_modulo._sanitizar_nombre_archivo(invalido)


def test_guardar_archivos_subidos_sin_sobrescribir_y_aislado(tmp_path: Path) -> None:
    dir_entrada = tmp_path / "entrada"
    subidos = [
        _ArchivoSubidoFalso(name="../../nota.txt", contenido=b"primera"),
        _ArchivoSubidoFalso(name="nota.txt", contenido=b"segunda"),
        _ArchivoSubidoFalso(name=".env", contenido=b"secreto"),
    ]

    guardados, errores = app_modulo._guardar_archivos_subidos(subidos, dir_entrada)

    assert len(guardados) == 2
    assert len(errores) == 1
    assert (dir_entrada / "nota.txt").read_bytes() == b"primera"
    assert (dir_entrada / "nota_1.txt").read_bytes() == b"segunda"
    assert not (dir_entrada / ".env").exists()


def test_cargar_datos_gastos_faltante_corrupto_y_no_numerico(tmp_path: Path) -> None:
    ruta_faltante = tmp_path / "no_existe.xlsx"
    df, total, error = app_modulo._cargar_datos_gastos(ruta_faltante)
    assert df is None
    assert total == 0.0
    assert error is None

    ruta_corrupta = tmp_path / "corrupto.xlsx"
    ruta_corrupta.write_bytes(b"no es un xlsx valido")
    df_c, total_c, err_c = app_modulo._cargar_datos_gastos(ruta_corrupta)
    assert df_c is None
    assert total_c == 0.0
    assert err_c is not None and "corrupto.xlsx" in err_c

    ruta_mixta = tmp_path / "gastos.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Gastos"
    ws.append(["Fecha", "Proveedor", "Subtotal", "Impuestos", "Total", "Archivo Origen", "Hash", "Registrado En"])
    ws.append(["2026-12-01", "Proveedor A", 100.0, 16.0, 116.0, "a.pdf", "h1", "2026-12-01 10:00:00"])
    ws.append(["2026-12-02", "Proveedor B", 50.0, 0.0, "invalido", "b.pdf", "h2", "2026-12-02 10:00:00"])
    wb.save(ruta_mixta)
    wb.close()

    df_m, total_m, err_m = app_modulo._cargar_datos_gastos(ruta_mixta)
    assert err_m is None
    assert df_m is not None and len(df_m) == 2
    assert total_m == pytest.approx(116.0)


def test_contar_y_listar_resumenes_y_revision(tmp_path: Path) -> None:
    dir_res = tmp_path / "resumenes"
    dir_rev = tmp_path / "revisar"
    assert app_modulo._contar_archivos(dir_res, solo_extension=".md") == 0
    assert app_modulo._listar_resumenes_md(dir_res) == []
    assert app_modulo._listar_pendientes_revision(dir_rev) == []

    dir_res.mkdir()
    (dir_res / "a_resumen.md").write_text("# A", encoding="utf-8")
    (dir_res / "notas.txt").write_text("ignorar", encoding="utf-8")
    (dir_res / ".oculto.md").write_text("oculto", encoding="utf-8")

    assert app_modulo._contar_archivos(dir_res, solo_extension=".md") == 1
    assert [p.name for p in app_modulo._listar_resumenes_md(dir_res)] == ["a_resumen.md"]

    latin = dir_rev / "latin.txt"
    dir_rev.mkdir()
    latin.write_bytes("Café".encode("latin-1"))
    assert app_modulo._leer_texto_seguro(latin) == "Café"
    assert [p.name for p in app_modulo._listar_pendientes_revision(dir_rev)] == ["latin.txt"]


def test_app_streamlit_render_sin_gastos_y_ejecucion_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_tmp = ConfiguracionOficina(raiz=tmp_path)
    config_tmp.asegurar_directorios()
    (config_tmp.dir_entrada / "apuntes.txt").write_text(
        "Apuntes detallados de ingeniería de software y pruebas unitarias.",
        encoding="utf-8",
    )

    def manejar_json(prompt: str, *_: Any) -> dict[str, Any]:
        if "Clasifica el siguiente archivo" in prompt:
            return {"categoria": "documento", "confianza": 0.95, "razon": "Apuntes"}
        return {
            "titulo": "Ingeniería de Software",
            "resumen": [f"Línea {i}" for i in range(1, 11)],
            "preguntas": [{"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)],
        }

    ia_falsa = FakeClienteIA(manejador_json=manejar_json)
    monkeypatch.setattr(app_modulo, "CONFIG", config_tmp)
    monkeypatch.setattr(app_modulo, "crear_cliente_ia", lambda **_: ia_falsa)

    def _run_app() -> None:
        import app as app_mod

        app_mod.main()

    at = AppTest.from_function(_run_app)
    at.run()
    assert not at.exception
    # Métricas iniciales en sidebar: 1 en entrada/, 0 en revisar/, 0 resúmenes
    assert [m.value for m in at.sidebar.metric] == ["1", "0", "0"]

    # Ejecutar pipeline desde el botón principal
    at.button[0].click().run()
    assert not at.exception
    assert (config_tmp.dir_resumenes / "apuntes_resumen.md").exists()
    # Métricas actualizadas tras ejecutar en la misma pasada
    assert [m.value for m in at.sidebar.metric] == ["0", "0", "1"]


def test_app_streamlit_muestra_gastos_cuando_existe_excel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_tmp = ConfiguracionOficina(raiz=tmp_path)
    config_tmp.asegurar_directorios()
    guardar_factura_excel(
        Factura(
            fecha="2026-12-01",
            proveedor="Papelería Central",
            subtotal=100.0,
            impuestos=16.0,
            total=116.0,
            archivo_origen="f1.pdf",
        ),
        config_tmp.ruta_excel,
        hash_archivo="abc123",
    )

    monkeypatch.setattr(app_modulo, "CONFIG", config_tmp)
    monkeypatch.setattr(app_modulo, "crear_cliente_ia", lambda **_: FakeClienteIA())

    def _run_app() -> None:
        import app as app_mod

        app_mod.main()

    at = AppTest.from_function(_run_app)
    at.run()
    assert not at.exception
    valores_metricas = [m.value for m in at.metric]
    assert "$116.00" in valores_metricas


def test_filtrar_gastos_y_correccion_manual_desde_revision(tmp_path: Path) -> None:
    config_tmp = ConfiguracionOficina(raiz=tmp_path)
    config_tmp.asegurar_directorios()

    archivo_rev = config_tmp.dir_revisar / "factura_descuadrada.pdf"
    archivo_rev.write_bytes(b"%PDF-1.4 contenido simulado")

    ok_fallo, msg_fallo = app_modulo._registrar_factura_corregida(
        ruta_revision=archivo_rev,
        fecha="2026-12-10",
        proveedor="Imprenta Sur",
        subtotal=100.0,
        impuestos=16.0,
        total=120.0,
        config=config_tmp,
    )
    assert not ok_fallo
    assert "no es válida" in msg_fallo
    assert archivo_rev.exists()

    ok_exito, _ = app_modulo._registrar_factura_corregida(
        ruta_revision=archivo_rev,
        fecha="2026-12-10",
        proveedor="Imprenta Sur",
        subtotal=100.0,
        impuestos=16.0,
        total=116.0,
        config=config_tmp,
        categoria_destino="facturas",
    )
    assert ok_exito
    assert not archivo_rev.exists()
    assert (config_tmp.dir_procesados / "facturas" / "factura_descuadrada.pdf").exists()

    df, total, err = app_modulo._cargar_datos_gastos(config_tmp.ruta_excel)
    assert err is None and df is not None
    assert total == pytest.approx(116.0)
    assert len(app_modulo._filtrar_gastos(df, "imprenta")) == 1
    assert len(app_modulo._filtrar_gastos(df, "inexistente")) == 0

    otro_rev = config_tmp.dir_revisar / "pendiente.txt"
    otro_rev.write_text("texto", encoding="utf-8")
    ok_mov, destino, _ = app_modulo._reenviar_a_entrada(otro_rev, config_tmp)
    assert ok_mov and destino is not None
    assert destino.parent == config_tmp.dir_entrada
    assert not otro_rev.exists()

