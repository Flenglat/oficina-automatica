"""Pipeline principal que conecta los 3 módulos independientes (Regla de oro #2)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.core.modelos import Factura, PreguntaRespuesta, Resultado, Resumen
from src.core.validaciones import validar_factura, validar_resumen
from src.modulos.enrutador import enrutar_comprobante
from src.modulos.facturas import procesar_factura
from src.modulos.facturas.lector_facturas import (
    PROMPT_EXTRACCION_FACTURA,
    _construir_factura,
    _resolver_fecha_automatica,
)
from src.modulos.organizador import organizar_archivo
from src.modulos.organizador.organizador import (
    EXTENSIONES_SOPORTADAS,
    UMBRAL_CONFIANZA_MINIMA,
    _construir_prompt_clasificacion,
    _normalizar_categoria,
    _normalizar_confianza,
)
from src.modulos.resumenes import generar_resumen
from src.modulos.resumenes.generador_resumenes import (
    MAX_PREGUNTAS,
    MIN_CARACTERES_DOCUMENTO,
    _dividir_en_bloques,
    _formatear_markdown,
    _normalizar_preguntas,
    _normalizar_texto_resumen,
    _sintetizar_bloques,
    _texto_escalar,
)
from src.servicios.almacen import calcular_hash_archivo, guardar_factura_excel
from src.servicios.archivos import mover_sin_sobrescribir, ruta_disponible
from src.servicios.ia import ClienteIA
from src.servicios.lector_pdf import extraer_contenido, leer_vista_previa
from src.servicios.observabilidad import (
    RegistroOperacional,
    nuevo_trace_id,
    obtener_logger,
    trace_id_actual,
)
from src.servicios.privacidad import enmascarar_secretos
from src.servicios.webhooks import ClienteWebhooks, crear_cliente_webhooks

_LOGGER = obtener_logger()
ProgresoCallback = Callable[[dict[str, Any]], None]


@dataclass
class ConfiguracionOficina:
    """Rutas de trabajo de la oficina automática."""

    raiz: Path

    @property
    def dir_entrada(self) -> Path:
        return self.raiz / "entrada"

    @property
    def dir_procesados(self) -> Path:
        return self.raiz / "procesados"

    @property
    def dir_revisar(self) -> Path:
        return self.dir_procesados / "revisar"

    @property
    def ruta_excel(self) -> Path:
        return self.raiz / "salida" / "gastos.xlsx"

    @property
    def ruta_config_webhooks(self) -> Path:
        return self.raiz / "salida" / "webhooks_config.json"

    @property
    def ruta_estado_sistema(self) -> Path:
        return self.raiz / "salida" / "estado_sistema.json"

    @property
    def ruta_db_orquestacion(self) -> Path:
        return self.raiz / "salida" / "orquestacion.db"

    @property
    def ruta_config_privacidad(self) -> Path:
        return self.raiz / "salida" / "privacidad_config.json"

    @property
    def ruta_config_supabase(self) -> Path:
        return self.raiz / "salida" / "supabase_config.json"

    @property
    def ruta_uso_ia(self) -> Path:
        return self.raiz / "salida" / "uso_ia.json"

    @property
    def ruta_metricas(self) -> Path:
        return self.raiz / "salida" / "metricas.json"

    @property
    def ruta_auditoria(self) -> Path:
        return self.raiz / "salida" / "auditoria.jsonl"

    @property
    def dir_resumenes(self) -> Path:
        return self.raiz / "salida" / "resumenes"

    def asegurar_directorios(self) -> None:
        """Garantiza que toda la estructura de carpetas exista antes de ejecutar."""
        for carpeta in (
            self.dir_entrada,
            self.dir_procesados / "facturas",
            self.dir_procesados / "tickets",
            self.dir_procesados / "documentos",
            self.dir_revisar,
            self.dir_resumenes,
        ):
            carpeta.mkdir(parents=True, exist_ok=True)


def _es_archivo_procesable(ruta: Path) -> bool:
    if not ruta.is_file():
        return False
    nombre = ruta.name
    if nombre.startswith(".") or nombre.startswith("~$") or nombre.lower().endswith(".tmp"):
        return False
    return True


def _resguardar_si_existe(ruta: Path, dir_revisar: Path) -> str | None:
    if ruta.exists() and ruta.is_file():
        try:
            return str(mover_sin_sobrescribir(ruta, dir_revisar))
        except OSError:
            return None
    return None


def _emitir_progreso(progreso_cb: ProgresoCallback | None, evento: dict[str, Any]) -> None:
    if progreso_cb is None:
        return
    payload = dict(evento)
    payload.setdefault("timestamp_utc", datetime.now(timezone.utc).isoformat())
    try:
        progreso_cb(payload)
    except Exception:
        pass


def _despachar_webhook_evento(
    webhooks: ClienteWebhooks,
    tipo_evento: str,
    ruta_archivo: Path,
    factura: Any = None,
    hash_archivo: str = "",
    metadatos_documento: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Despacha un evento auxiliar (revisar, error, documento) de forma segura."""
    if not webhooks.esta_configurado(tipo_evento):
        return None
    try:
        if metadatos_documento is not None:
            try:
                enviado = webhooks.enviar_comprobante(
                    tipo_evento,
                    ruta_archivo,
                    factura=factura,
                    hash_archivo=hash_archivo,
                    metadatos_documento=metadatos_documento,  # type: ignore[call-arg]
                )
            except TypeError:
                enviado = webhooks.enviar_comprobante(
                    tipo_evento,
                    ruta_archivo,
                    factura=factura,
                    hash_archivo=hash_archivo,
                )
        else:
            enviado = webhooks.enviar_comprobante(
                tipo_evento,
                ruta_archivo,
                factura=factura,
                hash_archivo=hash_archivo,
            )
        return {
            "webhook_enviado": bool(enviado.get("enviado", True)),
            "webhook_url": str(enviado.get("url", "")),
            "webhook_status": int(enviado.get("status", 0) or 0),
            "webhook_entregas": enviado.get("entregas", []),
            "webhook_error": enviado.get("webhook_error"),
        }
    except Exception as exc:
        err = enmascarar_secretos(str(exc))
        _LOGGER.warning(
            f"No se pudo enviar webhook ({tipo_evento}) para {ruta_archivo.name}: {err}"
        )
        return {
            "webhook_enviado": False,
            "webhook_url": webhooks.url_para_tipo(tipo_evento),
            "webhook_status": 0,
            "webhook_entregas": [],
            "webhook_error": err,
        }


def _extraer_metadatos_documento(datos_proc: dict[str, Any]) -> dict[str, Any]:
    resumen_obj = datos_proc.get("resumen")
    preguntas = []
    if resumen_obj is not None:
        for pq in getattr(resumen_obj, "preguntas", []) or []:
            preguntas.append(
                {
                    "pregunta": getattr(pq, "pregunta", ""),
                    "respuesta": getattr(pq, "respuesta", ""),
                }
            )
    return {
        "titulo": getattr(resumen_obj, "titulo", "") if resumen_obj is not None else "",
        "resumen": getattr(resumen_obj, "resumen", "") if resumen_obj is not None else "",
        "preguntas": preguntas,
        "ruta_salida": datos_proc.get("ruta_salida", ""),
    }


def _finalizar_resultado(
    resultado: dict[str, Any],
    inicio: float,
    observador: RegistroOperacional | None,
) -> dict[str, Any]:
    duracion_ms = round((time.perf_counter() - inicio) * 1000.0, 2)
    resultado["duracion_ms"] = duracion_ms
    resultado["trace_id"] = trace_id_actual.get()
    if observador is not None:
        observador.registrar_archivo(
            estado=str(resultado.get("estado", "error")),
            categoria=str(resultado.get("categoria", "revisar")),
            duracion_ms=duracion_ms,
        )
    _LOGGER.info(
        "Archivo procesado por pipeline",
        extra={
            "datos": {
                "archivo": resultado.get("archivo"),
                "estado": resultado.get("estado"),
                "categoria": resultado.get("categoria"),
                "duracion_ms": duracion_ms,
            }
        },
    )
    return resultado


def procesar_archivo(
    ruta_archivo: Path,
    config: ConfiguracionOficina,
    ia: ClienteIA,
    webhooks: ClienteWebhooks | None = None,
    progreso_cb: ProgresoCallback | None = None,
    observador: RegistroOperacional | None = None,
) -> dict[str, Any]:
    """Ejecuta el flujo completo para un archivo individual de `entrada/`."""
    config.asegurar_directorios()
    if webhooks is None:
        webhooks = crear_cliente_webhooks(
            env_path=config.raiz / ".env",
            config_json_path=config.ruta_config_webhooks,
            observador=observador,
        )

    token_trace = None
    if trace_id_actual.get() == "-":
        token_trace = trace_id_actual.set(nuevo_trace_id())

    inicio = time.perf_counter()
    nombre_original = ruta_archivo.name

    try:
        _emitir_progreso(
            progreso_cb,
            {
                "tipo": "archivo_iniciado",
                "archivo": nombre_original,
                "paso": "organizador",
                "estado_paso": "en_progreso",
                "mensaje": "Clasificando archivo con IA...",
            },
        )
        _emitir_progreso(
            progreso_cb,
            {
                "tipo": "paso_iniciado",
                "archivo": nombre_original,
                "paso": "organizador",
                "estado_paso": "en_progreso",
                "mensaje": "Clasificando archivo...",
            },
        )

        try:
            res_org = organizar_archivo(
                ruta_archivo=ruta_archivo,
                dir_procesados=config.dir_procesados,
                ia=ia,
            )
        except Exception as exc:
            err_limpio = enmascarar_secretos(str(exc))
            ruta_resguardo = _resguardar_si_existe(ruta_archivo, config.dir_revisar)
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "paso_completado",
                    "archivo": nombre_original,
                    "paso": "organizador",
                    "estado_paso": "error",
                    "categoria": "revisar",
                    "mensaje": f"Error en organizador: {err_limpio}",
                },
            )
            webhook_info = _despachar_webhook_evento(
                webhooks,
                "error",
                Path(ruta_resguardo) if ruta_resguardo else ruta_archivo,
            )
            salida = {
                "archivo": nombre_original,
                "estado": "error",
                "categoria": "revisar",
                "organizacion": None,
                "procesamiento": None,
                "mensaje": f"Error inesperado al organizar archivo ({err_limpio}); resguardado en revisar/.",
                "enrutamiento": None,
                "webhook": webhook_info,
            }
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "archivo_completado",
                    "archivo": nombre_original,
                    "estado": "error",
                    "categoria": "revisar",
                    "mensaje": salida["mensaje"],
                    "webhook": webhook_info,
                },
            )
            return _finalizar_resultado(salida, inicio, observador)

        datos_org = res_org.datos if isinstance(res_org.datos, dict) else {}
        categoria = str(datos_org.get("categoria", "revisar"))

        _emitir_progreso(
            progreso_cb,
            {
                "tipo": "paso_completado",
                "archivo": nombre_original,
                "paso": "organizador",
                "estado_paso": res_org.estado,
                "categoria": categoria,
                "confianza": datos_org.get("confianza"),
                "mensaje": res_org.mensaje,
            },
        )

        if res_org.estado != "ok":
            ruta_destino_org = Path(str(datos_org.get("ruta_destino") or ruta_archivo))
            tipo_ev = "error" if res_org.estado == "error" and webhooks.esta_configurado("error") else "revisar"
            webhook_info = None
            if webhooks.esta_configurado(tipo_ev):
                _emitir_progreso(
                    progreso_cb,
                    {
                        "tipo": "paso_iniciado",
                        "archivo": nombre_original,
                        "paso": "integraciones",
                        "estado_paso": "en_progreso",
                        "mensaje": f"Notificando destino externo ({tipo_ev})...",
                    },
                )
                webhook_info = _despachar_webhook_evento(webhooks, tipo_ev, ruta_destino_org)
                _emitir_progreso(
                    progreso_cb,
                    {
                        "tipo": "paso_completado",
                        "archivo": nombre_original,
                        "paso": "integraciones",
                        "estado_paso": "ok" if webhook_info and webhook_info.get("webhook_enviado") else "revisar",
                        "categoria": "revisar",
                        "webhook": webhook_info,
                        "mensaje": (
                            "Notificación enviada"
                            if webhook_info and webhook_info.get("webhook_enviado")
                            else "Error al notificar destino externo"
                        ),
                    },
                )
            salida = {
                "archivo": nombre_original,
                "estado": res_org.estado,
                "categoria": "revisar",
                "organizacion": res_org,
                "procesamiento": None,
                "mensaje": res_org.mensaje,
                "enrutamiento": None,
                "webhook": webhook_info,
            }
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "archivo_completado",
                    "archivo": nombre_original,
                    "estado": res_org.estado,
                    "categoria": "revisar",
                    "mensaje": res_org.mensaje,
                    "webhook": webhook_info,
                },
            )
            return _finalizar_resultado(salida, inicio, observador)

        ruta_destino_raw = datos_org.get("ruta_destino")
        if not ruta_destino_raw:
            _resguardar_si_existe(ruta_archivo, config.dir_revisar)
            salida = {
                "archivo": nombre_original,
                "estado": "error",
                "categoria": "revisar",
                "organizacion": res_org,
                "procesamiento": None,
                "mensaje": "El organizador no devolvió ruta_destino válida; resguardado en revisar/.",
                "enrutamiento": None,
                "webhook": None,
            }
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "archivo_completado",
                    "archivo": nombre_original,
                    "estado": "error",
                    "categoria": "revisar",
                    "mensaje": salida["mensaje"],
                },
            )
            return _finalizar_resultado(salida, inicio, observador)

        ruta_clasificada = Path(str(ruta_destino_raw))
        res_proc: Resultado | None = None

        _emitir_progreso(
            progreso_cb,
            {
                "tipo": "paso_iniciado",
                "archivo": nombre_original,
                "paso": "procesamiento",
                "categoria": categoria,
                "estado_paso": "en_progreso",
                "mensaje": (
                    "Extrayendo datos contables..."
                    if categoria in ("facturas", "tickets")
                    else "Generando resumen y preguntas..."
                ),
            },
        )

        try:
            if categoria in ("facturas", "tickets"):
                res_proc = procesar_factura(
                    ruta_archivo=ruta_clasificada,
                    ruta_excel=config.ruta_excel,
                    ia=ia,
                    dir_revisar=config.dir_revisar,
                    categoria=categoria,
                )
            elif categoria == "documentos":
                res_proc = generar_resumen(
                    ruta_archivo=ruta_clasificada,
                    dir_salida=config.dir_resumenes,
                    ia=ia,
                    dir_revisar=config.dir_revisar,
                )
        except Exception as exc:
            err_limpio = enmascarar_secretos(str(exc))
            ruta_resguardo = _resguardar_si_existe(ruta_clasificada, config.dir_revisar)
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "paso_completado",
                    "archivo": nombre_original,
                    "paso": "procesamiento",
                    "estado_paso": "error",
                    "categoria": categoria,
                    "mensaje": f"Error en procesamiento: {err_limpio}",
                },
            )
            webhook_info = _despachar_webhook_evento(
                webhooks,
                "error",
                Path(ruta_resguardo) if ruta_resguardo else ruta_clasificada,
            )
            salida = {
                "archivo": nombre_original,
                "estado": "error",
                "categoria": categoria,
                "organizacion": res_org,
                "procesamiento": None,
                "mensaje": f"Error inesperado al procesar '{categoria}' ({err_limpio}); resguardado en revisar/.",
                "enrutamiento": None,
                "webhook": webhook_info,
            }
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "archivo_completado",
                    "archivo": nombre_original,
                    "estado": "error",
                    "categoria": categoria,
                    "mensaje": salida["mensaje"],
                    "webhook": webhook_info,
                },
            )
            return _finalizar_resultado(salida, inicio, observador)

        if res_proc is not None:
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "paso_completado",
                    "archivo": nombre_original,
                    "paso": "procesamiento",
                    "estado_paso": res_proc.estado,
                    "categoria": categoria,
                    "mensaje": res_proc.mensaje,
                },
            )

        res_enrut = None
        webhook_info: dict[str, Any] | None = None
        if res_proc is not None and res_proc.estado == "ok" and categoria in ("facturas", "tickets"):
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "paso_iniciado",
                    "archivo": nombre_original,
                    "paso": "integraciones",
                    "estado_paso": "en_progreso",
                    "categoria": categoria,
                    "mensaje": "Validando enrutamiento y enviando destinos externos...",
                },
            )
            datos_proc = res_proc.datos if isinstance(res_proc.datos, dict) else {}
            res_enrut = enrutar_comprobante(
                ruta_archivo=ruta_clasificada,
                ia=ia,
                webhooks=webhooks,
                categoria_sugerida=categoria,
                factura=datos_proc.get("factura") if isinstance(datos_proc.get("factura"), object) else None,
                dir_procesados=config.dir_procesados,
                dir_revisar=config.dir_revisar,
                hash_archivo=str(datos_proc.get("hash", "")),
            )
            datos_enrut = res_enrut.datos if isinstance(res_enrut.datos, dict) else {}
            if datos_enrut.get("categoria") in ("facturas", "tickets", "revisar"):
                categoria = datos_enrut["categoria"]
            estado_final = res_enrut.estado
            mensaje_final = res_enrut.mensaje
            if res_enrut.estado == "ok" and datos_enrut.get("webhook_enviado"):
                mensaje_final += f" Webhook enviado (HTTP {datos_enrut.get('webhook_status')})."
                if datos_enrut.get("webhook_error"):
                    mensaje_final += f" Alerta parcial: {datos_enrut.get('webhook_error')}"
            _emitir_progreso(
                progreso_cb,
                {
                    "tipo": "paso_completado",
                    "archivo": nombre_original,
                    "paso": "integraciones",
                    "estado_paso": res_enrut.estado,
                    "categoria": categoria,
                    "webhook_enviado": bool(datos_enrut.get("webhook_enviado", False)),
                    "webhook_status": datos_enrut.get("webhook_status"),
                    "webhook_entregas": datos_enrut.get("webhook_entregas", []),
                    "webhook_error": datos_enrut.get("webhook_error"),
                    "mensaje": res_enrut.mensaje,
                },
            )
        else:
            estado_final = res_proc.estado if res_proc is not None else res_org.estado
            mensaje_final = res_proc.mensaje if res_proc is not None else res_org.mensaje
            datos_proc = res_proc.datos if (res_proc is not None and isinstance(res_proc.datos, dict)) else {}

            if res_proc is not None and res_proc.estado == "ok" and categoria == "documentos" and webhooks.esta_configurado("documento"):
                _emitir_progreso(
                    progreso_cb,
                    {
                        "tipo": "paso_iniciado",
                        "archivo": nombre_original,
                        "paso": "integraciones",
                        "estado_paso": "en_progreso",
                        "categoria": categoria,
                        "mensaje": "Enviando resumen a destinos externos...",
                    },
                )
                webhook_info = _despachar_webhook_evento(
                    webhooks,
                    "documento",
                    ruta_clasificada,
                    metadatos_documento=_extraer_metadatos_documento(datos_proc),
                )
                if webhook_info and webhook_info.get("webhook_enviado"):
                    mensaje_final += f" Destino externo notificado (HTTP {webhook_info.get('webhook_status')})."
                _emitir_progreso(
                    progreso_cb,
                    {
                        "tipo": "paso_completado",
                        "archivo": nombre_original,
                        "paso": "integraciones",
                        "estado_paso": "ok" if webhook_info and webhook_info.get("webhook_enviado") else "revisar",
                        "categoria": categoria,
                        "webhook": webhook_info,
                        "mensaje": (
                            "Resumen enviado a destino externo"
                            if webhook_info and webhook_info.get("webhook_enviado")
                            else "Error al notificar destino externo"
                        ),
                    },
                )
            elif res_proc is not None and res_proc.estado in ("revisar", "error"):
                tipo_ev = "error" if res_proc.estado == "error" and webhooks.esta_configurado("error") else "revisar"
                if webhooks.esta_configurado(tipo_ev):
                    _emitir_progreso(
                        progreso_cb,
                        {
                            "tipo": "paso_iniciado",
                            "archivo": nombre_original,
                            "paso": "integraciones",
                            "estado_paso": "en_progreso",
                            "categoria": categoria,
                            "mensaje": f"Notificando destino externo ({tipo_ev})...",
                        },
                    )
                    ruta_rev = Path(str(datos_proc.get("ruta_revision") or ruta_clasificada))
                    webhook_info = _despachar_webhook_evento(
                        webhooks,
                        tipo_ev,
                        ruta_rev,
                        factura=datos_proc.get("factura"),
                        hash_archivo=str(datos_proc.get("hash", "")),
                    )
                    _emitir_progreso(
                        progreso_cb,
                        {
                            "tipo": "paso_completado",
                            "archivo": nombre_original,
                            "paso": "integraciones",
                            "estado_paso": "ok" if webhook_info and webhook_info.get("webhook_enviado") else "revisar",
                            "categoria": categoria,
                            "webhook": webhook_info,
                            "mensaje": (
                                "Alerta enviada"
                                if webhook_info and webhook_info.get("webhook_enviado")
                                else "Error al enviar alerta"
                            ),
                        },
                    )

        salida = {
            "archivo": nombre_original,
            "estado": estado_final,
            "categoria": categoria,
            "organizacion": res_org,
            "procesamiento": res_proc,
            "mensaje": mensaje_final,
            "enrutamiento": res_enrut,
            "webhook": webhook_info,
        }
        _emitir_progreso(
            progreso_cb,
            {
                "tipo": "archivo_completado",
                "archivo": nombre_original,
                "estado": estado_final,
                "categoria": categoria,
                "mensaje": mensaje_final,
                "webhook": webhook_info,
            },
        )
        return _finalizar_resultado(salida, inicio, observador)
    finally:
        if token_trace is not None:
            trace_id_actual.reset(token_trace)


def procesar_entrada(
    config: ConfiguracionOficina,
    ia: ClienteIA,
    webhooks: ClienteWebhooks | None = None,
    progreso_cb: ProgresoCallback | None = None,
    observador: RegistroOperacional | None = None,
) -> list[dict[str, Any]]:
    """Procesa en lote todos los archivos pendientes dentro de `entrada/`."""
    config.asegurar_directorios()
    archivos = sorted(
        (p for p in config.dir_entrada.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )
    total = len(archivos)
    _emitir_progreso(
        progreso_cb,
        {
            "tipo": "lote_iniciado",
            "total": total,
            "archivos": [a.name for a in archivos],
        },
    )

    resultados: list[dict[str, Any]] = []
    for idx, archivo in enumerate(archivos, start=1):
        res = procesar_archivo(
            archivo,
            config=config,
            ia=ia,
            webhooks=webhooks,
            progreso_cb=progreso_cb,
            observador=observador,
        )
        resultados.append(res)
        _emitir_progreso(
            progreso_cb,
            {
                "tipo": "lote_progreso",
                "procesados": idx,
                "total": total,
                "porcentaje": round((idx / total) * 100) if total else 100,
                "archivo": archivo.name,
                "estado": res["estado"],
                "categoria": res["categoria"],
            },
        )

    _emitir_progreso(
        progreso_cb,
        {
            "tipo": "lote_completado",
            "total": total,
            "ok": sum(1 for r in resultados if r.get("estado") == "ok"),
            "revisar": sum(1 for r in resultados if r.get("estado") == "revisar"),
            "error": sum(1 for r in resultados if r.get("estado") == "error"),
            "llamadas_realizadas": getattr(ia, "llamadas_realizadas", 0),
            "gasto_estimado_usd": float(getattr(ia, "gasto_estimado_usd", 0.0)),
        },
    )
    return resultados


def previsualizar_archivo(
    ruta_archivo: Path,
    config: ConfiguracionOficina,
    ia: ClienteIA,
    webhooks: ClienteWebhooks | None = None,
) -> dict[str, Any]:
    """Simula el pipeline en modo solo lectura (sin mover archivos, sin Excel ni webhooks)."""
    config.asegurar_directorios()
    if webhooks is None:
        webhooks = crear_cliente_webhooks(
            env_path=config.raiz / ".env",
            config_json_path=config.ruta_config_webhooks,
        )

    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        return {
            "archivo": ruta_archivo.name,
            "estado": "error",
            "categoria": "revisar",
            "mensaje": f"No se encontró el archivo: {ruta_archivo}",
            "pasos": [],
            "datos_propuestos": {},
            "validacion": {"valida": False, "mensaje": "Archivo inexistente."},
        }

    ext = ruta_archivo.suffix.lower()
    pasos: list[dict[str, Any]] = []
    if ext not in EXTENSIONES_SOPORTADAS:
        pasos.append(
            {
                "agente": "organizador",
                "titulo": "1 · Organizador (vista previa)",
                "estado": "revisar",
                "confianza": None,
                "razon": f"Extensión {ext or '(sin extensión)'} no soportada.",
                "detalle": "Destino propuesto: procesados/revisar/",
            }
        )
        return {
            "archivo": ruta_archivo.name,
            "estado": "revisar",
            "categoria": "revisar",
            "mensaje": f"Extensión {ext or '(sin extensión)'} no soportada; se movería a revisar/.",
            "pasos": pasos,
            "datos_propuestos": {"categoria": "revisar"},
            "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
            "validacion": {"valida": False, "mensaje": "Extensión no soportada."},
        }

    try:
        with leer_vista_previa(ruta_archivo) as vista:
            if vista.tipo == "texto":
                if not vista.texto.strip():
                    return {
                        "archivo": ruta_archivo.name,
                        "estado": "revisar",
                        "categoria": "revisar",
                        "mensaje": "Archivo vacío; se movería a revisar/.",
                        "pasos": [
                            {
                                "agente": "organizador",
                                "titulo": "1 · Organizador (vista previa)",
                                "estado": "revisar",
                                "confianza": 0.0,
                                "razon": "Contenido vacío",
                                "detalle": "Destino propuesto: procesados/revisar/",
                            }
                        ],
                        "datos_propuestos": {"categoria": "revisar"},
                        "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
                        "validacion": {"valida": False, "mensaje": "Archivo vacío."},
                    }
                prompt_org = _construir_prompt_clasificacion(ruta_archivo.name, vista.texto)
                resp_org = ia.extraer_json(
                    prompt=prompt_org,
                    sistema="Eres un asistente administrativo experto en clasificación documental.",
                )
            else:
                if not vista.rutas_imagenes:
                    return {
                        "archivo": ruta_archivo.name,
                        "estado": "revisar",
                        "categoria": "revisar",
                        "mensaje": "No se pudo obtener imagen; se movería a revisar/.",
                        "pasos": [],
                        "datos_propuestos": {"categoria": "revisar"},
                        "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
                        "validacion": {"valida": False, "mensaje": "Sin imagen legible."},
                    }
                prompt_org = _construir_prompt_clasificacion(ruta_archivo.name, None)
                resp_org = ia.extraer_json(
                    prompt=prompt_org,
                    ruta_imagen=vista.rutas_imagenes[0],
                    sistema="Eres un asistente administrativo experto en clasificación visual de documentos.",
                )
    except Exception as exc:
        err_limpio = enmascarar_secretos(str(exc))
        return {
            "archivo": ruta_archivo.name,
            "estado": "error",
            "categoria": "revisar",
            "mensaje": f"Error de IA al previsualizar ({err_limpio}).",
            "pasos": [],
            "datos_propuestos": {"categoria": "revisar"},
            "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
            "validacion": {"valida": False, "mensaje": err_limpio},
        }

    categoria = _normalizar_categoria(resp_org.get("categoria") if isinstance(resp_org, dict) else None)
    confianza, conf_valida = _normalizar_confianza(
        resp_org.get("confianza") if isinstance(resp_org, dict) else None
    )
    razon_org = str(resp_org.get("razon", "") if isinstance(resp_org, dict) else "").strip()

    if not conf_valida or confianza < UMBRAL_CONFIANZA_MINIMA or categoria == "revisar":
        categoria = "revisar"
        pasos.append(
            {
                "agente": "organizador",
                "titulo": "1 · Organizador (vista previa)",
                "estado": "revisar",
                "confianza": confianza if conf_valida else 0.0,
                "razon": razon_org or f"Confianza insuficiente (< {UMBRAL_CONFIANZA_MINIMA:.2f}).",
                "detalle": "Se sugiere enviar a revisar/",
            }
        )
        return {
            "archivo": ruta_archivo.name,
            "estado": "revisar",
            "categoria": "revisar",
            "mensaje": razon_org or "Confianza insuficiente o categoría dudosa.",
            "pasos": pasos,
            "datos_propuestos": {"categoria": "revisar", "confianza": confianza, "razon": razon_org},
            "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
            "validacion": {"valida": False, "mensaje": "Requiere revisión humana o edición manual."},
        }

    pasos.append(
        {
            "agente": "organizador",
            "titulo": "1 · Organizador (vista previa)",
            "estado": "ok",
            "confianza": confianza,
            "razon": razon_org,
            "detalle": f"Categoría sugerida: {categoria}",
        }
    )

    if categoria in ("facturas", "tickets"):
        texto_doc = ""
        try:
            with extraer_contenido(ruta_archivo) as contenido:
                if contenido.tipo == "texto":
                    texto_doc = contenido.texto
                    datos_ia = ia.extraer_json(
                        prompt=f"{PROMPT_EXTRACCION_FACTURA}\n\nTexto del documento:\n{contenido.texto}",
                        sistema=(
                            "Eres un contador preciso. Extrae la fecha de emisión en formato YYYY-MM-DD "
                            "y montos numéricos exactos sin redondear."
                        ),
                    )
                else:
                    datos_ia = ia.extraer_json(
                        prompt=PROMPT_EXTRACCION_FACTURA,
                        ruta_imagen=contenido.rutas_imagenes[0],
                        sistema=(
                            "Eres un contador experto en OCR visual de facturas y tickets. "
                            "Extrae la fecha de emisión en formato YYYY-MM-DD y distingue sellos/logos de los montos reales."
                        ),
                    )
            factura = _construir_factura(datos_ia, archivo_origen=ruta_archivo.name)
            if not factura.fecha:
                factura.fecha = _resolver_fecha_automatica(datos_ia, texto_doc, ruta_archivo.name)
            factura.categoria = categoria
            es_valida, motivo = validar_factura(factura, tolerancia=0.01)
            pasos.append(
                {
                    "agente": "lector_facturas",
                    "titulo": "2 · Lector de facturas (vista previa)",
                    "estado": "ok" if es_valida else "revisar",
                    "confianza": None,
                    "razon": motivo,
                    "detalle": f"{factura.proveedor} · {factura.fecha} · ${factura.total:.2f}",
                }
            )
            tipo_wh = "factura" if categoria == "facturas" else "ticket"
            wh_activo = webhooks.esta_configurado(tipo_wh)
            if wh_activo:
                pasos.append(
                    {
                        "agente": "enrutador",
                        "titulo": "4 · Enrutador (vista previa)",
                        "estado": "ok",
                        "confianza": confianza,
                        "razon": f"Webhook '{tipo_wh}' se enviará al aprobar.",
                        "detalle": f"Destino: procesados/{categoria}/{ruta_archivo.name}",
                    }
                )
            return {
                "archivo": ruta_archivo.name,
                "estado": "ok" if es_valida else "revisar",
                "categoria": categoria,
                "mensaje": motivo,
                "pasos": pasos,
                "datos_propuestos": {
                    "categoria": categoria,
                    "fecha": factura.fecha,
                    "proveedor": factura.proveedor,
                    "subtotal": factura.subtotal,
                    "impuestos": factura.impuestos,
                    "total": factura.total,
                },
                "destino_propuesto": (
                    f"procesados/{categoria}/{ruta_archivo.name}"
                    if es_valida
                    else f"procesados/revisar/{ruta_archivo.name}"
                ),
                "webhook_se_enviara": wh_activo and es_valida,
                "validacion": {"valida": es_valida, "mensaje": motivo},
            }
        except Exception as exc:
            err_limpio = enmascarar_secretos(str(exc))
            pasos.append(
                {
                    "agente": "lector_facturas",
                    "titulo": "2 · Lector de facturas (vista previa)",
                    "estado": "revisar",
                    "confianza": None,
                    "razon": err_limpio,
                    "detalle": "No se pudieron extraer montos válidos.",
                }
            )
            return {
                "archivo": ruta_archivo.name,
                "estado": "revisar",
                "categoria": categoria,
                "mensaje": f"Extracción incompleta ({err_limpio}); puedes editar los campos antes de aprobar.",
                "pasos": pasos,
                "datos_propuestos": {
                    "categoria": categoria,
                    "fecha": "",
                    "proveedor": "",
                    "subtotal": 0.0,
                    "impuestos": 0.0,
                    "total": 0.0,
                },
                "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
                "validacion": {"valida": False, "mensaje": err_limpio},
            }

    try:
        with extraer_contenido(ruta_archivo) as contenido:
            texto_base = contenido.texto.strip() if contenido.tipo == "texto" else ""
        if len(texto_base) < MIN_CARACTERES_DOCUMENTO:
            return {
                "archivo": ruta_archivo.name,
                "estado": "revisar",
                "categoria": "revisar",
                "mensaje": "Texto insuficiente para resumir.",
                "pasos": pasos,
                "datos_propuestos": {"categoria": "revisar"},
                "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
                "validacion": {"valida": False, "mensaje": "Texto insuficiente."},
            }
        bloques = _dividir_en_bloques(texto_base)
        texto_sintesis = _sintetizar_bloques(bloques, ia)
        datos_res = ia.extraer_json(
            prompt=(
                "A partir del siguiente contenido, genera material de estudio en español.\n"
                "Devuelve exclusivamente un objeto JSON con:\n"
                '{"titulo": "...", "resumen": "10 líneas separadas por salto de línea", '
                '"preguntas": [{"pregunta": "...", "respuesta": "..."}]}\n\n'
                f"Contenido:\n{texto_sintesis}"
            ),
            sistema="Eres un profesor universitario creando guías de estudio claras y exactas.",
        )
        resumen = Resumen(
            titulo=_texto_escalar(datos_res.get("titulo")) or ruta_archivo.stem,
            resumen=_normalizar_texto_resumen(datos_res.get("resumen")),
            preguntas=_normalizar_preguntas(datos_res.get("preguntas")),
            archivo_origen=ruta_archivo.name,
        )
        valido, motivo = validar_resumen(resumen, preguntas_esperadas=MAX_PREGUNTAS)
        pasos.append(
            {
                "agente": "generador_resumenes",
                "titulo": "3 · Resúmenes (vista previa)",
                "estado": "ok" if valido else "revisar",
                "confianza": None,
                "razon": motivo,
                "detalle": f"{len(bloques)} bloque(s) · {len(resumen.preguntas)} preguntas",
            }
        )
        return {
            "archivo": ruta_archivo.name,
            "estado": "ok" if valido else "revisar",
            "categoria": "documentos",
            "mensaje": motivo,
            "pasos": pasos,
            "datos_propuestos": {
                "categoria": "documentos",
                "titulo": resumen.titulo,
                "lineas": [ln for ln in resumen.resumen.splitlines() if ln.strip()],
                "preguntas": [
                    {"pregunta": p.pregunta, "respuesta": p.respuesta}
                    for p in resumen.preguntas
                ],
            },
            "destino_propuesto": f"procesados/documentos/{ruta_archivo.name}",
            "validacion": {"valida": valido, "mensaje": motivo},
        }
    except Exception as exc:
        err_limpio = enmascarar_secretos(str(exc))
        return {
            "archivo": ruta_archivo.name,
            "estado": "revisar",
            "categoria": "revisar",
            "mensaje": f"No se pudo previsualizar resumen ({err_limpio}).",
            "pasos": pasos,
            "datos_propuestos": {"categoria": "revisar"},
            "destino_propuesto": f"procesados/revisar/{ruta_archivo.name}",
            "validacion": {"valida": False, "mensaje": err_limpio},
        }


def aplicar_archivo_previsualizado(
    ruta_archivo: Path,
    datos_aprobados: dict[str, Any],
    config: ConfiguracionOficina,
    webhooks: ClienteWebhooks | None = None,
) -> dict[str, Any]:
    """Aplica cambios aprobados (y posiblemente editados) de una vista previa, devolviendo snapshot deshacible."""
    config.asegurar_directorios()
    if webhooks is None:
        webhooks = crear_cliente_webhooks(
            env_path=config.raiz / ".env",
            config_json_path=config.ruta_config_webhooks,
        )
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        raise FileNotFoundError(f"No se encontró el archivo a aplicar: {ruta_archivo}")

    categoria = str(datos_aprobados.get("categoria", "revisar") or "revisar")
    if categoria not in ("facturas", "tickets", "documentos", "revisar"):
        categoria = "revisar"

    origen_str = str(ruta_archivo)
    movimientos: list[dict[str, str]] = []
    snapshot: dict[str, Any] = {"archivo": ruta_archivo.name, "movimientos": movimientos}

    if categoria == "revisar":
        destino = mover_sin_sobrescribir(ruta_archivo, config.dir_revisar)
        movimientos.append({"origen": origen_str, "destino": str(destino)})
        return {
            "estado": "revisar",
            "categoria": "revisar",
            "mensaje": f"Archivo movido a revisar/ ({destino.name}).",
            "snapshot_deshacer": snapshot,
        }

    if categoria in ("facturas", "tickets"):
        factura = Factura(
            fecha=str(datos_aprobados.get("fecha", "") or "").strip(),
            proveedor=str(datos_aprobados.get("proveedor", "") or "").strip(),
            subtotal=float(datos_aprobados.get("subtotal", 0) or 0),
            impuestos=float(datos_aprobados.get("impuestos", 0) or 0),
            total=float(datos_aprobados.get("total", 0) or 0),
            archivo_origen=ruta_archivo.name,
            categoria=categoria,
        )
        valida, motivo = validar_factura(factura, tolerancia=0.01)
        if not valida:
            raise ValueError(motivo)
        hash_archivo = calcular_hash_archivo(ruta_archivo)
        registrado, msg_excel = guardar_factura_excel(factura, config.ruta_excel, hash_archivo)
        destino = mover_sin_sobrescribir(ruta_archivo, config.dir_procesados / categoria)
        movimientos.append({"origen": origen_str, "destino": str(destino)})
        if registrado:
            snapshot["excel_insertado"] = {
                "indice": None,
                "hash": hash_archivo,
                "archivo_origen": ruta_archivo.name,
            }
        tipo_wh = "factura" if categoria == "facturas" else "ticket"
        wh_msg = ""
        if webhooks.esta_configurado(tipo_wh):
            try:
                enviado = webhooks.enviar_comprobante(
                    tipo=tipo_wh,
                    ruta_archivo=destino,
                    factura=factura,
                    hash_archivo=hash_archivo,
                )
                wh_msg = f" Webhook enviado (HTTP {enviado.get('status')})."
            except Exception as exc:
                wh_msg = f" Aviso webhook: {enmascarar_secretos(str(exc))}"
        return {
            "estado": "ok",
            "categoria": categoria,
            "mensaje": f"{msg_excel}{wh_msg}",
            "factura": {
                "fecha": factura.fecha,
                "proveedor": factura.proveedor,
                "subtotal": factura.subtotal,
                "impuestos": factura.impuestos,
                "total": factura.total,
                "categoria": factura.categoria,
            },
            "snapshot_deshacer": snapshot,
        }

    lineas_raw = datos_aprobados.get("lineas") or []
    if isinstance(lineas_raw, str):
        lineas_txt = "\n".join(x.strip() for x in lineas_raw.splitlines() if x.strip())
    else:
        lineas_txt = "\n".join(str(x).strip() for x in lineas_raw if str(x).strip())
    preguntas_raw = datos_aprobados.get("preguntas") or []
    resumen = Resumen(
        titulo=str(datos_aprobados.get("titulo") or ruta_archivo.stem).strip(),
        resumen=lineas_txt,
        preguntas=[
            PreguntaRespuesta(
                pregunta=str(p.get("pregunta", "")).strip(),
                respuesta=str(p.get("respuesta", "")).strip(),
            )
            for p in preguntas_raw
            if isinstance(p, dict)
        ],
        archivo_origen=ruta_archivo.name,
    )
    valido, motivo = validar_resumen(resumen, preguntas_esperadas=MAX_PREGUNTAS)
    if not valido:
        raise ValueError(motivo)

    ruta_md = ruta_disponible(config.dir_resumenes, f"{ruta_archivo.stem}_resumen.md")
    ruta_md.write_text(_formatear_markdown(resumen), encoding="utf-8")
    destino = mover_sin_sobrescribir(ruta_archivo, config.dir_procesados / "documentos")
    movimientos.append({"origen": origen_str, "destino": str(destino)})
    snapshot["resumen_creado"] = {"ruta": str(ruta_md)}
    return {
        "estado": "ok",
        "categoria": "documentos",
        "mensaje": f"Resumen guardado en {ruta_md.name}.",
        "ruta_salida": str(ruta_md),
        "snapshot_deshacer": snapshot,
    }
