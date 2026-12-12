"""Pruebas de observabilidad: logging estructurado, trazas, métricas, Prometheus y auditoría."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from fastapi.testclient import TestClient

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina, procesar_archivo
from src.servicios.ia import ClienteQwen, ConfiguracionIA
from src.servicios.observabilidad import (
    LOGGER_NOMBRE,
    RegistroOperacional,
    configurar_logging,
    trace_id_actual,
)
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks


def test_logging_json_y_enmascaramiento_de_secretos(tmp_path: Path) -> None:
    ruta_log = tmp_path / "oficina.jsonl"
    logger = configurar_logging(nivel="INFO", formato="json", archivo_log=ruta_log)
    tok = trace_id_actual.set("trace-abc123")
    try:
        logger.info(
            "Probando llamada con Authorization: Bearer secreto-super-token",
            extra={"datos": {"api_key": "sk-or-v1-secreto999", "modelo": "qwen3-8b"}},
        )
    finally:
        trace_id_actual.reset(tok)
        for h in list(logger.handlers):
            logger.removeHandler(h)
            h.close()

    contenido = ruta_log.read_text(encoding="utf-8")
    assert "secreto-super-token" not in contenido
    assert "sk-or-v1-secreto999" not in contenido
    evento = json.loads(contenido.strip().splitlines()[-1])
    assert evento["trace_id"] == "trace-abc123"
    assert evento["datos"]["api_key"] == "[SECRETO_REDACTADO]"
    assert evento["datos"]["modelo"] == "qwen3-8b"


def test_registro_operacional_metricas_prometheus_y_auditoria(tmp_path: Path) -> None:
    ruta_m = tmp_path / "metricas.json"
    ruta_a = tmp_path / "auditoria.jsonl"
    obs = RegistroOperacional(ruta_metricas=ruta_m, ruta_auditoria=ruta_a)

    obs.registrar_archivo("ok", "facturas", 42.5)
    obs.registrar_ia("openrouter", "qwen/qwen3-8b:free", "ok", 120, 45, 0.0, 150.0, {"emails": 1})
    obs.registrar_webhook("factura", True, 25.0)
    obs.registrar_http(200, 12.0)
    obs.registrar_http(401, 3.0)
    obs.registrar_auditoria("prueba.evento", actor="admin", detalle={"token": "secreto123", "ok": True})

    # Rehidratación desde disco
    obs2 = RegistroOperacional(ruta_metricas=ruta_m, ruta_auditoria=ruta_a)
    snap = obs2.snapshot()
    assert snap["archivos_procesados"]["ok"] == 1
    assert snap["ia"]["tokens_entrada"] == 120
    assert snap["ia"]["tokens_salida"] == 45
    assert snap["ia"]["redacciones_pii"]["emails"] == 1
    assert snap["http"]["errores_auth"] == 1
    assert snap["latencias_ms"]["pipeline"]["avg_ms"] == 42.5

    prom = obs2.exportar_prometheus()
    assert 'oficina_archivos_total{estado="ok"} 1' in prom
    assert 'oficina_ia_tokens_total{tipo="entrada"} 120' in prom
    assert "oficina_http_errores_auth_total 1" in prom

    eventos = obs2.leer_auditoria()
    assert len(eventos) == 1
    assert eventos[0]["detalle"]["token"] == "[SECRETO_REDACTADO]"


def test_pipeline_y_servidor_exponen_metricas_y_trace_id(tmp_path: Path, monkeypatch) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)
    monkeypatch.delenv("OFICINA_AUTH_REQUERIDA", raising=False)
    for var in ("OFICINA_API_TOKEN", "OFICINA_OPERADOR_TOKEN", "OFICINA_LECTOR_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    archivo = config.dir_entrada / "apunte.txt"
    archivo.write_text("Apuntes extensos sobre observabilidad y trazabilidad en Python.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "documento", "confianza": 0.99, "razon": "Apunte"}
            if "Clasifica" in prompt
            else {
                "titulo": "Observabilidad",
                "resumen": "\n".join(f"Línea {i}" for i in range(1, 11)),
                "preguntas": [
                    {"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)
                ],
            }
        )
    )
    ia.config = ConfiguracionIA(proveedor="ollama")
    ia.llamadas_realizadas = 0
    ia.gasto_estimado_usd = 0.0
    monkeypatch.setattr(servidor, "_ia", lambda: ia)
    monkeypatch.setattr(
        servidor,
        "_webhooks",
        lambda: DespachadorWebhooks(ConfiguracionWebhooks(), lambda *a: (200, "ok"), 0),
    )

    with TestClient(servidor.app) as client:
        res_proc = client.post("/api/procesar", headers={"X-Request-ID": "mi-traza-01"})
        assert res_proc.status_code == 200
        assert res_proc.headers["X-Request-ID"] == "mi-traza-01"
        assert res_proc.json()["resultados"][0]["trace_id"] == "mi-traza-01"

        salud_det = client.get("/api/salud/detalle")
        assert salud_det.status_code == 200
        assert salud_det.json()["checks"]["directorios_ok"] is True

        met = client.get("/api/metricas")
        assert met.status_code == 200
        assert met.json()["operacion"]["archivos_procesados"]["ok"] == 1

        prom = client.get("/api/metricas/prometheus")
        assert prom.status_code == 200
        assert 'oficina_archivos_total{estado="ok"} 1' in prom.text
