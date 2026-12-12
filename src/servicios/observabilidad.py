"""Observabilidad operacional: logging estructurado, métricas, trazas y auditoría."""

from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.servicios.privacidad import enmascarar_secretos

trace_id_actual: contextvars.ContextVar[str] = contextvars.ContextVar(
    "oficina_trace_id", default="-"
)

LOGGER_NOMBRE = "oficina_automatica"


def nuevo_trace_id() -> str:
    """Genera un identificador breve de correlación para solicitudes y ejecuciones."""
    return uuid.uuid4().hex[:12]


def _limpiar_valor_seguro(valor: Any) -> Any:
    if isinstance(valor, str):
        return enmascarar_secretos(valor)
    if isinstance(valor, dict):
        return {
            str(k): (
                "[SECRETO_REDACTADO]"
                if any(
                    sec in str(k).lower()
                    for sec in ("token", "api_key", "secret", "password", "authorization")
                )
                and valor[k] not in (None, "", False, True)
                else _limpiar_valor_seguro(v)
            )
            for k, v in valor.items()
        }
    if isinstance(valor, list):
        return [_limpiar_valor_seguro(item) for item in valor]
    return valor


class FiltroPrivacidadLog(logging.Filter):
    """Enmascara secretos en los mensajes de log y adjunta el `trace_id` activo."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = trace_id_actual.get()
        if isinstance(record.msg, str):
            record.msg = enmascarar_secretos(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: enmascarar_secretos(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    enmascarar_secretos(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


class FormateadorJSON(logging.Formatter):
    """Formatea registros como líneas JSON estructuradas."""

    def format(self, record: logging.LogRecord) -> str:
        evento: dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "nivel": record.levelname,
            "logger": record.name,
            "trace_id": getattr(record, "trace_id", trace_id_actual.get()),
            "mensaje": enmascarar_secretos(record.getMessage()),
        }
        datos = getattr(record, "datos", None)
        if isinstance(datos, dict) and datos:
            evento["datos"] = _limpiar_valor_seguro(datos)
        if record.exc_info:
            evento["excepcion"] = enmascarar_secretos(self.formatException(record.exc_info))
        return json.dumps(evento, ensure_ascii=False)


def configurar_logging(
    nivel: str | None = None,
    formato: str | None = None,
    archivo_log: Path | None = None,
) -> logging.Logger:
    """Configura el logger estructurado de Oficina Automática sin duplicar handlers."""
    nivel_efectivo = (nivel or os.getenv("LOG_LEVEL", "INFO")).strip().upper()
    formato_efectivo = (formato or os.getenv("LOG_FORMATO", "json")).strip().lower()
    ruta_archivo = archivo_log
    if ruta_archivo is None:
        env_log = os.getenv("LOG_ARCHIVO", "").strip()
        if env_log:
            ruta_archivo = Path(env_log)

    logger = logging.getLogger(LOGGER_NOMBRE)
    logger.setLevel(getattr(logging, nivel_efectivo, logging.INFO))
    logger.propagate = False

    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    if formato_efectivo == "texto":
        formatter: logging.Formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] [trace=%(trace_id)s] %(message)s"
        )
    else:
        formatter = FormateadorJSON()

    filtro = FiltroPrivacidadLog()
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(filtro)
    logger.addHandler(stream_handler)

    if ruta_archivo is not None:
        ruta_archivo.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(ruta_archivo, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler.addFilter(filtro)
        logger.addHandler(file_handler)

    return logger


def obtener_logger() -> logging.Logger:
    """Devuelve el logger principal de la aplicación."""
    logger = logging.getLogger(LOGGER_NOMBRE)
    if not logger.handlers:
        logger.addFilter(FiltroPrivacidadLog())
    return logger


def _latencia_vacia() -> dict[str, Any]:
    return {"count": 0, "total_ms": 0.0, "max_ms": 0.0, "last_ms": 0.0}


class RegistroOperacional:
    """Almacén en memoria y disco para métricas operacionales y auditoría de seguridad."""

    def __init__(
        self,
        ruta_metricas: Path | None = None,
        ruta_auditoria: Path | None = None,
    ) -> None:
        self.ruta_metricas = ruta_metricas
        self.ruta_auditoria = ruta_auditoria
        self._lock = threading.Lock()
        self._datos: dict[str, Any] = self._estado_inicial()
        if self.ruta_metricas is not None and self.ruta_metricas.is_file():
            self._cargar_sin_lock()

    @staticmethod
    def _estado_inicial() -> dict[str, Any]:
        return {
            "actualizado_utc": datetime.now(timezone.utc).isoformat(),
            "archivos_procesados": {
                "ok": 0,
                "revisar": 0,
                "error": 0,
                "por_categoria": {"facturas": 0, "tickets": 0, "documentos": 0, "revisar": 0},
            },
            "ia": {
                "llamadas_ok": 0,
                "llamadas_error": 0,
                "llamadas_bloqueadas": 0,
                "tokens_entrada": 0,
                "tokens_salida": 0,
                "costo_usd": 0.0,
                "redacciones_pii": {},
                "por_proveedor": {},
            },
            "webhooks": {"enviados_ok": 0, "errores": 0, "por_tipo": {}},
            "http": {
                "peticiones_total": 0,
                "por_estado": {},
                "errores_auth": 0,
                "errores_autorizacion": 0,
            },
            "latencias_ms": {
                "pipeline": _latencia_vacia(),
                "ia": _latencia_vacia(),
                "webhook": _latencia_vacia(),
                "http": _latencia_vacia(),
            },
        }

    def _cargar_sin_lock(self) -> None:
        if self.ruta_metricas is None or not self.ruta_metricas.is_file():
            return
        try:
            cargado = json.loads(self.ruta_metricas.read_text(encoding="utf-8"))
            if isinstance(cargado, dict):
                base = self._estado_inicial()
                for seccion in ("archivos_procesados", "ia", "webhooks", "http", "latencias_ms"):
                    if isinstance(cargado.get(seccion), dict):
                        base[seccion].update(cargado[seccion])
                self._datos = base
        except (OSError, json.JSONDecodeError):
            pass

    def _guardar_sin_lock(self) -> None:
        if self.ruta_metricas is None:
            return
        self.ruta_metricas.parent.mkdir(parents=True, exist_ok=True)
        self._datos["actualizado_utc"] = datetime.now(timezone.utc).isoformat()
        tmp = self.ruta_metricas.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._datos, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ruta_metricas)

    def _registrar_latencia_sin_lock(self, operacion: str, duracion_ms: float) -> None:
        valor = max(0.0, round(float(duracion_ms), 3))
        lat = self._datos["latencias_ms"].setdefault(operacion, _latencia_vacia())
        lat["count"] += 1
        lat["total_ms"] = round(lat["total_ms"] + valor, 3)
        lat["max_ms"] = round(max(lat["max_ms"], valor), 3)
        lat["last_ms"] = valor

    def registrar_archivo(self, estado: str, categoria: str, duracion_ms: float) -> None:
        with self._lock:
            ap = self._datos["archivos_procesados"]
            clave_estado = estado if estado in ("ok", "revisar", "error") else "error"
            ap[clave_estado] += 1
            cat = categoria if categoria in ("facturas", "tickets", "documentos", "revisar") else "revisar"
            ap["por_categoria"][cat] = ap["por_categoria"].get(cat, 0) + 1
            self._registrar_latencia_sin_lock("pipeline", duracion_ms)
            self._guardar_sin_lock()

    def registrar_ia(
        self,
        proveedor: str,
        modelo: str,
        estado: str,
        tokens_entrada: int = 0,
        tokens_salida: int = 0,
        costo_usd: float = 0.0,
        duracion_ms: float = 0.0,
        redacciones_pii: dict[str, int] | None = None,
    ) -> None:
        with self._lock:
            ia = self._datos["ia"]
            if estado == "ok":
                ia["llamadas_ok"] += 1
            elif estado == "bloqueada":
                ia["llamadas_bloqueadas"] += 1
            else:
                ia["llamadas_error"] += 1
            ia["tokens_entrada"] += max(0, int(tokens_entrada))
            ia["tokens_salida"] += max(0, int(tokens_salida))
            ia["costo_usd"] = round(ia["costo_usd"] + max(0.0, float(costo_usd)), 6)

            if redacciones_pii:
                for tipo, cnt in redacciones_pii.items():
                    ia["redacciones_pii"][tipo] = ia["redacciones_pii"].get(tipo, 0) + int(cnt)

            clave_prov = f"{proveedor}:{modelo}"
            prov = ia["por_proveedor"].setdefault(
                clave_prov,
                {"llamadas": 0, "errores": 0, "tokens_entrada": 0, "tokens_salida": 0, "costo_usd": 0.0},
            )
            if estado == "ok":
                prov["llamadas"] += 1
            else:
                prov["errores"] += 1
            prov["tokens_entrada"] += max(0, int(tokens_entrada))
            prov["tokens_salida"] += max(0, int(tokens_salida))
            prov["costo_usd"] = round(prov["costo_usd"] + max(0.0, float(costo_usd)), 6)

            if duracion_ms > 0:
                self._registrar_latencia_sin_lock("ia", duracion_ms)
            self._guardar_sin_lock()

    def registrar_webhook(self, tipo: str, ok: bool, duracion_ms: float = 0.0) -> None:
        with self._lock:
            wh = self._datos["webhooks"]
            if ok:
                wh["enviados_ok"] += 1
            else:
                wh["errores"] += 1
            slot = wh["por_tipo"].setdefault(tipo or "desconocido", {"ok": 0, "error": 0})
            slot["ok" if ok else "error"] += 1
            if duracion_ms > 0:
                self._registrar_latencia_sin_lock("webhook", duracion_ms)
            self._guardar_sin_lock()

    def registrar_http(self, status: int, duracion_ms: float) -> None:
        with self._lock:
            http = self._datos["http"]
            http["peticiones_total"] += 1
            clave = str(status)
            http["por_estado"][clave] = http["por_estado"].get(clave, 0) + 1
            if status == 401:
                http["errores_auth"] += 1
            elif status == 403:
                http["errores_autorizacion"] += 1
            self._registrar_latencia_sin_lock("http", duracion_ms)
            self._guardar_sin_lock()

    def registrar_auditoria(
        self,
        evento: str,
        actor: str = "sistema",
        detalle: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entrada = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "trace_id": trace_id_actual.get(),
            "evento": evento,
            "actor": actor,
            "detalle": _limpiar_valor_seguro(detalle or {}),
        }
        if self.ruta_auditoria is not None:
            with self._lock:
                self.ruta_auditoria.parent.mkdir(parents=True, exist_ok=True)
                with self.ruta_auditoria.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entrada, ensure_ascii=False) + "\n")
        return entrada

    def leer_auditoria(self, limite: int = 50) -> list[dict[str, Any]]:
        if self.ruta_auditoria is None or not self.ruta_auditoria.is_file():
            return []
        with self._lock:
            lineas = self.ruta_auditoria.read_text(encoding="utf-8").splitlines()
        registros: list[dict[str, Any]] = []
        for linea in lineas[-max(1, limite) :]:
            try:
                registros.append(json.loads(linea))
            except json.JSONDecodeError:
                continue
        registros.reverse()
        return registros

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            copia = json.loads(json.dumps(self._datos))
        for op, lat in copia.get("latencias_ms", {}).items():
            cnt = lat.get("count", 0)
            lat["avg_ms"] = round(lat["total_ms"] / cnt, 3) if cnt > 0 else 0.0
        return copia

    def exportar_prometheus(self) -> str:
        snap = self.snapshot()
        ap = snap["archivos_procesados"]
        ia = snap["ia"]
        wh = snap["webhooks"]
        http = snap["http"]
        lats = snap["latencias_ms"]
        lineas = [
            "# HELP oficina_archivos_total Total de archivos procesados por estado",
            "# TYPE oficina_archivos_total counter",
            f'oficina_archivos_total{{estado="ok"}} {ap["ok"]}',
            f'oficina_archivos_total{{estado="revisar"}} {ap["revisar"]}',
            f'oficina_archivos_total{{estado="error"}} {ap["error"]}',
            "# HELP oficina_ia_llamadas_total Llamadas al proveedor de IA",
            "# TYPE oficina_ia_llamadas_total counter",
            f'oficina_ia_llamadas_total{{estado="ok"}} {ia["llamadas_ok"]}',
            f'oficina_ia_llamadas_total{{estado="error"}} {ia["llamadas_error"]}',
            f'oficina_ia_llamadas_total{{estado="bloqueada"}} {ia["llamadas_bloqueadas"]}',
            "# HELP oficina_ia_tokens_total Tokens consumidos en llamadas de IA",
            "# TYPE oficina_ia_tokens_total counter",
            f'oficina_ia_tokens_total{{tipo="entrada"}} {ia["tokens_entrada"]}',
            f'oficina_ia_tokens_total{{tipo="salida"}} {ia["tokens_salida"]}',
            "# HELP oficina_ia_costo_usd_total Costo estimado acumulado en USD",
            "# TYPE oficina_ia_costo_usd_total counter",
            f'oficina_ia_costo_usd_total {ia["costo_usd"]}',
            "# HELP oficina_webhooks_total Webhooks despachados",
            "# TYPE oficina_webhooks_total counter",
            f'oficina_webhooks_total{{estado="ok"}} {wh["enviados_ok"]}',
            f'oficina_webhooks_total{{estado="error"}} {wh["errores"]}',
            "# HELP oficina_http_peticiones_total Peticiones HTTP procesadas",
            "# TYPE oficina_http_peticiones_total counter",
            f'oficina_http_peticiones_total {http["peticiones_total"]}',
            f'oficina_http_errores_auth_total {http["errores_auth"]}',
            f'oficina_http_errores_autorizacion_total {http["errores_autorizacion"]}',
            "# HELP oficina_latencia_promedio_ms Latencia promedio en ms por operación",
            "# TYPE oficina_latencia_promedio_ms gauge",
        ]
        for op, datos in lats.items():
            lineas.append(f'oficina_latencia_promedio_ms{{operacion="{op}"}} {datos.get("avg_ms", 0.0)}')
        return "\n".join(lineas) + "\n"
