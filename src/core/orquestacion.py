"""Modelos de dominio, validaciones y planificación pura para orquestación multiagente.

Regla de oro #1: este módulo no importa nada de `servicios/` ni `modulos/`.
"""

from __future__ import annotations

import math
import re
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

EstadoEjecucion = Literal[
    "pendiente",
    "en_progreso",
    "completada",
    "completada_parcial",
    "fallida",
    "revisar",
    "cancelada",
]

EstadoTarea = Literal[
    "pendiente",
    "asignada",
    "en_progreso",
    "completada",
    "revisar",
    "fallida",
    "bloqueada",
    "cancelada",
]

PoliticaFallo = Literal["reintentar", "delegar", "revisar", "fallar", "continuar"]

ESTADOS_EJECUCION: tuple[str, ...] = (
    "pendiente",
    "en_progreso",
    "completada",
    "completada_parcial",
    "fallida",
    "revisar",
    "cancelada",
)

ESTADOS_TAREA: tuple[str, ...] = (
    "pendiente",
    "asignada",
    "en_progreso",
    "completada",
    "revisar",
    "fallida",
    "bloqueada",
    "cancelada",
)

ESTADOS_TAREA_TERMINALES: tuple[str, ...] = (
    "completada",
    "revisar",
    "fallida",
    "bloqueada",
    "cancelada",
)

ESTADOS_TAREA_BLOQUEANTES: tuple[str, ...] = (
    "fallida",
    "bloqueada",
    "cancelada",
    "revisar",
)

POLITICAS_FALLO: tuple[str, ...] = (
    "reintentar",
    "delegar",
    "revisar",
    "fallar",
    "continuar",
)

TIPOS_EJECUTOR: tuple[str, ...] = (
    "modulo_organizador",
    "modulo_facturas",
    "modulo_resumenes",
    "modulo_enrutador",
    "ia_generativa",
    "personalizado",
)

_RE_ID_AGENTE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def ahora_utc_iso() -> str:
    """Devuelve la marca de tiempo UTC actual en formato ISO 8601."""
    return datetime.now(timezone.utc).isoformat()


def generar_id(prefijo: str) -> str:
    """Genera un identificador único legible con prefijo."""
    return f"{prefijo}_{uuid.uuid4().hex[:12]}"


@dataclass
class ConfiguracionAgente:
    """Definición y configuración operativa de un agente dentro del catálogo."""

    id: str
    nombre: str
    rol: str
    descripcion: str = ""
    capacidades: list[str] = field(default_factory=list)
    tipo_ejecutor: str = "ia_generativa"
    habilitado: bool = True
    prioridad: int = 10
    max_reintentos: int = 2
    timeout_segundos: float = 60.0
    politica_fallo: PoliticaFallo = "delegar"
    prompt_sistema: str = ""
    modelo_preferido: str = "default"
    es_sistema: bool = False
    config_extra: dict[str, Any] = field(default_factory=dict)
    creado_en: str = field(default_factory=ahora_utc_iso)
    actualizado_en: str = field(default_factory=ahora_utc_iso)

    def tiene_capacidad(self, capacidad: str) -> bool:
        """Indica si el agente soporta la capacidad requerida."""
        objetivo = capacidad.strip().lower()
        if not objetivo:
            return False
        caps = {str(c).strip().lower() for c in self.capacidades}
        return objetivo in caps or "*" in caps

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, datos: dict[str, Any]) -> ConfiguracionAgente:
        caps_raw = datos.get("capacidades") or []
        capacidades = [str(c).strip() for c in caps_raw if str(c).strip()]
        ahora = ahora_utc_iso()
        return cls(
            id=str(datos.get("id", "")).strip(),
            nombre=str(datos.get("nombre", "")).strip(),
            rol=str(datos.get("rol", "personalizado")).strip() or "personalizado",
            descripcion=str(datos.get("descripcion", "") or ""),
            capacidades=capacidades,
            tipo_ejecutor=str(datos.get("tipo_ejecutor", "ia_generativa")).strip() or "ia_generativa",
            habilitado=bool(datos.get("habilitado", True)),
            prioridad=int(datos.get("prioridad", 10)),
            max_reintentos=int(datos.get("max_reintentos", 2)),
            timeout_segundos=float(datos.get("timeout_segundos", 60.0)),
            politica_fallo=str(datos.get("politica_fallo", "delegar")).strip() or "delegar",  # type: ignore[arg-type]
            prompt_sistema=str(datos.get("prompt_sistema", "") or ""),
            modelo_preferido=str(datos.get("modelo_preferido", "default") or "default"),
            es_sistema=bool(datos.get("es_sistema", False)),
            config_extra=dict(datos.get("config_extra") or {}),
            creado_en=str(datos.get("creado_en") or ahora),
            actualizado_en=str(datos.get("actualizado_en") or ahora),
        )


@dataclass
class TareaOrquestacion:
    """Unidad de trabajo asignable a un agente dentro de una ejecución."""

    id: str
    titulo: str
    capacidad_requerida: str
    ejecucion_id: str = ""
    agente_id: str | None = None
    agente_asignado_nombre: str = ""
    depende_de: list[str] = field(default_factory=list)
    estado: EstadoTarea = "pendiente"
    prioridad: int = 10
    intentos: int = 0
    max_reintentos: int | None = None
    timeout_segundos: float | None = None
    permitir_fallback: bool = True
    agentes_intentados: list[str] = field(default_factory=list)
    entrada: dict[str, Any] = field(default_factory=dict)
    resultado: dict[str, Any] | None = None
    error: str = ""
    tipo_error: str = ""
    creado_en: str = field(default_factory=ahora_utc_iso)
    iniciado_en: str = ""
    finalizado_en: str = ""
    duracion_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, datos: dict[str, Any], indice: int = 1) -> TareaOrquestacion:
        tid = str(datos.get("id") or f"tarea_{indice}").strip()
        deps_raw = datos.get("depende_de") or []
        deps = [str(d).strip() for d in deps_raw if str(d).strip()]
        agente_id_raw = datos.get("agente_id")
        agente_id = str(agente_id_raw).strip() if agente_id_raw else None
        max_r = datos.get("max_reintentos")
        timeout = datos.get("timeout_segundos")
        return cls(
            id=tid,
            titulo=str(datos.get("titulo") or tid).strip(),
            capacidad_requerida=str(datos.get("capacidad_requerida") or "analisis").strip(),
            ejecucion_id=str(datos.get("ejecucion_id") or ""),
            agente_id=agente_id,
            agente_asignado_nombre=str(datos.get("agente_asignado_nombre") or ""),
            depende_de=deps,
            estado=str(datos.get("estado") or "pendiente"),  # type: ignore[arg-type]
            prioridad=int(datos.get("prioridad", 10)),
            intentos=int(datos.get("intentos", 0)),
            max_reintentos=int(max_r) if max_r is not None else None,
            timeout_segundos=float(timeout) if timeout is not None else None,
            permitir_fallback=bool(datos.get("permitir_fallback", True)),
            agentes_intentados=list(datos.get("agentes_intentados") or []),
            entrada=dict(datos.get("entrada") or {}),
            resultado=dict(datos["resultado"]) if isinstance(datos.get("resultado"), dict) else datos.get("resultado"),
            error=str(datos.get("error") or ""),
            tipo_error=str(datos.get("tipo_error") or ""),
            creado_en=str(datos.get("creado_en") or ahora_utc_iso()),
            iniciado_en=str(datos.get("iniciado_en") or ""),
            finalizado_en=str(datos.get("finalizado_en") or ""),
            duracion_ms=int(datos.get("duracion_ms", 0)),
        )


@dataclass
class EventoOrquestacion:
    """Registro auditable de transición de estado, asignación o fallo."""

    ejecucion_id: str
    tipo_evento: str
    mensaje: str
    tarea_id: str | None = None
    agente_id: str | None = None
    nivel: Literal["info", "warning", "error"] = "info"
    datos: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=ahora_utc_iso)
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EjecucionOrquestacion:
    """Flujo multiagente persistido con sus tareas, estado y resumen de resultados."""

    id: str
    titulo: str
    objetivo: str = ""
    tipo: str = "plan"
    estado: EstadoEjecucion = "pendiente"
    contexto: dict[str, Any] = field(default_factory=dict)
    tareas: list[TareaOrquestacion] = field(default_factory=list)
    resumen_resultado: dict[str, Any] | None = None
    error: str = ""
    creado_en: str = field(default_factory=ahora_utc_iso)
    iniciado_en: str = ""
    finalizado_en: str = ""

    def calcular_estadisticas(self) -> dict[str, Any]:
        conteo: dict[str, int] = {estado: 0 for estado in ESTADOS_TAREA}
        for tarea in self.tareas:
            conteo[tarea.estado] = conteo.get(tarea.estado, 0) + 1
        total = len(self.tareas)
        terminadas = sum(conteo.get(e, 0) for e in ESTADOS_TAREA_TERMINALES)
        progreso_pct = round((terminadas / total) * 100.0, 1) if total else 0.0
        return {
            "total_tareas": total,
            "terminadas": terminadas,
            "progreso_pct": progreso_pct,
            "por_estado": conteo,
        }

    def to_dict(self) -> dict[str, Any]:
        datos = asdict(self)
        datos["estadisticas"] = self.calcular_estadisticas()
        return datos


def validar_agente(agente: ConfiguracionAgente) -> tuple[bool, str]:
    """Valida los campos y rangos operativos de una configuración de agente."""
    if not agente.id or not _RE_ID_AGENTE.match(agente.id):
        return (
            False,
            "El id del agente debe tener entre 1 y 64 caracteres (minúsculas, dígitos, '-' o '_').",
        )
    if not agente.nombre or not agente.nombre.strip():
        return False, "El nombre del agente es obligatorio."
    if not agente.rol or not agente.rol.strip():
        return False, "El rol del agente es obligatorio."
    if not agente.capacidades or not any(str(c).strip() for c in agente.capacidades):
        return False, "El agente debe declarar al menos una capacidad."
    if agente.tipo_ejecutor not in TIPOS_EJECUTOR:
        return (
            False,
            f"tipo_ejecutor inválido ({agente.tipo_ejecutor!r}). Válidos: {', '.join(TIPOS_EJECUTOR)}.",
        )
    if agente.politica_fallo not in POLITICAS_FALLO:
        return (
            False,
            f"politica_fallo inválida ({agente.politica_fallo!r}). Válidas: {', '.join(POLITICAS_FALLO)}.",
        )
    if isinstance(agente.prioridad, bool) or not isinstance(agente.prioridad, int):
        return False, "La prioridad del agente debe ser un entero."
    if isinstance(agente.max_reintentos, bool) or not isinstance(agente.max_reintentos, int) or agente.max_reintentos < 0:
        return False, "max_reintentos debe ser un entero mayor o igual a 0."
    if (
        isinstance(agente.timeout_segundos, bool)
        or not isinstance(agente.timeout_segundos, (int, float))
        or not math.isfinite(agente.timeout_segundos)
        or agente.timeout_segundos <= 0
    ):
        return False, "timeout_segundos debe ser un número finito mayor a cero."
    return True, ""


def validar_grafo_tareas(tareas: list[TareaOrquestacion]) -> tuple[bool, str, list[str]]:
    """Valida unicidad, referencias y ausencia de ciclos en el DAG de tareas.

    Retorna `(es_valido, mensaje_error, orden_topologico)`.
    """
    if not tareas:
        return False, "La ejecución debe incluir al menos una tarea.", []

    ids_vistos: set[str] = set()
    por_id: dict[str, TareaOrquestacion] = {}
    for tarea in tareas:
        tid = tarea.id.strip()
        if not tid:
            return False, "Todas las tareas deben tener un id no vacío.", []
        if tid in ids_vistos:
            return False, f"ID de tarea duplicado en el plan: {tid!r}.", []
        if not tarea.titulo or not tarea.titulo.strip():
            return False, f"La tarea {tid!r} debe tener un título no vacío.", []
        if not tarea.capacidad_requerida or not tarea.capacidad_requerida.strip():
            return False, f"La tarea {tid!r} debe indicar una capacidad_requerida.", []
        if tarea.max_reintentos is not None and tarea.max_reintentos < 0:
            return False, f"La tarea {tid!r} tiene max_reintentos negativo.", []
        if tarea.timeout_segundos is not None and (
            not math.isfinite(tarea.timeout_segundos) or tarea.timeout_segundos <= 0
        ):
            return False, f"La tarea {tid!r} tiene timeout_segundos inválido.", []
        ids_vistos.add(tid)
        por_id[tid] = tarea

    grado_entrada: dict[str, int] = {tid: 0 for tid in por_id}
    sucesores: dict[str, list[str]] = {tid: [] for tid in por_id}

    for tid, tarea in por_id.items():
        deps_unicas: list[str] = []
        for dep in tarea.depende_de:
            if dep == tid:
                return False, f"La tarea {tid!r} no puede depender de sí misma.", []
            if dep not in por_id:
                return False, f"La tarea {tid!r} depende de una tarea inexistente: {dep!r}.", []
            if dep not in deps_unicas:
                deps_unicas.append(dep)
                sucesores[dep].append(tid)
                grado_entrada[tid] += 1
        tarea.depende_de = deps_unicas

    cola: deque[str] = deque(sorted(tid for tid, g in grado_entrada.items() if g == 0))
    orden: list[str] = []
    while cola:
        actual = cola.popleft()
        orden.append(actual)
        for sig in sorted(sucesores[actual]):
            grado_entrada[sig] -= 1
            if grado_entrada[sig] == 0:
                cola.append(sig)

    if len(orden) != len(por_id):
        restantes = sorted(tid for tid in por_id if tid not in set(orden))
        return False, f"Se detectó un ciclo de dependencias entre tareas: {', '.join(restantes)}.", []

    return True, "", orden


def seleccionar_agente_para_tarea(
    tarea: TareaOrquestacion,
    agentes: list[ConfiguracionAgente],
    excluir_ids: set[str] | None = None,
) -> tuple[ConfiguracionAgente | None, str]:
    """Selecciona el mejor agente habilitado para ejecutar una tarea."""
    excluidos = excluir_ids or set()
    por_id = {a.id: a for a in agentes}

    if tarea.agente_id and tarea.agente_id not in excluidos:
        solicitado = por_id.get(tarea.agente_id)
        if solicitado is None:
            if not tarea.permitir_fallback:
                return None, f"El agente solicitado {tarea.agente_id!r} no existe en el catálogo."
        elif not solicitado.habilitado:
            if not tarea.permitir_fallback:
                return None, f"El agente solicitado {tarea.agente_id!r} está deshabilitado."
        elif not solicitado.tiene_capacidad(tarea.capacidad_requerida):
            if not tarea.permitir_fallback:
                return (
                    None,
                    f"El agente {tarea.agente_id!r} no posee la capacidad {tarea.capacidad_requerida!r}.",
                )
        else:
            return solicitado, "asignacion_directa"

    candidatos = [
        a
        for a in agentes
        if a.habilitado
        and a.id not in excluidos
        and a.tiene_capacidad(tarea.capacidad_requerida)
    ]
    if not candidatos:
        if tarea.agente_id and tarea.agente_id in por_id and not por_id[tarea.agente_id].habilitado:
            return None, (
                f"El agente {tarea.agente_id!r} está deshabilitado y no hay otro agente habilitado "
                f"para la capacidad {tarea.capacidad_requerida!r}."
            )
        return None, f"No hay ningún agente habilitado con capacidad {tarea.capacidad_requerida!r}."

    candidatos.sort(key=lambda a: (a.prioridad, a.id))
    motivo = "fallback_capacidad" if excluidos or tarea.agente_id else "enrutamiento_capacidad"
    return candidatos[0], motivo
