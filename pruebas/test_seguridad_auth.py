"""Pruebas integradas de autenticación, autorización RBAC y sanitización HTTP."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina
from src.servicios.seguridad import resolver_ruta_segura, sanitizar_nombre_archivo
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks


@pytest.fixture
def cliente_http_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    monkeypatch.setenv("OFICINA_AUTH_REQUERIDA", "true")
    monkeypatch.setenv("OFICINA_API_TOKEN", "tok-admin-123")
    monkeypatch.setenv("OFICINA_OPERADOR_TOKEN", "tok-oper-456")
    monkeypatch.setenv("OFICINA_LECTOR_TOKEN", "tok-lect-789")
    monkeypatch.setenv("OFICINA_MAX_UPLOAD_MB", "1")
    monkeypatch.setenv("OFICINA_MAX_ARCHIVOS_LOTE", "2")

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "documento", "confianza": 0.95, "razon": "Apuntes"}
            if "Clasifica" in prompt
            else {
                "titulo": "Resumen",
                "resumen": "\n".join(f"Línea {i}" for i in range(1, 11)),
                "preguntas": [
                    {"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)
                ],
            }
        )
    )
    ia.config = type("Cfg", (), {"proveedor": "ollama", "ollama_modelo": "qwen2.5:7b", "ollama_modelo_vision": "qwen2.5vl:7b", "limite_gasto_usd": 1.0, "max_llamadas": 100})()
    ia.llamadas_realizadas = 0
    ia.gasto_estimado_usd = 0.0
    monkeypatch.setattr(servidor, "_ia", lambda: ia)
    monkeypatch.setattr(
        servidor,
        "_webhooks",
        lambda: DespachadorWebhooks(
            config=ConfiguracionWebhooks(),
            transport=lambda *a: (200, "ok"),
            espera_reintento=0,
        ),
    )

    with TestClient(servidor.app) as client:
        yield client, config


def test_sanitizar_y_resolver_ruta_segura(tmp_path: Path) -> None:
    assert sanitizar_nombre_archivo("factura_01.pdf") == "factura_01.pdf"
    for malo in ("", ".", "..", "../.env", "a/b.txt", "a\\b.txt", ".env", "~$doc.xlsx", "parcial.tmp"):
        with pytest.raises(ValueError):
            sanitizar_nombre_archivo(malo)
    with pytest.raises(ValueError):
        resolver_ruta_segura(tmp_path, "../secreto.txt")


def test_auth_publico_y_rechazo_sin_token(cliente_http_auth) -> None:
    client, _ = cliente_http_auth
    salud = client.get("/api/salud")
    assert salud.status_code == 200
    assert salud.json() == {"ok": True, "servicio": "oficina-automatica"}
    assert salud.headers["X-Content-Type-Options"] == "nosniff"
    assert salud.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "X-Request-ID" in salud.headers

    assert client.get("/api/estado").status_code == 401
    assert client.get("/api/estado", headers={"Authorization": "Bearer invalido"}).status_code == 401


def test_auth_fail_closed_sin_tokens_configurados(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)
    monkeypatch.setenv("OFICINA_AUTH_REQUERIDA", "true")
    for var in ("OFICINA_API_TOKEN", "OFICINA_OPERADOR_TOKEN", "OFICINA_LECTOR_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    with TestClient(servidor.app) as client:
        resp = client.get("/api/estado")
        assert resp.status_code == 503


def test_rbac_roles_lector_operador_admin(cliente_http_auth) -> None:
    client, _ = cliente_http_auth
    h_lector = {"Authorization": "Bearer tok-lect-789"}
    h_oper = {"X-API-Key": "tok-oper-456"}
    h_admin = {"Authorization": "Bearer tok-admin-123"}

    # Lector: puede leer estado/gastos/metricas, no procesar ni ver webhooks/auditoria
    assert client.get("/api/estado", headers=h_lector).status_code == 200
    assert client.get("/api/gastos", headers=h_lector).status_code == 200
    assert client.get("/api/metricas", headers=h_lector).status_code == 200
    assert client.post("/api/procesar", headers=h_lector).status_code == 403
    assert client.get("/api/webhooks", headers=h_lector).status_code == 403
    assert client.get("/api/auditoria", headers=h_lector).status_code == 403

    # Operador: puede subir y procesar, no tocar webhooks ni privacidad ni auditoria
    assert client.post("/api/procesar", headers=h_oper).status_code == 200
    assert client.get("/api/webhooks", headers=h_oper).status_code == 403
    assert client.post("/api/privacidad", json={"solo_local": True}, headers=h_oper).status_code == 403

    # Admin: acceso total
    assert client.get("/api/webhooks", headers=h_admin).status_code == 200
    assert client.get("/api/auditoria", headers=h_admin).status_code == 200
    assert client.post("/api/privacidad", json={"redactar_pii_nube": True}, headers=h_admin).status_code == 200


def test_login_cookie_y_logout(cliente_http_auth) -> None:
    client, _ = cliente_http_auth
    assert client.get("/api/auth/sesion").json()["autenticado"] is False
    bad = client.post("/api/auth/login", json={"token": "mal"})
    assert bad.status_code == 401

    ok = client.post("/api/auth/login", json={"token": "tok-admin-123"})
    assert ok.status_code == 200
    assert ok.json()["rol"] == "admin"
    assert client.get("/api/estado").status_code == 200

    client.post("/api/auth/logout")
    assert client.get("/api/estado").status_code == 401


def test_path_traversal_y_limites_carga(cliente_http_auth) -> None:
    client, _ = cliente_http_auth
    h_admin = {"Authorization": "Bearer tok-admin-123"}

    # Path traversal en revisar (URL-encoded ..%2F)
    resp_trav = client.post("/api/revisar/..%2F.env/reenviar", headers=h_admin)
    assert resp_trav.status_code in (400, 404)

    resp_hidden = client.post("/api/revisar/.env/registrar", json={}, headers=h_admin)
    assert resp_hidden.status_code == 400

    # Límite de archivos por lote (max=2)
    archivos = [
        ("archivos", ("a.txt", b"hola 1", "text/plain")),
        ("archivos", ("b.txt", b"hola 2", "text/plain")),
        ("archivos", ("c.txt", b"hola 3", "text/plain")),
    ]
    assert client.post("/api/entrada/subir", files=archivos, headers=h_admin).status_code == 400

    # Archivo excede max_upload_mb (1 MB) y archivo oculto rechazado
    grande = b"x" * (1024 * 1024 + 50)
    resp_subida = client.post(
        "/api/entrada/subir",
        files=[
            ("archivos", ("grande.txt", grande, "text/plain")),
            ("archivos", (".oculto.txt", b"secreto", "text/plain")),
        ],
        headers=h_admin,
    )
    assert resp_subida.status_code == 200
    datos = resp_subida.json()
    assert datos["guardados"] == []
    assert len(datos["errores"]) == 2
