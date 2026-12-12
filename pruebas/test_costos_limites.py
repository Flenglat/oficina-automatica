"""Pruebas de límites de tasa/tamaño, costos por proveedor/modelo, reintentos y persistencia."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.servicios.ia import (
    ClienteQwen,
    ConfiguracionIA,
    ErrorServicioIA,
    LimiteGastoExcedidoError,
    RegistroUsoIA,
    estimar_costo_modelo,
)


def test_estimar_costo_por_proveedor_y_modelo() -> None:
    # Ollama y modelos :free siempre cuestan $0.0
    assert estimar_costo_modelo("ollama", "qwen2.5:7b", {"prompt_tokens": 10000, "completion_tokens": 5000}) == (0.0, 10000, 5000)
    assert estimar_costo_modelo("openrouter", "qwen/qwen3-8b:free", {"prompt_tokens": 2000, "completion_tokens": 1000}) == (0.0, 2000, 1000)

    # OpenRouter pago usa usage.cost explícito si el proveedor lo reporta
    assert estimar_costo_modelo(
        "openrouter",
        "qwen/qwen-2.5-72b-instruct",
        {"prompt_tokens": 1000, "completion_tokens": 500, "cost": 0.001234},
    ) == (0.001234, 1000, 500)

    # OpenRouter pago sin usage.cost calcula desde tabla de tarifas
    costo_or, tin, tout = estimar_costo_modelo(
        "openrouter",
        "openai/gpt-4o-mini",
        {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000},
    )
    assert (tin, tout) == (1_000_000, 1_000_000)
    assert costo_or == pytest.approx(0.75)

    # DashScope qwen-max cobra tarifa específica (1.60 / 6.40 por 1M)
    costo_ds, _, _ = estimar_costo_modelo(
        "dashscope",
        "qwen-max",
        {"prompt_tokens": 500_000, "completion_tokens": 250_000},
    )
    assert costo_ds == pytest.approx(2.4)


def test_persistencia_registro_uso_entre_instancias(tmp_path: Path) -> None:
    ruta_uso = tmp_path / "uso_ia.json"
    uso1 = RegistroUsoIA(ruta_json=ruta_uso)
    cfg = ConfiguracionIA(
        proveedor="openrouter",
        openrouter_api_key="sk-or-v1-test123456",
        openrouter_modelo="openai/gpt-4o-mini",
        max_llamadas=2,
    )
    c1 = ClienteQwen(
        config=cfg,
        uso=uso1,
        transport=lambda *a: {
            "choices": [{"message": {"content": "ok1"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        },
    )
    assert c1.generar_texto("Uno") == "ok1"
    assert c1.tokens_entrada == 1000
    assert c1.tokens_salida == 500

    # Segunda instancia cargada desde el mismo archivo conserva la cuota y gasto acumulado
    uso2 = RegistroUsoIA(ruta_json=ruta_uso)
    c2 = ClienteQwen(
        config=cfg,
        uso=uso2,
        transport=lambda *a: {
            "choices": [{"message": {"content": "ok2"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        },
    )
    assert c2.llamadas_realizadas == 1
    assert c2.generar_texto("Dos") == "ok2"
    assert c2.llamadas_realizadas == 2

    with pytest.raises(LimiteGastoExcedidoError):
        c2.generar_texto("Tres bloqueada")

    uso2.reiniciar()
    assert c2.llamadas_realizadas == 0
    assert c2.gasto_estimado_usd == 0.0


def test_limite_rpm_y_max_chars_prompt() -> None:
    cfg = ConfiguracionIA(
        proveedor="ollama",
        rpm_max=2,
        max_chars_prompt=20,
    )
    cliente = ClienteQwen(
        config=cfg,
        transport=lambda *a: {"message": {"content": "ok"}},
    )

    with pytest.raises(ErrorServicioIA, match="excede el límite"):
        cliente.generar_texto("x" * 25)

    assert cliente.generar_texto("uno") == "ok"
    assert cliente.generar_texto("dos") == "ok"
    with pytest.raises(LimiteGastoExcedidoError, match="tasa"):
        cliente.generar_texto("tres")


def test_reintentos_transitorios_y_respaldo_proveedor() -> None:
    intentos: list[str] = []

    def transport_con_respaldo(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        intentos.append(url)
        if "openrouter" in url:
            raise ErrorServicioIA("Error HTTP 503 desde openrouter: ocupado")
        return {"message": {"content": "respuesta desde ollama"}, "prompt_eval_count": 10, "eval_count": 4}

    cfg = ConfiguracionIA(
        proveedor="openrouter",
        openrouter_api_key="sk-or-v1-test123456",
        proveedor_respaldo="ollama",
        reintentos=1,
        espera_reintento=0.0,
    )
    cliente = ClienteQwen(config=cfg, transport=transport_con_respaldo)
    resp = cliente.generar_texto("Hola")
    assert resp == "respuesta desde ollama"
    # 2 intentos en openrouter (original + 1 reintento) + 1 en respaldo ollama
    assert len(intentos) == 3
    resumen = cliente.resumen_uso()
    assert "ollama:qwen2.5:7b" in resumen["por_proveedor"]


def test_presupuesto_cero_permite_modelos_gratis_y_bloquea_pagos() -> None:
    assert estimar_costo_modelo("openrouter", "openrouter/free", {"prompt_tokens": 500, "completion_tokens": 200}) == (
        0.0,
        500,
        200,
    )

    cfg_gratis = ConfiguracionIA(
        proveedor="openrouter",
        openrouter_api_key="sk-or-v1-test123456",
        openrouter_modelo="openrouter/free",
        limite_gasto_usd=0.0,
    )
    cliente_gratis = ClienteQwen(
        config=cfg_gratis,
        transport=lambda *a: {
            "choices": [{"message": {"content": "gratis ok"}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
        },
    )
    assert cliente_gratis.generar_texto("Hola gratis") == "gratis ok"
    assert cliente_gratis.gasto_estimado_usd == 0.0

    cfg_pago = ConfiguracionIA(
        proveedor="dashscope",
        dashscope_api_key="sk-ds-test",
        limite_gasto_usd=0.0,
    )
    cliente_pago = ClienteQwen(
        config=cfg_pago,
        transport=lambda *a: {"choices": [{"message": {"content": "no deberia llamarse"}}]},
    )
    with pytest.raises(LimiteGastoExcedidoError):
        cliente_pago.generar_texto("Bloqueado con limite cero")


def test_reintento_en_respuesta_vacia_openrouter() -> None:
    intentos = 0

    def transport_vacio_luego_ok(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        nonlocal intentos
        intentos += 1
        assert payload["max_tokens"] >= 3200
        if intentos == 1:
            return {"choices": [{"message": {"content": ""}}]}
        return {"choices": [{"message": {"content": "respuesta recuperada"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    cfg = ConfiguracionIA(
        proveedor="openrouter",
        openrouter_api_key="sk-or-v1-test123456",
        openrouter_modelo="openrouter/free",
        limite_gasto_usd=0.0,
        reintentos=2,
        espera_reintento=0.0,
    )
    cliente = ClienteQwen(config=cfg, transport=transport_vacio_luego_ok)
    assert cliente.generar_texto("Prueba") == "respuesta recuperada"
    assert intentos == 2


def test_openrouter_gratuito_desactiva_razonamiento() -> None:
    payloads: list[dict] = []

    def transport(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        payloads.append(payload)
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    cfg = ConfiguracionIA(
        proveedor="openrouter",
        openrouter_api_key="sk-or-v1-test123456",
        openrouter_modelo="openrouter/free",
        limite_gasto_usd=0.0,
    )
    cliente = ClienteQwen(config=cfg, transport=transport)
    assert cliente.generar_texto("Prueba") == "ok"
    assert payloads[0]["reasoning"] == {"enabled": False}


def test_openrouter_reintenta_respuesta_truncada() -> None:
    intentos = 0

    def transport(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        nonlocal intentos
        intentos += 1
        if intentos == 1:
            return {
                "choices": [
                    {"message": {"content": '{"subtotal":'}, "finish_reason": "length"}
                ]
            }
        return {"choices": [{"message": {"content": "recuperado"}, "finish_reason": "stop"}]}

    cfg = ConfiguracionIA(
        proveedor="openrouter",
        openrouter_api_key="sk-or-v1-test123456",
        openrouter_modelo="openrouter/free",
        limite_gasto_usd=0.0,
        reintentos=2,
        espera_reintento=0.0,
    )
    cliente = ClienteQwen(config=cfg, transport=transport)
    assert cliente.generar_texto("Prueba") == "recuperado"
    assert intentos == 2


def test_limite_diario_gratuito_no_se_reintenta() -> None:
    from src.servicios.ia import _es_error_transitorio

    error = ErrorServicioIA(
        'Error HTTP 429 desde openrouter: {"error":{"message":"Rate limit exceeded: '
        'free-models-per-day."}}'
    )
    assert _es_error_transitorio(error) is False
