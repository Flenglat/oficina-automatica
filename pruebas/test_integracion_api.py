"""Pruebas integradas punta a punta sobre la API HTTP FastAPI (TestClient)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import escritorio.servidor as servidor
from src.pipeline import ConfiguracionOficina
from src.servicios.ia import ClienteQwen, ConfiguracionIA
from src.servicios.privacidad import ConfiguracionPrivacidad
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks


def _transport_ia_integrada(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    mensajes = payload.get("messages", [])
    contenido_usuario = mensajes[-1].get("content", "")
    texto_prompt = contenido_usuario if isinstance(contenido_usuario, str) else str(contenido_usuario)

    if "Clasifica el siguiente archivo" in texto_prompt:
        if "factura_texto_real" in texto_prompt:
            salida = '{"categoria": "factura", "confianza": 0.97, "razon": "Factura fiscal"}'
        elif "factura_descuadrada" in texto_prompt:
            salida = '{"categoria": "factura", "confianza": 0.96, "razon": "Factura"}'
        else:
            salida = '{"categoria": "documento", "confianza": 0.95, "razon": "Apuntes"}'
    elif "Extrae los datos contables" in texto_prompt:
        if "999" in texto_prompt:
            salida = '{"fecha": "2026-12-05", "proveedor": "Tienda X", "subtotal": 100, "impuestos": 16, "total": 999}'
        else:
            salida = '{"fecha": "2026-12-01", "proveedor": "Papelería Central", "subtotal": 1000, "impuestos": 160, "total": 1160}'
    else:
        salida = (
            '{"titulo": "Resumen Integrado", '
            '"resumen": ["L1","L2","L3","L4","L5","L6","L7","L8","L9","L10"], '
            '"preguntas": ['
            '{"pregunta": "P1", "respuesta": "R1"},'
            '{"pregunta": "P2", "respuesta": "R2"},'
            '{"pregunta": "P3", "respuesta": "R3"},'
            '{"pregunta": "P4", "respuesta": "R4"},'
            '{"pregunta": "P5", "respuesta": "R5"}'
            "]}"
        )

    return {
        "choices": [{"message": {"content": salida}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }


def test_flujo_http_completo_subida_proceso_revision_costos_y_metricas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)
    monkeypatch.setenv("OFICINA_AUTH_REQUERIDA", "true")
    monkeypatch.setenv("OFICINA_API_TOKEN", "admin-integracion")

    webhooks_recibidos: list[dict] = []

    def crear_ia_test():
        cfg = ConfiguracionIA(
            proveedor="openrouter",
            openrouter_api_key="sk-or-v1-clave-integracion",
            openrouter_modelo="openai/gpt-4o-mini",
            limite_gasto_usd=1.0,
            max_llamadas=50,
            espera_reintento=0.0,
        )
        return ClienteQwen(
            config=cfg,
            transport=_transport_ia_integrada,
            privacidad=servidor._privacidad(),
            uso=servidor._uso_ia(),
            observador=servidor._observador(),
        )

    monkeypatch.setattr(servidor, "_ia", crear_ia_test)
    monkeypatch.setattr(
        servidor,
        "_webhooks",
        lambda: DespachadorWebhooks(
            config=ConfiguracionWebhooks.desde_entorno(config_json_path=config.ruta_config_webhooks),
            transport=lambda url, payload, headers, timeout: (
                webhooks_recibidos.append({"url": url, "payload": payload}) or (200, '{"ok":true}')
            ),
            espera_reintento=0,
            observador=servidor._observador(),
        ),
    )

    h = {"Authorization": "Bearer admin-integracion"}
    muestra_pdf = Path(__file__).parent / "archivos_prueba" / "factura_texto_real.pdf"
    muestra_txt = Path(__file__).parent / "archivos_prueba" / "apuntes_arquitectura_largo.txt"

    with TestClient(servidor.app) as client:
        # 1. Configurar webhook
        assert client.post(
            "/api/webhooks",
            json={"webhook_facturas_url": "https://hooks.example/facturas"},
            headers=h,
        ).status_code == 200

        # 2. Subir archivos (1 factura válida, 1 factura descuadrada, 1 documento)
        subida = client.post(
            "/api/entrada/subir",
            files=[
                ("archivos", (muestra_pdf.name, muestra_pdf.read_bytes(), "application/pdf")),
                ("archivos", ("factura_descuadrada.txt", b"Subtotal 100 IVA 16 Total 999", "text/plain")),
                ("archivos", (muestra_txt.name, muestra_txt.read_bytes(), "text/plain")),
            ],
            headers=h,
        )
        assert subida.status_code == 200
        assert len(subida.json()["guardados"]) == 3

        # 3. Ejecutar pipeline completo
        proc = client.post("/api/procesar", headers=h)
        assert proc.status_code == 200
        data_proc = proc.json()
        assert len(data_proc["resultados"]) == 3
        assert data_proc["llamadas_realizadas"] > 0
        assert data_proc["gasto_estimado_usd"] > 0.0

        # 4. Verificar gastos, resúmenes y revisión humana
        gastos = client.get("/api/gastos", headers=h).json()
        assert len(gastos) == 1
        assert gastos[0]["total"] == 1160.0

        resumenes = client.get("/api/resumenes", headers=h).json()
        assert len(resumenes) == 1

        revisar = client.get("/api/revisar", headers=h).json()
        assert [r["nombre"] for r in revisar] == ["factura_descuadrada.txt"]

        # 5. Corregir manualmente la factura en revisión
        reg = client.post(
            "/api/revisar/factura_descuadrada.txt/registrar",
            json={
                "fecha": "2026-12-05",
                "proveedor": "Tienda Corregida",
                "subtotal": 100,
                "impuestos": 16,
                "total": 116,
                "categoria": "facturas",
            },
            headers=h,
        )
        assert reg.status_code == 200
        assert reg.json()["registrado"] is True
        assert len(client.get("/api/gastos", headers=h).json()) == 2

        # 6. Verificar estado acumulado, métricas, webhook y auditoría
        estado = client.get("/api/estado", headers=h).json()
        assert estado["llamadas_realizadas"] == data_proc["llamadas_realizadas"]
        assert estado["tokens_entrada"] > 0
        assert estado["tokens_salida"] > 0
        assert len(webhooks_recibidos) == 1

        metricas = client.get("/api/metricas", headers=h).json()
        assert metricas["operacion"]["archivos_procesados"]["ok"] == 2
        assert metricas["operacion"]["archivos_procesados"]["revisar"] == 1
        assert metricas["operacion"]["webhooks"]["enviados_ok"] == 1

        auditoria = client.get("/api/auditoria", headers=h).json()["eventos"]
        assert any(e["evento"] == "revisar.factura_registrada" for e in auditoria)

        # 7. Reiniciar uso IA
        reset = client.post("/api/ia/reiniciar-uso", headers=h)
        assert reset.status_code == 200
        assert reset.json()["llamadas_realizadas"] == 0
