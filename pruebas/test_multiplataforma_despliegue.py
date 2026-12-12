"""Pruebas de compatibilidad multiplataforma, UI adaptable, persistencia y despliegue."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import UploadFile

import escritorio.servidor as servidor
import lanzar
from pruebas.conftest import FakeClienteIA
from src.core.modelos import Factura
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen import guardar_factura_excel, leer_facturas_excel
from src.servicios.persistencia import (
    AlmacenEstadoSistema,
    detectar_modo_despliegue,
    obtener_info_plataforma,
    resolver_directorio_datos,
    resolver_ruta_env,
    sanitizar_nombre_archivo,
)


def test_resolver_directorio_datos_prioridades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codigo = tmp_path / "codigo"
    datos = tmp_path / "datos_persistentes"

    assert resolver_directorio_datos(raiz_codigo=codigo, env={}) == codigo.resolve()
    assert resolver_directorio_datos(
        raiz_codigo=codigo,
        env={"OFICINA_DATA_DIR": str(datos)},
    ) == datos.resolve()
    assert resolver_directorio_datos(
        raiz_codigo=codigo,
        env={"OFICINA_RAIZ": str(datos)},
    ) == datos.resolve()

    # Simulación de paquete macOS .app congelado
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        sys,
        "executable",
        "/Applications/Oficina Automatica.app/Contents/MacOS/Oficina Automatica",
    )
    res_macos = resolver_directorio_datos(raiz_codigo=codigo, env={})
    assert res_macos == (Path.home() / "Oficina Automatica").resolve()


def test_resolver_ruta_env_prioriza_datos(tmp_path: Path) -> None:
    codigo = tmp_path / "codigo"
    datos = tmp_path / "datos"
    codigo.mkdir()
    datos.mkdir()

    env_codigo = codigo / ".env"
    env_codigo.write_text("IA_PROVEEDOR=ollama\n", encoding="utf-8")
    assert resolver_ruta_env(datos, codigo) == env_codigo

    env_datos = datos / ".env"
    env_datos.write_text("IA_PROVEEDOR=openrouter\n", encoding="utf-8")
    assert resolver_ruta_env(datos, codigo) == env_datos


def test_sanitizar_nombre_archivo_multiplataforma() -> None:
    assert sanitizar_nombre_archivo("factura.pdf") == "factura.pdf"
    assert sanitizar_nombre_archivo(r"C:\Users\ana\Downloads\ticket_01.png") == "ticket_01.png"
    assert sanitizar_nombre_archivo("../../etc/passwd.txt") == "passwd.txt"

    for invalido in ("", "   ", ".", "..", ".env", "~$temp.docx", "archivo.tmp", "mal\x00.pdf"):
        with pytest.raises(ValueError):
            sanitizar_nombre_archivo(invalido)


def test_almacen_estado_sistema_persiste_y_tolera_corrupcion(tmp_path: Path) -> None:
    ruta = tmp_path / "salida" / "estado_sistema.json"
    almacen = AlmacenEstadoSistema(ruta)

    snap = almacen.registrar_uso_ia(3, 0.015)
    assert snap["ia_llamadas_realizadas"] == 3
    assert snap["ia_gasto_estimado_usd"] == pytest.approx(0.015)

    almacen.establecer_vigilancia(True)
    for i in range(60):
        almacen.registrar_actividad("ok", f"doc_{i}.pdf", "Procesado", "facturas")

    recargado = AlmacenEstadoSistema(ruta).obtener_snapshot()
    assert recargado["ia_llamadas_realizadas"] == 3
    assert recargado["vigilancia_activa"] is True
    assert len(recargado["actividad"]) == AlmacenEstadoSistema.MAX_ACTIVIDAD
    assert recargado["actividad"][0]["titulo"] == "doc_59.pdf"

    almacen.reiniciar_uso_ia()
    assert AlmacenEstadoSistema(ruta).obtener_snapshot()["ia_llamadas_realizadas"] == 0

    ruta.write_text("{corrupto", encoding="utf-8")
    seguro = AlmacenEstadoSistema(ruta).obtener_snapshot()
    assert seguro["ia_llamadas_realizadas"] == 0
    assert seguro["actividad"] == []


def test_guardar_y_leer_excel_atomico_sin_temporales_residuales(tmp_path: Path) -> None:
    ruta_excel = tmp_path / "salida" / "gastos.xlsx"
    factura = Factura(
        fecha="2026-12-11",
        proveedor="Papelería Norte",
        subtotal=100.0,
        impuestos=16.0,
        total=116.0,
        archivo_origen="f1.pdf",
        categoria="facturas",
    )
    ok, _ = guardar_factura_excel(factura, ruta_excel, hash_archivo="abc123")
    assert ok is True
    assert list(ruta_excel.parent.glob("*.tmp")) == []

    filas = leer_facturas_excel(ruta_excel)
    assert len(filas) == 1
    assert filas[0]["proveedor"] == "Papelería Norte"


def test_detectar_modo_despliegue_y_info_plataforma(tmp_path: Path) -> None:
    cfg = ConfiguracionOficina(raiz=tmp_path)
    cfg.asegurar_directorios()

    assert detectar_modo_despliegue({"SPACE_ID": "user/oficina"}) == "huggingface"
    assert detectar_modo_despliegue({"RENDER": "true"}) == "render"
    assert detectar_modo_despliegue({"DOCKER_CONTAINER": "1"}) == "docker"
    assert detectar_modo_despliegue({"OFICINA_MODO_DESPLIEGUE": "custom"}) == "custom"

    info = obtener_info_plataforma(tmp_path, tmp_path, env={"OFICINA_DATA_DIR": str(tmp_path)})
    assert info["directorios_escribibles"] is True
    assert info["data_dir_personalizado"] is True
    assert info["directorio_datos"] == str(tmp_path)


def test_endpoints_persistencia_despliegue_vigilancia_y_seguridad(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "documento", "confianza": 0.95, "razon": "Apuntes"}
            if "Clasifica" in prompt
            else {
                "titulo": "Resumen",
                "resumen": "\n".join(f"Línea {i}" for i in range(1, 11)),
                "preguntas": [{"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)],
            }
        )
    )
    ia.llamadas_realizadas = 0
    ia.gasto_estimado_usd = 0.0
    ia.config = servidor.crear_cliente_ia(env_path=tmp_path / ".env").config  # type: ignore[attr-defined]
    monkeypatch.setattr(servidor, "_ia", lambda: ia)

    # Subida con sanitización multiplataforma y rechazo de ocultos
    subidos = [
        UploadFile(filename=r"C:\fakepath\apuntes_win.txt", file=BytesIO(b"Texto de apuntes multiplataforma.")),
        UploadFile(filename=".env", file=BytesIO(b"SECRET=1")),
    ]
    res_subida = asyncio.run(servidor.subir_archivos(subidos))
    assert res_subida["guardados"] == ["apuntes_win.txt"]
    assert len(res_subida["errores"]) == 1
    assert (config.dir_entrada / "apuntes_win.txt").is_file()

    # Procesar persiste actividad y estado de IA
    res_proc = servidor.procesar_todo()
    assert len(res_proc["resultados"]) == 1
    assert res_proc["resultados"][0]["estado"] == "ok"
    assert len(servidor.listar_actividad()) == 1

    # Diagnóstico de despliegue
    diag = servidor.diagnostico_despliegue()
    assert diag["directorios_escribibles"] is True
    assert diag["persistencia"]["estado_sistema_json"] is True

    # Descarga de Excel y de resumen (con protección path traversal)
    resp_excel = servidor.descargar_gastos_excel()
    assert Path(resp_excel.path).is_file()
    resp_md = servidor.descargar_resumen("apuntes_win_resumen.md")
    assert Path(resp_md.path).is_file()
    with pytest.raises(servidor.HTTPException) as exc:
        servidor.descargar_resumen("../../secret.md")
    assert exc.value.status_code in (400, 404)

    # Vigilancia persistente
    try:
        v_on = servidor.configurar_vigilancia({"activa": True})
        assert v_on["activa"] is True
        assert servidor.obtener_vigilancia()["activa"] is True
    finally:
        v_off = servidor.configurar_vigilancia({"activa": False})
        assert v_off["activa"] is False


def test_lanzar_puerto_libre_y_cli() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as ocupado:
        ocupado.bind(("127.0.0.1", 0))
        puerto_ocupado = ocupado.getsockname()[1]
        libre = lanzar._buscar_puerto_libre("127.0.0.1", puerto_ocupado, intentos=10)
        assert libre != puerto_ocupado
        assert libre > 0

    args = lanzar.construir_parser().parse_args(["--web", "--puerto", "9001", "--host", "0.0.0.0"])
    assert args.web is True
    assert args.puerto == 9001
    assert args.host == "0.0.0.0"


def test_ui_adaptable_y_archivos_multiplataforma_despliegue() -> None:
    raiz = Path(__file__).resolve().parent.parent

    html = (raiz / "escritorio" / "ui" / "index.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in html
    assert 'id="sidebarBackdrop"' in html
    assert 'id="closeMenuBtn"' in html
    assert 'id="watchChip"' in html

    css = (raiz / "escritorio" / "ui" / "estilos.css").read_text(encoding="utf-8")
    for regla in ("@media (max-width: 1180px)", "@media (max-width: 1080px)", "@media (max-width: 900px)", "@media (max-width: 640px)", ".responsive-table", ".g-split"):
        assert regla in css

    js = (raiz / "escritorio" / "ui" / "app.js").read_text(encoding="utf-8")
    assert "/api/vigilancia" in js
    assert "/api/actividad" in js
    assert "/api/despliegue" in js
    assert "/api/gastos/descargar" in js
    assert "g-split" in js
    assert 'style="grid-template-columns:minmax(0,280px)' not in js

    for archivo in (
        "instalar.sh",
        "instalar.bat",
        "lanzar.sh",
        "Oficina Automatica.bat",
        "Oficina Automatica.command",
        "Oficina Automatica.desktop",
        "Dockerfile",
        "docker-compose.yml",
        "render.yaml",
        ".env.example",
        "pyproject.toml",
    ):
        assert (raiz / archivo).is_file(), f"Falta archivo esperado: {archivo}"

    compose = (raiz / "docker-compose.yml").read_text(encoding="utf-8")
    assert "OFICINA_DATA_DIR: /data" in compose
    assert "host.docker.internal:host-gateway" in compose

    dockerfile = (raiz / "Dockerfile").read_text(encoding="utf-8")
    assert "HEALTHCHECK" in dockerfile
    assert "/data" in dockerfile

    env_ex = (raiz / ".env.example").read_text(encoding="utf-8")
    assert "OFICINA_DATA_DIR=" in env_ex

    pyproject = (raiz / "pyproject.toml").read_text(encoding="utf-8")
    assert "requires-python" in pyproject
    assert "oficina-automatica" in pyproject
