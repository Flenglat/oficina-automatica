"""Despacho HTTP genérico para eventos de comprobantes."""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from dotenv import load_dotenv

from src.core.modelos import DecisionComprobante, Factura


class ErrorWebhook(RuntimeError):
    """Fallo al validar o entregar un webhook."""


def validar_url_webhook(url: str) -> tuple[bool, str]:
    if not url:
        return True, ""
    try:
        partes = urllib.parse.urlparse(url)
        if partes.scheme.lower() not in ("http", "https"):
            return False, "La URL debe usar http:// o https://."
        if not partes.netloc or not partes.hostname:
            return False, "La URL debe incluir un host válido."
        return True, ""
    except ValueError as exc:
        return False, f"URL inválida: {exc}"


@dataclass
class ConfiguracionWebhooks:
    webhook_facturas_url: str = ""
    webhook_tickets_url: str = ""
    webhook_revisar_url: str = ""
    webhook_token: str = ""
    webhook_incluir_archivo: bool = True
    webhook_max_mb: float = 5.0
    webhook_timeout_segundos: int = 20
    webhook_reintentos: int = 2
    webhook_reconfirmar_ia: bool = False

    @classmethod
    def desde_entorno(cls, env_path: Path | None = None, config_json_path: Path | None = None) -> ConfiguracionWebhooks:
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        elif env_path is None:
            load_dotenv(override=False)
        nombres = {"webhook_facturas_url":"WEBHOOK_FACTURAS_URL", "webhook_tickets_url":"WEBHOOK_TICKETS_URL", "webhook_revisar_url":"WEBHOOK_REVISAR_URL", "webhook_token":"WEBHOOK_TOKEN", "webhook_incluir_archivo":"WEBHOOK_INCLUIR_ARCHIVO", "webhook_max_mb":"WEBHOOK_MAX_MB", "webhook_timeout_segundos":"WEBHOOK_TIMEOUT_SEGUNDOS", "webhook_reintentos":"WEBHOOK_REINTENTOS", "webhook_reconfirmar_ia":"WEBHOOK_RECONFIRMAR_IA"}
        valores: dict[str, Any] = {}
        for campo, variable in nombres.items():
            raw = os.getenv(variable)
            if raw is None: continue
            if campo in ("webhook_incluir_archivo", "webhook_reconfirmar_ia"):
                valores[campo] = raw.strip().lower() in ("1", "true", "yes", "si", "sí", "on")
            elif campo in ("webhook_max_mb",): valores[campo] = float(raw)
            elif campo in ("webhook_timeout_segundos", "webhook_reintentos"): valores[campo] = int(raw)
            else: valores[campo] = raw.strip()
        if config_json_path is not None and config_json_path.is_file():
            try:
                override = json.loads(config_json_path.read_text(encoding="utf-8"))
                if isinstance(override, dict):
                    for key in nombres:
                        if key in override: valores[key] = override[key]
            except (json.JSONDecodeError, OSError): pass
        return cls(**valores)

    def url_para_tipo(self, tipo: str) -> str:
        return {"factura":self.webhook_facturas_url, "facturas":self.webhook_facturas_url, "ticket":self.webhook_tickets_url, "tickets":self.webhook_tickets_url, "revisar":self.webhook_revisar_url}.get(tipo, "")

    def esta_configurado(self, tipo: str | None = None) -> bool:
        return any((self.webhook_facturas_url.strip(), self.webhook_tickets_url.strip(), self.webhook_revisar_url.strip())) if tipo is None else bool(self.url_para_tipo(tipo).strip())

    def resumen_seguro(self) -> dict[str, Any]:
        return {"token_configurado":bool(self.webhook_token), "activo":self.esta_configurado(), "facturas_configurado":self.esta_configurado("factura"), "tickets_configurado":self.esta_configurado("ticket"), "revisar_configurado":self.esta_configurado("revisar"), "webhook_facturas_url":self.webhook_facturas_url, "webhook_tickets_url":self.webhook_tickets_url, "webhook_revisar_url":self.webhook_revisar_url, "webhook_incluir_archivo":self.webhook_incluir_archivo, "webhook_max_mb":self.webhook_max_mb, "webhook_reconfirmar_ia":self.webhook_reconfirmar_ia}

    def guardar_en_json(self, ruta_json: Path) -> None:
        ruta_json.parent.mkdir(parents=True, exist_ok=True)
        ruta_json.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")


def construir_payload_comprobante(tipo: str, ruta_archivo: Path, factura: Factura | None = None, decision: DecisionComprobante | None = None, incluir_archivo: bool = True, max_mb: float = 5.0, hash_archivo: str = "") -> dict[str, Any]:
    tam = ruta_archivo.stat().st_size if ruta_archivo.is_file() else 0
    limite = max_mb * 1024 * 1024
    archivo: dict[str, Any] = {"nombre":ruta_archivo.name, "extension":ruta_archivo.suffix, "mime_type":mimetypes.guess_type(str(ruta_archivo))[0] or "application/octet-stream", "tamano_bytes":tam, "sha256":hash_archivo, "incluido":False}
    if incluir_archivo and tam <= limite:
        archivo["incluido"] = True
        archivo["contenido_base64"] = base64.b64encode(ruta_archivo.read_bytes()).decode("ascii")
    else:
        archivo["motivo_omision"] = "La inclusión del archivo está desactivada." if not incluir_archivo else f"El archivo excede el límite de {max_mb} MB."
    comp = None if factura is None else {k:getattr(factura,k) for k in ("fecha","proveedor","subtotal","impuestos","total","categoria","archivo_origen")}
    return {"evento":"comprobante.clasificado", "tipo":tipo, "timestamp_utc":datetime.now(timezone.utc).isoformat(), "decision":asdict(decision) if decision else None, "comprobante":comp, "archivo":archivo}


@runtime_checkable
class ClienteWebhooks(Protocol):
    config: ConfiguracionWebhooks
    def esta_configurado(self, tipo: str | None = None) -> bool: ...
    def url_para_tipo(self, tipo: str) -> str: ...
    def enviar_comprobante(self, tipo: str, ruta_archivo: Path, factura: Factura | None = None, decision: DecisionComprobante | None = None, hash_archivo: str = "") -> dict[str, Any]: ...
    def probar_webhook(self, tipo: str, url_override: str | None = None) -> dict[str, Any]: ...


TransportWebhook = Callable[[str, dict[str, Any], dict[str, str], int], tuple[int, str]]


def _transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp: return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc: return exc.code, exc.read().decode("utf-8", errors="replace")


class DespachadorWebhooks:
    def __init__(self, config: ConfiguracionWebhooks | None = None, transport: TransportWebhook | None = None, espera_reintento: float = 0.25):
        self.config = config or ConfiguracionWebhooks.desde_entorno()
        self._transport = transport or _transport
        self.espera_reintento = espera_reintento

    def _post_json_webhook(self, url: str, payload: dict[str, Any]) -> tuple[int, str]:
        ok, motivo = validar_url_webhook(url)
        if not ok: raise ErrorWebhook(motivo)
        headers = {"Content-Type":"application/json", "User-Agent":"Oficina-Automatica/1.0"}
        if self.config.webhook_token:
            headers.update({"Authorization":f"Bearer {self.config.webhook_token}", "X-Webhook-Token":self.config.webhook_token})
        intentos = max(0, int(self.config.webhook_reintentos))
        for intento in range(intentos + 1):
            try:
                status, body = self._transport(url, payload, headers, self.config.webhook_timeout_segundos)
                if 200 <= status < 300: return status, body
                if status < 500 or intento >= intentos: raise ErrorWebhook(f"HTTP {status}: {body[:200]}")
            except ErrorWebhook: raise
            except Exception as exc:
                if intento >= intentos: raise ErrorWebhook(f"Error de red al enviar webhook: {exc}") from exc
            time.sleep(self.espera_reintento)
        raise ErrorWebhook("No se pudo enviar el webhook.")

    def url_para_tipo(self, tipo: str) -> str: return self.config.url_para_tipo(tipo)
    def esta_configurado(self, tipo: str | None = None) -> bool: return self.config.esta_configurado(tipo)

    def enviar_comprobante(self, tipo: str, ruta_archivo: Path, factura: Factura | None = None, decision: DecisionComprobante | None = None, hash_archivo: str = "") -> dict[str, Any]:
        url = self.url_para_tipo(tipo)
        if not url.strip(): return {"enviado":False,"url":"","status":0,"respuesta":""}
        payload = construir_payload_comprobante(tipo, ruta_archivo, factura, decision, self.config.webhook_incluir_archivo, self.config.webhook_max_mb, hash_archivo)
        status, body = self._post_json_webhook(url, payload)
        return {"enviado":True,"url":url,"status":status,"respuesta":body[:200]}

    def probar_webhook(self, tipo: str, url_override: str | None = None) -> dict[str, Any]:
        url = url_override if url_override is not None else self.url_para_tipo(tipo)
        ok, motivo = validar_url_webhook(url)
        if not ok or not url: raise ErrorWebhook(motivo or "No hay URL configurada.")
        payload = {"evento":"oficina.prueba","tipo":tipo,"mensaje":"Prueba de conexión desde Oficina Automática","timestamp_utc":datetime.now(timezone.utc).isoformat()}
        status, body = self._post_json_webhook(url, payload)
        return {"enviado":True,"tipo":tipo,"url":url,"status":status,"respuesta":body[:200]}


def crear_cliente_webhooks(env_path: Path | None = None, config_json_path: Path | None = None) -> DespachadorWebhooks:
    return DespachadorWebhooks(ConfiguracionWebhooks.desde_entorno(env_path, config_json_path))
