"""Motor de orquestación multiagente para Oficina Automática.

Coordina el catálogo de agentes, la planificación y asignación de tareas
en DAG con dependencias, el seguimiento de estados/resultados en SQLite,
la recuperación ante reinicios y el manejo de fallos (reintentos, timeouts,
delegación a respaldo y envío seguro a revisión).
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from src.core.modelos import Factura
from src.core.orquestacion import (
    ESTADOS_TAREA_BLOQUEANTES,
    ConfiguracionAgente,
    EjecucionOrquestacion,
    EventoOrquestacion,
    TareaOrquestacion,
    ahora_utc_iso,
    generar_id,
    seleccionar_agente_para_tarea,
    validar_grafo_tareas,
)
from src.modulos.enrutador import enrutar_comprobante
from src.modulos.facturas import procesar_factura
from src.modulos.organizador import organizar_archivo
from src.modulos.resumenes import generar_resumen
from src.servicios.almacen_orquestacion import AlmacenOrquestacion
from src.servicios.archivos import mover_sin_sobrescribir
from src.servicios.ia import ClienteIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.webhooks import ClienteWebhooks, crear_cliente_webhooks


class ErrorOrquestacion(RuntimeError):
    """Error de configuración, planificación o estado en la orquestación."""


class ErrorEjecucionTarea(RuntimeError):
    """Error controlado durante la ejecución de una tarea por un agente."""

    def __init__(self, mensaje: str, recuperable: bool = True) -> None:
        super().__init__(mensaje)
        self.recuperable = recuperable


EjecutorPersonalizado = Callable[
    [TareaOrquestacion, ConfiguracionAgente, dict[str, Any]],
    dict[str, Any],
]


def _es_archivo_procesable_local(ruta: Path) -> bool:
    if not ruta.is_file():
        return False
    nombre = ruta.name
    if nombre.startswith(".") or nombre.startswith("~$") or nombre.lower().endswith(".tmp"):
        return False
    return True


def _serializar_valor(valor: Any) -> Any:
    if hasattr(valor, "__dataclass_fields__"):
        return asdict(valor)
    if isinstance(valor, Path):
        return str(valor)
    if isinstance(valor, dict):
        return {str(k): _serializar_valor(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_serializar_valor(v) for v in valor]
    return valor


class OrquestadorMultiagente:
    """Coordinador central de agentes, tareas, persistencia y recuperación ante fallos."""

    def __init__(
        self,
        config: Any,
        ia: ClienteIA,
        webhooks: ClienteWebhooks | None = None,
        almacen: AlmacenOrquestacion | None = None,
        ejecutores_personalizados: dict[str, EjecutorPersonalizado] | None = None,
        max_concurrencia: int = 2,
        espera_reintento: float = 0.0,
    ) -> None:
        self.config = config
        self.config.asegurar_directorios()
        self.ia = ia
        self.webhooks = webhooks or crear_cliente_webhooks(
            env_path=config.raiz / ".env",
            config_json_path=config.ruta_config_webhooks,
        )
        ruta_db = getattr(config, "ruta_db_orquestacion", config.raiz / "salida" / "orquestacion.db")
        self.almacen = almacen or AlmacenOrquestacion(ruta_db)
        self._ejecutores_personalizados: dict[str, EjecutorPersonalizado] = dict(
            ejecutores_personalizados or {}
        )
        self.max_concurrencia = max(1, int(max_concurrencia))
        self.espera_reintento = max(0.0, float(espera_reintento))

    def registrar_ejecutor(self, clave: str, ejecutor: EjecutorPersonalizado) -> None:
        """Registra un manejador Python personalizado por `agente.id` o `agente.tipo_ejecutor`."""
        self._ejecutores_personalizados[clave] = ejecutor

    # ── Catálogo y configuración de agentes ───────────────────────────────

    def listar_agentes(
        self,
        solo_habilitados: bool = False,
        capacidad: str | None = None,
    ) -> list[ConfiguracionAgente]:
        return self.almacen.listar_agentes(
            solo_habilitados=solo_habilitados,
            capacidad=capacidad,
        )

    def obtener_agente(self, agente_id: str) -> ConfiguracionAgente | None:
        return self.almacen.obtener_agente(agente_id)

    def registrar_agente(self, agente: ConfiguracionAgente | dict[str, Any]) -> ConfiguracionAgente:
        modelo = (
            agente
            if isinstance(agente, ConfiguracionAgente)
            else ConfiguracionAgente.from_dict(agente)
        )
        return self.almacen.guardar_agente(modelo)

    def actualizar_agente(self, agente_id: str, cambios: dict[str, Any]) -> ConfiguracionAgente:
        actual = self.almacen.obtener_agente(agente_id)
        if actual is None:
            raise ErrorOrquestacion(f"No existe el agente {agente_id!r} en el catálogo.")
        datos = actual.to_dict()
        for clave, valor in cambios.items():
            if clave in ("id", "es_sistema", "creado_en"):
                continue
            if clave in datos:
                datos[clave] = valor
        actualizado = ConfiguracionAgente.from_dict(datos)
        actualizado.es_sistema = actual.es_sistema
        actualizado.creado_en = actual.creado_en
        return self.almacen.guardar_agente(actualizado)

    def eliminar_agente(self, agente_id: str) -> bool:
        return self.almacen.eliminar_agente(agente_id)

    def restablecer_catalogo(self) -> list[ConfiguracionAgente]:
        return self.almacen.restablecer_agentes_por_defecto()

    # ── Creación y consulta de ejecuciones ────────────────────────────────

    def crear_ejecucion(
        self,
        titulo: str,
        tareas: list[TareaOrquestacion | dict[str, Any]],
        objetivo: str = "",
        tipo: str = "plan",
        contexto: dict[str, Any] | None = None,
    ) -> EjecucionOrquestacion:
        if not titulo or not titulo.strip():
            raise ErrorOrquestacion("El título de la ejecución es obligatorio.")

        lista_tareas = [
            t if isinstance(t, TareaOrquestacion) else TareaOrquestacion.from_dict(t, indice=i)
            for i, t in enumerate(tareas, start=1)
        ]
        valido, motivo, _ = validar_grafo_tareas(lista_tareas)
        if not valido:
            raise ErrorOrquestacion(motivo)

        ej_id = generar_id("orch")
        ahora = ahora_utc_iso()
        for t in lista_tareas:
            t.ejecucion_id = ej_id
            t.estado = "pendiente"
            t.creado_en = t.creado_en or ahora

        ejecucion = EjecucionOrquestacion(
            id=ej_id,
            titulo=titulo.strip(),
            objetivo=objetivo.strip(),
            tipo=tipo,
            estado="pendiente",
            contexto=dict(contexto or {}),
            tareas=lista_tareas,
            creado_en=ahora,
        )
        self.almacen.crear_ejecucion(ejecucion)
        self.almacen.registrar_evento(
            EventoOrquestacion(
                ejecucion_id=ej_id,
                tipo_evento="ejecucion_creada",
                nivel="info",
                mensaje=f"Ejecución creada con {len(lista_tareas)} tarea(s).",
                datos={"titulo": ejecucion.titulo, "tipo": ejecucion.tipo},
            )
        )
        return ejecucion

    def obtener_ejecucion(self, ejecucion_id: str) -> EjecucionOrquestacion | None:
        return self.almacen.obtener_ejecucion(ejecucion_id)

    def listar_ejecuciones(
        self, estado: str | None = None, limite: int = 50
    ) -> list[EjecucionOrquestacion]:
        return self.almacen.listar_ejecuciones(estado=estado, limite=limite)

    def listar_eventos(self, ejecucion_id: str, limite: int = 200) -> list[EventoOrquestacion]:
        return self.almacen.listar_eventos(ejecucion_id=ejecucion_id, limite=limite)

    def recuperar_interrumpidas(self) -> list[str]:
        return self.almacen.recuperar_ejecuciones_interrumpidas()

    # ── Planificación específica de archivos de Oficina Automática ────────

    def planificar_archivo(self, ruta_archivo: Path) -> EjecucionOrquestacion:
        """Crea un flujo multiagente adaptativo para procesar un archivo."""
        ruta = Path(ruta_archivo)
        tarea_inicial = TareaOrquestacion(
            id="clasificar",
            titulo=f"Clasificar {ruta.name}",
            capacidad_requerida="clasificar",
            entrada={"ruta_archivo": str(ruta), "nombre_archivo": ruta.name},
            prioridad=1,
        )
        return self.crear_ejecucion(
            titulo=f"Procesar {ruta.name}",
            objetivo=f"Clasificar, procesar y enrutar el archivo {ruta.name} sin pérdida de datos.",
            tipo="archivo",
            contexto={"ruta_archivo": str(ruta), "nombre_archivo": ruta.name},
            tareas=[tarea_inicial],
        )

    def orquestar_archivo(self, ruta_archivo: Path) -> EjecucionOrquestacion:
        ejecucion = self.planificar_archivo(ruta_archivo)
        return self.ejecutar(ejecucion.id)

    def orquestar_entrada(self) -> list[EjecucionOrquestacion]:
        """Orquesta en flujo multiagente todos los archivos procesables de `entrada/`."""
        self.config.asegurar_directorios()
        archivos = sorted(
            (p for p in self.config.dir_entrada.iterdir() if _es_archivo_procesable_local(p)),
            key=lambda p: p.name.lower(),
        )
        return [self.orquestar_archivo(archivo) for archivo in archivos]

    # ── Ejecución, coordinación DAG, reintentos y cancelación ─────────────

    def ejecutar(self, ejecucion_id: str) -> EjecucionOrquestacion:
        """Ejecuta las tareas pendientes de una ejecución respetando dependencias y políticas."""
        ejecucion = self.almacen.obtener_ejecucion(ejecucion_id)
        if ejecucion is None:
            raise ErrorOrquestacion(f"No se encontró la ejecución {ejecucion_id!r}.")
        if ejecucion.estado == "cancelada":
            raise ErrorOrquestacion(f"La ejecución {ejecucion_id!r} fue cancelada.")
        if ejecucion.estado == "completada":
            return ejecucion

        ahora = ahora_utc_iso()
        if not ejecucion.iniciado_en:
            ejecucion.iniciado_en = ahora
        ejecucion.estado = "en_progreso"
        self.almacen.actualizar_ejecucion(
            ejecucion_id,
            estado="en_progreso",
            iniciado_en=ejecucion.iniciado_en,
            error="",
        )
        self.almacen.registrar_evento(
            EventoOrquestacion(
                ejecucion_id=ejecucion_id,
                tipo_evento="ejecucion_iniciada",
                nivel="info",
                mensaje=f"Iniciando coordinación de '{ejecucion.titulo}'.",
            )
        )

        while True:
            ejecucion = self.almacen.obtener_ejecucion(ejecucion_id)
            if ejecucion is None:
                raise ErrorOrquestacion(f"La ejecución {ejecucion_id!r} desapareció durante el proceso.")
            if ejecucion.estado == "cancelada":
                break

            if self._bloquear_tareas_dependientes(ejecucion):
                ejecucion = self.almacen.obtener_ejecucion(ejecucion_id) or ejecucion

            listas = self._obtener_tareas_listas(ejecucion)
            if not listas:
                # Si aún hay pendientes pero ninguna lista ni bloqueada, romper ciclo defensivo
                pendientes = [t for t in ejecucion.tareas if t.estado == "pendiente"]
                for t in pendientes:
                    t.estado = "bloqueada"
                    t.error = "No fue posible resolver las dependencias pendientes."
                    t.finalizado_en = ahora_utc_iso()
                    self.almacen.guardar_tarea(t)
                break

            por_id = {t.id: t for t in ejecucion.tareas}
            if self.max_concurrencia == 1 or len(listas) == 1:
                for tarea in listas:
                    self._ejecutar_tarea_con_politicas(ejecucion, tarea, por_id)
            else:
                workers = min(self.max_concurrencia, len(listas))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futuros = [
                        pool.submit(self._ejecutar_tarea_con_politicas, ejecucion, tarea, por_id)
                        for tarea in listas
                    ]
                    for fut in futuros:
                        fut.result()

            if ejecucion.tipo == "archivo":
                ejecucion_actualizada = self.almacen.obtener_ejecucion(ejecucion_id) or ejecucion
                self._expandir_flujo_archivo(ejecucion_actualizada)

        return self._finalizar_ejecucion(ejecucion_id)

    def reintentar_ejecucion(
        self, ejecucion_id: str, solo_tarea_id: str | None = None
    ) -> EjecucionOrquestacion:
        """Reintenta las tareas fallidas, bloqueadas o en revisión sin repetir las completadas."""
        ejecucion = self.almacen.obtener_ejecucion(ejecucion_id)
        if ejecucion is None:
            raise ErrorOrquestacion(f"No se encontró la ejecución {ejecucion_id!r}.")
        if ejecucion.estado == "en_progreso":
            raise ErrorOrquestacion(f"La ejecución {ejecucion_id!r} ya está en progreso.")

        reactivadas: list[str] = []
        for tarea in ejecucion.tareas:
            if solo_tarea_id and tarea.id != solo_tarea_id:
                continue
            if tarea.estado in ("fallida", "bloqueada", "revisar", "cancelada"):
                tarea.estado = "pendiente"
                tarea.error = ""
                tarea.tipo_error = ""
                tarea.agentes_intentados = []
                tarea.finalizado_en = ""
                self.almacen.guardar_tarea(tarea)
                reactivadas.append(tarea.id)

        if not reactivadas:
            return ejecucion

        self.almacen.actualizar_ejecucion(
            ejecucion_id,
            estado="pendiente",
            finalizado_en="",
            error="",
        )
        self.almacen.registrar_evento(
            EventoOrquestacion(
                ejecucion_id=ejecucion_id,
                tipo_evento="ejecucion_reintentada",
                nivel="info",
                mensaje=f"Reintentando {len(reactivadas)} tarea(s): {', '.join(reactivadas)}.",
                datos={"tareas": reactivadas},
            )
        )
        return self.ejecutar(ejecucion_id)

    def cancelar_ejecucion(self, ejecucion_id: str, motivo: str = "Cancelada por el usuario.") -> EjecucionOrquestacion:
        ejecucion = self.almacen.obtener_ejecucion(ejecucion_id)
        if ejecucion is None:
            raise ErrorOrquestacion(f"No se encontró la ejecución {ejecucion_id!r}.")
        ahora = ahora_utc_iso()
        for tarea in ejecucion.tareas:
            if tarea.estado in ("pendiente", "asignada", "en_progreso"):
                tarea.estado = "cancelada"
                tarea.error = motivo
                tarea.finalizado_en = ahora
                self.almacen.guardar_tarea(tarea)
        self.almacen.actualizar_ejecucion(
            ejecucion_id,
            estado="cancelada",
            error=motivo,
            finalizado_en=ahora,
        )
        self.almacen.registrar_evento(
            EventoOrquestacion(
                ejecucion_id=ejecucion_id,
                tipo_evento="ejecucion_cancelada",
                nivel="warning",
                mensaje=motivo,
            )
        )
        return self.almacen.obtener_ejecucion(ejecucion_id) or ejecucion

    # ── Lógica interna de coordinación y fallos ───────────────────────────

    def _bloquear_tareas_dependientes(self, ejecucion: EjecucionOrquestacion) -> bool:
        por_id = {t.id: t for t in ejecucion.tareas}
        hubo_cambios = False
        for tarea in ejecucion.tareas:
            if tarea.estado != "pendiente":
                continue
            for dep_id in tarea.depende_de:
                dep = por_id.get(dep_id)
                if dep and dep.estado in ESTADOS_TAREA_BLOQUEANTES:
                    tarea.estado = "bloqueada"
                    tarea.error = f"Bloqueada por dependencia '{dep_id}' en estado '{dep.estado}'."
                    tarea.tipo_error = "DependenciaBloqueada"
                    tarea.finalizado_en = ahora_utc_iso()
                    self.almacen.guardar_tarea(tarea)
                    self.almacen.registrar_evento(
                        EventoOrquestacion(
                            ejecucion_id=ejecucion.id,
                            tarea_id=tarea.id,
                            tipo_evento="tarea_bloqueada",
                            nivel="warning",
                            mensaje=tarea.error,
                            datos={"dependencia": dep_id, "estado_dependencia": dep.estado},
                        )
                    )
                    hubo_cambios = True
                    break
        return hubo_cambios

    @staticmethod
    def _obtener_tareas_listas(ejecucion: EjecucionOrquestacion) -> list[TareaOrquestacion]:
        por_id = {t.id: t for t in ejecucion.tareas}
        listas: list[TareaOrquestacion] = []
        for tarea in ejecucion.tareas:
            if tarea.estado != "pendiente":
                continue
            if all(
                por_id.get(dep_id) is not None and por_id[dep_id].estado == "completada"
                for dep_id in tarea.depende_de
            ):
                listas.append(tarea)
        listas.sort(key=lambda t: (t.prioridad, t.id))
        return listas

    def _expandir_flujo_archivo(self, ejecucion: EjecucionOrquestacion) -> None:
        ids_actuales = {t.id for t in ejecucion.tareas}
        por_id = {t.id: t for t in ejecucion.tareas}
        clasif = por_id.get("clasificar")
        if clasif is None or clasif.estado != "completada" or not isinstance(clasif.resultado, dict):
            return

        categoria = str(clasif.resultado.get("categoria", "revisar"))
        ruta_destino = str(clasif.resultado.get("ruta_destino", ""))
        nuevas: list[TareaOrquestacion] = []

        if categoria in ("facturas", "tickets") and "extraer_factura" not in ids_actuales:
            nuevas.append(
                TareaOrquestacion(
                    id="extraer_factura",
                    ejecucion_id=ejecucion.id,
                    titulo=f"Extraer datos contables ({categoria})",
                    capacidad_requerida=categoria,
                    depende_de=["clasificar"],
                    entrada={"ruta_archivo": ruta_destino, "categoria": categoria},
                    prioridad=2,
                )
            )
            nuevas.append(
                TareaOrquestacion(
                    id="enrutar",
                    ejecucion_id=ejecucion.id,
                    titulo="Enrutar comprobante y webhooks",
                    capacidad_requerida="enrutar",
                    depende_de=["extraer_factura"],
                    entrada={"ruta_archivo": ruta_destino, "categoria": categoria},
                    prioridad=3,
                )
            )
        elif categoria == "documentos" and "generar_resumen" not in ids_actuales:
            nuevas.append(
                TareaOrquestacion(
                    id="generar_resumen",
                    ejecucion_id=ejecucion.id,
                    titulo="Generar resumen y preguntas de estudio",
                    capacidad_requerida="resumenes",
                    depende_de=["clasificar"],
                    entrada={"ruta_archivo": ruta_destino},
                    prioridad=2,
                )
            )

        if nuevas:
            self.almacen.agregar_tareas(ejecucion.id, nuevas)
            self.almacen.registrar_evento(
                EventoOrquestacion(
                    ejecucion_id=ejecucion.id,
                    tipo_evento="plan_expandido",
                    nivel="info",
                    mensaje=f"Flujo adaptado para categoría '{categoria}': +{len(nuevas)} tarea(s).",
                    datos={"categoria": categoria, "tareas": [t.id for t in nuevas]},
                )
            )

    def _ejecutar_tarea_con_politicas(
        self,
        ejecucion: EjecucionOrquestacion,
        tarea: TareaOrquestacion,
        por_id: dict[str, TareaOrquestacion],
    ) -> None:
        agentes = self.almacen.listar_agentes()
        agente, motivo_sel = seleccionar_agente_para_tarea(
            tarea,
            agentes,
            excluir_ids=set(tarea.agentes_intentados),
        )
        if agente is None:
            tarea.estado = "fallida"
            tarea.error = motivo_sel
            tarea.tipo_error = "SinAgenteDisponible"
            tarea.finalizado_en = ahora_utc_iso()
            self.almacen.guardar_tarea(tarea)
            self.almacen.registrar_evento(
                EventoOrquestacion(
                    ejecucion_id=ejecucion.id,
                    tarea_id=tarea.id,
                    tipo_evento="tarea_fallida",
                    nivel="error",
                    mensaje=motivo_sel,
                    datos={"tipo_error": tarea.tipo_error},
                )
            )
            return

        resultados_deps = {
            dep_id: por_id[dep_id].resultado
            for dep_id in tarea.depende_de
            if dep_id in por_id and por_id[dep_id].resultado is not None
        }
        inicio_total = time.monotonic()

        while agente is not None:
            tarea.agente_id = agente.id
            tarea.agente_asignado_nombre = agente.nombre
            tarea.estado = "asignada"
            self.almacen.guardar_tarea(tarea)
            self.almacen.registrar_evento(
                EventoOrquestacion(
                    ejecucion_id=ejecucion.id,
                    tarea_id=tarea.id,
                    agente_id=agente.id,
                    tipo_evento="tarea_asignada",
                    nivel="info",
                    mensaje=f"Tarea '{tarea.titulo}' asignada a {agente.nombre} ({motivo_sel}).",
                    datos={"motivo": motivo_sel},
                )
            )

            max_reintentos = (
                tarea.max_reintentos if tarea.max_reintentos is not None else agente.max_reintentos
            )
            timeout = (
                tarea.timeout_segundos
                if tarea.timeout_segundos is not None
                else agente.timeout_segundos
            )
            ultimo_error = ""
            ultimo_tipo = ""

            for intento_idx in range(max_reintentos + 1):
                tarea.intentos += 1
                tarea.estado = "en_progreso"
                if not tarea.iniciado_en:
                    tarea.iniciado_en = ahora_utc_iso()
                self.almacen.guardar_tarea(tarea)
                self.almacen.registrar_evento(
                    EventoOrquestacion(
                        ejecucion_id=ejecucion.id,
                        tarea_id=tarea.id,
                        agente_id=agente.id,
                        tipo_evento="tarea_iniciada",
                        nivel="info",
                        mensaje=f"Ejecutando intento #{tarea.intentos} con agente {agente.id!r}.",
                        datos={"intento": tarea.intentos, "max_reintentos": max_reintentos},
                    )
                )

                try:
                    resultado = self._invocar_con_timeout(
                        tarea=tarea,
                        agente=agente,
                        resultados_dependencias=resultados_deps,
                        timeout=timeout,
                    )
                    duracion = int((time.monotonic() - inicio_total) * 1000)
                    tarea.duracion_ms = duracion
                    tarea.finalizado_en = ahora_utc_iso()
                    tarea.resultado = _serializar_valor(resultado)

                    if isinstance(resultado, dict) and resultado.get("estado_modulo") == "revisar":
                        tarea.estado = "revisar"
                        tarea.error = str(resultado.get("mensaje") or "Enviado a revisión humana.")
                        tarea.tipo_error = "RequiereRevision"
                        self.almacen.guardar_tarea(tarea)
                        self.almacen.registrar_evento(
                            EventoOrquestacion(
                                ejecucion_id=ejecucion.id,
                                tarea_id=tarea.id,
                                agente_id=agente.id,
                                tipo_evento="tarea_revisar",
                                nivel="warning",
                                mensaje=tarea.error,
                                datos={"resultado": tarea.resultado},
                            )
                        )
                        return

                    tarea.estado = "completada"
                    tarea.error = ""
                    tarea.tipo_error = ""
                    self.almacen.guardar_tarea(tarea)
                    self.almacen.registrar_evento(
                        EventoOrquestacion(
                            ejecucion_id=ejecucion.id,
                            tarea_id=tarea.id,
                            agente_id=agente.id,
                            tipo_evento="tarea_completada",
                            nivel="info",
                            mensaje=f"Tarea '{tarea.titulo}' completada por {agente.id!r} en {duracion} ms.",
                            datos={"duracion_ms": duracion, "intentos": tarea.intentos},
                        )
                    )
                    return

                except LimiteGastoExcedidoError as exc:
                    tarea.estado = "fallida"
                    tarea.error = str(exc)
                    tarea.tipo_error = "LimiteGastoExcedidoError"
                    tarea.finalizado_en = ahora_utc_iso()
                    tarea.duracion_ms = int((time.monotonic() - inicio_total) * 1000)
                    self.almacen.guardar_tarea(tarea)
                    self.almacen.registrar_evento(
                        EventoOrquestacion(
                            ejecucion_id=ejecucion.id,
                            tarea_id=tarea.id,
                            agente_id=agente.id,
                            tipo_evento="tarea_fallida",
                            nivel="error",
                            mensaje=f"Límite de presupuesto IA alcanzado: {exc}",
                            datos={"tipo_error": tarea.tipo_error},
                        )
                    )
                    return

                except (FutureTimeoutError, TimeoutError):
                    ultimo_error = f"Tiempo de espera agotado ({timeout}s) en agente {agente.id!r}."
                    ultimo_tipo = "TimeoutError"
                    recuperable = True
                except ErrorEjecucionTarea as exc:
                    ultimo_error = str(exc)
                    ultimo_tipo = type(exc).__name__
                    recuperable = exc.recuperable
                except Exception as exc:
                    ultimo_error = str(exc)
                    ultimo_tipo = type(exc).__name__
                    recuperable = True

                if recuperable and intento_idx < max_reintentos:
                    self.almacen.registrar_evento(
                        EventoOrquestacion(
                            ejecucion_id=ejecucion.id,
                            tarea_id=tarea.id,
                            agente_id=agente.id,
                            tipo_evento="tarea_reintento",
                            nivel="warning",
                            mensaje=(
                                f"Fallo en intento #{tarea.intentos} ({ultimo_error}); "
                                f"reintentando con {agente.id!r}."
                            ),
                            datos={"tipo_error": ultimo_tipo, "intento": tarea.intentos},
                        )
                    )
                    if self.espera_reintento > 0:
                        time.sleep(self.espera_reintento)
                else:
                    break

            # Reintentos agotados o error no recuperable en este agente
            if agente.id not in tarea.agentes_intentados:
                tarea.agentes_intentados.append(agente.id)

            if agente.politica_fallo == "delegar" and tarea.permitir_fallback:
                respaldo, motivo_sel = seleccionar_agente_para_tarea(
                    tarea,
                    agentes,
                    excluir_ids=set(tarea.agentes_intentados),
                )
                if respaldo is not None:
                    self.almacen.registrar_evento(
                        EventoOrquestacion(
                            ejecucion_id=ejecucion.id,
                            tarea_id=tarea.id,
                            agente_id=agente.id,
                            tipo_evento="tarea_delegada",
                            nivel="warning",
                            mensaje=(
                                f"Agente {agente.id!r} agotó reintentos ({ultimo_error}); "
                                f"delegando a respaldo {respaldo.id!r}."
                            ),
                            datos={"de_agente": agente.id, "a_agente": respaldo.id},
                        )
                    )
                    agente = respaldo
                    continue

            tarea.duracion_ms = int((time.monotonic() - inicio_total) * 1000)
            tarea.finalizado_en = ahora_utc_iso()
            tarea.error = ultimo_error
            tarea.tipo_error = ultimo_tipo

            if agente.politica_fallo == "revisar":
                ruta_resguardada = self._resguardar_archivo_si_en_entrada(tarea)
                tarea.estado = "revisar"
                tarea.resultado = {
                    "estado_modulo": "revisar",
                    "mensaje": ultimo_error,
                    "ruta_revision": ruta_resguardada,
                }
                self.almacen.guardar_tarea(tarea)
                self.almacen.registrar_evento(
                    EventoOrquestacion(
                        ejecucion_id=ejecucion.id,
                        tarea_id=tarea.id,
                        agente_id=agente.id,
                        tipo_evento="tarea_revisar",
                        nivel="warning",
                        mensaje=f"Fallo gestionado enviando a revisión humana: {ultimo_error}",
                        datos={"ruta_revision": ruta_resguardada},
                    )
                )
                return

            if agente.politica_fallo == "continuar":
                tarea.estado = "completada"
                tarea.resultado = {
                    "estado_modulo": "continuar",
                    "advertencia": ultimo_error,
                }
                self.almacen.guardar_tarea(tarea)
                self.almacen.registrar_evento(
                    EventoOrquestacion(
                        ejecucion_id=ejecucion.id,
                        tarea_id=tarea.id,
                        agente_id=agente.id,
                        tipo_evento="tarea_completada",
                        nivel="warning",
                        mensaje=f"Tarea continuada con advertencia ({agente.id!r}): {ultimo_error}",
                        datos={"advertencia": ultimo_error},
                    )
                )
                return

            tarea.estado = "fallida"
            self.almacen.guardar_tarea(tarea)
            self.almacen.registrar_evento(
                EventoOrquestacion(
                    ejecucion_id=ejecucion.id,
                    tarea_id=tarea.id,
                    agente_id=agente.id,
                    tipo_evento="tarea_fallida",
                    nivel="error",
                    mensaje=f"Tarea '{tarea.titulo}' fallida en agente {agente.id!r}: {ultimo_error}",
                    datos={"tipo_error": ultimo_tipo, "intentos": tarea.intentos},
                )
            )
            return

    def _invocar_con_timeout(
        self,
        tarea: TareaOrquestacion,
        agente: ConfiguracionAgente,
        resultados_dependencias: dict[str, Any],
        timeout: float,
    ) -> dict[str, Any]:
        pool = ThreadPoolExecutor(max_workers=1)
        futuro = pool.submit(
            self._ejecutar_con_agente,
            tarea,
            agente,
            resultados_dependencias,
        )
        try:
            return futuro.result(timeout=timeout)
        except FutureTimeoutError:
            futuro.cancel()
            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _ejecutar_con_agente(
        self,
        tarea: TareaOrquestacion,
        agente: ConfiguracionAgente,
        resultados_dependencias: dict[str, Any],
    ) -> dict[str, Any]:
        if agente.id in self._ejecutores_personalizados:
            return self._ejecutores_personalizados[agente.id](tarea, agente, resultados_dependencias)
        if agente.tipo_ejecutor in self._ejecutores_personalizados:
            return self._ejecutores_personalizados[agente.tipo_ejecutor](
                tarea, agente, resultados_dependencias
            )

        tipo = agente.tipo_ejecutor
        if tipo == "modulo_organizador":
            return self._ejecutor_organizador(tarea)
        if tipo == "modulo_facturas":
            return self._ejecutor_facturas(tarea, resultados_dependencias)
        if tipo == "modulo_resumenes":
            return self._ejecutor_resumenes(tarea, resultados_dependencias)
        if tipo == "modulo_enrutador":
            return self._ejecutor_enrutador(tarea, resultados_dependencias)
        if tipo in ("ia_generativa", "personalizado"):
            return self._ejecutor_ia_generativa(tarea, agente, resultados_dependencias)

        raise ErrorEjecucionTarea(
            f"No existe ejecutor registrado para tipo_ejecutor={tipo!r}.",
            recuperable=False,
        )

    def _resolver_ruta_archivo(
        self,
        tarea: TareaOrquestacion,
        resultados_dependencias: dict[str, Any],
    ) -> Path:
        ruta_raw = tarea.entrada.get("ruta_archivo")
        if not ruta_raw:
            for dep_res in resultados_dependencias.values():
                if isinstance(dep_res, dict) and dep_res.get("ruta_destino"):
                    ruta_raw = dep_res["ruta_destino"]
                    break
        if not ruta_raw:
            raise ErrorEjecucionTarea("La tarea no especifica 'ruta_archivo'.", recuperable=False)
        return Path(str(ruta_raw))

    def _ejecutor_organizador(self, tarea: TareaOrquestacion) -> dict[str, Any]:
        ruta = self._resolver_ruta_archivo(tarea, {})
        res = organizar_archivo(
            ruta_archivo=ruta,
            dir_procesados=self.config.dir_procesados,
            ia=self.ia,
        )
        if res.estado == "error":
            raise ErrorEjecucionTarea(res.mensaje, recuperable=False)
        datos = res.datos if isinstance(res.datos, dict) else {}
        return {
            "estado_modulo": res.estado,
            "mensaje": res.mensaje,
            "categoria": datos.get("categoria", "revisar"),
            "ruta_destino": datos.get("ruta_destino", ""),
            "confianza": datos.get("confianza"),
            "razon": datos.get("razon"),
        }

    def _ejecutor_facturas(
        self, tarea: TareaOrquestacion, resultados_dependencias: dict[str, Any]
    ) -> dict[str, Any]:
        ruta = self._resolver_ruta_archivo(tarea, resultados_dependencias)
        categoria = str(tarea.entrada.get("categoria") or "facturas")
        if "clasificar" in resultados_dependencias and isinstance(resultados_dependencias["clasificar"], dict):
            categoria = str(resultados_dependencias["clasificar"].get("categoria") or categoria)
        res = procesar_factura(
            ruta_archivo=ruta,
            ruta_excel=self.config.ruta_excel,
            ia=self.ia,
            dir_revisar=self.config.dir_revisar,
            categoria=categoria,
        )
        if res.estado == "error":
            raise ErrorEjecucionTarea(res.mensaje, recuperable=True)
        datos = res.datos if isinstance(res.datos, dict) else {}
        return {
            "estado_modulo": res.estado,
            "mensaje": res.mensaje,
            "categoria": categoria,
            "ruta_destino": str(datos.get("ruta_revision") or ruta),
            "hash": datos.get("hash", ""),
            "factura": _serializar_valor(datos.get("factura")),
        }

    def _ejecutor_resumenes(
        self, tarea: TareaOrquestacion, resultados_dependencias: dict[str, Any]
    ) -> dict[str, Any]:
        ruta = self._resolver_ruta_archivo(tarea, resultados_dependencias)
        res = generar_resumen(
            ruta_archivo=ruta,
            dir_salida=self.config.dir_resumenes,
            ia=self.ia,
            dir_revisar=self.config.dir_revisar,
        )
        if res.estado == "error":
            raise ErrorEjecucionTarea(res.mensaje, recuperable=True)
        datos = res.datos if isinstance(res.datos, dict) else {}
        return {
            "estado_modulo": res.estado,
            "mensaje": res.mensaje,
            "ruta_salida": str(datos.get("ruta_salida", "")),
            "resumen": _serializar_valor(datos.get("resumen")),
        }

    def _ejecutor_enrutador(
        self, tarea: TareaOrquestacion, resultados_dependencias: dict[str, Any]
    ) -> dict[str, Any]:
        ruta = self._resolver_ruta_archivo(tarea, resultados_dependencias)
        categoria = str(tarea.entrada.get("categoria") or "")
        hash_archivo = str(tarea.entrada.get("hash") or "")
        factura_obj: Factura | None = None

        extraer_res = resultados_dependencias.get("extraer_factura")
        if isinstance(extraer_res, dict):
            categoria = str(extraer_res.get("categoria") or categoria)
            hash_archivo = str(extraer_res.get("hash") or hash_archivo)
            f_dict = extraer_res.get("factura")
            if isinstance(f_dict, dict):
                factura_obj = Factura(
                    fecha=str(f_dict.get("fecha", "")),
                    proveedor=str(f_dict.get("proveedor", "")),
                    subtotal=float(f_dict.get("subtotal", 0)),
                    impuestos=float(f_dict.get("impuestos", 0)),
                    total=float(f_dict.get("total", 0)),
                    archivo_origen=str(f_dict.get("archivo_origen", "")),
                    categoria=str(f_dict.get("categoria", categoria or "facturas")),
                )

        res = enrutar_comprobante(
            ruta_archivo=ruta,
            ia=self.ia,
            webhooks=self.webhooks,
            categoria_sugerida=categoria or None,
            factura=factura_obj,
            dir_procesados=self.config.dir_procesados,
            dir_revisar=self.config.dir_revisar,
            hash_archivo=hash_archivo,
        )
        if res.estado == "error":
            raise ErrorEjecucionTarea(res.mensaje, recuperable=True)
        datos = res.datos if isinstance(res.datos, dict) else {}
        return {
            "estado_modulo": res.estado,
            "mensaje": res.mensaje,
            "categoria": datos.get("categoria"),
            "ruta_destino": datos.get("ruta_destino"),
            "decision": _serializar_valor(datos.get("decision")),
            "webhook_enviado": bool(datos.get("webhook_enviado", False)),
            "webhook_url": datos.get("webhook_url", ""),
            "webhook_status": datos.get("webhook_status"),
            "webhook_error": datos.get("webhook_error"),
        }

    def _ejecutor_ia_generativa(
        self,
        tarea: TareaOrquestacion,
        agente: ConfiguracionAgente,
        resultados_dependencias: dict[str, Any],
    ) -> dict[str, Any]:
        instruccion = str(
            tarea.entrada.get("instruccion")
            or tarea.entrada.get("prompt")
            or tarea.titulo
        )
        contexto_texto = str(tarea.entrada.get("texto") or "")
        ruta_imagen_raw = tarea.entrada.get("ruta_imagen")
        ruta_imagen = Path(str(ruta_imagen_raw)) if ruta_imagen_raw else None

        partes_prompt = [f"Tarea: {tarea.titulo}", f"Instrucción: {instruccion}"]
        if contexto_texto:
            partes_prompt.append(f"Contenido de entrada:\n{contexto_texto[:6000]}")
        if resultados_dependencias:
            partes_prompt.append(
                f"Resultados de tareas previas:\n{resultados_dependencias}"
            )
        prompt = "\n\n".join(partes_prompt)
        sistema = agente.prompt_sistema or (
            f"Eres {agente.nombre} ({agente.rol}). Responde en JSON estructurado."
        )

        try:
            salida = self.ia.extraer_json(prompt, ruta_imagen=ruta_imagen, sistema=sistema)
        except ErrorServicioIA:
            raise

        return {
            "estado_modulo": "ok",
            "agente": agente.id,
            "salida": salida,
        }

    def _resguardar_archivo_si_en_entrada(self, tarea: TareaOrquestacion) -> str | None:
        ruta_raw = tarea.entrada.get("ruta_archivo")
        if not ruta_raw:
            return None
        ruta = Path(str(ruta_raw))
        if ruta.exists() and ruta.is_file():
            try:
                if ruta.parent.resolve() == self.config.dir_entrada.resolve():
                    destino = mover_sin_sobrescribir(ruta, self.config.dir_revisar)
                    return str(destino)
            except OSError:
                return None
        return str(ruta) if ruta.exists() else None

    def _finalizar_ejecucion(self, ejecucion_id: str) -> EjecucionOrquestacion:
        ejecucion = self.almacen.obtener_ejecucion(ejecucion_id)
        if ejecucion is None:
            raise ErrorOrquestacion(f"No se encontró la ejecución {ejecucion_id!r}.")

        if ejecucion.estado != "cancelada":
            tareas = ejecucion.tareas
            fallidas = [t for t in tareas if t.estado == "fallida"]
            revisar = [t for t in tareas if t.estado == "revisar"]
            completadas = [t for t in tareas if t.estado == "completada"]
            canceladas = [t for t in tareas if t.estado == "cancelada"]

            if canceladas and not completadas and not fallidas:
                estado_final = "cancelada"
            elif len(completadas) == len(tareas):
                estado_final = "completada"
            elif revisar and not fallidas:
                estado_final = "revisar"
            elif completadas and (fallidas or revisar or canceladas):
                estado_final = "completada_parcial"
            else:
                estado_final = "fallida"

            resumen = {
                "estadisticas": ejecucion.calcular_estadisticas(),
                "duracion_total_ms": sum(t.duracion_ms for t in tareas),
                "intentos_totales": sum(t.intentos for t in tareas),
                "resultados_por_tarea": {
                    t.id: t.resultado for t in tareas if t.resultado is not None
                },
                "errores": [
                    {"tarea_id": t.id, "agente_id": t.agente_id, "error": t.error, "tipo_error": t.tipo_error}
                    for t in tareas
                    if t.error
                ],
            }
            ahora = ahora_utc_iso()
            error_general = "; ".join(e["error"] for e in resumen["errores"][:3])
            self.almacen.actualizar_ejecucion(
                ejecucion_id,
                estado=estado_final,
                resumen_resultado=resumen,
                error=error_general,
                finalizado_en=ahora,
            )
            self.almacen.registrar_evento(
                EventoOrquestacion(
                    ejecucion_id=ejecucion_id,
                    tipo_evento="ejecucion_finalizada",
                    nivel="info" if estado_final == "completada" else ("warning" if estado_final in ("revisar", "completada_parcial") else "error"),
                    mensaje=f"Ejecución finalizada con estado '{estado_final}'.",
                    datos=resumen["estadisticas"],
                )
            )

        return self.almacen.obtener_ejecucion(ejecucion_id) or ejecucion
