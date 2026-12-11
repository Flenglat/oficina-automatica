"""Única puerta de acceso a modelos de IA (Regla de oro #3).

Soporta Qwen local mediante Ollama como proveedor principal (gratis y privado)
y DashScope de Alibaba Cloud como respaldo configurable desde `.env`.
Centraliza el control de límite de gasto y cantidad máxima de llamadas.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from dotenv import load_dotenv


class LimiteGastoExcedidoError(RuntimeError):
    """Se lanza cuando se alcanza el tope configurado de llamadas o gasto USD."""


class ErrorServicioIA(RuntimeError):
    """Error de comunicación o formato inesperado al consultar el proveedor de IA."""


@runtime_checkable
class ClienteIA(Protocol):
    """Contrato abstracto que consumen los módulos de negocio."""

    def generar_texto(self, prompt: str, sistema: str = "") -> str:
        """Envía un prompt de texto y devuelve la respuesta textual del modelo."""

    def analizar_imagen(self, ruta_imagen: Path, prompt: str, sistema: str = "") -> str:
        """Analiza una imagen usando un modelo con visión y devuelve la respuesta."""

    def extraer_json(
        self,
        prompt: str,
        ruta_imagen: Path | None = None,
        sistema: str = "",
    ) -> dict[str, Any]:
        """Solicita una respuesta JSON estructurada (texto o visión) y la parsea."""


@dataclass
class ConfiguracionIA:
    """Parámetros de conexión y control de presupuesto para el cliente Qwen."""

    proveedor: str = "ollama"
    ollama_url: str = "http://localhost:11434"
    ollama_modelo: str = "qwen2.5:7b"
    ollama_modelo_vision: str = "qwen2.5vl:7b"
    dashscope_api_key: str = ""
    dashscope_url: str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"
    dashscope_modelo: str = "qwen-plus"
    dashscope_modelo_vision: str = "qwen-vl-plus"
    openrouter_api_key: str = ""
    openrouter_url: str = "https://openrouter.ai/api/v1/chat/completions"
    openrouter_modelo: str = "qwen/qwen3-8b:free"
    openrouter_modelo_vision: str = "qwen/qwen2.5-vl-7b-instruct:free"
    limite_gasto_usd: float = 1.00
    max_llamadas: int = 100
    timeout_segundos: int = 90

    @classmethod
    def desde_entorno(cls, env_path: Path | None = None) -> ConfiguracionIA:
        """Carga la configuración desde `.env` y variables de entorno."""
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        else:
            load_dotenv(override=False)

        return cls(
            proveedor=os.getenv("IA_PROVEEDOR", "ollama").strip().lower(),
            ollama_url=os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/"),
            ollama_modelo=os.getenv("OLLAMA_MODELO", "qwen2.5:7b").strip(),
            ollama_modelo_vision=os.getenv("OLLAMA_MODELO_VISION", "qwen2.5vl:7b").strip(),
            dashscope_api_key=os.getenv("DASHSCOPE_API_KEY", "").strip(),
            dashscope_url=os.getenv(
                "DASHSCOPE_URL",
                "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
            ).strip(),
            dashscope_modelo=os.getenv("DASHSCOPE_MODELO", "qwen-plus").strip(),
            dashscope_modelo_vision=os.getenv("DASHSCOPE_MODELO_VISION", "qwen-vl-plus").strip(),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
            openrouter_url=os.getenv(
                "OPENROUTER_URL", "https://openrouter.ai/api/v1/chat/completions"
            ).strip(),
            openrouter_modelo=os.getenv("OPENROUTER_MODELO", "qwen/qwen3-8b:free").strip(),
            openrouter_modelo_vision=os.getenv(
                "OPENROUTER_MODELO_VISION", "qwen/qwen2.5-vl-7b-instruct:free"
            ).strip(),
            limite_gasto_usd=float(os.getenv("IA_LIMITE_GASTO_USD", "1.00")),
            max_llamadas=int(os.getenv("IA_MAX_LLAMADAS", "100")),
            timeout_segundos=int(os.getenv("IA_TIMEOUT_SEGUNDOS", "90")),
        )


def parsear_json_respuesta(texto: str) -> dict[str, Any]:
    """Extrae un diccionario JSON válido desde la respuesta libre de un LLM."""
    limpio = texto.strip()
    bloque = re.search(r"```(?:json)?\s*(\{.*\})\s*```", limpio, re.DOTALL | re.IGNORECASE)
    if bloque:
        limpio = bloque.group(1).strip()

    try:
        resultado = json.loads(limpio)
        if isinstance(resultado, dict):
            return resultado
    except json.JSONDecodeError:
        pass

    inicio = limpio.find("{")
    fin = limpio.rfind("}")
    if inicio != -1 and fin > inicio:
        try:
            resultado = json.loads(limpio[inicio : fin + 1])
            if isinstance(resultado, dict):
                return resultado
        except json.JSONDecodeError as exc:
            raise ErrorServicioIA(f"No se pudo interpretar el JSON devuelto por la IA: {exc}") from exc

    raise ErrorServicioIA(f"La IA no devolvió un objeto JSON válido: {texto[:200]!r}")


def _codificar_imagen_base64(ruta_imagen: Path) -> tuple[str, str]:
    if not ruta_imagen.exists():
        raise FileNotFoundError(f"Imagen no encontrada: {ruta_imagen}")
    ext = ruta_imagen.suffix.lower().lstrip(".")
    mime = "jpeg" if ext in ("jpg", "jpeg") else (ext or "png")
    datos = base64.b64encode(ruta_imagen.read_bytes()).decode("ascii")
    return datos, f"image/{mime}"


def _post_json_http(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: int,
) -> dict[str, Any]:
    cuerpo = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=cuerpo, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detalle = exc.read().decode("utf-8", errors="replace")
        raise ErrorServicioIA(f"Error HTTP {exc.code} desde {url}: {detalle}") from exc
    except urllib.error.URLError as exc:
        raise ErrorServicioIA(f"No se pudo conectar con {url}: {exc.reason}") from exc


TransportHTTP = Callable[[str, dict[str, Any], dict[str, str], int], dict[str, Any]]


class ClienteQwen:
    """Cliente único hacia Qwen (Ollama local o DashScope cloud) con control de gasto."""

    _COSTO_FALLBACK_DASHSCOPE_USD = 0.002

    def __init__(
        self,
        config: ConfiguracionIA | None = None,
        transport: TransportHTTP | None = None,
    ) -> None:
        self.config = config or ConfiguracionIA.desde_entorno()
        self._transport = transport or _post_json_http
        self.llamadas_realizadas: int = 0
        self.gasto_estimado_usd: float = 0.0

    def generar_texto(self, prompt: str, sistema: str = "") -> str:
        """Genera una respuesta de texto usando el proveedor configurado."""
        return self._invocar(prompt=prompt, sistema=sistema, ruta_imagen=None)

    def analizar_imagen(self, ruta_imagen: Path, prompt: str, sistema: str = "") -> str:
        """Analiza una imagen usando el modelo Qwen-VL correspondiente."""
        return self._invocar(prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen)

    def extraer_json(
        self,
        prompt: str,
        ruta_imagen: Path | None = None,
        sistema: str = "",
    ) -> dict[str, Any]:
        """Solicita JSON estricto al modelo y devuelve un diccionario Python."""
        sistema_json = (
            f"{sistema.strip()}\n"
            "Responde EXCLUSIVAMENTE con un objeto JSON válido, sin explicaciones ni texto adicional."
        ).strip()
        respuesta = self._invocar(prompt=prompt, sistema=sistema_json, ruta_imagen=ruta_imagen)
        return parsear_json_respuesta(respuesta)

    def _verificar_limites(self) -> None:
        if self.llamadas_realizadas >= self.config.max_llamadas:
            raise LimiteGastoExcedidoError(
                f"Se alcanzó el límite máximo de {self.config.max_llamadas} llamadas a la IA."
            )
        if self.gasto_estimado_usd >= self.config.limite_gasto_usd:
            raise LimiteGastoExcedidoError(
                f"Se alcanzó el límite de gasto configurado (${self.config.limite_gasto_usd:.2f} USD)."
            )

    def _invocar(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> str:
        self._verificar_limites()
        proveedor = self.config.proveedor

        if proveedor == "ollama":
            texto = self._llamar_ollama(prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen)
            costo = 0.0
        elif proveedor == "dashscope":
            texto, costo = self._llamar_dashscope(
                prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen
            )
        elif proveedor == "openrouter":
            texto, costo = self._llamar_openrouter(
                prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen
            )
        else:
            raise ErrorServicioIA(
                f"Proveedor de IA no soportado: {proveedor!r}. Usa 'ollama', 'dashscope' u 'openrouter'."
            )

        self.llamadas_realizadas += 1
        self.gasto_estimado_usd = round(self.gasto_estimado_usd + costo, 6)
        return texto

    def _llamar_ollama(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> str:
        modelo = self.config.ollama_modelo_vision if ruta_imagen else self.config.ollama_modelo
        mensajes: list[dict[str, Any]] = []
        if sistema:
            mensajes.append({"role": "system", "content": sistema})

        mensaje_usuario: dict[str, Any] = {"role": "user", "content": prompt}
        if ruta_imagen is not None:
            b64, _ = _codificar_imagen_base64(ruta_imagen)
            mensaje_usuario["images"] = [b64]
        mensajes.append(mensaje_usuario)

        payload = {"model": modelo, "messages": mensajes, "stream": False}
        url = f"{self.config.ollama_url}/api/chat"
        respuesta = self._transport(
            url,
            payload,
            {"Content-Type": "application/json"},
            self.config.timeout_segundos,
        )
        contenido = respuesta.get("message", {}).get("content", "")
        if not contenido:
            raise ErrorServicioIA(f"Respuesta vacía desde Ollama ({modelo}).")
        return str(contenido)

    def _llamar_dashscope(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, float]:
        if not self.config.dashscope_api_key:
            raise ErrorServicioIA(
                "Falta DASHSCOPE_API_KEY en el entorno o archivo .env para usar DashScope."
            )

        modelo = (
            self.config.dashscope_modelo_vision if ruta_imagen else self.config.dashscope_modelo
        )
        mensajes: list[dict[str, Any]] = []
        if sistema:
            mensajes.append({"role": "system", "content": sistema})

        if ruta_imagen is not None:
            b64, mime = _codificar_imagen_base64(ruta_imagen)
            contenido_usuario: Any = [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                {"type": "text", "text": prompt},
            ]
        else:
            contenido_usuario = prompt
        mensajes.append({"role": "user", "content": contenido_usuario})

        payload = {"model": modelo, "messages": mensajes}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.dashscope_api_key}",
        }
        respuesta = self._transport(
            self.config.dashscope_url,
            payload,
            headers,
            self.config.timeout_segundos,
        )

        elecciones = respuesta.get("choices", [])
        if not elecciones:
            raise ErrorServicioIA("Respuesta sin 'choices' desde DashScope.")

        contenido = elecciones[0].get("message", {}).get("content", "")
        if not contenido:
            raise ErrorServicioIA(f"Respuesta vacía desde DashScope ({modelo}).")

        costo = self._estimar_costo_dashscope(respuesta.get("usage"))
        return str(contenido), costo

    def _estimar_costo_dashscope(self, usage: dict[str, Any] | None) -> float:
        if not isinstance(usage, dict):
            return self._COSTO_FALLBACK_DASHSCOPE_USD
        prompt_tokens = float(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = float(usage.get("completion_tokens", 0) or 0)
        if prompt_tokens == 0 and completion_tokens == 0:
            return self._COSTO_FALLBACK_DASHSCOPE_USD
        return round((prompt_tokens * 0.0004 + completion_tokens * 0.0012) / 1000.0, 6)

    def _llamar_openrouter(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, float]:
        if not self.config.openrouter_api_key:
            raise ErrorServicioIA(
                "Falta OPENROUTER_API_KEY en el entorno o archivo .env para usar OpenRouter."
            )
        modelo = (
            self.config.openrouter_modelo_vision
            if ruta_imagen
            else self.config.openrouter_modelo
        )
        mensajes: list[dict[str, Any]] = []
        if sistema:
            mensajes.append({"role": "system", "content": sistema})

        if ruta_imagen is not None:
            b64, mime = _codificar_imagen_base64(ruta_imagen)
            contenido_usuario: Any = [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                {"type": "text", "text": prompt},
            ]
        else:
            contenido_usuario = prompt
        mensajes.append({"role": "user", "content": contenido_usuario})

        payload = {"model": modelo, "messages": mensajes}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.openrouter_api_key}",
            "HTTP-Referer": "https://github.com/oficina-automatica",
            "X-Title": "Oficina Automatica",
        }
        respuesta = self._transport(
            self.config.openrouter_url,
            payload,
            headers,
            self.config.timeout_segundos,
        )
        elecciones = respuesta.get("choices", [])
        if not elecciones:
            raise ErrorServicioIA("Respuesta sin 'choices' desde OpenRouter.")
        contenido = elecciones[0].get("message", {}).get("content", "")
        if not contenido:
            raise ErrorServicioIA(f"Respuesta vacía desde OpenRouter ({modelo}).")
        return str(contenido), 0.0


def crear_cliente_ia(env_path: Path | None = None) -> ClienteQwen:
    """Crea la instancia configurada de ClienteQwen lista para usarse en el pipeline."""
    return ClienteQwen(config=ConfiguracionIA.desde_entorno(env_path=env_path))
