"""Persistencia SQLite para catálogo de agentes, ejecuciones, tareas y eventos."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from src.core.orquestacion import (
    ConfiguracionAgente,
    EjecucionOrquestacion,
    EventoOrquestacion,
    TareaOrquestacion,
    ahora_utc_iso,
    validar_agente,
)


def agentes_por_defecto() -> list[ConfiguracionAgente]:
    """Catálogo inicial de agentes especializados de Oficina Automática."""
    ahora = ahora_utc_iso()
    return [
        ConfiguracionAgente(
            id="organizador",
            nombre="Agente Organizador",
            rol="clasificador",
            descripcion="Clasifica archivos de entrada en facturas, tickets, documentos o revisar usando vista previa e IA.",
            capacidades=["clasificar", "ocr", "pdf", "texto", "imagen"],
            tipo_ejecutor="modulo_organizador",
            habilitado=True,
            prioridad=10,
            max_reintentos=2,
            timeout_segundos=60.0,
            politica_fallo="revisar",
            prompt_sistema="Clasifica archivos administrativos con alta precisión sin borrar ningún archivo.",
            es_sistema=True,
            creado_en=ahora,
            actualizado_en=ahora,
        ),
        ConfiguracionAgente(
            id="lector_facturas",
            nombre="Agente Lector de Facturas",
            rol="extractor_contable",
            descripcion="Extrae datos contables de facturas y tickets, valida subtotal + impuestos = total y persiste en gastos.xlsx.",
            capacidades=["facturas", "tickets", "extraer_factura", "cuadre_contable"],
            tipo_ejecutor="modulo_facturas",
            habilitado=True,
            prioridad=10,
            max_reintentos=2,
            timeout_segundos=90.0,
            politica_fallo="revisar",
            prompt_sistema="Extrae montos contables exactos y verifica cuadre con tolerancia de ±$0.01.",
            es_sistema=True,
            creado_en=ahora,
            actualizado_en=ahora,
        ),
        ConfiguracionAgente(
            id="generador_resumenes",
            nombre="Agente de Resúmenes",
            rol="resumidor",
            descripcion="Divide documentos extensos en bloques, genera resumen de 10 líneas y 5 preguntas de estudio en Markdown.",
            capacidades=["resumenes", "generar_resumen", "documentos", "estudio"],
            tipo_ejecutor="modulo_resumenes",
            habilitado=True,
            prioridad=10,
            max_reintentos=2,
            timeout_segundos=120.0,
            politica_fallo="revisar",
            prompt_sistema="Resume documentos largos preservando precisión técnica y preguntas útiles de estudio.",
            es_sistema=True,
            creado_en=ahora,
            actualizado_en=ahora,
        ),
        ConfiguracionAgente(
            id="enrutador",
            nombre="Agente Enrutador y Webhooks",
            rol="enrutador",
            descripcion="Verifica señales fiscales vs punto de venta y despacha comprobantes clasificados por webhook.",
            capacidades=["enrutar", "enrutar_comprobante", "webhooks"],
            tipo_ejecutor="modulo_enrutador",
            habilitado=True,
            prioridad=10,
            max_reintentos=2,
            timeout_segundos=60.0,
            politica_fallo="revisar",
            prompt_sistema="Distingue facturas fiscales de tickets de compra y asegura entregas confiables.",
            es_sistema=True,
            creado_en=ahora,
            actualizado_en=ahora,
        ),
        ConfiguracionAgente(
            id="analista_ia",
            nombre="Agente Analista IA",
            rol="analista",
            descripcion="Agente generativo multi-propósito para análisis, auditoría, síntesis y tareas personalizadas.",
            capacidades=["analisis", "auditoria", "sintesis", "redaccion", "personalizado"],
            tipo_ejecutor="ia_generativa",
            habilitado=True,
            prioridad=50,
            max_reintentos=2,
            timeout_segundos=90.0,
            politica_fallo="delegar",
            prompt_sistema=(
                "Eres un agente analista de Oficina Automática. Responde de forma concisa, "
                "estructurada en JSON válido con claves 'resumen', 'hallazgos' y 'acciones'."
            ),
            es_sistema=True,
            creado_en=ahora,
            actualizado_en=ahora,
        ),
    ]


class AlmacenOrquestacion:
    """Repositorio SQLite thread-safe para el subsistema de orquestación multiagente."""

    def __init__(self, ruta_db: Path) -> None:
        self.ruta_db = Path(ruta_db)
        self._lock = threading.RLock()
        self.inicializar()

    @contextmanager
    def _conexion(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.ruta_db.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.ruta_db), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def inicializar(self) -> None:
        """Crea el esquema si no existe y siembra el catálogo base de agentes."""
        with self._conexion() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS agentes (
                    id TEXT PRIMARY KEY,
                    nombre TEXT NOT NULL,
                    rol TEXT NOT NULL,
                    descripcion TEXT NOT NULL DEFAULT '',
                    capacidades_json TEXT NOT NULL,
                    tipo_ejecutor TEXT NOT NULL,
                    habilitado INTEGER NOT NULL DEFAULT 1,
                    prioridad INTEGER NOT NULL DEFAULT 10,
                    max_reintentos INTEGER NOT NULL DEFAULT 2,
                    timeout_segundos REAL NOT NULL DEFAULT 60.0,
                    politica_fallo TEXT NOT NULL DEFAULT 'delegar',
                    prompt_sistema TEXT NOT NULL DEFAULT '',
                    modelo_preferido TEXT NOT NULL DEFAULT 'default',
                    es_sistema INTEGER NOT NULL DEFAULT 0,
                    config_extra_json TEXT NOT NULL DEFAULT '{}',
                    creado_en TEXT NOT NULL,
                    actualizado_en TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ejecuciones (
                    id TEXT PRIMARY KEY,
                    titulo TEXT NOT NULL,
                    objetivo TEXT NOT NULL DEFAULT '',
                    tipo TEXT NOT NULL DEFAULT 'plan',
                    estado TEXT NOT NULL DEFAULT 'pendiente',
                    contexto_json TEXT NOT NULL DEFAULT '{}',
                    resumen_resultado_json TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    creado_en TEXT NOT NULL,
                    iniciado_en TEXT NOT NULL DEFAULT '',
                    finalizado_en TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS tareas (
                    id TEXT NOT NULL,
                    ejecucion_id TEXT NOT NULL,
                    orden INTEGER NOT NULL DEFAULT 0,
                    titulo TEXT NOT NULL,
                    capacidad_requerida TEXT NOT NULL,
                    agente_id TEXT,
                    agente_asignado_nombre TEXT NOT NULL DEFAULT '',
                    depende_de_json TEXT NOT NULL DEFAULT '[]',
                    estado TEXT NOT NULL DEFAULT 'pendiente',
                    prioridad INTEGER NOT NULL DEFAULT 10,
                    intentos INTEGER NOT NULL DEFAULT 0,
                    max_reintentos INTEGER,
                    timeout_segundos REAL,
                    permitir_fallback INTEGER NOT NULL DEFAULT 1,
                    agentes_intentados_json TEXT NOT NULL DEFAULT '[]',
                    entrada_json TEXT NOT NULL DEFAULT '{}',
                    resultado_json TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    tipo_error TEXT NOT NULL DEFAULT '',
                    creado_en TEXT NOT NULL,
                    iniciado_en TEXT NOT NULL DEFAULT '',
                    finalizado_en TEXT NOT NULL DEFAULT '',
                    duracion_ms INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (ejecucion_id, id),
                    FOREIGN KEY (ejecucion_id) REFERENCES ejecuciones(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS eventos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ejecucion_id TEXT NOT NULL,
                    tarea_id TEXT,
                    agente_id TEXT,
                    tipo_evento TEXT NOT NULL,
                    nivel TEXT NOT NULL DEFAULT 'info',
                    mensaje TEXT NOT NULL DEFAULT '',
                    datos_json TEXT NOT NULL DEFAULT '{}',
                    timestamp TEXT NOT NULL,
                    FOREIGN KEY (ejecucion_id) REFERENCES ejecuciones(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_tareas_ejecucion ON tareas(ejecucion_id, orden);
                CREATE INDEX IF NOT EXISTS idx_eventos_ejecucion ON eventos(ejecucion_id, id);
                """
            )
        self.asegurar_agentes_por_defecto()

    # ── Catálogo de agentes ───────────────────────────────────────────────

    def asegurar_agentes_por_defecto(self) -> None:
        """Inserta los agentes del sistema faltantes sin sobrescribir configuraciones existentes."""
        with self._conexion() as conn:
            existentes = {
                row["id"] for row in conn.execute("SELECT id FROM agentes").fetchall()
            }
            for agente in agentes_por_defecto():
                if agente.id not in existentes:
                    self._upsert_agente_conn(conn, agente)

    def restablecer_agentes_por_defecto(self) -> list[ConfiguracionAgente]:
        """Restaura los valores predeterminados de los agentes de sistema."""
        with self._conexion() as conn:
            for agente in agentes_por_defecto():
                self._upsert_agente_conn(conn, agente)
        return self.listar_agentes()

    def _upsert_agente_conn(self, conn: sqlite3.Connection, agente: ConfiguracionAgente) -> None:
        conn.execute(
            """
            INSERT INTO agentes (
                id, nombre, rol, descripcion, capacidades_json, tipo_ejecutor,
                habilitado, prioridad, max_reintentos, timeout_segundos,
                politica_fallo, prompt_sistema, modelo_preferido, es_sistema,
                config_extra_json, creado_en, actualizado_en
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                nombre = excluded.nombre,
                rol = excluded.rol,
                descripcion = excluded.descripcion,
                capacidades_json = excluded.capacidades_json,
                tipo_ejecutor = excluded.tipo_ejecutor,
                habilitado = excluded.habilitado,
                prioridad = excluded.prioridad,
                max_reintentos = excluded.max_reintentos,
                timeout_segundos = excluded.timeout_segundos,
                politica_fallo = excluded.politica_fallo,
                prompt_sistema = excluded.prompt_sistema,
                modelo_preferido = excluded.modelo_preferido,
                es_sistema = excluded.es_sistema,
                config_extra_json = excluded.config_extra_json,
                actualizado_en = excluded.actualizado_en
            """,
            (
                agente.id,
                agente.nombre,
                agente.rol,
                agente.descripcion,
                json.dumps(agente.capacidades, ensure_ascii=False),
                agente.tipo_ejecutor,
                1 if agente.habilitado else 0,
                agente.prioridad,
                agente.max_reintentos,
                float(agente.timeout_segundos),
                agente.politica_fallo,
                agente.prompt_sistema,
                agente.modelo_preferido,
                1 if agente.es_sistema else 0,
                json.dumps(agente.config_extra, ensure_ascii=False),
                agente.creado_en,
                agente.actualizado_en,
            ),
        )

    @staticmethod
    def _row_a_agente(row: sqlite3.Row) -> ConfiguracionAgente:
        return ConfiguracionAgente(
            id=row["id"],
            nombre=row["nombre"],
            rol=row["rol"],
            descripcion=row["descripcion"],
            capacidades=json.loads(row["capacidades_json"] or "[]"),
            tipo_ejecutor=row["tipo_ejecutor"],
            habilitado=bool(row["habilitado"]),
            prioridad=int(row["prioridad"]),
            max_reintentos=int(row["max_reintentos"]),
            timeout_segundos=float(row["timeout_segundos"]),
            politica_fallo=row["politica_fallo"],
            prompt_sistema=row["prompt_sistema"],
            modelo_preferido=row["modelo_preferido"],
            es_sistema=bool(row["es_sistema"]),
            config_extra=json.loads(row["config_extra_json"] or "{}"),
            creado_en=row["creado_en"],
            actualizado_en=row["actualizado_en"],
        )

    def guardar_agente(self, agente: ConfiguracionAgente) -> ConfiguracionAgente:
        valido, motivo = validar_agente(agente)
        if not valido:
            raise ValueError(motivo)
        agente.actualizado_en = ahora_utc_iso()
        with self._conexion() as conn:
            existente = conn.execute(
                "SELECT creado_en, es_sistema FROM agentes WHERE id = ?", (agente.id,)
            ).fetchone()
            if existente:
                agente.creado_en = existente["creado_en"]
                if existente["es_sistema"]:
                    agente.es_sistema = True
            self._upsert_agente_conn(conn, agente)
        return agente

    def obtener_agente(self, agente_id: str) -> ConfiguracionAgente | None:
        with self._conexion() as conn:
            row = conn.execute("SELECT * FROM agentes WHERE id = ?", (agente_id,)).fetchone()
            return self._row_a_agente(row) if row else None

    def listar_agentes(
        self,
        solo_habilitados: bool = False,
        capacidad: str | None = None,
    ) -> list[ConfiguracionAgente]:
        with self._conexion() as conn:
            sql = "SELECT * FROM agentes"
            params: tuple[Any, ...] = ()
            if solo_habilitados:
                sql += " WHERE habilitado = 1"
            sql += " ORDER BY prioridad ASC, id ASC"
            rows = conn.execute(sql, params).fetchall()
        agentes = [self._row_a_agente(r) for r in rows]
        if capacidad:
            agentes = [a for a in agentes if a.tiene_capacidad(capacidad)]
        return agentes

    def eliminar_agente(self, agente_id: str) -> bool:
        with self._conexion() as conn:
            row = conn.execute("SELECT es_sistema FROM agentes WHERE id = ?", (agente_id,)).fetchone()
            if not row:
                return False
            if row["es_sistema"]:
                raise ValueError(f"No se puede eliminar el agente del sistema {agente_id!r}; puedes deshabilitarlo.")
            conn.execute("DELETE FROM agentes WHERE id = ?", (agente_id,))
            return True

    # ── Ejecuciones y tareas ──────────────────────────────────────────────

    @staticmethod
    def _row_a_tarea(row: sqlite3.Row) -> TareaOrquestacion:
        return TareaOrquestacion(
            id=row["id"],
            ejecucion_id=row["ejecucion_id"],
            titulo=row["titulo"],
            capacidad_requerida=row["capacidad_requerida"],
            agente_id=row["agente_id"],
            agente_asignado_nombre=row["agente_asignado_nombre"],
            depende_de=json.loads(row["depende_de_json"] or "[]"),
            estado=row["estado"],
            prioridad=int(row["prioridad"]),
            intentos=int(row["intentos"]),
            max_reintentos=int(row["max_reintentos"]) if row["max_reintentos"] is not None else None,
            timeout_segundos=float(row["timeout_segundos"]) if row["timeout_segundos"] is not None else None,
            permitir_fallback=bool(row["permitir_fallback"]),
            agentes_intentados=json.loads(row["agentes_intentados_json"] or "[]"),
            entrada=json.loads(row["entrada_json"] or "{}"),
            resultado=json.loads(row["resultado_json"]) if row["resultado_json"] is not None else None,
            error=row["error"],
            tipo_error=row["tipo_error"],
            creado_en=row["creado_en"],
            iniciado_en=row["iniciado_en"],
            finalizado_en=row["finalizado_en"],
            duracion_ms=int(row["duracion_ms"]),
        )

    @staticmethod
    def _row_a_ejecucion(row: sqlite3.Row, tareas: list[TareaOrquestacion]) -> EjecucionOrquestacion:
        return EjecucionOrquestacion(
            id=row["id"],
            titulo=row["titulo"],
            objetivo=row["objetivo"],
            tipo=row["tipo"],
            estado=row["estado"],
            contexto=json.loads(row["contexto_json"] or "{}"),
            tareas=tareas,
            resumen_resultado=(
                json.loads(row["resumen_resultado_json"])
                if row["resumen_resultado_json"] is not None
                else None
            ),
            error=row["error"],
            creado_en=row["creado_en"],
            iniciado_en=row["iniciado_en"],
            finalizado_en=row["finalizado_en"],
        )

    def _insertar_tarea_conn(
        self, conn: sqlite3.Connection, ejecucion_id: str, orden: int, tarea: TareaOrquestacion
    ) -> None:
        tarea.ejecucion_id = ejecucion_id
        conn.execute(
            """
            INSERT INTO tareas (
                id, ejecucion_id, orden, titulo, capacidad_requerida, agente_id,
                agente_asignado_nombre, depende_de_json, estado, prioridad, intentos,
                max_reintentos, timeout_segundos, permitir_fallback,
                agentes_intentados_json, entrada_json, resultado_json, error,
                tipo_error, creado_en, iniciado_en, finalizado_en, duracion_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tarea.id,
                ejecucion_id,
                orden,
                tarea.titulo,
                tarea.capacidad_requerida,
                tarea.agente_id,
                tarea.agente_asignado_nombre,
                json.dumps(tarea.depende_de, ensure_ascii=False),
                tarea.estado,
                tarea.prioridad,
                tarea.intentos,
                tarea.max_reintentos,
                tarea.timeout_segundos,
                1 if tarea.permitir_fallback else 0,
                json.dumps(tarea.agentes_intentados, ensure_ascii=False),
                json.dumps(tarea.entrada, ensure_ascii=False),
                json.dumps(tarea.resultado, ensure_ascii=False) if tarea.resultado is not None else None,
                tarea.error,
                tarea.tipo_error,
                tarea.creado_en,
                tarea.iniciado_en,
                tarea.finalizado_en,
                tarea.duracion_ms,
            ),
        )

    def crear_ejecucion(self, ejecucion: EjecucionOrquestacion) -> EjecucionOrquestacion:
        with self._conexion() as conn:
            conn.execute(
                """
                INSERT INTO ejecuciones (
                    id, titulo, objetivo, tipo, estado, contexto_json,
                    resumen_resultado_json, error, creado_en, iniciado_en, finalizado_en
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ejecucion.id,
                    ejecucion.titulo,
                    ejecucion.objetivo,
                    ejecucion.tipo,
                    ejecucion.estado,
                    json.dumps(ejecucion.contexto, ensure_ascii=False),
                    (
                        json.dumps(ejecucion.resumen_resultado, ensure_ascii=False)
                        if ejecucion.resumen_resultado is not None
                        else None
                    ),
                    ejecucion.error,
                    ejecucion.creado_en,
                    ejecucion.iniciado_en,
                    ejecucion.finalizado_en,
                ),
            )
            for idx, tarea in enumerate(ejecucion.tareas):
                self._insertar_tarea_conn(conn, ejecucion.id, idx, tarea)
        return ejecucion

    def agregar_tareas(self, ejecucion_id: str, nuevas_tareas: list[TareaOrquestacion]) -> None:
        if not nuevas_tareas:
            return
        with self._conexion() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(orden), -1) AS max_orden FROM tareas WHERE ejecucion_id = ?",
                (ejecucion_id,),
            ).fetchone()
            base = int(row["max_orden"]) + 1 if row else 0
            for idx, tarea in enumerate(nuevas_tareas):
                self._insertar_tarea_conn(conn, ejecucion_id, base + idx, tarea)

    def obtener_ejecucion(self, ejecucion_id: str) -> EjecucionOrquestacion | None:
        with self._conexion() as conn:
            row_ej = conn.execute(
                "SELECT * FROM ejecuciones WHERE id = ?", (ejecucion_id,)
            ).fetchone()
            if not row_ej:
                return None
            rows_t = conn.execute(
                "SELECT * FROM tareas WHERE ejecucion_id = ? ORDER BY orden ASC",
                (ejecucion_id,),
            ).fetchall()
            tareas = [self._row_a_tarea(r) for r in rows_t]
            return self._row_a_ejecucion(row_ej, tareas)

    def listar_ejecuciones(
        self, estado: str | None = None, limite: int = 50
    ) -> list[EjecucionOrquestacion]:
        with self._conexion() as conn:
            sql = "SELECT * FROM ejecuciones"
            params: list[Any] = []
            if estado:
                sql += " WHERE estado = ?"
                params.append(estado)
            sql += " ORDER BY creado_en DESC LIMIT ?"
            params.append(max(1, int(limite)))
            rows_ej = conn.execute(sql, tuple(params)).fetchall()
            ejecuciones: list[EjecucionOrquestacion] = []
            for row_ej in rows_ej:
                rows_t = conn.execute(
                    "SELECT * FROM tareas WHERE ejecucion_id = ? ORDER BY orden ASC",
                    (row_ej["id"],),
                ).fetchall()
                ejecuciones.append(
                    self._row_a_ejecucion(row_ej, [self._row_a_tarea(r) for r in rows_t])
                )
            return ejecuciones

    def actualizar_ejecucion(self, ejecucion_id: str, **campos: Any) -> None:
        if not campos:
            return
        mapeo_json = {
            "contexto": "contexto_json",
            "resumen_resultado": "resumen_resultado_json",
        }
        columnas: list[str] = []
        valores: list[Any] = []
        for clave, valor in campos.items():
            if clave in mapeo_json:
                columnas.append(f"{mapeo_json[clave]} = ?")
                valores.append(json.dumps(valor, ensure_ascii=False) if valor is not None else None)
            else:
                columnas.append(f"{clave} = ?")
                valores.append(valor)
        valores.append(ejecucion_id)
        with self._conexion() as conn:
            conn.execute(
                f"UPDATE ejecuciones SET {', '.join(columnas)} WHERE id = ?",
                tuple(valores),
            )

    def guardar_tarea(self, tarea: TareaOrquestacion) -> None:
        with self._conexion() as conn:
            conn.execute(
                """
                UPDATE tareas SET
                    titulo = ?,
                    capacidad_requerida = ?,
                    agente_id = ?,
                    agente_asignado_nombre = ?,
                    depende_de_json = ?,
                    estado = ?,
                    prioridad = ?,
                    intentos = ?,
                    max_reintentos = ?,
                    timeout_segundos = ?,
                    permitir_fallback = ?,
                    agentes_intentados_json = ?,
                    entrada_json = ?,
                    resultado_json = ?,
                    error = ?,
                    tipo_error = ?,
                    iniciado_en = ?,
                    finalizado_en = ?,
                    duracion_ms = ?
                WHERE ejecucion_id = ? AND id = ?
                """,
                (
                    tarea.titulo,
                    tarea.capacidad_requerida,
                    tarea.agente_id,
                    tarea.agente_asignado_nombre,
                    json.dumps(tarea.depende_de, ensure_ascii=False),
                    tarea.estado,
                    tarea.prioridad,
                    tarea.intentos,
                    tarea.max_reintentos,
                    tarea.timeout_segundos,
                    1 if tarea.permitir_fallback else 0,
                    json.dumps(tarea.agentes_intentados, ensure_ascii=False),
                    json.dumps(tarea.entrada, ensure_ascii=False),
                    json.dumps(tarea.resultado, ensure_ascii=False) if tarea.resultado is not None else None,
                    tarea.error,
                    tarea.tipo_error,
                    tarea.iniciado_en,
                    tarea.finalizado_en,
                    tarea.duracion_ms,
                    tarea.ejecucion_id,
                    tarea.id,
                ),
            )

    # ── Eventos / bitácora ────────────────────────────────────────────────

    def registrar_evento(self, evento: EventoOrquestacion) -> EventoOrquestacion:
        with self._conexion() as conn:
            cur = conn.execute(
                """
                INSERT INTO eventos (
                    ejecucion_id, tarea_id, agente_id, tipo_evento, nivel, mensaje, datos_json, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evento.ejecucion_id,
                    evento.tarea_id,
                    evento.agente_id,
                    evento.tipo_evento,
                    evento.nivel,
                    evento.mensaje,
                    json.dumps(evento.datos, ensure_ascii=False),
                    evento.timestamp,
                ),
            )
            evento.id = cur.lastrowid
        return evento

    def listar_eventos(self, ejecucion_id: str, limite: int = 200) -> list[EventoOrquestacion]:
        with self._conexion() as conn:
            rows = conn.execute(
                "SELECT * FROM eventos WHERE ejecucion_id = ? ORDER BY id ASC LIMIT ?",
                (ejecucion_id, max(1, int(limite))),
            ).fetchall()
        return [
            EventoOrquestacion(
                id=int(r["id"]),
                ejecucion_id=r["ejecucion_id"],
                tarea_id=r["tarea_id"],
                agente_id=r["agente_id"],
                tipo_evento=r["tipo_evento"],
                nivel=r["nivel"],
                mensaje=r["mensaje"],
                datos=json.loads(r["datos_json"] or "{}"),
                timestamp=r["timestamp"],
            )
            for r in rows
        ]

    # ── Recuperación tras reinicio ────────────────────────────────────────

    def recuperar_ejecuciones_interrumpidas(self) -> list[str]:
        """Recupera ejecuciones que quedaron en progreso tras un cierre inesperado.

        Devuelve los IDs de ejecuciones restablecidas a estado `pendiente` para poder reanudarse.
        """
        recuperadas: list[str] = []
        with self._conexion() as conn:
            rows = conn.execute(
                "SELECT id FROM ejecuciones WHERE estado = 'en_progreso'"
            ).fetchall()
            ahora = ahora_utc_iso()
            for row in rows:
                ej_id = row["id"]
                conn.execute(
                    """
                    UPDATE tareas
                    SET estado = 'pendiente',
                        error = CASE
                            WHEN error = '' THEN 'Tarea interrumpida por reinicio del sistema; lista para reanudar.'
                            ELSE error
                        END
                    WHERE ejecucion_id = ? AND estado IN ('asignada', 'en_progreso')
                    """,
                    (ej_id,),
                )
                conn.execute(
                    "UPDATE ejecuciones SET estado = 'pendiente' WHERE id = ?",
                    (ej_id,),
                )
                conn.execute(
                    """
                    INSERT INTO eventos (
                        ejecucion_id, tarea_id, agente_id, tipo_evento, nivel, mensaje, datos_json, timestamp
                    ) VALUES (?, NULL, NULL, 'recuperacion', 'warning', ?, '{}', ?)
                    """,
                    (
                        ej_id,
                        "Ejecución recuperada tras interrupción; tareas activas devueltas a 'pendiente'.",
                        ahora,
                    ),
                )
                recuperadas.append(ej_id)
        return recuperadas
