"""Pruebas de integración para los endpoints de escritorio y webhooks."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks


@pytest.fixture
def cliente(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    ia = FakeClienteIA()

    def responder(prompt: str, ruta_imagen: Path | None, sistema: str):
        if "Clasifica el siguiente archivo" in prompt:
            return {"categoria": "factura", "confianza": 0.98, "razon": "Factura de prueba"}
        if "Extrae los datos contables" in prompt:
            return {"fecha": "2026-12-01", "proveedor": "Prueba SA", "subtotal": 100, "impuestos": 16, "total": 116}
        return {}

    ia.manejador_json = responder
    ia.llamadas_realizadas = 0
    ia.gasto_estimado_usd = 0.0
    monkeypatch.setattr(servidor, "_ia", lambda: ia)

    def factory():
        cfg = ConfiguracionWebhooks.desde_entorno(
            env_path=tmp_path / ".env", config_json_path=config.ruta_config_webhooks
        )
        return DespachadorWebhooks(
            config=cfg,
            transport=lambda url, payload, headers, timeout: (200, '{"recibido":true}'),
            espera_reintento=0,
        )

    monkeypatch.setattr(servidor, "_webhooks", factory)
    yield config


def test_salud(cliente):
    assert servidor.salud() == {"ok": True, "servicio": "oficina-automatica"}


def test_configuracion_webhooks_valida_persiste_y_no_expone_token(cliente):
    config = cliente
    assert servidor.obtener_webhooks()["activo"] is False
    cfg = ConfiguracionWebhooks(webhook_token="secreto-anterior")
    cfg.guardar_en_json(config.ruta_config_webhooks)

    response = servidor.guardar_webhooks({"webhook_facturas_url": "https://hooks.example/facturas"})
    assert response["token_configurado"] is True
    assert "secreto-anterior" not in json.dumps(response)
    saved = ConfiguracionWebhooks.desde_entorno(config_json_path=config.ruta_config_webhooks)
    assert saved.webhook_facturas_url == "https://hooks.example/facturas"
    assert saved.webhook_token == "secreto-anterior"

    with pytest.raises(servidor.HTTPException) as exc:
        servidor.guardar_webhooks({"webhook_tickets_url": "ftp://mal"})
    assert exc.value.status_code == 400
    assert "http:// o https://" in exc.value.detail


def test_probar_webhook_con_transport_falso(cliente):
    servidor.guardar_webhooks({"webhook_facturas_url": "https://hooks.example/facturas"})
    response = servidor.probar_webhook({"tipo": "factura"})
    assert response["ok"] is True
    assert response["status"] == 200


def test_procesar_serializa_enrutamiento_y_envia_webhook(cliente):
    config = cliente
    servidor.guardar_webhooks({"webhook_facturas_url": "https://hooks.example/facturas"})
    muestra = Path(__file__).parent / "archivos_prueba" / "factura_texto_real.pdf"
    shutil.copy2(muestra, config.dir_entrada / muestra.name)

    response = servidor.procesar_todo()
    item = response["resultados"][0]
    enrutamiento = item["enrutamiento"]
    assert enrutamiento["estado"] == "ok"
    assert enrutamiento["tipo"] == "factura"
    assert enrutamiento["confianza"] == pytest.approx(0.93)
    assert enrutamiento["origen_decision"] == "reglas"
    assert enrutamiento["webhook_enviado"] is True
    assert enrutamiento["webhook_status"] == 200
