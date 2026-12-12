import base64
import os
from pathlib import Path

import pytest

from src.core.modelos import Factura
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks, ErrorWebhook, construir_payload_comprobante, validar_url_webhook


def test_validar_urls():
    assert validar_url_webhook("")[0]
    assert validar_url_webhook("https://ejemplo.test/hook")[0]
    assert not validar_url_webhook("ftp://ejemplo.test")[0]
    assert not validar_url_webhook("https:///sin-host")[0]


def test_config_env_json_override_y_resumen_seguro(tmp_path: Path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("WEBHOOK_TOKEN=secreto\nWEBHOOK_FACTURAS_URL=https://env.test\n")
    cfg = tmp_path / "config.json"
    cfg.write_text('{"webhook_facturas_url":"https://json.test"}')
    for nombre in ("WEBHOOK_FACTURAS_URL", "WEBHOOK_TICKETS_URL", "WEBHOOK_REVISAR_URL", "WEBHOOK_TOKEN", "WEBHOOK_INCLUIR_ARCHIVO", "WEBHOOK_MAX_MB", "WEBHOOK_TIMEOUT_SEGUNDOS", "WEBHOOK_REINTENTOS", "WEBHOOK_RECONFIRMAR_IA"):
        monkeypatch.delenv(nombre, raising=False)
    c = ConfiguracionWebhooks.desde_entorno(env, cfg)
    for nombre in ("WEBHOOK_FACTURAS_URL", "WEBHOOK_TICKETS_URL", "WEBHOOK_REVISAR_URL", "WEBHOOK_TOKEN", "WEBHOOK_INCLUIR_ARCHIVO", "WEBHOOK_MAX_MB", "WEBHOOK_TIMEOUT_SEGUNDOS", "WEBHOOK_REINTENTOS", "WEBHOOK_RECONFIRMAR_IA"):
        os.environ.pop(nombre, None)
    assert c.webhook_facturas_url == "https://json.test"
    assert c.webhook_token == "secreto"
    assert "secreto" not in str(c.resumen_seguro())


def test_payload_archivo_base64_y_limite(tmp_path: Path):
    p = tmp_path / "a.txt"
    p.write_bytes(b"abc")
    f = Factura("2026-01-01", "A", 1, 0, 1)
    payload = construir_payload_comprobante("ticket", p, f, incluir_archivo=True)
    assert base64.b64decode(payload["archivo"]["contenido_base64"]) == b"abc"
    assert payload["comprobante"]["categoria"] == "facturas"
    assert not construir_payload_comprobante("ticket", p, max_mb=0)["archivo"]["incluido"]


def test_despacho_headers_reintentos_y_respuestas(tmp_path: Path):
    p=tmp_path/"x"; p.write_text("x")
    calls=[]
    def transport(url,payload,headers,timeout):
        calls.append(headers)
        return (503,"busy") if len(calls)==1 else (202,"Accepted")
    c=ConfiguracionWebhooks(webhook_tickets_url="https://x.test", webhook_token="tok", webhook_reintentos=1)
    d=DespachadorWebhooks(c,transport,0)
    assert d.enviar_comprobante("ticket",p)["status"] == 202
    assert calls[-1]["Authorization"] == "Bearer tok"
    d4=DespachadorWebhooks(c,lambda *a:(400,"bad"),0)
    with pytest.raises(ErrorWebhook): d4.probar_webhook("ticket")
    assert DespachadorWebhooks(c,lambda *a:(200,"ok")).probar_webhook("ticket")["status"] == 200
