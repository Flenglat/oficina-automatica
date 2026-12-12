"""Despacho HTTP robusto e integraciones externas para eventos de Oficina Automática."""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from dotenv import load_dotenv

from src.core.modelos import DecisionComprobante, Factura
from src.servicios.observabilidad import RegistroOperacional, obtener_logger, trace_id_actual
from src.servicios.persistencia import escribir_texto_atomico
from src.servicios.privacidad import enmascarar_secretos, redactar_pii

_LOGGER = obtener_logger()

TIPOS_DESTINO_EXTERNO = (
    "webhook",
    "make",
    "n8n",
    "pipedream",
    "slack",
    "discord",
    "google_sheets",
    "notion",
)

EVENTOS_DESTINO_VALIDOS = ("factura", "ticket", "documento", "revisar", "error", "*")

_MAPA_EVENTOS = {
    "factura": "factura",
    "facturas": "factura",
    "ticket": "ticket",
    "tickets": "ticket",
    "documento": "documento",
    "documentos": "documento",
    "resumen": "documento",
    "resumenes": "documento",
    "revisar": "revisar",
    "error": "error",
    "*": "*",
    "todos": "*",
}

_ESTADOS_REINTENTABLES = {408, 425, 429}
_MAX_HISTORIAL = 100
_MAX_COLA_PENDIENTES = 200


class ErrorWebhook(RuntimeError):
    """Fallo al validar o entregar un webhook."""


def normalizar_tipo_evento(tipo: str) -> str:
    """Normaliza nombres de tipo/categoría a un evento canónico."""
    clave = str(tipo or "").strip().lower()
    return _MAPA_EVENTOS.get(clave, clave)


def _es_ip_prohibida(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validar_url_webhook(url: str, permitir_redes_privadas: bool = False) -> tuple[bool, str]:
    """Valida sintaxis HTTP(S) y bloquea destinos locales/privados (SSRF) salvo autorización."""
    if not url:
        return True, ""
    if any(ord(c) < 32 or c.isspace() for c in url):
        return False, "La URL no debe contener espacios ni caracteres de control."
    try:
        partes = urllib.parse.urlparse(url)
        if partes.scheme.lower() not in ("http", "https"):
            return False, "La URL debe usar http:// o https://."
        if not partes.netloc or not partes.hostname:
            return False, "La URL debe incluir un host válido."
        _ = partes.port
        if not permitir_redes_privadas:
            host = partes.hostname.strip().lower().rstrip(".")
            if host in ("localhost", "0.0.0.0", "metadata.google.internal") or host.endswith(
                (".local", ".internal", ".localhost")
            ):
                return False, "Host local o interno bloqueado por protección SSRF."
            try:
                ip_obj = ipaddress.ip_address(host)
                if _es_ip_prohibida(ip_obj):
                    return False, "Dirección IP privada o de metadatos bloqueada por protección SSRF."
            except ValueError:
                pass
        return True, ""
    except ValueError as exc:
        return False, f"URL inválida: {exc}"


def enmascarar_url(url: str) -> str:
    """Oculta credenciales o query tokens sensibles al mostrar URLs en historial."""
    if not url:
        return ""
    try:
        partes = urllib.parse.urlparse(url)
        host = partes.hostname or ""
        if partes.port:
            host = f"{host}:{partes.port}"
        ruta = partes.path or ""
        if len(ruta) > 64:
            ruta = ruta[:36] + "…" + ruta[-16:]
        return f"{partes.scheme}://{host}{ruta}"
    except ValueError:
        return url[:64]


def sanitizar_headers_extra(headers: dict[str, Any] | None) -> dict[str, str]:
    """Valida y limpia cabeceras HTTP personalizadas contra inyección CRLF."""
    if not isinstance(headers, dict):
        return {}
    limpios: dict[str, str] = {}
    for k, v in headers.items():
        cruda_clave = str(k or "")
        crudo_valor = str(v or "")
        if any(c in cruda_clave for c in ("\r", "\n", ":")) or any(c in crudo_valor for c in ("\r", "\n")):
            raise ValueError(f"Cabecera HTTP inválida: {cruda_clave.strip()!r}")
        clave = cruda_clave.strip()
        valor = crudo_valor.strip()
        if not clave:
            continue
        limpios[clave] = valor
    return limpios


def firmar_payload_hmac(cuerpo_bytes: bytes, secreto: str) -> str:
    """Genera firma HMAC-SHA256 estilo `sha256=<hex>` sobre el cuerpo JSON exacto."""
    digest = hmac.new(secreto.encode("utf-8"), cuerpo_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@dataclass
class DestinoExterno:
    """Representa un destino externo configurado (Make, n8n, Slack, Discord, Sheets, etc.)."""

    id: str
    nombre: str
    tipo: str = "webhook"
    url: str = ""
    activo: bool = True
    eventos: list[str] = field(default_factory=lambda: ["factura", "ticket", "revisar"])
    token: str = ""
    auth_header: str = ""
    secreto_hmac: str = ""
    incluir_archivo: bool | None = None
    headers_extra: dict[str, str] = field(default_factory=dict)
    timeout_segundos: int | None = None
    reintentos: int | None = None

    def __post_init__(self) -> None:
        self.id = str(self.id or "").strip() or f"dest_{uuid.uuid4().hex[:8]}"
        self.nombre = str(self.nombre or "").strip() or "Destino externo"
        tipo_norm = str(self.tipo or "webhook").strip().lower()
        self.tipo = tipo_norm if tipo_norm in TIPOS_DESTINO_EXTERNO else "webhook"
        self.url = str(self.url or "").strip()
        self.activo = bool(self.activo)
        eventos_norm: list[str] = []
        for ev in self.eventos or []:
            canon = normalizar_tipo_evento(str(ev))
            if canon in EVENTOS_DESTINO_VALIDOS and canon not in eventos_norm:
                eventos_norm.append(canon)
        self.eventos = eventos_norm or ["factura", "ticket", "revisar"]
        self.token = str(self.token or "").strip()
        self.auth_header = str(self.auth_header or "").strip()
        self.secreto_hmac = str(self.secreto_hmac or "").strip()
        self.headers_extra = sanitizar_headers_extra(self.headers_extra)

    def acepta_evento(self, tipo: str) -> bool:
        if not self.activo or not self.url.strip():
            return False
        canon = normalizar_tipo_evento(tipo)
        return "*" in self.eventos or canon in self.eventos

    @classmethod
    def desde_dict(cls, raw: dict[str, Any]) -> DestinoExterno:
        eventos_raw = raw.get("eventos", ["factura", "ticket", "revisar"])
        if isinstance(eventos_raw, str):
            eventos = [x.strip() for x in eventos_raw.split(",") if x.strip()]
        elif isinstance(eventos_raw, list):
            eventos = [str(x).strip() for x in eventos_raw if str(x).strip()]
        else:
            eventos = ["factura", "ticket", "revisar"]
        incluir_raw = raw.get("incluir_archivo")
        incluir = None if incluir_raw is None else bool(incluir_raw)
        timeout_raw = raw.get("timeout_segundos")
        timeout = int(timeout_raw) if timeout_raw not in (None, "") else None
        reintentos_raw = raw.get("reintentos")
        reintentos = int(reintentos_raw) if reintentos_raw not in (None, "") else None
        return cls(
            id=str(raw.get("id") or f"dest_{uuid.uuid4().hex[:8]}"),
            nombre=str(raw.get("nombre") or "Destino externo"),
            tipo=str(raw.get("tipo") or "webhook"),
            url=str(raw.get("url") or ""),
            activo=bool(raw.get("activo", True)),
            eventos=eventos,
            token=str(raw.get("token") or ""),
            auth_header=str(raw.get("auth_header") or ""),
            secreto_hmac=str(raw.get("secreto_hmac") or ""),
            incluir_archivo=incluir,
            headers_extra=sanitizar_headers_extra(raw.get("headers_extra")),
            timeout_segundos=timeout,
            reintentos=reintentos,
        )

    def resumen_seguro(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "nombre": self.nombre,
            "tipo": self.tipo,
            "url": self.url,
            "activo": self.activo,
            "eventos": list(self.eventos),
            "token_configurado": bool(self.token),
            "auth_header": self.auth_header,
            "hmac_configurado": bool(self.secreto_hmac),
            "incluir_archivo": self.incluir_archivo,
            "headers_extra_claves": sorted(self.headers_extra.keys()),
            "timeout_segundos": self.timeout_segundos,
            "reintentos": self.reintentos,
        }


@dataclass
class ConfiguracionWebhooks:
    webhook_facturas_url: str = ""
    webhook_tickets_url: str = ""
    webhook_revisar_url: str = ""
    webhook_documentos_url: str = ""
    webhook_token: str = ""
    webhook_hmac_secreto: str = ""
    webhook_incluir_archivo: bool = True
    webhook_max_mb: float = 5.0
    webhook_timeout_segundos: int = 20
    webhook_reintentos: int = 2
    webhook_reconfirmar_ia: bool = False
    webhook_backoff_factor: float = 2.0
    webhook_circuit_breaker_umbral: int = 5
    webhook_circuit_breaker_segundos: int = 60
    webhook_permitir_redes_privadas: bool = False
    webhook_redactar_pii: bool = False
    destinos: list[DestinoExterno] = field(default_factory=list)

    @classmethod
    def desde_entorno(
        cls,
        env_path: Path | None = None,
        config_json_path: Path | None = None,
    ) -> ConfiguracionWebhooks:
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        elif env_path is None:
            load_dotenv(override=False)

        nombres = {
            "webhook_facturas_url": "WEBHOOK_FACTURAS_URL",
            "webhook_tickets_url": "WEBHOOK_TICKETS_URL",
            "webhook_revisar_url": "WEBHOOK_REVISAR_URL",
            "webhook_documentos_url": "WEBHOOK_DOCUMENTOS_URL",
            "webhook_token": "WEBHOOK_TOKEN",
            "webhook_hmac_secreto": "WEBHOOK_HMAC_SECRETO",
            "webhook_incluir_archivo": "WEBHOOK_INCLUIR_ARCHIVO",
            "webhook_max_mb": "WEBHOOK_MAX_MB",
            "webhook_timeout_segundos": "WEBHOOK_TIMEOUT_SEGUNDOS",
            "webhook_reintentos": "WEBHOOK_REINTENTOS",
            "webhook_reconfirmar_ia": "WEBHOOK_RECONFIRMAR_IA",
            "webhook_backoff_factor": "WEBHOOK_BACKOFF_FACTOR",
            "webhook_circuit_breaker_umbral": "WEBHOOK_CIRCUIT_BREAKER_UMBRAL",
            "webhook_circuit_breaker_segundos": "WEBHOOK_CIRCUIT_BREAKER_SEGUNDOS",
            "webhook_permitir_redes_privadas": "WEBHOOK_PERMITIR_REDES_PRIVADAS",
            "webhook_redactar_pii": "WEBHOOK_REDACTAR_PII",
        }
        bool_fields = {
            "webhook_incluir_archivo",
            "webhook_reconfirmar_ia",
            "webhook_permitir_redes_privadas",
            "webhook_redactar_pii",
        }
        float_fields = {"webhook_max_mb", "webhook_backoff_factor"}
        int_fields = {
            "webhook_timeout_segundos",
            "webhook_reintentos",
            "webhook_circuit_breaker_umbral",
            "webhook_circuit_breaker_segundos",
        }

        valores: dict[str, Any] = {}
        for campo, variable in nombres.items():
            raw = os.getenv(variable)
            if raw is None:
                continue
            if campo in bool_fields:
                valores[campo] = raw.strip().lower() in ("1", "true", "yes", "si", "sí", "on")
            elif campo in float_fields:
                valores[campo] = float(raw)
            elif campo in int_fields:
                valores[campo] = int(raw)
            else:
                valores[campo] = raw.strip()

        destinos_raw = os.getenv("WEBHOOK_DESTINOS_JSON")
        if destinos_raw:
            try:
                parsed = json.loads(destinos_raw)
                if isinstance(parsed, list):
                    valores["destinos"] = [
                        DestinoExterno.desde_dict(d) for d in parsed if isinstance(d, dict)
                    ]
            except (json.JSONDecodeError, ValueError):
                pass

        if config_json_path is not None and config_json_path.is_file():
            try:
                override = json.loads(config_json_path.read_text(encoding="utf-8"))
                if isinstance(override, dict):
                    for key in nombres:
                        if key in override:
                            valores[key] = override[key]
                    if "destinos" in override and isinstance(override["destinos"], list):
                        valores["destinos"] = [
                            DestinoExterno.desde_dict(d)
                            for d in override["destinos"]
                            if isinstance(d, dict)
                        ]
            except (json.JSONDecodeError, OSError, ValueError):
                pass

        return cls(**valores)

    def _destinos_legacy(self) -> list[DestinoExterno]:
        pares = (
            ("legacy_factura", "Webhook Facturas", "factura", self.webhook_facturas_url),
            ("legacy_ticket", "Webhook Tickets", "ticket", self.webhook_tickets_url),
            ("legacy_revisar", "Webhook Revisión", "revisar", self.webhook_revisar_url),
            ("legacy_documento", "Webhook Documentos", "documento", self.webhook_documentos_url),
        )
        salida: list[DestinoExterno] = []
        for did, nombre, evento, url in pares:
            if url and url.strip():
                salida.append(
                    DestinoExterno(
                        id=did,
                        nombre=nombre,
                        tipo="webhook",
                        url=url.strip(),
                        activo=True,
                        eventos=[evento],
                    )
                )
        return salida

    def destinos_para_tipo(self, tipo: str) -> list[DestinoExterno]:
        """Devuelve todos los destinos externos activos que suscriben al evento `tipo`."""
        canon = normalizar_tipo_evento(tipo)
        encontrados: list[DestinoExterno] = []
        vistos: set[tuple[str, str]] = set()
        for dest in self.destinos:
            if dest.acepta_evento(canon):
                encontrados.append(dest)
                vistos.add((dest.url.strip(), canon))
        for legacy in self._destinos_legacy():
            if legacy.acepta_evento(canon) and (legacy.url.strip(), canon) not in vistos:
                encontrados.append(legacy)
                vistos.add((legacy.url.strip(), canon))
        return encontrados

    def obtener_destino(self, destino_id: str) -> DestinoExterno | None:
        for dest in self.destinos:
            if dest.id == destino_id:
                return dest
        for legacy in self._destinos_legacy():
            if legacy.id == destino_id:
                return legacy
        return None

    def url_para_tipo(self, tipo: str) -> str:
        legacy = {
            "factura": self.webhook_facturas_url,
            "facturas": self.webhook_facturas_url,
            "ticket": self.webhook_tickets_url,
            "tickets": self.webhook_tickets_url,
            "revisar": self.webhook_revisar_url,
            "documento": self.webhook_documentos_url,
            "documentos": self.webhook_documentos_url,
            "resumen": self.webhook_documentos_url,
        }.get(tipo, "")
        if legacy.strip():
            return legacy.strip()
        destinos = self.destinos_para_tipo(tipo)
        return destinos[0].url if destinos else ""

    def esta_configurado(self, tipo: str | None = None) -> bool:
        if tipo is None:
            legacy_ok = any(
                (
                    self.webhook_facturas_url.strip(),
                    self.webhook_tickets_url.strip(),
                    self.webhook_revisar_url.strip(),
                    self.webhook_documentos_url.strip(),
                )
            )
            destinos_ok = any(d.activo and bool(d.url.strip()) for d in self.destinos)
            return legacy_ok or destinos_ok
        return bool(self.destinos_para_tipo(tipo))

    def resumen_seguro(self) -> dict[str, Any]:
        return {
            "token_configurado": bool(self.webhook_token),
            "hmac_configurado": bool(self.webhook_hmac_secreto),
            "activo": self.esta_configurado(),
            "facturas_configurado": self.esta_configurado("factura"),
            "tickets_configurado": self.esta_configurado("ticket"),
            "documentos_configurado": self.esta_configurado("documento"),
            "revisar_configurado": self.esta_configurado("revisar"),
            "webhook_facturas_url": self.webhook_facturas_url,
            "webhook_tickets_url": self.webhook_tickets_url,
            "webhook_revisar_url": self.webhook_revisar_url,
            "webhook_documentos_url": self.webhook_documentos_url,
            "webhook_incluir_archivo": self.webhook_incluir_archivo,
            "webhook_max_mb": self.webhook_max_mb,
            "webhook_timeout_segundos": self.webhook_timeout_segundos,
            "webhook_reintentos": self.webhook_reintentos,
            "webhook_reconfirmar_ia": self.webhook_reconfirmar_ia,
            "webhook_backoff_factor": self.webhook_backoff_factor,
            "webhook_circuit_breaker_umbral": self.webhook_circuit_breaker_umbral,
            "webhook_circuit_breaker_segundos": self.webhook_circuit_breaker_segundos,
            "webhook_permitir_redes_privadas": self.webhook_permitir_redes_privadas,
            "webhook_redactar_pii": self.webhook_redactar_pii,
            "destinos": [d.resumen_seguro() for d in self.destinos],
            "total_destinos": len(self.destinos),
            "tipos_destino_disponibles": list(TIPOS_DESTINO_EXTERNO),
            "eventos_disponibles": [ev for ev in EVENTOS_DESTINO_VALIDOS if ev != "*"],
        }

    def guardar_en_json(self, ruta_json: Path) -> None:
        datos = asdict(self)
        escribir_texto_atomico(ruta_json, json.dumps(datos, ensure_ascii=False, indent=2))


def _construir_bloque_archivo(
    ruta_archivo: Path,
    incluir_archivo: bool = True,
    max_mb: float = 5.0,
    hash_archivo: str = "",
) -> dict[str, Any]:
    tam = ruta_archivo.stat().st_size if ruta_archivo.is_file() else 0
    limite = max_mb * 1024 * 1024
    archivo: dict[str, Any] = {
        "nombre": ruta_archivo.name,
        "extension": ruta_archivo.suffix,
        "mime_type": mimetypes.guess_type(str(ruta_archivo))[0] or "application/octet-stream",
        "tamano_bytes": tam,
        "sha256": hash_archivo,
        "incluido": False,
    }
    if incluir_archivo and ruta_archivo.is_file() and tam <= limite:
        archivo["incluido"] = True
        archivo["contenido_base64"] = base64.b64encode(ruta_archivo.read_bytes()).decode("ascii")
    elif not incluir_archivo:
        archivo["motivo_omision"] = "La inclusión del archivo está desactivada."
    elif not ruta_archivo.is_file():
        archivo["motivo_omision"] = "El archivo no está disponible en disco."
    else:
        archivo["motivo_omision"] = f"El archivo excede el límite de {max_mb} MB."
    return archivo


def construir_payload_comprobante(
    tipo: str,
    ruta_archivo: Path,
    factura: Factura | None = None,
    decision: DecisionComprobante | None = None,
    incluir_archivo: bool = True,
    max_mb: float = 5.0,
    hash_archivo: str = "",
    redactar_pii_texto: bool = False,
) -> dict[str, Any]:
    archivo = _construir_bloque_archivo(
        ruta_archivo=ruta_archivo,
        incluir_archivo=incluir_archivo,
        max_mb=max_mb,
        hash_archivo=hash_archivo,
    )
    comp = (
        None
        if factura is None
        else {
            k: getattr(factura, k)
            for k in ("fecha", "proveedor", "subtotal", "impuestos", "total", "categoria", "archivo_origen")
        }
    )
    decision_dict = asdict(decision) if decision else None
    if redactar_pii_texto:
        if comp and isinstance(comp.get("proveedor"), str):
            comp["proveedor"] = redactar_pii(comp["proveedor"])[0]
        if decision_dict and isinstance(decision_dict.get("razon"), str):
            decision_dict["razon"] = redactar_pii(decision_dict["razon"])[0]
    return {
        "id_evento": str(uuid.uuid4()),
        "evento": "comprobante.clasificado",
        "tipo": tipo,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "decision": decision_dict,
        "comprobante": comp,
        "archivo": archivo,
    }


def construir_payload_documento(
    ruta_archivo: Path,
    ruta_salida: Path | None = None,
    titulo: str = "",
    resumen: str = "",
    preguntas: list[dict[str, str]] | None = None,
    incluir_archivo: bool = True,
    max_mb: float = 5.0,
    hash_archivo: str = "",
    redactar_pii_texto: bool = False,
) -> dict[str, Any]:
    archivo = _construir_bloque_archivo(
        ruta_archivo=ruta_archivo,
        incluir_archivo=incluir_archivo,
        max_mb=max_mb,
        hash_archivo=hash_archivo,
    )
    titulo_final = titulo or ruta_archivo.stem
    resumen_final = resumen
    if redactar_pii_texto:
        titulo_final = redactar_pii(titulo_final)[0]
        resumen_final = redactar_pii(resumen_final)[0]
    return {
        "id_evento": str(uuid.uuid4()),
        "evento": "documento.resumido",
        "tipo": "documento",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "documento": {
            "titulo": titulo_final,
            "resumen": resumen_final,
            "preguntas": preguntas or [],
            "ruta_salida": str(ruta_salida) if ruta_salida else "",
            "archivo_origen": ruta_archivo.name,
        },
        "archivo": archivo,
    }


def formatear_payload_destino(destino: DestinoExterno, payload_base: dict[str, Any]) -> dict[str, Any]:
    """Adapta el payload al formato nativo del destino externo configurado."""
    tipo_dest = destino.tipo
    if tipo_dest in ("webhook", "make", "n8n", "pipedream", "notion"):
        return payload_base

    evento = str(payload_base.get("evento", ""))
    tipo_ev = str(payload_base.get("tipo", ""))
    comp = payload_base.get("comprobante") or {}
    doc = payload_base.get("documento") or {}
    archivo = payload_base.get("archivo") or {}
    decision = payload_base.get("decision") or {}
    nombre_archivo = archivo.get("nombre") or doc.get("archivo_origen") or comp.get("archivo_origen") or "archivo"

    if tipo_dest == "google_sheets":
        copia = copy.deepcopy(payload_base)
        copia["fila"] = {
            "id_evento": payload_base.get("id_evento", ""),
            "timestamp_utc": payload_base.get("timestamp_utc", ""),
            "evento": evento,
            "tipo": tipo_ev,
            "fecha": comp.get("fecha", ""),
            "proveedor": comp.get("proveedor", ""),
            "subtotal": comp.get("subtotal", ""),
            "impuestos": comp.get("impuestos", ""),
            "total": comp.get("total", ""),
            "categoria": comp.get("categoria") or tipo_ev,
            "titulo_documento": doc.get("titulo", ""),
            "archivo": nombre_archivo,
            "sha256": archivo.get("sha256", ""),
            "razon": decision.get("razon", ""),
            "confianza": decision.get("confianza", ""),
        }
        return copia

    if evento == "oficina.prueba":
        texto = f"Prueba de conexión desde Oficina Automática para *{destino.nombre}* (evento `{tipo_ev}`)."
        detalles = [
            ("Destino", destino.nombre),
            ("Evento", tipo_ev),
            ("Estado", "Conectado correctamente"),
        ]
        color = 0x2D55E0
    elif evento == "documento.resumido":
        titulo = doc.get("titulo") or nombre_archivo
        texto = f"Documento resumido: *{titulo}* (`{nombre_archivo}`)"
        detalles = [
            ("Archivo", str(nombre_archivo)),
            ("Título", str(titulo)),
            ("Salida", str(doc.get("ruta_salida") or "salida/resumenes/")),
        ]
        color = 0x7A4FD6
    else:
        proveedor = comp.get("proveedor") or "Sin proveedor"
        total = comp.get("total")
        total_txt = f"${float(total):,.2f}" if isinstance(total, (int, float)) else "N/A"
        fecha = comp.get("fecha") or "Sin fecha"
        texto = f"[{tipo_ev.upper()}] {nombre_archivo} · {proveedor} · {total_txt}"
        detalles = [
            ("Tipo", tipo_ev),
            ("Archivo", str(nombre_archivo)),
            ("Proveedor", str(proveedor)),
            ("Fecha", str(fecha)),
            ("Total", total_txt),
            ("Motivo", str(decision.get("razon") or "Procesado en pipeline")),
        ]
        color = 0x17905A if tipo_ev in ("factura", "ticket") else 0xC27A00

    if tipo_dest == "slack":
        return {
            "text": texto,
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": f"Oficina Automática · {tipo_ev.upper()}"}},
                {"type": "section", "text": {"type": "mrkdwn", "text": texto}},
                {
                    "type": "section",
                    "fields": [{"type": "mrkdwn", "text": f"*{k}:*\n{v}"} for k, v in detalles[:6]],
                },
                {
                    "type": "context",
                    "elements": [
                        {"type": "mrkdwn", "text": f"ID: `{payload_base.get('id_evento', '')}` · {payload_base.get('timestamp_utc', '')}"}
                    ],
                },
            ],
        }

    if tipo_dest == "discord":
        return {
            "content": texto,
            "embeds": [
                {
                    "title": f"Oficina Automática · {tipo_ev.upper()}",
                    "description": texto,
                    "color": color,
                    "fields": [{"name": k, "value": str(v) or "-", "inline": True} for k, v in detalles[:6]],
                    "footer": {"text": f"ID {payload_base.get('id_evento', '')}"},
                    "timestamp": payload_base.get("timestamp_utc"),
                }
            ],
        }

    return payload_base


@runtime_checkable
class ClienteWebhooks(Protocol):
    config: ConfiguracionWebhooks

    def esta_configurado(self, tipo: str | None = None) -> bool: ...
    def url_para_tipo(self, tipo: str) -> str: ...
    def enviar_comprobante(
        self,
        tipo: str,
        ruta_archivo: Path,
        factura: Factura | None = None,
        decision: DecisionComprobante | None = None,
        hash_archivo: str = "",
    ) -> dict[str, Any]: ...
    def probar_webhook(self, tipo: str, url_override: str | None = None) -> dict[str, Any]: ...


TransportWebhook = Callable[[str, dict[str, Any], dict[str, str], int], tuple[int, str]]


def _transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


class DespachadorWebhooks:
    """Despachador HTTP resiliente con reintentos, firma HMAC, SSRF, circuit breaker e historial."""

    def __init__(
        self,
        config: ConfiguracionWebhooks | None = None,
        transport: TransportWebhook | None = None,
        espera_reintento: float = 0.25,
        ruta_historial: Path | None = None,
        ruta_cola: Path | None = None,
        observador: RegistroOperacional | None = None,
    ):
        self.config = config or ConfiguracionWebhooks.desde_entorno()
        self._transport = transport or _transport
        self.espera_reintento = max(0.0, float(espera_reintento))
        self.ruta_historial = ruta_historial
        self.ruta_cola = ruta_cola
        self.observador = observador
        self._lock = threading.Lock()
        self._circuitos: dict[str, dict[str, Any]] = {}
        self._historial_mem: list[dict[str, Any]] = self._cargar_lista_json(ruta_historial)
        self._cola_mem: list[dict[str, Any]] = self._cargar_lista_json(ruta_cola)

    @staticmethod
    def _cargar_lista_json(ruta: Path | None) -> list[dict[str, Any]]:
        if ruta is None or not ruta.is_file():
            return []
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
            if isinstance(datos, list):
                return [x for x in datos if isinstance(x, dict)]
        except (OSError, json.JSONDecodeError):
            pass
        return []

    @staticmethod
    def _guardar_lista_json(ruta: Path | None, items: list[dict[str, Any]]) -> None:
        if ruta is None:
            return
        try:
            escribir_texto_atomico(ruta, json.dumps(items, ensure_ascii=False, indent=2))
        except OSError:
            pass

    def _clave_circuito(self, destino: DestinoExterno) -> str:
        return f"{destino.id}:{destino.url.strip()}"

    def _circuito_abierto(self, destino: DestinoExterno) -> tuple[bool, float]:
        umbral = int(self.config.webhook_circuit_breaker_umbral)
        if umbral <= 0:
            return False, 0.0
        clave = self._clave_circuito(destino)
        with self._lock:
            estado = self._circuitos.get(clave)
            if not estado:
                return False, 0.0
            abierto_hasta = float(estado.get("abierto_hasta", 0.0))
            restante = abierto_hasta - time.monotonic()
            if restante > 0:
                return True, restante
            return False, 0.0

    def _registrar_resultado_circuito(self, destino: DestinoExterno, exito: bool, error: str = "") -> None:
        umbral = int(self.config.webhook_circuit_breaker_umbral)
        ventana = max(1, int(self.config.webhook_circuit_breaker_segundos))
        clave = self._clave_circuito(destino)
        with self._lock:
            if exito:
                self._circuitos.pop(clave, None)
                return
            estado = self._circuitos.setdefault(
                clave,
                {
                    "destino_id": destino.id,
                    "destino_nombre": destino.nombre,
                    "url": enmascarar_url(destino.url),
                    "fallos_consecutivos": 0,
                    "abierto_hasta": 0.0,
                    "ultimo_error": "",
                },
            )
            estado["fallos_consecutivos"] = int(estado.get("fallos_consecutivos", 0)) + 1
            estado["ultimo_error"] = enmascarar_secretos(error[:200])
            if umbral > 0 and estado["fallos_consecutivos"] >= umbral:
                estado["abierto_hasta"] = time.monotonic() + ventana

    def _registrar_historial(self, registro: dict[str, Any]) -> None:
        with self._lock:
            self._historial_mem.insert(0, registro)
            self._historial_mem = self._historial_mem[:_MAX_HISTORIAL]
            self._guardar_lista_json(self.ruta_historial, self._historial_mem)

    def _encolar_reintento(
        self,
        destino: DestinoExterno,
        evento: str,
        tipo: str,
        payload_destino: dict[str, Any],
        archivo: str,
        error: str,
        id_entrega: str,
        idempotency_key: str,
    ) -> None:
        error_seguro = enmascarar_secretos(error[:240])
        with self._lock:
            for existente in self._cola_mem:
                if existente.get("id_entrega") == id_entrega:
                    existente["intentos_acumulados"] = int(existente.get("intentos_acumulados", 1)) + 1
                    existente["ultimo_error"] = error_seguro
                    existente["actualizado_en"] = datetime.now(timezone.utc).isoformat()
                    self._guardar_lista_json(self.ruta_cola, self._cola_mem)
                    return
            item = {
                "id_entrega": id_entrega,
                "idempotency_key": idempotency_key,
                "destino_id": destino.id,
                "destino_nombre": destino.nombre,
                "destino_tipo": destino.tipo,
                "url": destino.url,
                "url_segura": enmascarar_url(destino.url),
                "evento": evento,
                "tipo": tipo,
                "archivo": archivo,
                "payload": payload_destino,
                "intentos_acumulados": 1,
                "ultimo_error": error_seguro,
                "creado_en": datetime.now(timezone.utc).isoformat(),
                "actualizado_en": datetime.now(timezone.utc).isoformat(),
            }
            self._cola_mem.append(item)
            if len(self._cola_mem) > _MAX_COLA_PENDIENTES:
                self._cola_mem = self._cola_mem[-_MAX_COLA_PENDIENTES:]
            self._guardar_lista_json(self.ruta_cola, self._cola_mem)

    def _construir_headers(
        self,
        destino: DestinoExterno,
        payload_destino: dict[str, Any],
        evento: str,
        idempotency_key: str,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "User-Agent": "Oficina-Automatica/1.0",
            "X-Request-ID": trace_id_actual.get(),
            "X-Webhook-Event": evento,
            "X-Webhook-Id": idempotency_key,
            "Idempotency-Key": idempotency_key,
            "X-Webhook-Timestamp": str(int(time.time())),
        }
        headers.update(destino.headers_extra)

        token = destino.token.strip() or self.config.webhook_token.strip()
        if token:
            if destino.auth_header.strip():
                headers[destino.auth_header.strip()] = token
            else:
                headers["Authorization"] = f"Bearer {token}"
                headers["X-Webhook-Token"] = token

        secreto_hmac = destino.secreto_hmac.strip() or self.config.webhook_hmac_secreto.strip()
        if secreto_hmac:
            cuerpo_bytes = json.dumps(payload_destino, ensure_ascii=False).encode("utf-8")
            headers["X-Webhook-Signature-256"] = firmar_payload_hmac(cuerpo_bytes, secreto_hmac)

        return headers

    def _post_json_webhook(
        self,
        url: str,
        payload: dict[str, Any],
        destino: DestinoExterno | None = None,
        idempotency_key: str | None = None,
        respetar_circuito: bool = True,
    ) -> tuple[int, str, int]:
        ok, motivo = validar_url_webhook(
            url, permitir_redes_privadas=self.config.webhook_permitir_redes_privadas
        )
        if not ok:
            raise ErrorWebhook(motivo)

        dest = destino or DestinoExterno(id="directo", nombre="Webhook", tipo="webhook", url=url)
        if respetar_circuito:
            abierto, restante = self._circuito_abierto(dest)
            if abierto:
                raise ErrorWebhook(
                    f"Circuito temporalmente abierto para {dest.nombre} ({restante:.0f}s restantes)."
                )

        clave_idemp = idempotency_key or str(payload.get("id_evento") or uuid.uuid4())
        evento = str(payload.get("evento") or "comprobante.clasificado")
        headers = self._construir_headers(dest, payload, evento, clave_idemp)

        reintentos_cfg = dest.reintentos if dest.reintentos is not None else self.config.webhook_reintentos
        intentos = max(0, int(reintentos_cfg))
        timeout_cfg = dest.timeout_segundos if dest.timeout_segundos is not None else self.config.webhook_timeout_segundos
        timeout = max(1, int(timeout_cfg))
        backoff = max(1.0, float(self.config.webhook_backoff_factor))

        ultimo_error = "No se pudo enviar el webhook."
        for intento in range(intentos + 1):
            try:
                status, body = self._transport(url, payload, headers, timeout)
                if 200 <= status < 300:
                    self._registrar_resultado_circuito(dest, True)
                    return status, body, intento + 1
                ultimo_error = f"HTTP {status}: {enmascarar_secretos(body[:200])}"
                reintentable = status >= 500 or status in _ESTADOS_REINTENTABLES
                if not reintentable or intento >= intentos:
                    self._registrar_resultado_circuito(dest, False, ultimo_error)
                    raise ErrorWebhook(ultimo_error)
            except ErrorWebhook:
                raise
            except Exception as exc:
                ultimo_error = f"Error de red al enviar webhook: {enmascarar_secretos(str(exc))}"
                if intento >= intentos:
                    self._registrar_resultado_circuito(dest, False, ultimo_error)
                    raise ErrorWebhook(ultimo_error) from exc

            if self.espera_reintento > 0:
                pausa = min(15.0, self.espera_reintento * (backoff ** intento))
                time.sleep(pausa)

        self._registrar_resultado_circuito(dest, False, ultimo_error)
        raise ErrorWebhook(ultimo_error)

    def _enviar_a_destino(
        self,
        destino: DestinoExterno,
        tipo: str,
        payload_base: dict[str, Any],
        archivo: str = "",
        idempotency_key: str | None = None,
        encolar_si_falla: bool = True,
        respetar_circuito: bool = True,
        ya_formateado: bool = False,
    ) -> dict[str, Any]:
        id_entrega = str(uuid.uuid4())
        clave_idemp = idempotency_key or str(payload_base.get("id_evento") or id_entrega)
        payload_destino = payload_base if ya_formateado else formatear_payload_destino(destino, payload_base)
        evento = str(payload_base.get("evento") or "comprobante.clasificado")
        inicio = time.perf_counter()

        try:
            status, body, intentos_usados = self._post_json_webhook(
                destino.url,
                payload_destino,
                destino=destino,
                idempotency_key=clave_idemp,
                respetar_circuito=respetar_circuito,
            )
            duracion_ms = round((time.perf_counter() - inicio) * 1000.0, 2)
            if self.observador is not None:
                self.observador.registrar_webhook(tipo, ok=True, duracion_ms=duracion_ms)
            _LOGGER.info(
                "Webhook enviado correctamente",
                extra={"datos": {"tipo": tipo, "destino": destino.id, "status": status, "duracion_ms": duracion_ms}},
            )
            registro = {
                "id_entrega": id_entrega,
                "idempotency_key": clave_idemp,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "evento": evento,
                "tipo": tipo,
                "destino_id": destino.id,
                "destino_nombre": destino.nombre,
                "destino_tipo": destino.tipo,
                "url": enmascarar_url(destino.url),
                "exito": True,
                "status": status,
                "intentos": intentos_usados,
                "duracion_ms": int(duracion_ms),
                "error": "",
                "archivo": archivo,
            }
            self._registrar_historial(registro)
            return {
                "enviado": True,
                "destino_id": destino.id,
                "destino_nombre": destino.nombre,
                "destino_tipo": destino.tipo,
                "url": destino.url,
                "status": status,
                "respuesta": body[:200],
                "intentos": intentos_usados,
                "duracion_ms": int(duracion_ms),
                "id_entrega": id_entrega,
            }
        except ErrorWebhook as exc:
            duracion_ms = round((time.perf_counter() - inicio) * 1000.0, 2)
            error_limpio = enmascarar_secretos(str(exc))
            if self.observador is not None:
                self.observador.registrar_webhook(tipo, ok=False, duracion_ms=duracion_ms)
            _LOGGER.error(
                f"Fallo al enviar webhook ({tipo}): {error_limpio}",
                extra={"datos": {"tipo": tipo, "destino": destino.id, "duracion_ms": duracion_ms}},
            )
            registro = {
                "id_entrega": id_entrega,
                "idempotency_key": clave_idemp,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "evento": evento,
                "tipo": tipo,
                "destino_id": destino.id,
                "destino_nombre": destino.nombre,
                "destino_tipo": destino.tipo,
                "url": enmascarar_url(destino.url),
                "exito": False,
                "status": 0,
                "intentos": int(
                    (destino.reintentos if destino.reintentos is not None else self.config.webhook_reintentos) + 1
                ),
                "duracion_ms": int(duracion_ms),
                "error": error_limpio[:240],
                "archivo": archivo,
            }
            self._registrar_historial(registro)
            if encolar_si_falla:
                self._encolar_reintento(
                    destino=destino,
                    evento=evento,
                    tipo=tipo,
                    payload_destino=payload_destino,
                    archivo=archivo,
                    error=error_limpio,
                    id_entrega=id_entrega,
                    idempotency_key=clave_idemp,
                )
            return {
                "enviado": False,
                "destino_id": destino.id,
                "destino_nombre": destino.nombre,
                "destino_tipo": destino.tipo,
                "url": destino.url,
                "status": 0,
                "respuesta": "",
                "error": error_limpio,
                "duracion_ms": int(duracion_ms),
                "id_entrega": id_entrega,
            }

    def url_para_tipo(self, tipo: str) -> str:
        return self.config.url_para_tipo(tipo)

    def esta_configurado(self, tipo: str | None = None) -> bool:
        return self.config.esta_configurado(tipo)

    def _construir_payload_para_destino(
        self,
        destino: DestinoExterno,
        tipo: str,
        ruta_archivo: Path,
        factura: Factura | None = None,
        decision: DecisionComprobante | None = None,
        hash_archivo: str = "",
        metadatos_documento: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        incluir = self.config.webhook_incluir_archivo if destino.incluir_archivo is None else destino.incluir_archivo
        canon = normalizar_tipo_evento(tipo)
        if canon == "documento":
            meta = metadatos_documento or {}
            return construir_payload_documento(
                ruta_archivo=ruta_archivo,
                ruta_salida=meta.get("ruta_salida"),
                titulo=str(meta.get("titulo") or ""),
                resumen=str(meta.get("resumen") or ""),
                preguntas=meta.get("preguntas") if isinstance(meta.get("preguntas"), list) else None,
                incluir_archivo=incluir,
                max_mb=self.config.webhook_max_mb,
                hash_archivo=hash_archivo,
                redactar_pii_texto=self.config.webhook_redactar_pii,
            )
        return construir_payload_comprobante(
            tipo=tipo,
            ruta_archivo=ruta_archivo,
            factura=factura,
            decision=decision,
            incluir_archivo=incluir,
            max_mb=self.config.webhook_max_mb,
            hash_archivo=hash_archivo,
            redactar_pii_texto=self.config.webhook_redactar_pii,
        )

    def enviar_comprobante(
        self,
        tipo: str,
        ruta_archivo: Path,
        factura: Factura | None = None,
        decision: DecisionComprobante | None = None,
        hash_archivo: str = "",
        metadatos_documento: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        destinos = self.config.destinos_para_tipo(tipo)
        if not destinos:
            return {
                "enviado": False,
                "url": "",
                "status": 0,
                "respuesta": "",
                "entregas": [],
                "exitosos": 0,
                "fallidos": 0,
            }

        entregas: list[dict[str, Any]] = []
        cache_payload: dict[bool, dict[str, Any]] = {}
        for dest in destinos:
            incluir = self.config.webhook_incluir_archivo if dest.incluir_archivo is None else dest.incluir_archivo
            if incluir not in cache_payload:
                cache_payload[incluir] = self._construir_payload_para_destino(
                    dest,
                    tipo=tipo,
                    ruta_archivo=ruta_archivo,
                    factura=factura,
                    decision=decision,
                    hash_archivo=hash_archivo,
                    metadatos_documento=metadatos_documento,
                )
            entrega = self._enviar_a_destino(
                destino=dest,
                tipo=tipo,
                payload_base=cache_payload[incluir],
                archivo=ruta_archivo.name,
                encolar_si_falla=True,
                respetar_circuito=True,
            )
            entregas.append(entrega)

        exitosas = [e for e in entregas if e.get("enviado")]
        fallidas = [e for e in entregas if not e.get("enviado")]

        if not exitosas and fallidas:
            errores = "; ".join(f"{e['destino_nombre']}: {e.get('error', '')}" for e in fallidas)
            raise ErrorWebhook(fallidas[0].get("error") or errores)

        primera = exitosas[0]
        resultado: dict[str, Any] = {
            "enviado": True,
            "url": primera["url"],
            "status": primera["status"],
            "respuesta": primera["respuesta"],
            "entregas": entregas,
            "exitosos": len(exitosas),
            "fallidos": len(fallidas),
        }
        if fallidas:
            resultado["parcial"] = True
            resultado["webhook_error"] = "; ".join(
                f"{e['destino_nombre']}: {e.get('error', '')}" for e in fallidas
            )
        return resultado

    def probar_webhook(
        self,
        tipo: str,
        url_override: str | None = None,
        destino_id: str | None = None,
        destino_override: DestinoExterno | None = None,
    ) -> dict[str, Any]:
        destino: DestinoExterno | None = destino_override
        if destino is None and destino_id:
            destino = self.config.obtener_destino(destino_id)
            if destino is None:
                raise ErrorWebhook(f"No se encontró el destino externo '{destino_id}'.")

        if destino is None:
            url = url_override if url_override is not None else self.url_para_tipo(tipo)
            ok, motivo = validar_url_webhook(
                url, permitir_redes_privadas=self.config.webhook_permitir_redes_privadas
            )
            if not ok or not url:
                raise ErrorWebhook(motivo or "No hay URL configurada.")
            destinos_tipo = self.config.destinos_para_tipo(tipo)
            if url_override is None and destinos_tipo:
                destino = destinos_tipo[0]
            else:
                destino = DestinoExterno(
                    id=f"prueba_{tipo}",
                    nombre=f"Prueba {tipo}",
                    tipo="webhook",
                    url=url,
                    activo=True,
                    eventos=[normalizar_tipo_evento(tipo)],
                )
        elif url_override is not None:
            destino = DestinoExterno(
                id=destino.id,
                nombre=destino.nombre,
                tipo=destino.tipo,
                url=url_override,
                activo=True,
                eventos=destino.eventos,
                token=destino.token,
                auth_header=destino.auth_header,
                secreto_hmac=destino.secreto_hmac,
                headers_extra=destino.headers_extra,
            )

        ok, motivo = validar_url_webhook(
            destino.url, permitir_redes_privadas=self.config.webhook_permitir_redes_privadas
        )
        if not ok or not destino.url:
            raise ErrorWebhook(motivo or "No hay URL configurada.")

        payload_base = {
            "id_evento": str(uuid.uuid4()),
            "evento": "oficina.prueba",
            "tipo": tipo,
            "mensaje": "Prueba de conexión desde Oficina Automática",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        }
        entrega = self._enviar_a_destino(
            destino=destino,
            tipo=tipo,
            payload_base=payload_base,
            archivo="",
            encolar_si_falla=False,
            respetar_circuito=False,
        )
        if not entrega.get("enviado"):
            raise ErrorWebhook(str(entrega.get("error") or "Error al probar webhook."))
        return {
            "enviado": True,
            "tipo": tipo,
            "destino_id": destino.id,
            "destino_nombre": destino.nombre,
            "destino_tipo": destino.tipo,
            "url": entrega["url"],
            "status": entrega["status"],
            "respuesta": entrega["respuesta"],
            "duracion_ms": entrega["duracion_ms"],
        }

    def reintentar_pendientes(self, id_entrega: str | None = None) -> dict[str, Any]:
        """Reintenta entregas fallidas en la cola persistente (dead-letter / outbox)."""
        with self._lock:
            pendientes = list(self._cola_mem)

        seleccionados = [p for p in pendientes if id_entrega is None or p.get("id_entrega") == id_entrega]
        resultados: list[dict[str, Any]] = []
        exitosos_ids: set[str] = set()

        for item in seleccionados:
            destino = self.config.obtener_destino(str(item.get("destino_id", "")))
            if destino is None:
                destino = DestinoExterno(
                    id=str(item.get("destino_id") or "reintento"),
                    nombre=str(item.get("destino_nombre") or "Destino"),
                    tipo=str(item.get("destino_tipo") or "webhook"),
                    url=str(item.get("url") or ""),
                    activo=True,
                )
            entrega = self._enviar_a_destino(
                destino=destino,
                tipo=str(item.get("tipo") or "revisar"),
                payload_base=dict(item.get("payload") or {}),
                archivo=str(item.get("archivo") or ""),
                idempotency_key=str(item.get("idempotency_key") or item.get("id_entrega") or ""),
                encolar_si_falla=False,
                respetar_circuito=False,
                ya_formateado=True,
            )
            entrega["id_entrega_cola"] = item.get("id_entrega")
            resultados.append(entrega)
            if entrega.get("enviado"):
                exitosos_ids.add(str(item.get("id_entrega")))
            else:
                with self._lock:
                    for col_item in self._cola_mem:
                        if col_item.get("id_entrega") == item.get("id_entrega"):
                            col_item["intentos_acumulados"] = int(col_item.get("intentos_acumulados", 1)) + 1
                            col_item["ultimo_error"] = str(entrega.get("error") or "")[:240]
                            col_item["actualizado_en"] = datetime.now(timezone.utc).isoformat()
                            break
                    self._guardar_lista_json(self.ruta_cola, self._cola_mem)

        if exitosos_ids:
            with self._lock:
                self._cola_mem = [p for p in self._cola_mem if p.get("id_entrega") not in exitosos_ids]
                self._guardar_lista_json(self.ruta_cola, self._cola_mem)

        return {
            "procesados": len(resultados),
            "exitosos": len(exitosos_ids),
            "fallidos": len(resultados) - len(exitosos_ids),
            "pendientes_restantes": len(self._cola_mem),
            "resultados": resultados,
        }

    def descartar_pendiente(self, id_entrega: str) -> bool:
        with self._lock:
            antes = len(self._cola_mem)
            self._cola_mem = [p for p in self._cola_mem if p.get("id_entrega") != id_entrega]
            if len(self._cola_mem) != antes:
                self._guardar_lista_json(self.ruta_cola, self._cola_mem)
                return True
        return False

    def obtener_historial(self, limite: int = 40) -> dict[str, Any]:
        ahora_mono = time.monotonic()
        with self._lock:
            circuitos = []
            for est in self._circuitos.values():
                restante = max(0.0, float(est.get("abierto_hasta", 0.0)) - ahora_mono)
                if restante > 0 or int(est.get("fallos_consecutivos", 0)) > 0:
                    circuitos.append(
                        {
                            "destino_id": est.get("destino_id", ""),
                            "destino_nombre": est.get("destino_nombre", ""),
                            "url": est.get("url", ""),
                            "fallos_consecutivos": est.get("fallos_consecutivos", 0),
                            "abierto": restante > 0,
                            "segundos_restantes": round(restante, 1),
                            "ultimo_error": est.get("ultimo_error", ""),
                        }
                    )
            cola_segura = [
                {
                    "id_entrega": c.get("id_entrega", ""),
                    "idempotency_key": c.get("idempotency_key", ""),
                    "destino_id": c.get("destino_id", ""),
                    "destino_nombre": c.get("destino_nombre", ""),
                    "destino_tipo": c.get("destino_tipo", "webhook"),
                    "url": c.get("url_segura") or enmascarar_url(str(c.get("url") or "")),
                    "evento": c.get("evento", ""),
                    "tipo": c.get("tipo", ""),
                    "archivo": c.get("archivo", ""),
                    "intentos_acumulados": c.get("intentos_acumulados", 1),
                    "ultimo_error": c.get("ultimo_error", ""),
                    "creado_en": c.get("creado_en", ""),
                    "actualizado_en": c.get("actualizado_en", ""),
                }
                for c in self._cola_mem
            ]
            return {
                "historial": list(self._historial_mem[:max(1, limite)]),
                "cola_pendientes": cola_segura,
                "total_pendientes": len(cola_segura),
                "circuitos": circuitos,
            }


def crear_cliente_webhooks(
    env_path: Path | None = None,
    config_json_path: Path | None = None,
    ruta_historial: Path | None = None,
    ruta_cola: Path | None = None,
    observador: RegistroOperacional | None = None,
) -> DespachadorWebhooks:
    if config_json_path is not None:
        if ruta_historial is None:
            ruta_historial = config_json_path.parent / "webhooks_historial.json"
        if ruta_cola is None:
            ruta_cola = config_json_path.parent / "webhooks_cola.json"
    return DespachadorWebhooks(
        ConfiguracionWebhooks.desde_entorno(env_path, config_json_path),
        ruta_historial=ruta_historial,
        ruta_cola=ruta_cola,
        observador=observador,
    )
