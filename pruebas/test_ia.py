"""Pruebas unitarias del servicio único de IA (`src/servicios/ia.py`)."""

from pathlib import Path

import pytest

from src.servicios.ia import (
    ClienteQwen,
    ConfiguracionIA,
    ErrorServicioIA,
    LimiteGastoExcedidoError,
    parsear_json_respuesta,
)


def test_parsear_json_con_markdown() -> None:
    texto = 'Aquí tienes el resultado:\n```json\n{"categoria": "factura", "confianza": 0.95}\n```'
    datos = parsear_json_respuesta(texto)
    assert datos == {"categoria": "factura", "confianza": 0.95}


def test_cliente_ollama_texto_y_vision(tmp_path: Path) -> None:
    capturas: list[tuple[str, dict]] = []

    def fake_transport(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        capturas.append((url, payload))
        return {"message": {"content": '{"ok": true}'}}

    cfg = ConfiguracionIA(
        proveedor="ollama",
        ollama_url="http://localhost:11434",
        ollama_modelo="qwen2.5:7b",
        ollama_modelo_vision="qwen2.5vl:7b",
    )
    cliente = ClienteQwen(config=cfg, transport=fake_transport)

    res_texto = cliente.extraer_json("Clasifica esto")
    assert res_texto == {"ok": True}
    assert capturas[0][0] == "http://localhost:11434/api/chat"
    assert capturas[0][1]["model"] == "qwen2.5:7b"

    img = tmp_path / "ticket.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    cliente.analizar_imagen(img, "Lee este ticket")
    assert capturas[1][1]["model"] == "qwen2.5vl:7b"
    assert "images" in capturas[1][1]["messages"][-1]
    assert cliente.llamadas_realizadas == 2
    assert cliente.gasto_estimado_usd == 0.0


def test_cliente_dashscope_y_limite_gasto() -> None:
    def fake_transport(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        assert headers["Authorization"] == "Bearer clave-prueba"
        return {
            "choices": [{"message": {"content": "respuesta cloud"}}],
            "usage": {"prompt_tokens": 5000, "completion_tokens": 2000},
        }

    cfg = ConfiguracionIA(
        proveedor="dashscope",
        dashscope_api_key="clave-prueba",
        limite_gasto_usd=0.004,
        max_llamadas=10,
    )
    cliente = ClienteQwen(config=cfg, transport=fake_transport)

    # Primera llamada cuesta (5000*0.0004 + 2000*0.0012)/1000 = 0.0044 >= 0.004
    assert cliente.generar_texto("Hola") == "respuesta cloud"
    assert cliente.gasto_estimado_usd == pytest.approx(0.0044)

    with pytest.raises(LimiteGastoExcedidoError):
        cliente.generar_texto("Segunda llamada bloqueada")


def test_limite_max_llamadas() -> None:
    cfg = ConfiguracionIA(proveedor="ollama", max_llamadas=1)
    cliente = ClienteQwen(
        config=cfg,
        transport=lambda *_: {"message": {"content": "uno"}},
    )
    assert cliente.generar_texto("Uno") == "uno"
    with pytest.raises(LimiteGastoExcedidoError):
        cliente.generar_texto("Dos")


def test_dashscope_sin_api_key_falla() -> None:
    cfg = ConfiguracionIA(proveedor="dashscope", dashscope_api_key="")
    cliente = ClienteQwen(config=cfg, transport=lambda *_: {})
    with pytest.raises(ErrorServicioIA):
        cliente.generar_texto("Hola")


def test_cuota_del_proveedor_activa_modo_demo_y_conserva_json() -> None:
    def proveedor_agotado(*_args):
        raise ErrorServicioIA("Error HTTP 429: free-models-per-day quota agotada")

    cfg = ConfiguracionIA(proveedor="openrouter", openrouter_api_key="clave", reintentos=0)
    cliente = ClienteQwen(config=cfg, transport=proveedor_agotado)

    resultado = cliente.extraer_json("Clasifica el siguiente archivo factura_123.pdf")

    assert resultado["categoria"] == "factura"
    assert cliente.estado_demo()["activo"] is True
    assert "agotada" in cliente.estado_demo()["motivo"].lower()


def test_modo_demo_se_puede_desactivar() -> None:
    def proveedor_agotado(*_args):
        raise ErrorServicioIA("Error HTTP 429: quota agotada")

    cfg = ConfiguracionIA(proveedor="openrouter", openrouter_api_key="clave", modo_demo_habilitado=False, reintentos=0)
    cliente = ClienteQwen(config=cfg, transport=proveedor_agotado)

    with pytest.raises(ErrorServicioIA):
        cliente.generar_texto("Hola")


def test_cliente_gemini_texto_vision_y_costo_cero(tmp_path: Path) -> None:
    capturas: list[tuple[str, dict, dict]] = []

    def fake_transport(url: str, payload: dict, headers: dict, timeout: int) -> dict:
        capturas.append((url, payload, headers))
        return {
            "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    cfg = ConfiguracionIA(
        proveedor="gemini",
        gemini_api_key="clave-gemini",
        limite_gasto_usd=0.0,
    )
    cliente = ClienteQwen(config=cfg, transport=fake_transport)

    assert cliente.extraer_json("Clasifica esto") == {"ok": True}
    assert capturas[0][0].startswith("https://generativelanguage.googleapis.com/")
    assert capturas[0][1]["model"] == "gemini-3.5-flash-lite"
    assert capturas[0][2]["Authorization"] == "Bearer clave-gemini"
    assert cliente.gasto_estimado_usd == 0.0

    img = tmp_path / "ticket.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    cliente.analizar_imagen(img, "Lee este ticket")
    assert capturas[1][1]["model"] == "gemini-3.5-flash-lite"
    assert cliente.gasto_estimado_usd == 0.0


def test_proveedor_auto_prefiere_gemini() -> None:
    from src.servicios.ia import resolver_proveedor_efectivo

    cfg = ConfiguracionIA(
        proveedor="auto",
        gemini_api_key="clave-gemini",
        openrouter_api_key="clave-or",
    )
    assert resolver_proveedor_efectivo(cfg) == "gemini"
    assert resolver_proveedor_efectivo(cfg, "openrouter") == "openrouter"

    sin_gemini = ConfiguracionIA(proveedor="auto", openrouter_api_key="clave-or")
    assert resolver_proveedor_efectivo(sin_gemini) == "openrouter"
