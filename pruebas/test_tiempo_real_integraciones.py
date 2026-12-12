"""Pruebas para actualización de progreso en tiempo real, robustez de webhooks y destinos externos."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

import escritorio.servidor as servidor
from escritorio.tiempo_real import CentroEventosTiempoReal, VigilanteEntrada, formato_sse
from pruebas.conftest import FakeClienteIA
from src.core.modelos import Factura
from src.pipeline import ConfiguracionOficina, _es_archivo_procesable, procesar_entrada
from src.servicios.webhooks import (
    ConfiguracionWebhooks,
    DespachadorWebhooks,
    DestinoExterno,
    ErrorWebhook,
    sanitizar_headers_extra,
    validar_url_webhook,
)


def test_validacion_url_y_headers_seguros() -> None:
    assert not validar_url_webhook("https://ejemplo.test/hook con espacio")[0]
    assert not validar_url_webhook("https://ejemplo.test:99999/hook")[0]
    assert not validar_url_webhook("https://ejemplo.test\r\n/hook")[0]
    assert validar_url_webhook("https://hooks.slack.com/services/T00/B00/XXX")[0]

    assert sanitizar_headers_extra({"X-Custom": "valor"}) == {"X-Custom": "valor"}
    with pytest.raises(ValueError):
        sanitizar_headers_extra({"X-Malo\r\n": "1"})
    with pytest.raises(ValueError):
        sanitizar_headers_extra({"X-Malo": "a\nb"})


def test_webhooks_robustez_reintentos_429_hmac_idempotencia(tmp_path: Path) -> None:
    archivo = tmp_path / "factura.txt"
    archivo.write_text("CFDI demo", encoding="utf-8")

    intentos: list[tuple[dict[str, Any], dict[str, str]]] = []

    def transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int):
        intentos.append((payload, headers))
        if len(intentos) == 1:
            return 429, "rate limit"
        if len(intentos) == 2:
            return 502, "bad gateway"
        return 200, "ok"

    cfg = ConfiguracionWebhooks(
        webhook_facturas_url="https://hooks.example/facturas",
        webhook_token="tok-123",
        webhook_hmac_secreto="secreto-hmac",
        webhook_reintentos=2,
    )
    desp = DespachadorWebhooks(config=cfg, transport=transport, espera_reintento=0)
    res = desp.enviar_comprobante("factura", archivo, factura=Factura("2026-12-10", "ACME", 100, 16, 116))

    assert res["enviado"] is True
    assert res["status"] == 200
    assert len(intentos) == 3

    # Idempotency-Key constante entre reintentos de la misma entrega
    claves_idemp = {h["Idempotency-Key"] for _, h in intentos}
    assert len(claves_idemp) == 1
    assert intentos[-1][1]["X-Webhook-Id"] == intentos[0][1]["X-Webhook-Id"]

    # Firma HMAC-SHA256 exacta sobre el JSON serializado
    cuerpo = json.dumps(intentos[-1][0], ensure_ascii=False).encode("utf-8")
    esperada = "sha256=" + hmac.new(b"secreto-hmac", cuerpo, hashlib.sha256).hexdigest()
    assert intentos[-1][1]["X-Webhook-Signature-256"] == esperada

    # 400 Bad Request no reintenta
    llamadas_400 = []
    desp_400 = DespachadorWebhooks(
        config=cfg,
        transport=lambda *a: (llamadas_400.append(1) or (400, "bad")),
        espera_reintento=0,
    )
    with pytest.raises(ErrorWebhook):
        desp_400.enviar_comprobante("factura", archivo)
    assert len(llamadas_400) == 1


def test_webhooks_circuit_breaker_y_cola_reintentos(tmp_path: Path) -> None:
    archivo = tmp_path / "ticket.txt"
    archivo.write_text("Ticket demo", encoding="utf-8")
    ruta_hist = tmp_path / "webhooks_historial.json"
    ruta_cola = tmp_path / "webhooks_cola.json"

    estado_remoto = {"fallar": True, "llamadas": 0}

    def transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int):
        estado_remoto["llamadas"] += 1
        if estado_remoto["fallar"]:
            return 500, "caido"
        return 200, "recuperado"

    cfg = ConfiguracionWebhooks(
        webhook_tickets_url="https://hooks.example/tickets",
        webhook_reintentos=0,
        webhook_circuit_breaker_umbral=2,
        webhook_circuit_breaker_segundos=60,
    )
    desp = DespachadorWebhooks(
        config=cfg,
        transport=transport,
        espera_reintento=0,
        ruta_historial=ruta_hist,
        ruta_cola=ruta_cola,
    )

    # 2 fallos abren el circuito y encolan ambas entregas
    with pytest.raises(ErrorWebhook):
        desp.enviar_comprobante("ticket", archivo)
    with pytest.raises(ErrorWebhook):
        desp.enviar_comprobante("ticket", archivo)
    assert estado_remoto["llamadas"] == 2

    # Con circuito abierto, falla rápido sin llamar al transport
    with pytest.raises(ErrorWebhook, match="Circuito temporalmente abierto"):
        desp.enviar_comprobante("ticket", archivo)
    assert estado_remoto["llamadas"] == 2

    hist = desp.obtener_historial()
    assert hist["total_pendientes"] == 3
    assert hist["circuitos"][0]["abierto"] is True
    assert ruta_hist.is_file() and ruta_cola.is_file()

    # Al recuperarse el endpoint, probar_webhook resetea el circuito y reintentar_pendientes vacía la cola
    estado_remoto["fallar"] = False
    prueba = desp.probar_webhook("ticket")
    assert prueba["status"] == 200
    assert desp.obtener_historial()["circuitos"] == []

    # Descartamos uno manualmente y reintentamos los otros dos
    primer_id = desp.obtener_historial()["cola_pendientes"][0]["id_entrega"]
    assert desp.descartar_pendiente(primer_id) is True
    reintento = desp.reintentar_pendientes()
    assert reintento["procesados"] == 2
    assert reintento["exitosos"] == 2
    assert reintento["pendientes_restantes"] == 0


def test_destinos_externos_multiples_formatos_y_fallo_parcial(tmp_path: Path) -> None:
    archivo = tmp_path / "f1.pdf"
    archivo.write_bytes(b"%PDF-1.4")

    destinos = [
        DestinoExterno(
            id="slack_1",
            nombre="Slack Finanzas",
            tipo="slack",
            url="https://hooks.slack.com/services/T/B/1",
            eventos=["factura"],
            token="slack-secret",
        ),
        DestinoExterno(
            id="sheets_1",
            nombre="Google Sheets",
            tipo="google_sheets",
            url="https://script.google.com/macros/s/abc/exec",
            eventos=["factura"],
            auth_header="X-API-Key",
            token="key-sheets",
        ),
        DestinoExterno(
            id="discord_1",
            nombre="Discord Alertas",
            tipo="discord",
            url="https://discord.com/api/webhooks/1/a",
            eventos=["revisar"],
            secreto_hmac="hmac-discord",
        ),
    ]
    cfg = ConfiguracionWebhooks(destinos=destinos, webhook_reintentos=0)
    seguro = cfg.resumen_seguro()
    assert "slack-secret" not in json.dumps(seguro)
    assert "key-sheets" not in json.dumps(seguro)
    assert "hmac-discord" not in json.dumps(seguro)
    assert cfg.esta_configurado("factura") is True
    assert cfg.esta_configurado("revisar") is True
    assert cfg.esta_configurado("documento") is False

    enviados: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int):
        enviados.append((url, payload, headers))
        if "script.google.com" in url:
            return 503, "temporalmente ocupado"
        return 200, "ok"

    cola_path = tmp_path / "cola.json"
    desp = DespachadorWebhooks(config=cfg, transport=transport, espera_reintento=0, ruta_cola=cola_path)
    res = desp.enviar_comprobante(
        "factura",
        archivo,
        factura=Factura("2026-12-11", "Papelería Sol", 200, 32, 232),
    )

    assert res["enviado"] is True
    assert res["exitosos"] == 1
    assert res["fallidos"] == 1
    assert res["parcial"] is True
    assert len(enviados) == 2

    # Slack recibió formato con blocks y text
    slack_payload = enviados[0][1]
    assert "blocks" in slack_payload and "Papelería Sol" in slack_payload["text"]

    # Google Sheets recibió fila plana y cabecera personalizada X-API-Key
    sheets_payload, sheets_headers = enviados[1][1], enviados[1][2]
    assert sheets_headers["X-API-Key"] == "key-sheets"
    assert sheets_payload["fila"]["proveedor"] == "Papelería Sol"
    assert sheets_payload["fila"]["total"] == 232

    # El destino fallido quedó en cola de reintentos
    assert desp.obtener_historial()["total_pendientes"] == 1


def test_pipeline_progreso_tiempo_real_y_destinos_documento_revisar(tmp_path: Path) -> None:
    cfg = ConfiguracionOficina(raiz=tmp_path)
    cfg.asegurar_directorios()

    doc = cfg.dir_entrada / "apuntes.txt"
    doc.write_text("Apuntes extensos de contabilidad e integraciones en tiempo real.", encoding="utf-8")
    dudoso = cfg.dir_entrada / "raro.bin"
    dudoso.write_bytes(b"\x00\x01\x02")

    enviados: list[tuple[str, dict[str, Any]]] = []
    wh_cfg = ConfiguracionWebhooks(
        destinos=[
            DestinoExterno(
                id="n8n_docs",
                nombre="n8n Resúmenes",
                tipo="n8n",
                url="https://n8n.example/resumenes",
                eventos=["documento"],
            ),
            DestinoExterno(
                id="discord_rev",
                nombre="Discord Revisar",
                tipo="discord",
                url="https://discord.com/api/webhooks/1/rev",
                eventos=["revisar"],
            ),
        ],
        webhook_reintentos=0,
    )
    hooks = DespachadorWebhooks(
        config=wh_cfg,
        transport=lambda url, payload, headers, timeout: (enviados.append((url, payload)) or (200, "ok")),
        espera_reintento=0,
    )

    def manejar_json(prompt: str, *_: Any) -> dict[str, Any]:
        if "Clasifica" in prompt:
            return {"categoria": "documento", "confianza": 0.96, "razon": "Documento de estudio"}
        return {
            "titulo": "Integraciones en tiempo real",
            "resumen": [f"Punto {i}" for i in range(1, 11)],
            "preguntas": [{"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)],
        }

    ia = FakeClienteIA(manejador_json=manejar_json)
    eventos: list[dict[str, Any]] = []

    def cb_con_ruido(ev: dict[str, Any]) -> None:
        eventos.append(ev)
        if ev.get("tipo") == "paso_iniciado":
            # Simula listener ruidoso; nunca debe romper el pipeline
            raise RuntimeError("Error simulado en listener")

    resultados = procesar_entrada(config=cfg, ia=ia, webhooks=hooks, progreso_cb=cb_con_ruido)
    assert len(resultados) == 2

    tipos_eventos = [e["tipo"] for e in eventos]
    assert tipos_eventos[0] == "lote_iniciado"
    assert "archivo_iniciado" in tipos_eventos
    assert "paso_iniciado" in tipos_eventos
    assert "paso_completado" in tipos_eventos
    assert "archivo_completado" in tipos_eventos
    assert "lote_progreso" in tipos_eventos
    assert tipos_eventos[-1] == "lote_completado"
    assert eventos[-1]["ok"] == 1
    assert eventos[-1]["revisar"] == 1

    # Tanto el documento resumido como el archivo enviado a revisar desde el organizador despacharon destino
    urls_enviadas = [u for u, _ in enviados]
    assert "https://n8n.example/resumenes" in urls_enviadas
    assert "https://discord.com/api/webhooks/1/rev" in urls_enviadas
    payload_doc = next(p for u, p in enviados if "resumenes" in u)
    assert payload_doc["evento"] == "documento.resumido"
    assert payload_doc["documento"]["titulo"] == "Integraciones en tiempo real"


def test_servidor_sse_vigilancia_progreso_y_destinos_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = ConfiguracionOficina(raiz=tmp_path)
    cfg.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", cfg)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)
    monkeypatch.setattr(servidor, "CENTRO_EVENTOS", CentroEventosTiempoReal())
    monkeypatch.setattr(servidor, "_VIGILANTE", None)

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "factura", "confianza": 0.98, "razon": "Factura"}
            if "Clasifica el siguiente archivo" in prompt
            else {"fecha": "2026-12-11", "proveedor": "Proveedor SSE", "subtotal": 100, "impuestos": 16, "total": 116}
        )
    )
    monkeypatch.setattr(servidor, "_ia", lambda: ia)

    llamadas_wh: list[str] = []

    def factory_wh():
        c = ConfiguracionWebhooks.desde_entorno(
            env_path=tmp_path / ".env", config_json_path=cfg.ruta_config_webhooks
        )
        return DespachadorWebhooks(
            config=c,
            transport=lambda url, payload, headers, timeout: (llamadas_wh.append(url) or (200, "ok")),
            espera_reintento=0,
            ruta_historial=cfg.ruta_config_webhooks.parent / "webhooks_historial.json",
            ruta_cola=cfg.ruta_config_webhooks.parent / "webhooks_cola.json",
        )

    monkeypatch.setattr(servidor, "_webhooks", factory_wh)

    # Guardar destino externo con secreto y verificar que actualización sin token lo preserva
    guardado = servidor.guardar_webhooks(
        {
            "destinos": [
                {
                    "id": "make_1",
                    "nombre": "Make Facturas",
                    "tipo": "make",
                    "url": "https://hook.us1.make.com/demo",
                    "eventos": ["factura"],
                    "token": "secreto-destino",
                }
            ]
        }
    )
    assert guardado["total_destinos"] == 1
    assert guardado["destinos"][0]["token_configurado"] is True
    assert "secreto-destino" not in json.dumps(guardado)

    # Re-guardar editando nombre sin reenviar token -> debe conservar secreto-destino
    re_guardado = servidor.guardar_webhooks(
        {
            "destinos": [
                {
                    "id": "make_1",
                    "nombre": "Make Facturas Editado",
                    "tipo": "make",
                    "url": "https://hook.us1.make.com/demo",
                    "eventos": ["factura"],
                }
            ]
        }
    )
    assert re_guardado["destinos"][0]["nombre"] == "Make Facturas Editado"
    assert re_guardado["destinos"][0]["token_configurado"] is True

    # Probar destino por ID y probar destino sin guardar
    assert servidor.probar_webhook({"tipo": "factura", "destino_id": "make_1"})["ok"] is True
    assert (
        servidor.probar_webhook(
            {
                "tipo": "ticket",
                "destino": {"nombre": "Slack Demo", "tipo": "slack", "url": "https://hooks.slack.com/services/1/2/3"},
            }
        )["ok"]
        is True
    )

    # Procesar archivo y comprobar SSE + snapshot de progreso + historial
    muestra = Path(__file__).parent / "archivos_prueba" / "factura_texto_real.pdf"
    shutil.copy2(muestra, cfg.dir_entrada / muestra.name)

    res = servidor.procesar_todo()
    assert res["resultados"][0]["enrutamiento"]["webhook_enviado"] is True
    assert "https://hook.us1.make.com/demo" in llamadas_wh

    prog = servidor.obtener_progreso()
    assert prog["lote"]["ejecutando"] is False
    assert prog["lote"]["porcentaje"] == 100
    assert prog["lote"]["ok"] == 1
    assert prog["ultimo_id"] > 0

    # Verificar streaming SSE con ?una_vez=true
    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    async def leer_sse() -> str:
        resp = await servidor.stream_eventos(_FakeRequest(), ultimo_id=0, last_event_id=None, una_vez=True)  # type: ignore[arg-type]
        chunks: list[str] = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk)
        return "".join(chunks)

    sse_texto = asyncio.run(leer_sse())
    assert "event: snapshot" in sse_texto
    assert "Make Facturas Editado" in json.dumps(servidor.obtener_webhooks())

    hist = servidor.historial_webhooks()
    assert len(hist["historial"]) >= 3

    # Verificar encendido/apagado de vigilancia en tiempo real y detección de archivo
    vig_on = servidor.configurar_vigilancia({"activo": True})
    assert vig_on["activo"] is True
    assert servidor.estado_vigilancia()["activo"] is True
    vig_off = servidor.configurar_vigilancia({"activo": False})
    assert vig_off["activo"] is False


def test_vigilante_entrada_detecta_archivo_estabilizado(tmp_path: Path) -> None:
    detectados: list[str] = []
    vigilante = VigilanteEntrada(
        dir_entrada=tmp_path,
        es_procesable=_es_archivo_procesable,
        al_detectar=lambda r: detectados.append(r.name),
        intervalo=0.05,
    )
    (tmp_path / ".oculto").write_text("x", encoding="utf-8")
    (tmp_path / "doc.tmp").write_text("x", encoding="utf-8")
    archivo = tmp_path / "nuevo.txt"
    archivo.write_text("contenido estable", encoding="utf-8")

    # Primera pasada registra tamaño; segunda pasada detecta estabilidad
    assert vigilante.revisar_una_vez() == []
    assert vigilante.revisar_una_vez() == ["nuevo.txt"]
    assert detectados == ["nuevo.txt"]

    # Formato SSE válido
    frame = formato_sse("lote_progreso", {"porcentaje": 50}, event_id=7)
    assert "id: 7\nevent: lote_progreso\ndata: " in frame
    assert frame.endswith("\n\n")
