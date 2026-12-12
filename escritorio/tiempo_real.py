"""Bus de eventos en tiempo real (SSE) y vigilante de carpeta entrada/ para el servidor."""

from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


def formato_sse(evento: str, datos: dict[str, Any], event_id: int | None = None) -> str:
    """Serializa un evento en formato Server-Sent Events (SSE)."""
    lineas: list[str] = []
    if event_id is not None:
        lineas.append(f"id: {event_id}")
    if evento:
        lineas.append(f"event: {evento}")
    cuerpo = json.dumps(datos, ensure_ascii=False)
    for linea in cuerpo.splitlines() or ["{}"]:
        lineas.append(f"data: {linea}")
    return "\n".join(lineas) + "\n\n"


class CentroEventosTiempoReal:
    """Pub-sub seguro entre hilos para transmitir progreso del pipeline en vivo."""

    def __init__(self, max_eventos: int = 200) -> None:
        self._lock = threading.Lock()
        self._ultimo_id = 0
        self._eventos: deque[dict[str, Any]] = deque(maxlen=max_eventos)
        self._suscriptores: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        self.vigilancia_activa = False
        self._lote: dict[str, Any] = self._estado_lote_vacio()

    @staticmethod
    def _estado_lote_vacio() -> dict[str, Any]:
        return {
            "ejecutando": False,
            "origen": "",
            "total": 0,
            "procesados": 0,
            "porcentaje": 0,
            "ok": 0,
            "revisar": 0,
            "error": 0,
            "archivo_actual": "",
            "archivos": {},
            "actualizado_en": "",
        }

    def _actualizar_estado(self, evento: dict[str, Any]) -> None:
        tipo = str(evento.get("tipo", ""))
        ahora = str(evento.get("timestamp_utc") or datetime.now(timezone.utc).isoformat())
        self._lote["actualizado_en"] = ahora

        if tipo == "vigilancia_estado":
            self.vigilancia_activa = bool(evento.get("activo", False))
            return

        if tipo == "lote_iniciado":
            archivos = {}
            for nombre in evento.get("archivos") or []:
                archivos[str(nombre)] = {
                    "archivo": str(nombre),
                    "estado": "pendiente",
                    "categoria": None,
                    "mensaje": "",
                    "pasos": {
                        "organizador": {"estado": "pendiente", "mensaje": ""},
                        "procesamiento": {"estado": "pendiente", "mensaje": ""},
                        "integraciones": {"estado": "pendiente", "mensaje": ""},
                    },
                }
            total = int(evento.get("total", len(archivos)))
            self._lote.update(
                ejecutando=total > 0,
                origen=str(evento.get("origen") or "manual"),
                total=total,
                procesados=0,
                porcentaje=0 if total > 0 else 100,
                ok=0,
                revisar=0,
                error=0,
                archivo_actual="",
                archivos=archivos,
            )
            return

        nombre = str(evento.get("archivo") or "")
        if tipo == "archivo_iniciado" and nombre:
            self._lote["archivo_actual"] = nombre
            if not self._lote["ejecutando"]:
                self._lote["ejecutando"] = True
                if self._lote["total"] == 0:
                    self._lote["total"] = 1
            self._lote["archivos"][nombre] = {
                "archivo": nombre,
                "estado": "procesando",
                "categoria": None,
                "mensaje": str(evento.get("mensaje") or "Iniciando..."),
                "pasos": {
                    "organizador": {"estado": "en_progreso", "mensaje": "Clasificando..."},
                    "procesamiento": {"estado": "pendiente", "mensaje": ""},
                    "integraciones": {"estado": "pendiente", "mensaje": ""},
                },
            }
            return

        if tipo in ("paso_iniciado", "paso_completado") and nombre:
            reg = self._lote["archivos"].setdefault(
                nombre,
                {
                    "archivo": nombre,
                    "estado": "procesando",
                    "categoria": None,
                    "mensaje": "",
                    "pasos": {
                        "organizador": {"estado": "pendiente", "mensaje": ""},
                        "procesamiento": {"estado": "pendiente", "mensaje": ""},
                        "integraciones": {"estado": "pendiente", "mensaje": ""},
                    },
                },
            )
            paso = str(evento.get("paso") or "")
            if paso in reg["pasos"]:
                reg["pasos"][paso] = {
                    "estado": str(evento.get("estado_paso") or "en_progreso"),
                    "mensaje": str(evento.get("mensaje") or ""),
                    "categoria": evento.get("categoria"),
                    "confianza": evento.get("confianza"),
                    "webhook_enviado": evento.get("webhook_enviado"),
                    "webhook_status": evento.get("webhook_status"),
                    "webhook_error": evento.get("webhook_error"),
                }
            if evento.get("categoria"):
                reg["categoria"] = evento["categoria"]
            if tipo == "paso_completado" and paso == "organizador" and evento.get("estado_paso") in ("revisar", "error"):
                reg["pasos"]["procesamiento"] = {"estado": "omitido", "mensaje": "Omitido"}
                if reg["pasos"]["integraciones"]["estado"] == "pendiente":
                    reg["pasos"]["integraciones"] = {"estado": "omitido", "mensaje": "Sin despacho"}
            return

        if tipo == "archivo_completado" and nombre:
            reg = self._lote["archivos"].setdefault(
                nombre,
                {
                    "archivo": nombre,
                    "estado": str(evento.get("estado") or "ok"),
                    "categoria": evento.get("categoria"),
                    "mensaje": "",
                    "pasos": {
                        "organizador": {"estado": "ok", "mensaje": ""},
                        "procesamiento": {"estado": "ok", "mensaje": ""},
                        "integraciones": {"estado": "ok", "mensaje": ""},
                    },
                },
            )
            reg["estado"] = str(evento.get("estado") or "ok")
            reg["categoria"] = evento.get("categoria") or reg.get("categoria")
            reg["mensaje"] = str(evento.get("mensaje") or "")
            if evento.get("webhook") is not None:
                reg["webhook"] = evento.get("webhook")
            return

        if tipo == "lote_progreso":
            self._lote["procesados"] = int(evento.get("procesados", self._lote["procesados"]))
            self._lote["total"] = int(evento.get("total", self._lote["total"]))
            self._lote["porcentaje"] = int(evento.get("porcentaje", self._lote["porcentaje"]))
            est = str(evento.get("estado") or "")
            if est in ("ok", "revisar", "error"):
                self._lote[est] = int(self._lote.get(est, 0)) + 1
            return

        if tipo == "lote_completado":
            self._lote["ejecutando"] = False
            self._lote["archivo_actual"] = ""
            total = int(evento.get("total", self._lote["total"]))
            self._lote["total"] = total
            self._lote["procesados"] = total
            self._lote["porcentaje"] = 100
            self._lote["ok"] = int(evento.get("ok", self._lote["ok"]))
            self._lote["revisar"] = int(evento.get("revisar", self._lote["revisar"]))
            self._lote["error"] = int(evento.get("error", self._lote["error"]))

    def publicar(self, evento: dict[str, Any]) -> dict[str, Any]:
        """Publica un evento a todos los clientes SSE conectados."""
        payload = copy.deepcopy(evento)
        payload.setdefault("timestamp_utc", datetime.now(timezone.utc).isoformat())
        with self._lock:
            self._ultimo_id += 1
            payload["id"] = self._ultimo_id
            self._actualizar_estado(payload)
            self._eventos.append(payload)
            suscriptores = list(self._suscriptores)

        for loop, cola in suscriptores:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._encolar_sin_bloquear, cola, payload)
            except RuntimeError:
                pass
        return payload

    @staticmethod
    def _encolar_sin_bloquear(cola: asyncio.Queue[dict[str, Any]], payload: dict[str, Any]) -> None:
        if cola.full():
            try:
                cola.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            cola.put_nowait(payload)
        except asyncio.QueueFull:
            pass

    def suscribir(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[dict[str, Any]]:
        cola: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._suscriptores.append((loop, cola))
        return cola

    def desuscribir(self, cola: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._suscriptores = [(lp, q) for lp, q in self._suscriptores if q is not cola]

    def eventos_desde(self, ultimo_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(ev) for ev in self._eventos if int(ev.get("id", 0)) > ultimo_id]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ultimo_id": self._ultimo_id,
                "vigilancia_activa": self.vigilancia_activa,
                "lote": copy.deepcopy(self._lote),
                "eventos_recientes": [copy.deepcopy(ev) for ev in list(self._eventos)[-30:]],
            }


class VigilanteEntrada:
    """Vigilante ligero multiplataforma (sin depender de inotify) para `entrada/`."""

    def __init__(
        self,
        dir_entrada: Path,
        es_procesable: Callable[[Path], bool],
        al_detectar: Callable[[Path], None],
        al_cambiar_estado: Callable[[bool], None] | None = None,
        intervalo: float = 1.0,
    ) -> None:
        self.dir_entrada = dir_entrada
        self._es_procesable = es_procesable
        self._al_detectar = al_detectar
        self._al_cambiar_estado = al_cambiar_estado
        self.intervalo = max(0.05, float(intervalo))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._hilo: threading.Thread | None = None
        self._tamanos_previos: dict[str, int] = {}

    @property
    def activo(self) -> bool:
        with self._lock:
            return self._hilo is not None and self._hilo.is_alive() and not self._stop_event.is_set()

    def iniciar(self) -> bool:
        with self._lock:
            if self._hilo is not None and self._hilo.is_alive() and not self._stop_event.is_set():
                return True
            self._stop_event.clear()
            self._tamanos_previos.clear()
            self._hilo = threading.Thread(target=self._bucle, name="vigilante-entrada", daemon=True)
            self._hilo.start()
        if self._al_cambiar_estado:
            self._al_cambiar_estado(True)
        return True

    def detener(self) -> bool:
        hilo: threading.Thread | None = None
        with self._lock:
            self._stop_event.set()
            hilo = self._hilo
        if hilo is not None and hilo.is_alive():
            hilo.join(timeout=2.0)
        with self._lock:
            self._hilo = None
            self._tamanos_previos.clear()
        if self._al_cambiar_estado:
            self._al_cambiar_estado(False)
        return False

    def _bucle(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.revisar_una_vez()
            except Exception:
                pass
            self._stop_event.wait(self.intervalo)

    def revisar_una_vez(self) -> list[str]:
        """Escanea `entrada/` y procesa archivos cuyo tamaño se haya estabilizado."""
        if not self.dir_entrada.exists():
            return []
        procesados: list[str] = []
        actuales: dict[str, int] = {}
        for ruta in sorted(self.dir_entrada.iterdir(), key=lambda p: p.name.lower()):
            if self._stop_event.is_set():
                break
            if not self._es_procesable(ruta):
                continue
            try:
                tam = ruta.stat().st_size
            except OSError:
                continue
            clave = str(ruta.resolve())
            actuales[clave] = tam
            if self._tamanos_previos.get(clave) == tam:
                procesados.append(ruta.name)
                try:
                    self._al_detectar(ruta)
                except Exception:
                    pass
                actuales.pop(clave, None)
        self._tamanos_previos = actuales
        return procesados
