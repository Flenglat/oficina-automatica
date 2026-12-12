"""Pruebas unitarias e integradas de privacidad, redacción de PII y protección SSRF."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.servicios.ia import ClienteQwen, ConfiguracionIA, ErrorServicioIA
from src.servicios.privacidad import (
    ConfiguracionPrivacidad,
    ErrorPrivacidad,
    enmascarar_secretos,
    redactar_pii,
    validar_proveedor_privacidad,
)
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks, ErrorWebhook, validar_url_webhook


def test_redactar_pii_preserva_datos_contables_y_oculta_sensibles() -> None:
    texto = (
        "Factura #2026-001 Fecha: 2026-12-10 UUID: 550e8400-e29b-41d4-a716-446655440000\n"
        "Subtotal: $1,000.00 IVA: $160.00 Total: $1,160.00\n"
        "Cliente: juan.perez@empresa.mx Tel: +52 55 1234 5678\n"
        "CURP: AECD900101HDFRRL01 CLABE: 012180001234567890\n"
        "Tarjeta: 4532 0151 1283 0366\n"
        "Authorization: Bearer sk-or-v1-secreto1234567890"
    )
    limpio, conteos = redactar_pii(texto)

    assert "2026-12-10" in limpio
    assert "$1,000.00" in limpio
    assert "$1,160.00" in limpio
    assert "550e8400-e29b-41d4-a716-446655440000" in limpio

    assert "juan.perez@empresa.mx" not in limpio
    assert "1234 5678" not in limpio
    assert "AECD900101HDFRRL01" not in limpio
    assert "012180001234567890" not in limpio
    assert "4532 0151 1283 0366" not in limpio
    assert "sk-or-v1-secreto1234567890" not in limpio

    assert "[EMAIL_REDACTADO]" in limpio
    assert "[TELEFONO_REDACTADO]" in limpio
    assert "[CURP_REDACTADA]" in limpio
    assert "[CUENTA_REDACTADA]" in limpio
    assert "[TARJETA_REDACTADA]" in limpio
    assert "[SECRETO_REDACTADO]" in limpio
    assert conteos["emails"] == 1
    assert conteos["tarjetas"] == 1
    assert conteos["cuentas"] >= 1


def test_enmascarar_secretos_en_mensajes() -> None:
    msg = "Fallo con Bearer abc.def.ghi y api_key=mi_clave_super_secreta sk-or-v1-1234567890abcdef"
    limpio = enmascarar_secretos(msg)
    assert "abc.def.ghi" not in limpio
    assert "mi_clave_super_secreta" not in limpio
    assert "sk-or-v1-1234567890abcdef" not in limpio


def test_politica_solo_local_bloquea_nube() -> None:
    priv = ConfiguracionPrivacidad(solo_local=True)
    validar_proveedor_privacidad("ollama", priv)
    with pytest.raises(ErrorPrivacidad):
        validar_proveedor_privacidad("openrouter", priv)

    cliente = ClienteQwen(
        config=ConfiguracionIA(proveedor="openrouter", openrouter_api_key="sk-or-v1-prueba123456"),
        privacidad=priv,
        transport=lambda *a: {},
    )
    with pytest.raises(ErrorServicioIA, match="solo-local"):
        cliente.generar_texto("Hola")


def test_openrouter_redacta_pii_y_envia_zero_retention() -> None:
    capturados: list[dict] = []

    def fake_transport(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        capturados.append(payload)
        return {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    cfg = ConfiguracionIA(proveedor="openrouter", openrouter_api_key="sk-or-v1-testkey123456")
    priv = ConfiguracionPrivacidad(redactar_pii_nube=True, openrouter_zero_retention=True)
    cliente = ClienteQwen(config=cfg, transport=fake_transport, privacidad=priv)

    cliente.generar_texto("Correo del cliente: maria@correo.com total $500.00")
    enviado = capturados[0]["messages"][-1]["content"]
    assert "maria@correo.com" not in enviado
    assert "[EMAIL_REDACTADO]" in enviado
    assert "$500.00" in enviado
    assert capturados[0]["provider"] == {"data_collection": "deny"}


def test_ssrf_bloquea_redes_locales_y_metadatos() -> None:
    for url_peligrosa in (
        "http://localhost:8765/api/estado",
        "http://127.0.0.1:5678/webhook",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/hook",
        "http://192.168.1.20/hook",
        "http://metadata.google.internal/computeMetadata/v1/",
    ):
        ok, _ = validar_url_webhook(url_peligrosa, permitir_redes_privadas=False)
        assert not ok, f"Debió bloquear {url_peligrosa}"
        assert validar_url_webhook(url_peligrosa, permitir_redes_privadas=True)[0]

    despachador = DespachadorWebhooks(
        config=ConfiguracionWebhooks(
            webhook_facturas_url="http://169.254.169.254/latest/meta-data/",
            webhook_permitir_redes_privadas=False,
        ),
        transport=lambda *a: (200, "ok"),
        espera_reintento=0,
    )
    with pytest.raises(ErrorWebhook, match="SSRF"):
        despachador.probar_webhook("factura")


def test_webhook_redacta_pii_en_payload_si_habilitado(tmp_path: Path) -> None:
    archivo = tmp_path / "f.txt"
    archivo.write_text("demo", encoding="utf-8")
    enviados: list[dict] = []

    def transport(url, payload, headers, timeout):
        enviados.append(payload)
        return 200, "ok"

    from src.core.modelos import Factura

    cfg = ConfiguracionWebhooks(
        webhook_facturas_url="https://hooks.example/facturas",
        webhook_redactar_pii=True,
    )
    despachador = DespachadorWebhooks(config=cfg, transport=transport, espera_reintento=0)
    despachador.enviar_comprobante(
        "factura",
        archivo,
        factura=Factura("2026-12-10", "Tienda soporte@tienda.mx", 100, 16, 116),
    )
    assert "soporte@tienda.mx" not in enviados[0]["comprobante"]["proveedor"]
    assert "[EMAIL_REDACTADO]" in enviados[0]["comprobante"]["proveedor"]
