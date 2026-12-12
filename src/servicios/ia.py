"""Única puerta de acceso a modelos de IA (Regla de oro #3).

Soporta Qwen local mediante Ollama (gratis y privado), OpenRouter y DashScope,
centralizando límites de gasto/tasa, costos por proveedor/modelo, privacidad PII,
reintentos con respaldo y telemetría operacional.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from dotenv import load_dotenv

from src.servicios.observabilidad import RegistroOperacional, obtener_logger
from src.servicios.privacidad import (
    ConfiguracionPrivacidad,
    ErrorPrivacidad,
    enmascarar_secretos,
    redactar_pii,
    validar_proveedor_privacidad,
)

_LOGGER = obtener_logger()


class LimiteGastoExcedidoError(RuntimeError):
    """Se lanza cuando se alcanza el tope configurado de llamadas, tasa o gasto USD."""


class ErrorServicioIA(RuntimeError):
    """Error de comunicación, política o formato inesperado al consultar el proveedor de IA."""


# Tarifas de referencia en USD por 1,000,000 de tokens: (entrada, salida)
TARIFAS_POR_MILLON_TOKENS: dict[tuple[str, str], tuple[float, float]] = {
    ("dashscope", "qwen-plus"): (0.40, 1.20),
    ("dashscope", "qwen-turbo"): (0.05, 0.20),
    ("dashscope", "qwen-max"): (1.60, 6.40),
    ("dashscope", "qwen-vl-plus"): (0.50, 1.50),
    ("dashscope", "qwen-vl-max"): (1.60, 6.40),
    ("openrouter", "qwen/qwen3-8b"): (0.10, 0.30),
    ("openrouter", "qwen/qwen-2.5-72b-instruct"): (0.35, 0.40),
    ("openrouter", "qwen/qwen2.5-vl-7b-instruct"): (0.20, 0.20),
    ("openrouter", "openai/gpt-4o-mini"): (0.15, 0.60),
    ("openrouter", "anthropic/claude-3.5-haiku"): (0.80, 4.00),
}

_TARIFA_FALLBACK_NUBE = (0.50, 1.50)
_COSTO_FALLBACK_NUBE_USD = 0.002


def es_modelo_gratuito(proveedor: str, modelo: str) -> bool:
    """Indica si el par proveedor/modelo opera sin costo por token ($0.00 USD)."""
    prov = (proveedor or "").strip().lower()
    mod = (modelo or "").strip().lower()
    if prov in ("ollama", "gemini"):
        # Gemini (Google AI Studio) tiene nivel gratuito; no se cobra por token.
        return True
    if prov == "openrouter" and (mod == "openrouter/free" or mod.endswith((":free", "/free"))):
        return True
    return mod.endswith(":free")


def resolver_proveedor_efectivo(
    config: "ConfiguracionIA", proveedor: str | None = None
) -> str:
    """Resuelve `auto`: usa Gemini si hay clave, luego OpenRouter, DashScope u Ollama."""
    prov = (proveedor if proveedor is not None else getattr(config, "proveedor", "")) or ""
    prov = prov.strip().lower()
    if prov != "auto":
        return prov
    if getattr(config, "gemini_api_key", ""):
        return "gemini"
    if getattr(config, "openrouter_api_key", ""):
        return "openrouter"
    if getattr(config, "dashscope_api_key", ""):
        return "dashscope"
    return "ollama"


def estimar_costo_modelo(
    proveedor: str,
    modelo: str,
    usage: dict[str, Any] | None,
) -> tuple[float, int, int]:
    """Calcula `(costo_usd, tokens_entrada, tokens_salida)` según proveedor, modelo y `usage`."""
    prov = (proveedor or "").strip().lower()
    mod = (modelo or "").strip().lower()

    prompt_tokens = 0
    completion_tokens = 0
    costo_reportado: float | None = None

    if isinstance(usage, dict):
        prompt_tokens = int(float(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0))
        completion_tokens = int(
            float(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        )
        raw_cost = usage.get("cost")
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) and raw_cost >= 0:
            costo_reportado = round(float(raw_cost), 6)

    if es_modelo_gratuito(prov, mod):
        return 0.0, prompt_tokens, completion_tokens

    if costo_reportado is not None:
        return costo_reportado, prompt_tokens, completion_tokens

    if prompt_tokens == 0 and completion_tokens == 0:
        return _COSTO_FALLBACK_NUBE_USD, 0, 0

    tarifa = TARIFAS_POR_MILLON_TOKENS.get((prov, mod), _TARIFA_FALLBACK_NUBE)
    costo = (prompt_tokens * tarifa[0] + completion_tokens * tarifa[1]) / 1_000_000.0
    return round(costo, 6), prompt_tokens, completion_tokens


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
    """Parámetros de conexión, presupuesto, límites y resiliencia para el cliente IA."""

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
    openrouter_modelo: str = "openrouter/free"
    openrouter_modelo_vision: str = "openrouter/free"
    gemini_api_key: str = ""
    gemini_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    gemini_modelo: str = "gemini-3.5-flash-lite"
    gemini_modelo_vision: str = "gemini-3.5-flash-lite"
    limite_gasto_usd: float = 1.00
    max_llamadas: int = 100
    timeout_segundos: int = 90
    max_tokens_salida: int = 1500
    max_chars_prompt: int = 24000
    rpm_max: int = 0
    reintentos: int = 2
    espera_reintento: float = 0.5
    proveedor_respaldo: str = ""
    modo_demo_habilitado: bool = True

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
            openrouter_modelo=os.getenv("OPENROUTER_MODELO", "openrouter/free").strip(),
            openrouter_modelo_vision=os.getenv(
                "OPENROUTER_MODELO_VISION", "openrouter/free"
            ).strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_url=os.getenv(
                "GEMINI_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            ).strip(),
            gemini_modelo=os.getenv("GEMINI_MODELO", "gemini-3.5-flash-lite").strip(),
            gemini_modelo_vision=os.getenv("GEMINI_MODELO_VISION", "gemini-3.5-flash-lite").strip(),
            limite_gasto_usd=float(os.getenv("IA_LIMITE_GASTO_USD", "1.00")),
            max_llamadas=int(os.getenv("IA_MAX_LLAMADAS", "100")),
            timeout_segundos=int(os.getenv("IA_TIMEOUT_SEGUNDOS", "90")),
            max_tokens_salida=int(os.getenv("IA_MAX_TOKENS_SALIDA", "1500")),
            max_chars_prompt=int(os.getenv("IA_MAX_CHARS_PROMPT", "24000")),
            rpm_max=int(os.getenv("IA_RPM_MAX", "0")),
            reintentos=max(0, int(os.getenv("IA_REINTENTOS", "2"))),
            espera_reintento=max(0.0, float(os.getenv("IA_ESPERA_REINTENTO", "0.5"))),
            proveedor_respaldo=os.getenv("IA_PROVEEDOR_RESPALDO", "").strip().lower(),
            modo_demo_habilitado=os.getenv("IA_MODO_DEMO", "true").strip().lower()
            not in ("0", "false", "no", "off"),
        )


class RegistroUsoIA:
    """Contador thread-safe de llamadas, tokens y costo USD con persistencia opcional."""

    def __init__(self, ruta_json: Path | None = None, reinicio_diario: bool = False) -> None:
        self.ruta_json = ruta_json
        self.reinicio_diario = reinicio_diario
        self._lock = threading.Lock()
        self._marcas_rpm: deque[float] = deque()
        self._datos: dict[str, Any] = self._vacio()
        if self.ruta_json is not None and self.ruta_json.is_file():
            self._cargar_sin_lock()

    @staticmethod
    def _hoy_utc() -> str:
        return datetime.now(timezone.utc).date().isoformat()

    @classmethod
    def _vacio(cls) -> dict[str, Any]:
        return {
            "fecha_ventana": cls._hoy_utc(),
            "llamadas_realizadas": 0,
            "llamadas_fallidas": 0,
            "gasto_estimado_usd": 0.0,
            "tokens_entrada": 0,
            "tokens_salida": 0,
            "por_proveedor": {},
            "modo_demo_activo": False,
            "modo_demo_motivo": "",
        }

    def _verificar_ventana_sin_lock(self) -> None:
        if self.reinicio_diario and self._datos.get("fecha_ventana") != self._hoy_utc():
            self._datos = self._vacio()
            self._marcas_rpm.clear()

    def _cargar_sin_lock(self) -> None:
        if self.ruta_json is None or not self.ruta_json.is_file():
            return
        try:
            cargado = json.loads(self.ruta_json.read_text(encoding="utf-8"))
            if isinstance(cargado, dict):
                base = self._vacio()
                for k in (
                    "fecha_ventana",
                    "llamadas_realizadas",
                    "llamadas_fallidas",
                    "gasto_estimado_usd",
                    "tokens_entrada",
                    "tokens_salida",
                    "por_proveedor",
                    "modo_demo_activo",
                    "modo_demo_motivo",
                ):
                    if k in cargado:
                        base[k] = cargado[k]
                self._datos = base
                self._verificar_ventana_sin_lock()
        except (OSError, json.JSONDecodeError):
            pass

    def _guardar_sin_lock(self) -> None:
        if self.ruta_json is None:
            return
        self.ruta_json.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta_json.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._datos, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ruta_json)

    @staticmethod
    def _modelo_config(config: ConfiguracionIA, proveedor: str, es_vision: bool = False) -> str:
        prov = (proveedor or "").strip().lower()
        if prov == "ollama":
            return str(
                getattr(config, "ollama_modelo_vision" if es_vision else "ollama_modelo", "")
            )
        if prov == "dashscope":
            return str(
                getattr(config, "dashscope_modelo_vision" if es_vision else "dashscope_modelo", "")
            )
        if prov == "openrouter":
            return str(
                getattr(
                    config, "openrouter_modelo_vision" if es_vision else "openrouter_modelo", ""
                )
            )
        if prov == "gemini":
            return str(
                getattr(config, "gemini_modelo_vision" if es_vision else "gemini_modelo", "")
            )
        return ""

    def presupuesto_permite(
        self,
        config: ConfiguracionIA,
        proveedor: str | None = None,
        es_vision: bool = False,
    ) -> bool:
        """Indica si el presupuesto USD permite usar `proveedor` (0.00 USD permite modelos gratis)."""
        with self._lock:
            self._verificar_ventana_sin_lock()
            gasto = float(self._datos["gasto_estimado_usd"])
            limite = float(getattr(config, "limite_gasto_usd", 0.0))
            if gasto < limite:
                return True
            if limite <= 0.0 and gasto <= 0.0:
                prov = resolver_proveedor_efectivo(
                    config, proveedor or getattr(config, "proveedor", "")
                )
                modelo = self._modelo_config(config, prov, es_vision=es_vision)
                return es_modelo_gratuito(prov, modelo)
            return False

    def verificar_limites(self, config: ConfiguracionIA, es_vision: bool = False) -> None:
        """Valida cuota de llamadas, presupuesto USD y tasa RPM antes de invocar al proveedor."""
        with self._lock:
            self._verificar_ventana_sin_lock()
            max_llamadas = int(getattr(config, "max_llamadas", 100))
            if self._datos["llamadas_realizadas"] >= max_llamadas:
                raise LimiteGastoExcedidoError(
                    f"Se alcanzó el límite máximo de {max_llamadas} llamadas a la IA."
                )
            gasto = float(self._datos["gasto_estimado_usd"])
            limite = float(getattr(config, "limite_gasto_usd", 0.0))
            prov = resolver_proveedor_efectivo(config)
            modelo = self._modelo_config(config, prov, es_vision=es_vision)
            permite_gratis_en_cero = (
                limite <= 0.0 and gasto <= 0.0 and es_modelo_gratuito(prov, modelo)
            )
            if gasto >= limite and not permite_gratis_en_cero:
                raise LimiteGastoExcedidoError(
                    f"Se alcanzó el límite de gasto configurado (${limite:.2f} USD)."
                )
            rpm_max = int(getattr(config, "rpm_max", 0) or 0)
            if rpm_max > 0:
                ahora = time.monotonic()
                while self._marcas_rpm and (ahora - self._marcas_rpm[0]) >= 60.0:
                    self._marcas_rpm.popleft()
                if len(self._marcas_rpm) >= rpm_max:
                    raise LimiteGastoExcedidoError(
                        f"Se alcanzó el límite de tasa ({rpm_max} llamadas/minuto)."
                    )
                self._marcas_rpm.append(ahora)

    def registrar_exito(
        self,
        proveedor: str,
        modelo: str,
        costo_usd: float,
        tokens_entrada: int,
        tokens_salida: int,
    ) -> None:
        with self._lock:
            self._verificar_ventana_sin_lock()
            self._datos["llamadas_realizadas"] += 1
            self._datos["gasto_estimado_usd"] = round(
                float(self._datos["gasto_estimado_usd"]) + max(0.0, float(costo_usd)), 6
            )
            self._datos["tokens_entrada"] += max(0, int(tokens_entrada))
            self._datos["tokens_salida"] += max(0, int(tokens_salida))

            clave = f"{proveedor}:{modelo}"
            slot = self._datos["por_proveedor"].setdefault(
                clave,
                {
                    "proveedor": proveedor,
                    "modelo": modelo,
                    "llamadas": 0,
                    "tokens_entrada": 0,
                    "tokens_salida": 0,
                    "costo_usd": 0.0,
                },
            )
            slot["llamadas"] += 1
            slot["tokens_entrada"] += max(0, int(tokens_entrada))
            slot["tokens_salida"] += max(0, int(tokens_salida))
            slot["costo_usd"] = round(float(slot["costo_usd"]) + max(0.0, float(costo_usd)), 6)
            self._guardar_sin_lock()

    def registrar_fallo(self) -> None:
        with self._lock:
            self._verificar_ventana_sin_lock()
            self._datos["llamadas_fallidas"] += 1
            self._guardar_sin_lock()

    def reiniciar(self) -> None:
        with self._lock:
            self._datos = self._vacio()
            self._marcas_rpm.clear()
            self._guardar_sin_lock()

    def resumen(self) -> dict[str, Any]:
        with self._lock:
            self._verificar_ventana_sin_lock()
            return json.loads(json.dumps(self._datos))

    def marcar_modo_demo(self, motivo: str) -> None:
        with self._lock:
            self._datos["modo_demo_activo"] = True
            self._datos["modo_demo_motivo"] = str(motivo)[:240]
            self._guardar_sin_lock()

    def estado_modo_demo(self) -> tuple[bool, str]:
        with self._lock:
            return bool(self._datos.get("modo_demo_activo", False)), str(
                self._datos.get("modo_demo_motivo", "") or ""
            )

    @property
    def llamadas_realizadas(self) -> int:
        with self._lock:
            return int(self._datos["llamadas_realizadas"])

    @llamadas_realizadas.setter
    def llamadas_realizadas(self, valor: int) -> None:
        with self._lock:
            self._datos["llamadas_realizadas"] = int(valor)
            self._guardar_sin_lock()

    @property
    def gasto_estimado_usd(self) -> float:
        with self._lock:
            return float(self._datos["gasto_estimado_usd"])

    @gasto_estimado_usd.setter
    def gasto_estimado_usd(self, valor: float) -> None:
        with self._lock:
            self._datos["gasto_estimado_usd"] = float(valor)
            self._guardar_sin_lock()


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


def _es_error_transitorio(exc: Exception) -> bool:
    texto = str(exc)
    if "free-models-per-day" in texto:
        # El cupo diario gratuito no se recupera reintentando: falla rápido y claro.
        return False
    if any(code in texto for code in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")):
        return True
    return (
        "No se pudo conectar" in texto
        or "Respuesta vacía desde" in texto
        or "Respuesta truncada desde" in texto
        or isinstance(exc, TimeoutError)
    )


def _es_fallo_recuperable_para_demo(exc: Exception) -> bool:
    """Distingue indisponibilidad/cuota del proveedor de errores de configuración local."""
    texto = str(exc).lower()
    if "falta " in texto or "api_key" in texto or "proveedor de ia no soportado" in texto:
        return False
    return any(
        marca in texto
        for marca in (
            "http 429",
            "quota",
            "cuota",
            "rate limit",
            "resource exhausted",
            "free-models-per-day",
            "no se pudo conectar",
            "timeout",
            "http 500",
            "http 502",
            "http 503",
            "http 504",
            "respuesta vacía",
            "respuesta truncada",
        )
    )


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
        detalle = enmascarar_secretos(exc.read().decode("utf-8", errors="replace"))
        if exc.code == 429 and "free-models-per-day" in detalle:
            detalle += (
                " | Se agotó el cupo diario gratuito de OpenRouter (~50 solicitudes). "
                "Se restablece a las 00:00 UTC; o agrega crédito para subir el límite."
            )
        raise ErrorServicioIA(f"Error HTTP {exc.code} desde {url}: {detalle}") from exc
    except urllib.error.URLError as exc:
        raise ErrorServicioIA(f"No se pudo conectar con {url}: {enmascarar_secretos(str(exc.reason))}") from exc


TransportHTTP = Callable[[str, dict[str, Any], dict[str, str], int], dict[str, Any]]


class ClienteQwen:
    """Cliente único hacia proveedores IA con control de gasto, límites, privacidad y observabilidad."""

    _COSTO_FALLBACK_DASHSCOPE_USD = _COSTO_FALLBACK_NUBE_USD

    def __init__(
        self,
        config: ConfiguracionIA | None = None,
        transport: TransportHTTP | None = None,
        privacidad: ConfiguracionPrivacidad | None = None,
        uso: RegistroUsoIA | None = None,
        observador: RegistroOperacional | None = None,
    ) -> None:
        self.config = config or ConfiguracionIA.desde_entorno()
        self._transport = transport or _post_json_http
        self.privacidad = privacidad or ConfiguracionPrivacidad()
        self._uso = uso or RegistroUsoIA()
        self.observador = observador
        self.modo_demo_activo = False
        self.modo_demo_motivo = ""

    @property
    def llamadas_realizadas(self) -> int:
        return self._uso.llamadas_realizadas

    @llamadas_realizadas.setter
    def llamadas_realizadas(self, valor: int) -> None:
        self._uso.llamadas_realizadas = valor

    @property
    def gasto_estimado_usd(self) -> float:
        return self._uso.gasto_estimado_usd

    @gasto_estimado_usd.setter
    def gasto_estimado_usd(self, valor: float) -> None:
        self._uso.gasto_estimado_usd = valor

    @property
    def tokens_entrada(self) -> int:
        return int(self._uso.resumen().get("tokens_entrada", 0))

    @property
    def tokens_salida(self) -> int:
        return int(self._uso.resumen().get("tokens_salida", 0))

    def resumen_uso(self) -> dict[str, Any]:
        return self._uso.resumen()

    def estado_demo(self) -> dict[str, Any]:
        """Estado público del fallback para mostrarlo claramente en la interfaz."""
        activo, motivo = self._uso.estado_modo_demo()
        habilitado = bool(getattr(self.config, "modo_demo_habilitado", True))
        return {
            "habilitado": habilitado,
            "activo": bool(habilitado and (self.modo_demo_activo or activo)),
            "motivo": self.modo_demo_motivo or motivo,
        }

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

    def _verificar_limites(self, es_vision: bool = False) -> None:
        self._uso.verificar_limites(self.config, es_vision=es_vision)

    def _activar_modo_demo(self, motivo: Exception | str) -> None:
        self.modo_demo_activo = True
        self.modo_demo_motivo = str(motivo)[:240]
        self._uso.marcar_modo_demo(self.modo_demo_motivo)
        _LOGGER.warning(
            "Modo demo IA activado; se usarán respuestas preparadas",
            extra={"datos": {"motivo": self.modo_demo_motivo}},
        )

    @staticmethod
    def _respuesta_demo(prompt: str, ruta_imagen: Path | None) -> str:
        """Respuestas deterministas suficientes para mantener el flujo operativo sin proveedor."""
        texto = (prompt or "").lower()
        if "clasifica el siguiente archivo" in texto:
            nombre = texto
            if any(x in nombre for x in ("factura", "rfc", "subtotal", "iva", "total")):
                categoria, confianza, razon = "factura", 0.82, "Patrón demo: documento con datos fiscales o importes."
            elif "ticket" in nombre or ruta_imagen is not None:
                categoria, confianza, razon = "ticket", 0.72, "Patrón demo: comprobante breve o imagen."
            elif any(x in nombre for x in ("apuntes", "documento", "manual", "resumen")):
                categoria, confianza, razon = "documento", 0.78, "Patrón demo: texto documental."
            else:
                categoria, confianza, razon = "revisar", 0.35, "El modo demo no pudo determinar la categoría con seguridad."
            return json.dumps({"categoria": categoria, "confianza": confianza, "razon": razon}, ensure_ascii=False)

        if "extrae los datos contables" in texto or "extraer los datos contables" in texto:
            return json.dumps(
                {
                    "fecha": "2026-01-01",
                    "proveedor": "Proveedor detectado (modo demo)",
                    "subtotal": 100.0,
                    "impuestos": 16.0,
                    "total": 116.0,
                },
                ensure_ascii=False,
            )

        if "genera material de estudio" in texto:
            return json.dumps(
                {
                    "titulo": "Resumen generado en modo demo",
                    "resumen": [
                        f"Idea clave {i}: contenido procesado con una respuesta preparada." for i in range(1, 11)
                    ],
                    "preguntas": [
                        {"pregunta": f"¿Cuál es la idea clave {i}?", "respuesta": "Consulta el contenido original para validarla."}
                        for i in range(1, 6)
                    ],
                },
                ensure_ascii=False,
            )

        if "asistente de oficina automática" in texto:
            return json.dumps(
                {
                    "respuesta": "Estoy trabajando en modo demo porque el proveedor de IA no está disponible. Puedo consultar el estado local y dejar acciones para revisión, pero valida cualquier dato antes de aprobarlo.",
                    "razonamiento": "Respuesta preparada de continuidad operativa; no se realizó una inferencia externa.",
                    "acciones_propuestas": [],
                    "resultado_enfocado": {"vista": "panel", "indice": None, "nombre": None},
                },
                ensure_ascii=False,
            )

        return json.dumps(
            {"respuesta": "La IA está temporalmente en modo demo. El flujo local sigue disponible; revisa y confirma manualmente los resultados."},
            ensure_ascii=False,
        )

    def _modelo_para_proveedor(self, proveedor: str, es_vision: bool) -> str:
        if proveedor == "ollama":
            return self.config.ollama_modelo_vision if es_vision else self.config.ollama_modelo
        if proveedor == "dashscope":
            return self.config.dashscope_modelo_vision if es_vision else self.config.dashscope_modelo
        if proveedor == "openrouter":
            return self.config.openrouter_modelo_vision if es_vision else self.config.openrouter_modelo
        if proveedor == "gemini":
            return self.config.gemini_modelo_vision if es_vision else self.config.gemini_modelo
        return "desconocido"

    def _proveedor_efectivo(
        self, proveedor: str, config: ConfiguracionIA | None = None
    ) -> str:
        return resolver_proveedor_efectivo(config or self.config, proveedor)

    def _preparar_prompt_privacidad(
        self,
        proveedor: str,
        prompt: str,
        sistema: str,
    ) -> tuple[str, str, dict[str, int]]:
        es_nube = proveedor in ("dashscope", "openrouter", "gemini")
        debe_redactar = (
            self.privacidad.redactar_pii_nube if es_nube else self.privacidad.redactar_pii_local
        )
        if not debe_redactar:
            return prompt, sistema, {}

        prompt_limpio, conteos_p = redactar_pii(prompt)
        sistema_limpio, conteos_s = redactar_pii(sistema)
        conteos = dict(conteos_p)
        for k, v in conteos_s.items():
            conteos[k] = conteos.get(k, 0) + v
        return prompt_limpio, sistema_limpio, conteos

    def _ejecutar_proveedor_con_reintentos(
        self,
        proveedor: str,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, float, int, int, str]:
        modelo = self._modelo_para_proveedor(proveedor, ruta_imagen is not None)
        intentos_max = max(0, int(self.config.reintentos))
        ultimo_error: Exception | None = None

        for intento in range(intentos_max + 1):
            try:
                if proveedor == "ollama":
                    texto, tin, tout = self._llamar_ollama(
                        prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen
                    )
                    return texto, 0.0, tin, tout, modelo
                if proveedor == "dashscope":
                    texto, costo, tin, tout = self._llamar_dashscope(
                        prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen
                    )
                    return texto, costo, tin, tout, modelo
                if proveedor == "openrouter":
                    texto, costo, tin, tout = self._llamar_openrouter(
                        prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen
                    )
                    return texto, costo, tin, tout, modelo
                if proveedor == "gemini":
                    texto, costo, tin, tout = self._llamar_gemini(
                        prompt=prompt, sistema=sistema, ruta_imagen=ruta_imagen
                    )
                    return texto, costo, tin, tout, modelo
                raise ErrorServicioIA(
                    f"Proveedor de IA no soportado: {proveedor!r}. "
                    "Usa 'auto', 'ollama', 'dashscope', 'openrouter' o 'gemini'."
                )
            except ErrorServicioIA as exc:
                ultimo_error = exc
                if intento < intentos_max and _es_error_transitorio(exc):
                    if self.config.espera_reintento > 0:
                        time.sleep(self.config.espera_reintento * (2**intento))
                    continue
                raise

        raise ErrorServicioIA(str(ultimo_error or "Error desconocido en proveedor IA."))

    def _invocar(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> str:
        if self.config.max_chars_prompt > 0 and len(prompt) > self.config.max_chars_prompt:
            raise ErrorServicioIA(
                f"El prompt ({len(prompt)} chars) excede el límite configurado de "
                f"{self.config.max_chars_prompt} caracteres."
            )

        demo_activo, demo_motivo = self._uso.estado_modo_demo()
        if getattr(self.config, "modo_demo_habilitado", True) and demo_activo:
            self.modo_demo_activo = True
            self.modo_demo_motivo = demo_motivo
            return self._respuesta_demo(prompt, ruta_imagen)

        proveedor = self._proveedor_efectivo(self.config.proveedor)
        modelo = self._modelo_para_proveedor(proveedor, ruta_imagen is not None)

        try:
            validar_proveedor_privacidad(proveedor, self.privacidad)
        except ErrorPrivacidad as exc:
            if self.observador is not None:
                self.observador.registrar_ia(proveedor, modelo, "bloqueada")
                self.observador.registrar_auditoria(
                    "ia.bloqueada_privacidad",
                    detalle={"proveedor": proveedor, "motivo": str(exc)},
                )
            raise ErrorServicioIA(str(exc)) from exc

        try:
            self._verificar_limites(es_vision=ruta_imagen is not None)
        except LimiteGastoExcedidoError:
            if self.observador is not None:
                self.observador.registrar_ia(proveedor, modelo, "bloqueada")
                self.observador.registrar_auditoria(
                    "ia.limite_excedido",
                    detalle={"proveedor": proveedor, "modelo": modelo},
                )
            raise

        inicio = time.perf_counter()
        prompt_seguro, sistema_seguro, redacciones = self._preparar_prompt_privacidad(
            proveedor, prompt, sistema
        )

        proveedores_a_intentar = [proveedor]
        respaldo = self._proveedor_efectivo((self.config.proveedor_respaldo or "").strip().lower())
        if respaldo and respaldo != proveedor:
            try:
                validar_proveedor_privacidad(respaldo, self.privacidad)
                if self._uso.presupuesto_permite(
                    self.config, proveedor=respaldo, es_vision=ruta_imagen is not None
                ):
                    proveedores_a_intentar.append(respaldo)
            except ErrorPrivacidad:
                pass

        ultimo_error: Exception | None = None
        for idx, prov_actual in enumerate(proveedores_a_intentar):
            if idx > 0:
                prompt_seguro, sistema_seguro, redacciones = self._preparar_prompt_privacidad(
                    prov_actual, prompt, sistema
                )
                modelo = self._modelo_para_proveedor(prov_actual, ruta_imagen is not None)
                _LOGGER.warning(
                    "Activando proveedor de respaldo IA",
                    extra={"datos": {"origen": proveedor, "respaldo": prov_actual}},
                )
            try:
                texto, costo, tin, tout, modelo_usado = self._ejecutar_proveedor_con_reintentos(
                    proveedor=prov_actual,
                    prompt=prompt_seguro,
                    sistema=sistema_seguro,
                    ruta_imagen=ruta_imagen,
                )
                duracion_ms = (time.perf_counter() - inicio) * 1000.0
                self._uso.registrar_exito(
                    proveedor=prov_actual,
                    modelo=modelo_usado,
                    costo_usd=costo,
                    tokens_entrada=tin,
                    tokens_salida=tout,
                )
                if self.observador is not None:
                    self.observador.registrar_ia(
                        proveedor=prov_actual,
                        modelo=modelo_usado,
                        estado="ok",
                        tokens_entrada=tin,
                        tokens_salida=tout,
                        costo_usd=costo,
                        duracion_ms=duracion_ms,
                        redacciones_pii=redacciones,
                    )
                _LOGGER.info(
                    "Llamada IA completada",
                    extra={
                        "datos": {
                            "proveedor": prov_actual,
                            "modelo": modelo_usado,
                            "tokens_entrada": tin,
                            "tokens_salida": tout,
                            "costo_usd": costo,
                            "duracion_ms": round(duracion_ms, 2),
                            "redacciones_pii": redacciones,
                        }
                    },
                )
                return texto
            except ErrorServicioIA as exc:
                ultimo_error = exc
                if idx + 1 < len(proveedores_a_intentar) and _es_error_transitorio(exc):
                    continue
                duracion_ms = (time.perf_counter() - inicio) * 1000.0
                self._uso.registrar_fallo()
                if self.observador is not None:
                    self.observador.registrar_ia(
                        proveedor=prov_actual,
                        modelo=modelo,
                        estado="error",
                        duracion_ms=duracion_ms,
                        redacciones_pii=redacciones,
                    )
                _LOGGER.error(
                    f"Fallo en proveedor IA ({prov_actual}): {enmascarar_secretos(str(exc))}",
                    extra={"datos": {"proveedor": prov_actual, "modelo": modelo}},
                )
                if getattr(self.config, "modo_demo_habilitado", True) and _es_fallo_recuperable_para_demo(exc):
                    self._activar_modo_demo(exc)
                    return self._respuesta_demo(prompt, ruta_imagen)
                raise

        raise ErrorServicioIA(str(ultimo_error or "Fallo inesperado en proveedor IA."))

    def _llamar_ollama(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, int, int]:
        modelo = self.config.ollama_modelo_vision if ruta_imagen else self.config.ollama_modelo
        mensajes: list[dict[str, Any]] = []
        if sistema:
            mensajes.append({"role": "system", "content": sistema})

        mensaje_usuario: dict[str, Any] = {"role": "user", "content": prompt}
        if ruta_imagen is not None:
            b64, _ = _codificar_imagen_base64(ruta_imagen)
            mensaje_usuario["images"] = [b64]
        mensajes.append(mensaje_usuario)

        payload: dict[str, Any] = {"model": modelo, "messages": mensajes, "stream": False}
        if self.config.max_tokens_salida > 0:
            payload["options"] = {"num_predict": self.config.max_tokens_salida}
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
        tin = int(respuesta.get("prompt_eval_count", 0) or 0)
        tout = int(respuesta.get("eval_count", 0) or 0)
        return str(contenido), tin, tout

    def _llamar_dashscope(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, float, int, int]:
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

        payload: dict[str, Any] = {"model": modelo, "messages": mensajes}
        if self.config.max_tokens_salida > 0:
            payload["max_tokens"] = self.config.max_tokens_salida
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

        costo, tin, tout = estimar_costo_modelo("dashscope", modelo, respuesta.get("usage"))
        return str(contenido), costo, tin, tout

    def _estimar_costo_dashscope(self, usage: dict[str, Any] | None) -> float:
        costo, _, _ = estimar_costo_modelo("dashscope", self.config.dashscope_modelo, usage)
        return costo

    def _llamar_openrouter(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, float, int, int]:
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

        payload: dict[str, Any] = {"model": modelo, "messages": mensajes}
        gratuito = es_modelo_gratuito("openrouter", modelo)
        if self.config.max_tokens_salida > 0:
            # Los modelos gratuitos suelen razonar antes de responder y agotan max_tokens sin JSON.
            payload["max_tokens"] = (
                max(self.config.max_tokens_salida, 3200)
                if gratuito
                else self.config.max_tokens_salida
            )
        if gratuito:
            # Desactiva el razonamiento interno: los modelos gratuitos lo gastan en `reasoning` y
            # truncan el `content` (finish_reason=length), rompiendo la extracción JSON.
            payload["reasoning"] = {"enabled": False}
        if self.privacidad.openrouter_zero_retention:
            payload["provider"] = {"data_collection": "deny"}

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
        eleccion = elecciones[0]
        if str(eleccion.get("finish_reason") or "").lower() == "length":
            raise ErrorServicioIA(
                f"Respuesta truncada desde OpenRouter ({modelo}): se agotó max_tokens."
            )
        contenido = str(eleccion.get("message", {}).get("content") or "").strip()
        if not contenido:
            raise ErrorServicioIA(f"Respuesta vacía desde OpenRouter ({modelo}).")
        costo, tin, tout = estimar_costo_modelo("openrouter", modelo, respuesta.get("usage"))
        return contenido, costo, tin, tout

    def _llamar_gemini(
        self,
        prompt: str,
        sistema: str,
        ruta_imagen: Path | None,
    ) -> tuple[str, float, int, int]:
        if not self.config.gemini_api_key:
            raise ErrorServicioIA(
                "Falta GEMINI_API_KEY en el entorno o archivo .env para usar Gemini."
            )

        modelo = self.config.gemini_modelo_vision if ruta_imagen else self.config.gemini_modelo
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

        payload: dict[str, Any] = {"model": modelo, "messages": mensajes}
        if self.config.max_tokens_salida > 0:
            payload["max_tokens"] = self.config.max_tokens_salida
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.gemini_api_key}",
        }
        respuesta = self._transport(
            self.config.gemini_url,
            payload,
            headers,
            self.config.timeout_segundos,
        )

        elecciones = respuesta.get("choices", [])
        if not elecciones:
            raise ErrorServicioIA("Respuesta sin 'choices' desde Gemini.")
        eleccion = elecciones[0]
        if str(eleccion.get("finish_reason") or "").lower() == "length":
            raise ErrorServicioIA(
                f"Respuesta truncada desde Gemini ({modelo}): se agotó max_tokens."
            )
        contenido = str(eleccion.get("message", {}).get("content") or "").strip()
        if not contenido:
            raise ErrorServicioIA(f"Respuesta vacía desde Gemini ({modelo}).")

        costo, tin, tout = estimar_costo_modelo("gemini", modelo, respuesta.get("usage"))
        return contenido, costo, tin, tout


def crear_cliente_ia(
    env_path: Path | None = None,
    privacidad: ConfiguracionPrivacidad | None = None,
    uso: RegistroUsoIA | None = None,
    observador: RegistroOperacional | None = None,
) -> ClienteQwen:
    """Crea la instancia configurada de ClienteQwen lista para usarse en el pipeline."""
    return ClienteQwen(
        config=ConfiguracionIA.desde_entorno(env_path=env_path),
        privacidad=privacidad,
        uso=uso,
        observador=observador,
    )
