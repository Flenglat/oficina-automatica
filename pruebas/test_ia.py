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
