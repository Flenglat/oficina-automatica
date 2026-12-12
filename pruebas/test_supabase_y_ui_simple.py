"""Pruebas para persistencia en Supabase (PostgreSQL + Storage), respaldo local y UI simplificada."""

from __future__ import annotations

import json
import shutil
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.core.modelos import Factura
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen_supabase import (
    ClienteSupabase,
    ConfiguracionSupabase,
    SQL_ESQUEMA_SUPABASE,
    TABLAS_REQUERIDAS,
)

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"
DIR_UI = Path(__file__).resolve().parent.parent / "escritorio" / "ui"


class FakeSupabaseBackend:
    """Simula PostgREST y Storage API de Supabase en memoria para pruebas deterministas."""

    def __init__(self, *, crear_tablas: bool = True, bucket_inicial: bool = True) -> None:
        self.tablas: dict[str, list[dict[str, Any]]] = (
            {t: [] for t in TABLAS_REQUERIDAS} if crear_tablas else {}
        )
        self.buckets: set[str] = {"oficina-automatica"} if bucket_inicial else set()
        self.objetos: dict[str, dict[str, bytes]] = {"oficina-automatica": {}} if bucket_inicial else {}
        self.next_gasto_id = 1

    def transport(
        self,
        metodo: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: int,
    ) -> tuple[int, bytes]:
        parsed = urllib.parse.urlparse(url)
        ruta = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        metodo = metodo.upper()

        # Storage: GET /storage/v1/bucket/{bucket}
        if ruta.startswith("/storage/v1/bucket/"):
            b = urllib.parse.unquote(ruta.split("/storage/v1/bucket/", 1)[1])
            if b in self.buckets:
                return 200, json.dumps({"id": b, "name": b}).encode("utf-8")
            return 404, b'{"error":"Bucket not found"}'

        # Storage: POST /storage/v1/bucket
        if ruta == "/storage/v1/bucket" and metodo == "POST":
            datos = json.loads((body or b"{}").decode("utf-8"))
            b = datos["name"]
            self.buckets.add(b)
            self.objetos.setdefault(b, {})
            return 201, json.dumps({"name": b}).encode("utf-8")

        # Storage: POST /storage/v1/object/list/{bucket}
        if ruta.startswith("/storage/v1/object/list/") and metodo == "POST":
            b = urllib.parse.unquote(ruta.split("/storage/v1/object/list/", 1)[1])
            datos = json.loads((body or b"{}").decode("utf-8"))
            pref = str(datos.get("prefix", "")).strip("/")
            pref_slash = f"{pref}/" if pref else ""
            salida = []
            for key, raw in sorted(self.objetos.get(b, {}).items()):
                if key.startswith(pref_slash):
                    nombre = key[len(pref_slash) :]
                    if "/" not in nombre and nombre:
                        salida.append({"name": nombre, "metadata": {"size": len(raw)}})
            return 200, json.dumps(salida).encode("utf-8")

        # Storage: /storage/v1/object/{bucket}/{path}
        if ruta.startswith("/storage/v1/object/"):
            resto = ruta.split("/storage/v1/object/", 1)[1]
            b_enc, obj_enc = resto.split("/", 1)
            b = urllib.parse.unquote(b_enc)
            obj = urllib.parse.unquote(obj_enc)
            store = self.objetos.setdefault(b, {})
            if metodo == "POST":
                store[obj] = body or b""
                return 200, json.dumps({"Key": f"{b}/{obj}"}).encode("utf-8")
            if metodo == "GET":
                if obj not in store:
                    return 404, b'{"error":"not_found"}'
                return 200, store[obj]
            if metodo == "DELETE":
                store.pop(obj, None)
                return 200, b'{"deleted":true}'

        # PostgREST: /rest/v1/{tabla}
        if ruta.startswith("/rest/v1/"):
            tabla = urllib.parse.unquote(ruta.split("/rest/v1/", 1)[1])
            if tabla not in self.tablas:
                return 404, json.dumps({"code": "PGRST205", "message": f"Table {tabla} missing"}).encode("utf-8")
            filas = self.tablas[tabla]

            def _filtrar(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                res = list(items)
                for k, vals in qs.items():
                    if k in ("select", "order", "limit", "on_conflict"):
                        continue
                    v = vals[0]
                    if v.startswith("eq."):
                        esperado = v[3:]
                        res = [x for x in res if str(x.get(k)) == esperado]
                    elif v.startswith("ilike."):
                        esperado = v[6:].lower()
                        res = [x for x in res if str(x.get(k, "")).lower() == esperado]
                return res

            if metodo == "GET":
                res = _filtrar(filas)
                order = qs.get("order", [""])[0]
                if order:
                    col, _, direction = order.partition(".")
                    res.sort(key=lambda x: str(x.get(col, "")), reverse=(direction == "desc"))
                if "limit" in qs:
                    res = res[: int(qs["limit"][0])]
                return 200, json.dumps(res).encode("utf-8")

            if metodo == "POST":
                dato = json.loads((body or b"{}").decode("utf-8"))
                conflict = qs.get("on_conflict", [""])[0]
                if tabla == "gastos" and "id" not in dato:
                    dato["id"] = self.next_gasto_id
                    self.next_gasto_id += 1
                if conflict:
                    idx = next((i for i, x in enumerate(filas) if str(x.get(conflict)) == str(dato.get(conflict))), None)
                    if idx is not None:
                        filas[idx] = {**filas[idx], **dato}
                        return 200, json.dumps([filas[idx]]).encode("utf-8")
                filas.append(dato)
                return 201, json.dumps([dato]).encode("utf-8")

            if metodo == "PATCH":
                dato = json.loads((body or b"{}").decode("utf-8"))
                act = []
                for i, x in enumerate(filas):
                    if x in _filtrar([x]):
                        filas[i] = {**x, **dato}
                        act.append(filas[i])
                return 200, json.dumps(act).encode("utf-8")

            if metodo == "DELETE":
                coinciden = _filtrar(filas)
                self.tablas[tabla] = [x for x in filas if x not in coinciden]
                return 200, json.dumps(coinciden).encode("utf-8")

        return 404, b'{"error":"unknown_endpoint"}'


def test_configuracion_supabase_respaldo_y_mascarado_secretos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_KEY", "SUPABASE_ANON_KEY", "SUPABASE_BUCKET"):
        monkeypatch.delenv(var, raising=False)

    cfg_vacia = ConfiguracionSupabase.desde_entorno(
        env_path=tmp_path / ".env",
        config_json_path=tmp_path / "supabase_config.json",
    )
    assert cfg_vacia.esta_configurado() is False
    resumen_vacio = cfg_vacia.resumen_seguro()
    assert resumen_vacio["modo"] == "local"
    assert resumen_vacio["activo"] is False

    # Guardar desde UI nunca expone la clave completa en resumen_seguro()
    cfg_ui = ConfiguracionSupabase(
        url="https://demo.supabase.co",
        key="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secreto_super_largo",
        bucket="mi-bucket",
        habilitado=True,
        origen="ui",
    )
    ruta_json = tmp_path / "supabase_config.json"
    cfg_ui.guardar_en_json(ruta_json)

    cargada = ConfiguracionSupabase.desde_entorno(env_path=tmp_path / ".env", config_json_path=ruta_json)
    assert cargada.esta_configurado() is True
    assert cargada.origen == "ui"
    seg = cargada.resumen_seguro()
    assert seg["modo"] == "supabase"
    assert seg["key_configurada"] is True
    assert "secreto_super_largo" not in json.dumps(seg)


def test_cliente_supabase_crea_bucket_y_verifica_tablas() -> None:
    fake = FakeSupabaseBackend(crear_tablas=True, bucket_inicial=False)
    cfg = ConfiguracionSupabase(
        url="https://demo.supabase.co",
        key="service-role-key-demo",
        bucket="oficina-automatica",
    )
    cliente = ClienteSupabase(config=cfg, transport=fake.transport)

    diag = cliente.verificar_conexion()
    assert diag["ok"] is True
    assert diag["bucket_ok"] is True
    assert diag["bucket_creado"] is True
    assert all(diag["tablas"][t]["ok"] for t in TABLAS_REQUERIDAS)

    # Si falta una tabla, reporta diagnóstico claro
    fake_sin_tablas = FakeSupabaseBackend(crear_tablas=False, bucket_inicial=True)
    cliente2 = ClienteSupabase(config=cfg, transport=fake_sin_tablas.transport)
    diag2 = cliente2.verificar_conexion()
    assert diag2["ok"] is False
    assert diag2["bucket_ok"] is True
    assert set(diag2["faltan_tablas"]) == set(TABLAS_REQUERIDAS)
    assert "CREATE TABLE IF NOT EXISTS public.gastos" in SQL_ESQUEMA_SUPABASE


def test_flujo_completo_supabase_con_reinicio_efimero_y_descargas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    fake_sb = FakeSupabaseBackend(crear_tablas=True, bucket_inicial=True)
    cfg_sb = ConfiguracionSupabase(
        url="https://demo.supabase.co",
        key="service-role-demo-123456",
        bucket="oficina-automatica",
        origen="entorno",
    )
    monkeypatch.setattr(servidor, "_supabase", lambda: ClienteSupabase(config=cfg_sb, transport=fake_sb.transport))

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "factura", "confianza": 0.97, "razon": "Factura fiscal"}
            if ("Clasifica" in prompt and "factura_" in prompt)
            else {"categoria": "documento", "confianza": 0.96, "razon": "Apuntes"}
            if ("Clasifica" in prompt and "apuntes_" in prompt)
            else {"categoria": "revisar", "confianza": 0.30, "razon": "Dudoso"}
            if "Clasifica" in prompt
            else {
                "fecha": "2026-12-10",
                "proveedor": "Papelería Nube S.A.",
                "subtotal": 100.0,
                "impuestos": 16.0,
                "total": 116.0,
            }
            if "Extrae los datos contables" in prompt
            else {
                "titulo": "Resumen Nube",
                "resumen": [f"Punto clave {i}." for i in range(1, 11)],
                "preguntas": [{"pregunta": f"¿P{i}?", "respuesta": f"R{i}."} for i in range(1, 6)],
            }
        )
    )
    ia.config = servidor.crear_cliente_ia(env_path=tmp_path / ".env").config  # type: ignore[attr-defined]
    ia.llamadas_realizadas = 0
    ia.gasto_estimado_usd = 0.0
    monkeypatch.setattr(servidor, "_ia", lambda: ia)

    client = TestClient(servidor.app)

    muestra_pdf = DIR_MUESTRAS / "factura_texto_real.pdf"
    muestra_txt = DIR_MUESTRAS / "apuntes_arquitectura_largo.txt"
    muestra_dudoso = DIR_MUESTRAS / "archivo_dudoso.dat"

    # 1. Subir y procesar 3 archivos (factura, documento, dudoso)
    r_up = client.post(
        "/api/entrada/subir",
        files=[
            ("archivos", (muestra_pdf.name, muestra_pdf.read_bytes(), "application/pdf")),
            ("archivos", (muestra_txt.name, muestra_txt.read_bytes(), "text/plain")),
            ("archivos", (muestra_dudoso.name, muestra_dudoso.read_bytes(), "application/octet-stream")),
        ],
    )
    assert r_up.status_code == 200
    assert len(fake_sb.objetos["oficina-automatica"]) >= 3

    r_proc = client.post("/api/procesar")
    assert r_proc.status_code == 200
    assert len(fake_sb.tablas["gastos"]) == 1
    assert len(fake_sb.tablas["resumenes"]) == 1
    assert len(fake_sb.tablas["pendientes_revision"]) == 1
    assert len(fake_sb.tablas["trazas"]) >= 3
    assert f"procesados/facturas/{muestra_pdf.name}" in fake_sb.objetos["oficina-automatica"]
    assert f"procesados/revisar/{muestra_dudoso.name}" in fake_sb.objetos["oficina-automatica"]
    assert f"entrada/{muestra_pdf.name}" not in fake_sb.objetos["oficina-automatica"]

    # 2. Simular reinicio de contenedor efímero (borrar disco local manteniendo Supabase)
    for carpeta in (config.dir_entrada, config.dir_procesados, config.dir_resumenes):
        shutil.rmtree(carpeta, ignore_errors=True)
    if config.ruta_excel.exists():
        config.ruta_excel.unlink()
    (config.raiz / "salida" / "trazabilidad.json").unlink(missing_ok=True)
    (config.raiz / "salida" / "acciones.json").unlink(missing_ok=True)
    config.asegurar_directorios()

    # Todo sigue disponible desde Supabase PostgreSQL + Storage
    gastos = client.get("/api/gastos").json()
    assert len(gastos) == 1
    assert gastos[0]["proveedor"] == "Papelería Nube S.A."
    assert gastos[0]["origen_persistencia"] == "supabase"

    r_excel = client.get("/api/gastos/descargar")
    assert r_excel.status_code == 200
    assert len(r_excel.content) > 500

    resumenes = client.get("/api/resumenes").json()
    assert len(resumenes) == 1
    assert resumenes[0]["estructurado"]["titulo"] == "Resumen Nube"

    revisar = client.get("/api/revisar").json()
    assert [r["nombre"] for r in revisar] == [muestra_dudoso.name]

    # Editar gasto en PostgreSQL desde API
    r_edit = client.put(
        "/api/gastos/0",
        json={
            "fecha": "2026-12-10",
            "proveedor": "Papelería Nube Editada",
            "subtotal": 100.0,
            "impuestos": 16.0,
            "total": 116.0,
            "categoria": "facturas",
        },
    )
    assert r_edit.status_code == 200
    assert client.get("/api/gastos").json()[0]["proveedor"] == "Papelería Nube Editada"

    # Descargar comprobante original hidratado desde Supabase Storage tras reinicio
    r_dl = client.get(
        "/api/archivos/descargar",
        params={"ubicacion": "facturas", "nombre": muestra_pdf.name},
    )
    assert r_dl.status_code == 200
    assert r_dl.content == muestra_pdf.read_bytes()

    # Corregir elemento en revisión hidratado desde Storage
    r_fix = client.post(
        f"/api/revisar/{muestra_dudoso.name}/registrar",
        json={
            "fecha": "2026-12-11",
            "proveedor": "Proveedor Recuperado",
            "subtotal": 50,
            "impuestos": 8,
            "total": 58,
            "categoria": "tickets",
        },
    )
    assert r_fix.status_code == 200
    assert client.get("/api/revisar").json() == []
    assert len(client.get("/api/gastos").json()) == 2
    assert f"procesados/tickets/{muestra_dudoso.name}" in fake_sb.objetos["oficina-automatica"]


def test_endpoints_config_supabase_y_sincronizacion_local(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    fake_sb = FakeSupabaseBackend(crear_tablas=True, bucket_inicial=False)
    monkeypatch.setattr(
        servidor,
        "crear_cliente_supabase",
        lambda env_path=None, config_json_path=None, transport=None: ClienteSupabase(
            config=ConfiguracionSupabase.desde_entorno(env_path=env_path, config_json_path=config_json_path),
            transport=fake_sb.transport,
        ),
    )

    # Primero crear datos locales antes de conectar Supabase
    from src.servicios.almacen import guardar_factura_excel

    guardar_factura_excel(
        Factura("2026-12-01", "Proveedor Local", 200.0, 32.0, 232.0, "local.pdf", "facturas"),
        config.ruta_excel,
        hash_archivo="hashlocal123",
    )
    (config.dir_procesados / "facturas" / "local.pdf").write_bytes(b"%PDF-local")
    (config.dir_resumenes / "nota_resumen.md").write_text("# Nota\n\n> Archivo origen: `nota.txt`\n\n## Resumen (10 líneas)\n\nL1\n", encoding="utf-8")

    client = TestClient(servidor.app)

    # Sin configurar -> modo local
    assert client.get("/api/supabase").json()["modo"] == "local"
    assert "CREATE TABLE" in client.get("/api/supabase/schema").json()["sql"]

    # Guardar desde UI y probar conexión
    r_save = client.post(
        "/api/supabase",
        json={
            "url": "https://proyecto-expo.supabase.co",
            "key": "clave-service-role-secreta",
            "bucket": "oficina-automatica",
            "habilitado": True,
        },
    )
    assert r_save.status_code == 200
    body = r_save.json()
    assert body["activo"] is True
    assert body["diagnostico"]["ok"] is True
    assert "clave-service-role-secreta" not in r_save.text

    # Sincronizar datos locales hacia Supabase
    r_sync = client.post("/api/supabase/sincronizar", json={})
    assert r_sync.status_code == 200
    assert r_sync.json()["sincronizado"]["gastos"] == 1
    assert r_sync.json()["sincronizado"]["resumenes"] == 1
    assert len(fake_sb.tablas["gastos"]) == 1
    assert "procesados/facturas/local.pdf" in fake_sb.objetos["oficina-automatica"]


def test_ui_expo_simplificada_y_modo_avanzado_opcional() -> None:
    html = (DIR_UI / "index.html").read_text(encoding="utf-8")
    css = (DIR_UI / "estilos.css").read_text(encoding="utf-8")
    js = (DIR_UI / "app.js").read_text(encoding="utf-8")

    # Modo simple por defecto y toggle de modo avanzado
    assert 'data-advanced="false"' in html
    assert 'id="advModeBtn"' in html
    assert 'id="storageChip"' in html
    for vista_av in ('data-view="procesar"', 'data-view="acciones"', 'data-view="orquestacion"', 'data-view="operacion"'):
        idx = html.index(vista_av)
        fragmento = html[idx : idx + 60]
        assert "adv-only" in fragmento, f"La vista técnica {vista_av} debe ocultarse en modo simple"

    assert 'body:not([data-advanced="true"]) .adv-only' in css
    assert "oa-advanced-mode" in js
    assert "/api/supabase" in js
    assert "/api/supabase/probar" in js
    assert "/api/supabase/sincronizar" in js
    assert "/api/supabase/schema" in js
