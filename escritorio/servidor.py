"""Backend FastAPI para la app de escritorio y nube de Oficina Automática.

Expone el pipeline Python, progreso en tiempo real (SSE), orquestación multiagente,
asistente conversacional trazable y editable, persistencia multiplataforma,
seguridad RBAC, privacidad y observabilidad.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import date
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, File, HTTPException, Header, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from escritorio.tiempo_real import CentroEventosTiempoReal, VigilanteEntrada, formato_sse
from src.core.modelos import Factura, PreguntaRespuesta, Resumen
from src.core.orquestacion import ConfiguracionAgente
from src.core.validaciones import validar_factura, validar_resumen
from src.pipeline import (
    ConfiguracionOficina,
    _es_archivo_procesable,
    aplicar_archivo_previsualizado,
    previsualizar_archivo,
    procesar_archivo,
)
from src.servicios.almacen import (
    _asegurar_libro,
    _guardar_libro_atomico,
    actualizar_factura_excel,
    calcular_hash_archivo,
    guardar_factura_excel,
    leer_facturas_excel,
)
from src.servicios.almacen_supabase import (
    ConfiguracionSupabase,
    ErrorSupabase,
    SQL_ESQUEMA_SUPABASE,
    _validar_url_supabase,
    crear_cliente_supabase,
)
from src.servicios.archivos import mover_sin_sobrescribir, ruta_disponible
from src.servicios.asistente import conversar_asistente
from src.servicios.ia import RegistroUsoIA, crear_cliente_ia
from src.servicios.observabilidad import (
    RegistroOperacional,
    configurar_logging,
    nuevo_trace_id,
    obtener_logger,
    trace_id_actual,
)
from src.servicios.orquestador import ErrorOrquestacion, OrquestadorMultiagente
from src.servicios.persistencia import (
    AlmacenEstadoSistema,
    escribir_bytes_atomico,
    escribir_texto_atomico,
    obtener_info_plataforma,
    resolver_directorio_codigo,
    resolver_directorio_datos,
    resolver_ruta_env,
    sanitizar_nombre_archivo as sanitizar_nombre_upload,
)
from src.servicios.privacidad import ConfiguracionPrivacidad, enmascarar_secretos
from src.servicios.repositorio import RepositorioOficina
from src.servicios.seguridad import (
    COOKIE_REFRESH,
    COOKIE_SESION,
    ConfiguracionSeguridad,
    UsuarioAutenticado,
    extraer_token_peticion,
    resolver_ruta_segura,
    sanitizar_nombre_archivo as sanitizar_nombre_estricto,
    sanitizar_user_id,
)
from src.servicios.trazabilidad import (
    _ahora_iso,
    actualizar_accion_en_almacen,
    construir_traza_pipeline,
    crear_accion_propuesta,
    deshacer_accion,
    deshacer_ultima_accion,
    extraer_entrada_usada,
    formatear_resumen_markdown,
    info_ia_segura,
    listar_acciones,
    listar_trazas,
    obtener_accion,
    obtener_traza_archivo,
    parsear_resumen_markdown,
    rechazar_accion,
    registrar_accion_ejecutada,
    registrar_traza,
)
from src.servicios.webhooks import (
    DestinoExterno,
    ErrorWebhook,
    crear_cliente_webhooks,
    sanitizar_headers_extra,
    validar_url_webhook,
)

RAIZ = resolver_directorio_codigo()
DIR_UI = RAIZ / "escritorio" / "ui"
DATA_DIR = resolver_directorio_datos(raiz_codigo=RAIZ)

CONFIG = ConfiguracionOficina(raiz=DATA_DIR)
CONFIG.asegurar_directorios()
configurar_logging()
_LOGGER = obtener_logger()

_PROCESAMIENTO_LOCK = threading.RLock()
_PROCESAMIENTO_LOCKS: dict[Path, threading.RLock] = {}
_ALMACENES_ESTADO: dict[Path, AlmacenEstadoSistema] = {}
_ALMACENES_LOCK = threading.Lock()
_CACHE_RAIZ_OBS: Path | None = None
_OBSERVADOR_INST: RegistroOperacional | None = None
_USOS_IA: dict[Path, RegistroUsoIA] = {}
_CACHE_RAIZ_USO: Path | None = None
_USO_IA_INST: RegistroUsoIA | None = None

CENTRO_EVENTOS = CentroEventosTiempoReal()
_CENTROS_USUARIOS: dict[str, CentroEventosTiempoReal] = {}
_CENTROS_LOCK = threading.Lock()
_VIGILANTE_LOCK = threading.Lock()
_VIGILANTE: VigilanteEntrada | None = None
_VIGILANTES_USUARIOS: dict[Path, VigilanteEntrada] = {}

_USUARIO_ACTUAL_CTX: ContextVar[UsuarioAutenticado | None] = ContextVar(
    "oficina_usuario_actual",
    default=None,
)


def _usuario_actual() -> UsuarioAutenticado | None:
    return _USUARIO_ACTUAL_CTX.get()


def _config_actual() -> ConfiguracionOficina:
    usuario = _usuario_actual()
    if usuario is not None and usuario.user_id:
        uid = sanitizar_user_id(usuario.user_id)
        cfg = ConfiguracionOficina(raiz=CONFIG.raiz / "usuarios" / uid)
        cfg.asegurar_directorios()
        return cfg
    return CONFIG


def _lock_procesamiento_actual() -> threading.RLock:
    raiz = _config_actual().raiz.resolve()
    if raiz == CONFIG.raiz.resolve():
        return _PROCESAMIENTO_LOCK
    with _ALMACENES_LOCK:
        lock = _PROCESAMIENTO_LOCKS.get(raiz)
        if lock is None:
            lock = threading.RLock()
            _PROCESAMIENTO_LOCKS[raiz] = lock
        return lock


def _centro_eventos_actual() -> CentroEventosTiempoReal:
    usuario = _usuario_actual()
    if usuario is None or not usuario.user_id:
        return CENTRO_EVENTOS
    uid = sanitizar_user_id(usuario.user_id)
    with _CENTROS_LOCK:
        centro = _CENTROS_USUARIOS.get(uid)
        if centro is None:
            centro = CentroEventosTiempoReal()
            _CENTROS_USUARIOS[uid] = centro
        return centro


def _almacen_estado() -> AlmacenEstadoSistema:
    ruta = _config_actual().ruta_estado_sistema.resolve()
    with _ALMACENES_LOCK:
        almacen = _ALMACENES_ESTADO.get(ruta)
        if almacen is None:
            almacen = AlmacenEstadoSistema(ruta)
            _ALMACENES_ESTADO[ruta] = almacen
        return almacen


def _observador() -> RegistroOperacional:
    global _CACHE_RAIZ_OBS, _OBSERVADOR_INST
    raiz_actual = CONFIG.raiz.resolve()
    if _OBSERVADOR_INST is None or _CACHE_RAIZ_OBS != raiz_actual:
        _CACHE_RAIZ_OBS = raiz_actual
        _OBSERVADOR_INST = RegistroOperacional(
            ruta_metricas=CONFIG.ruta_metricas,
            ruta_auditoria=CONFIG.ruta_auditoria,
        )
    return _OBSERVADOR_INST


def _uso_ia() -> RegistroUsoIA:
    global _CACHE_RAIZ_USO, _USO_IA_INST
    cfg = _config_actual()
    raiz_actual = cfg.raiz.resolve()
    if raiz_actual == CONFIG.raiz.resolve():
        if _USO_IA_INST is None or _CACHE_RAIZ_USO != raiz_actual:
            _CACHE_RAIZ_USO = raiz_actual
            _USO_IA_INST = RegistroUsoIA(ruta_json=cfg.ruta_uso_ia)
        return _USO_IA_INST
    with _ALMACENES_LOCK:
        uso = _USOS_IA.get(raiz_actual)
        if uso is None:
            uso = RegistroUsoIA(ruta_json=cfg.ruta_uso_ia)
            _USOS_IA[raiz_actual] = uso
        return uso


def _ruta_env() -> Path:
    return resolver_ruta_env(CONFIG.raiz, RAIZ)


def _seguridad() -> ConfiguracionSeguridad:
    return ConfiguracionSeguridad.desde_entorno(env_path=_ruta_env())


def _privacidad() -> ConfiguracionPrivacidad:
    return ConfiguracionPrivacidad.desde_entorno(
        env_path=_ruta_env(),
        config_json_path=CONFIG.ruta_config_privacidad,
    )


def _ia():
    return crear_cliente_ia(
        env_path=_ruta_env(),
        privacidad=_privacidad(),
        uso=_uso_ia(),
        observador=_observador(),
    )


def _webhooks():
    return crear_cliente_webhooks(
        env_path=_ruta_env(),
        config_json_path=CONFIG.ruta_config_webhooks,
        observador=_observador(),
    )


def _supabase():
    cliente = crear_cliente_supabase(
        env_path=_ruta_env(),
        config_json_path=CONFIG.ruta_config_supabase,
    )
    usuario = _usuario_actual()
    if usuario is not None and usuario.user_id:
        cliente.user_id = usuario.user_id
        cliente.user_token = usuario.access_token or None
    return cliente


def _repositorio() -> RepositorioOficina:
    usuario = _usuario_actual()
    sb = _supabase()
    return RepositorioOficina(
        config=_config_actual(),
        supabase=sb,
        user_id=(usuario.user_id if usuario else None),
    )


def _orquestador() -> OrquestadorMultiagente:
    return OrquestadorMultiagente(config=_config_actual(), ia=_ia(), webhooks=_webhooks())


def _directorio_ubicacion(ubicacion: str) -> Path:
    cfg = _config_actual()
    mapa = {
        "entrada": cfg.dir_entrada,
        "facturas": cfg.dir_procesados / "facturas",
        "tickets": cfg.dir_procesados / "tickets",
        "documentos": cfg.dir_procesados / "documentos",
        "revisar": cfg.dir_revisar,
        "resumenes": cfg.dir_resumenes,
    }
    if ubicacion not in mapa:
        raise HTTPException(status_code=400, detail=f"Ubicación no válida: {ubicacion}")
    return mapa[ubicacion]


def _resolver_archivo_seguro(ubicacion_o_carpeta: str | Path, nombre: str) -> Path:
    carpeta = (
        ubicacion_o_carpeta
        if isinstance(ubicacion_o_carpeta, Path)
        else _directorio_ubicacion(ubicacion_o_carpeta)
    )
    try:
        return resolver_ruta_segura(carpeta, nombre)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _leer_texto_seguro(ruta: Path) -> str:
    try:
        return ruta.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ruta.read_text(encoding="latin-1")


def _sincronizar_uso_ia(ia: Any, prev_llamadas: int, prev_gasto: float) -> None:
    actual_llamadas = int(getattr(ia, "llamadas_realizadas", 0) or 0)
    actual_gasto = float(getattr(ia, "gasto_estimado_usd", 0.0) or 0.0)
    delta_llamadas = max(0, actual_llamadas - prev_llamadas)
    delta_gasto = max(0.0, actual_gasto - prev_gasto)
    if delta_llamadas > 0 or delta_gasto > 0:
        _almacen_estado().registrar_uso_ia(delta_llamadas, delta_gasto)


def _registrar_actividad_resultados(resultados: list[dict[str, Any]]) -> None:
    almacen = _almacen_estado()
    for r in resultados:
        almacen.registrar_actividad(
            tipo="ok" if r.get("estado") == "ok" else "revisar",
            titulo=str(r.get("archivo", "")),
            mensaje=str(r.get("mensaje", "")),
            categoria=str(r.get("categoria", "revisar")),
        )


def _metricas_ia(ia: Any) -> tuple[int, float]:
    llamadas = int(getattr(ia, "llamadas_realizadas", len(getattr(ia, "llamadas", []))))
    gasto = float(getattr(ia, "gasto_estimado_usd", 0.0))
    return llamadas, gasto


def _serializar_factura(f: Any) -> dict | None:
    if f is None:
        return None
    return {
        "fecha": f.fecha,
        "proveedor": f.proveedor,
        "subtotal": f.subtotal,
        "impuestos": f.impuestos,
        "total": f.total,
        "archivo_origen": f.archivo_origen,
        "categoria": getattr(f, "categoria", "facturas"),
    }


def _serializar_resultado(res: dict[str, Any]) -> dict[str, Any]:
    """Convierte un resultado del pipeline en JSON serializable."""
    org = res.get("organizacion")
    proc = res.get("procesamiento")
    enr = res.get("enrutamiento")
    enr_datos = enr.datos if enr and isinstance(enr.datos, dict) else {}
    decision = enr_datos.get("decision")
    if isinstance(decision, dict):
        decision_val = lambda campo: decision.get(campo)
    else:
        decision_val = lambda campo: getattr(decision, campo, None)
    enrutamiento = (
        None
        if enr is None
        else {
            "estado": enr.estado,
            "mensaje": enr.mensaje,
            "tipo": decision_val("tipo"),
            "confianza": decision_val("confianza"),
            "razon": decision_val("razon"),
            "senales": decision_val("senales"),
            "origen_decision": decision_val("origen_decision"),
            "webhook_enviado": bool(enr_datos.get("webhook_enviado", False)),
            "webhook_url": enr_datos.get("webhook_url", ""),
            "webhook_status": enr_datos.get("webhook_status"),
            "webhook_error": enr_datos.get("webhook_error"),
            "webhook_entregas": enr_datos.get("webhook_entregas", []),
            "webhook_exitosos": enr_datos.get("webhook_exitosos", 0),
            "webhook_fallidos": enr_datos.get("webhook_fallidos", 0),
        }
    )
    return {
        "archivo": res["archivo"],
        "estado": res["estado"],
        "categoria": res["categoria"],
        "mensaje": res["mensaje"],
        "confianza": org.datos.get("confianza") if org and org.datos else None,
        "razon": org.datos.get("razon") if org and org.datos else None,
        "factura": _serializar_factura(proc.datos.get("factura") if proc and proc.datos else None),
        "ruta_salida": str(proc.datos.get("ruta_salida", "")) if proc and proc.datos else None,
        "enrutamiento": enrutamiento,
        "webhook": res.get("webhook"),
        "duracion_ms": res.get("duracion_ms"),
        "trace_id": res.get("trace_id"),
    }


def _ruta_destino_final_resultado(res: dict[str, Any]) -> str | None:
    enr = res.get("enrutamiento")
    if enr and isinstance(enr.datos, dict) and enr.datos.get("ruta_destino"):
        return str(enr.datos["ruta_destino"])
    proc = res.get("procesamiento")
    if proc and isinstance(proc.datos, dict) and proc.datos.get("ruta_revision"):
        return str(proc.datos["ruta_revision"])
    org = res.get("organizacion")
    if org and isinstance(org.datos, dict) and org.datos.get("ruta_destino"):
        return str(org.datos["ruta_destino"])
    return None


def _ejecutar_y_registrar_archivo(
    ruta_origen: Path,
    ia: Any,
    webhooks: Any,
    origen_traza: str = "pipeline",
    progreso_cb: Any = None,
    observador: RegistroOperacional | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Ejecuta `procesar_archivo` capturando entradas usadas, traza, progreso SSE y snapshot deshacible."""
    cfg = _config_actual()
    entrada_usada = extraer_entrada_usada(ruta_origen, cfg.raiz, max_chars=1200, incluir_imagen=False)
    t0 = time.monotonic()
    res = procesar_archivo(
        ruta_origen,
        config=cfg,
        ia=ia,
        webhooks=webhooks,
        progreso_cb=progreso_cb,
        observador=observador,
    )
    duracion_ms = int((time.monotonic() - t0) * 1000)

    repo = _repositorio()
    traza_raw = construir_traza_pipeline(
        res=res,
        raiz=cfg.raiz,
        ruta_origen=ruta_origen,
        entrada_usada=entrada_usada,
        ia=ia,
        duracion_ms=duracion_ms,
        origen=origen_traza,
    )
    traza = repo.registrar_traza(traza_raw)

    destino_final = _ruta_destino_final_resultado(res)
    repo.sincronizar_resultado_pipeline(res, ruta_origen, destino_final, traza)

    accion_reg: dict[str, Any] | None = None
    if destino_final:
        proc = res.get("procesamiento")
        proc_datos = proc.datos if proc and isinstance(proc.datos, dict) else {}
        snap: dict[str, Any] = {
            "archivo": res["archivo"],
            "movimientos": [{"origen": str(ruta_origen), "destino": destino_final}],
        }
        if proc and proc.estado == "ok" and proc_datos.get("registrado"):
            snap["excel_insertado"] = {
                "indice": None,
                "hash": str(proc_datos.get("hash", "")),
                "archivo_origen": res["archivo"],
            }
        if proc and proc.estado == "ok" and proc_datos.get("ruta_salida"):
            snap["resumen_creado"] = {"ruta": str(proc_datos["ruta_salida"])}

        accion_reg = repo.registrar_accion_ejecutada(
            tipo="procesar_archivo",
            titulo=f"Procesado: {res['archivo']}",
            descripcion=res["mensaje"],
            snapshot_deshacer=snap,
            previsualizacion={
                "resumen_cambio": f"{entrada_usada.get('ruta')} → {res['categoria']}/",
                "cambios": [{"campo": "estado", "antes": "pendiente", "despues": res["estado"]}],
                "archivos_afectados": [{"accion": "mover", "origen": str(ruta_origen), "destino": destino_final}],
                "validacion": {"valida": res["estado"] == "ok", "mensaje": res["mensaje"]},
            },
            entradas_usadas=[entrada_usada],
            traza_id=traza["id"],
            origen=origen_traza,
        )

    serializado = _serializar_resultado(res)
    serializado["traza_id"] = traza["id"]
    serializado["traza"] = traza
    serializado["entradas_usadas"] = [entrada_usada]
    if accion_reg:
        serializado["accion_id"] = accion_reg["id"]
    return serializado, traza, accion_reg


def _procesar_archivo_vigilado(ruta: Path) -> None:
    if not _es_archivo_procesable(ruta):
        return
    centro = _centro_eventos_actual()
    with _lock_procesamiento_actual():
        if not _es_archivo_procesable(ruta):
            return
        ia = _ia()
        prev_llamadas, prev_gasto = _metricas_ia(ia)
        webhooks = _webhooks()
        centro.publicar(
            {
                "tipo": "lote_iniciado",
                "origen": "vigilancia",
                "total": 1,
                "archivos": [ruta.name],
            }
        )
        serializado, _, _ = _ejecutar_y_registrar_archivo(
            ruta,
            ia=ia,
            webhooks=webhooks,
            origen_traza="vigilancia",
            progreso_cb=centro.publicar,
            observador=_observador(),
        )
        _sincronizar_uso_ia(ia, prev_llamadas, prev_gasto)
        _registrar_actividad_resultados([serializado])
        llamadas, gasto = _metricas_ia(ia)
        centro.publicar(
            {
                "tipo": "lote_progreso",
                "procesados": 1,
                "total": 1,
                "porcentaje": 100,
                "archivo": ruta.name,
                "estado": serializado.get("estado", "ok"),
                "categoria": serializado.get("categoria", "revisar"),
            }
        )
        centro.publicar(
            {
                "tipo": "lote_completado",
                "origen": "vigilancia",
                "total": 1,
                "ok": 1 if serializado.get("estado") == "ok" else 0,
                "revisar": 1 if serializado.get("estado") == "revisar" else 0,
                "error": 1 if serializado.get("estado") == "error" else 0,
                "llamadas_realizadas": llamadas,
                "gasto_estimado_usd": gasto,
            }
        )


def _obtener_vigilante() -> VigilanteEntrada:
    global _VIGILANTE
    cfg = _config_actual()
    usuario = _usuario_actual()
    centro = _centro_eventos_actual()

    def _detectar_con_ctx(ruta: Path) -> None:
        tok = _USUARIO_ACTUAL_CTX.set(usuario)
        try:
            _procesar_archivo_vigilado(ruta)
        finally:
            _USUARIO_ACTUAL_CTX.reset(tok)

    def _estado_con_ctx(activo: bool) -> None:
        centro.publicar({"tipo": "vigilancia_estado", "activo": activo})

    with _VIGILANTE_LOCK:
        if usuario is None or not usuario.user_id:
            if _VIGILANTE is None or _VIGILANTE.dir_entrada != cfg.dir_entrada:
                if _VIGILANTE is not None and _VIGILANTE.activo:
                    _VIGILANTE.detener()
                _VIGILANTE = VigilanteEntrada(
                    dir_entrada=cfg.dir_entrada,
                    es_procesable=_es_archivo_procesable,
                    al_detectar=_procesar_archivo_vigilado,
                    al_cambiar_estado=lambda activo: CENTRO_EVENTOS.publicar(
                        {"tipo": "vigilancia_estado", "activo": activo}
                    ),
                    intervalo=1.0,
                )
            return _VIGILANTE

        clave = cfg.raiz.resolve()
        vig = _VIGILANTES_USUARIOS.get(clave)
        if vig is None or vig.dir_entrada != cfg.dir_entrada:
            if vig is not None and vig.activo:
                vig.detener()
            vig = VigilanteEntrada(
                dir_entrada=cfg.dir_entrada,
                es_procesable=_es_archivo_procesable,
                al_detectar=_detectar_con_ctx,
                al_cambiar_estado=_estado_con_ctx,
                intervalo=1.0,
            )
            _VIGILANTES_USUARIOS[clave] = vig
        return vig


@asynccontextmanager
async def _lifespan(_: FastAPI):
    CONFIG.asegurar_directorios()
    if _almacen_estado().obtener_snapshot().get("vigilancia_activa"):
        _obtener_vigilante().iniciar()
    try:
        yield
    finally:
        with _VIGILANTE_LOCK:
            if _VIGILANTE is not None and _VIGILANTE.activo:
                _VIGILANTE.detener()
            for vig in _VIGILANTES_USUARIOS.values():
                if vig.activo:
                    vig.detener()


_SEGURIDAD_INICIAL = _seguridad()

app = FastAPI(title="Oficina Automática", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_SEGURIDAD_INICIAL.cors_origins,
    allow_credentials="*" not in _SEGURIDAD_INICIAL.cors_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Request-ID"],
)

# Sirve el HTML/CSS/JS del escritorio directamente desde la raíz
app.mount("/static", StaticFiles(directory=str(DIR_UI)), name="ui")

_RUTAS_PUBLICAS = {
    "/api/salud",
    "/api/auth/sesion",
    "/api/auth/login",
    "/api/auth/registro",
    "/api/auth/refresh",
    "/api/auth/logout",
}


def _rol_requerido(metodo: str, ruta: str) -> str:
    if ruta == "/api/supabase/schema" and metodo.upper() == "GET":
        return "lector"
    if (
        ruta.startswith("/api/webhooks")
        or ruta.startswith("/api/privacidad")
        or ruta.startswith("/api/supabase")
        or ruta in ("/api/ia/reiniciar-uso", "/api/estado/reiniciar-ia", "/api/auditoria")
    ):
        return "admin"
    if metodo.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        return "operador"
    return "lector"


def _supabase_auth_http(
    seg: ConfiguracionSeguridad,
    ruta: str,
    payload: dict[str, Any] | None = None,
    *,
    bearer_token: str = "",
) -> tuple[int, dict[str, Any]]:
    if not seg.supabase_url or not seg.supabase_publishable_key:
        raise HTTPException(
            status_code=503,
            detail="Supabase Auth no está configurado en el servidor.",
        )
    url = f"{seg.supabase_url}{ruta}"
    headers = {
        "apikey": seg.supabase_publishable_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = (exc.read() or b"").decode("utf-8", errors="replace")
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"msg": raw}
        return int(exc.code), data if isinstance(data, dict) else {"msg": str(data)}
    except urllib.error.URLError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"No se pudo conectar con Supabase Auth: {exc.reason}",
        ) from exc


def _establecer_cookies_sesion(
    response: Response,
    token: str,
    refresh_token: str = "",
    *,
    secure: bool = False,
) -> None:
    response.set_cookie(
        key=COOKIE_SESION,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    if refresh_token:
        response.set_cookie(
            key=COOKIE_REFRESH,
            value=refresh_token,
            httponly=True,
            samesite="lax",
            secure=secure,
        )


def _respuesta_sesion(
    seg: ConfiguracionSeguridad,
    usuario: UsuarioAutenticado | None,
    *,
    refresh_disponible: bool = False,
) -> dict[str, Any]:
    if not seg.requiere_autenticacion():
        return {
            "auth_requerida": False,
            "autenticado": True,
            "rol": "local-admin",
            "modo": "local",
            "tokens_fallback": False,
            "usuario": None,
            "refresh_disponible": False,
            "supabase_auth": seg.info_supabase_publica(),
        }
    return {
        "auth_requerida": True,
        "autenticado": usuario is not None,
        "rol": usuario.rol if usuario else None,
        "modo": "supabase" if seg.supabase_auth_activa() else "token",
        "tokens_fallback": seg.tokens_configurados(),
        "usuario": usuario.resumen_publico() if usuario else None,
        "refresh_disponible": refresh_disponible,
        "supabase_auth": seg.info_supabase_publica(),
    }


@app.middleware("http")
async def middleware_seguridad_y_observabilidad(request: Request, call_next):
    trace_id = request.headers.get("X-Request-ID") or nuevo_trace_id()
    token_trace = trace_id_actual.set(trace_id)
    token_usuario = _USUARIO_ACTUAL_CTX.set(None)
    inicio = time.perf_counter()
    obs = _observador()
    seg = _seguridad()
    ruta = request.url.path
    metodo = request.method.upper()

    try:
        request.state.rol = "local-admin"
        request.state.usuario = None
        if ruta.startswith("/api/") and ruta not in _RUTAS_PUBLICAS and metodo != "OPTIONS":
            if seg.requiere_autenticacion():
                if not seg.tokens_configurados() and not seg.supabase_auth_activa():
                    duracion = (time.perf_counter() - inicio) * 1000.0
                    obs.registrar_http(503, duracion)
                    resp = JSONResponse(
                        status_code=503,
                        content={
                            "detail": "Autenticación habilitada pero no hay tokens ni Supabase Auth configurados en el servidor."
                        },
                    )
                    resp.headers["X-Request-ID"] = trace_id
                    return resp

                token = extraer_token_peticion(
                    authorization=request.headers.get("Authorization"),
                    x_api_key=request.headers.get("X-API-Key"),
                    cookie_token=request.cookies.get(COOKIE_SESION),
                )
                usuario = seg.autenticar_peticion(token)
                if usuario is None:
                    duracion = (time.perf_counter() - inicio) * 1000.0
                    obs.registrar_http(401, duracion)
                    obs.registrar_auditoria(
                        "auth.fallida",
                        actor="anonimo",
                        detalle={"metodo": metodo, "ruta": ruta},
                    )
                    resp = JSONResponse(
                        status_code=401,
                        content={
                            "detail": "No autenticado. Inicia sesión o proporciona un token válido."
                        },
                    )
                    resp.headers["X-Request-ID"] = trace_id
                    return resp

                rol_req = _rol_requerido(metodo, ruta)
                if not seg.tiene_permiso(usuario.rol, rol_req):
                    duracion = (time.perf_counter() - inicio) * 1000.0
                    obs.registrar_http(403, duracion)
                    obs.registrar_auditoria(
                        "auth.denegada",
                        actor=usuario.email or usuario.rol,
                        detalle={"metodo": metodo, "ruta": ruta, "rol_requerido": rol_req},
                    )
                    resp = JSONResponse(
                        status_code=403,
                        content={"detail": f"Permiso insuficiente: se requiere rol '{rol_req}'."},
                    )
                    resp.headers["X-Request-ID"] = trace_id
                    return resp

                request.state.rol = usuario.rol
                request.state.usuario = usuario
                _USUARIO_ACTUAL_CTX.set(usuario)

        response = await call_next(request)
        duracion = (time.perf_counter() - inicio) * 1000.0
        obs.registrar_http(response.status_code, duracion)
        response.headers["X-Request-ID"] = trace_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response
    finally:
        _USUARIO_ACTUAL_CTX.reset(token_usuario)
        trace_id_actual.reset(token_trace)


# ── Salud, Auth y Estado ─────────────────────────────────────────────────────


@app.get("/api/salud")
def salud():
    return {"ok": True, "servicio": "oficina-automatica"}


@app.get("/api/salud/detalle")
def salud_detalle():
    cfg_dir = _config_actual()
    ia = _ia()
    priv = _privacidad()
    seg = _seguridad()
    directorios_ok = all(
        d.is_dir()
        for d in (
            cfg_dir.dir_entrada,
            cfg_dir.dir_procesados,
            cfg_dir.dir_revisar,
            cfg_dir.dir_resumenes,
        )
    )
    llamadas_ia, gasto_ia = _metricas_ia(ia)
    cfg = getattr(ia, "config", None)
    presupuesto_restante = max(0.0, round(float(getattr(cfg, "limite_gasto_usd", 1.0)) - gasto_ia, 6))
    llamadas_restantes = max(0, int(getattr(cfg, "max_llamadas", 100)) - llamadas_ia)
    return {
        "ok": directorios_ok,
        "servicio": "oficina-automatica",
        "checks": {
            "directorios_ok": directorios_ok,
            "auth_requerida": seg.requiere_autenticacion(),
            "tokens_configurados": seg.tokens_configurados(),
            "supabase_auth_activa": seg.supabase_auth_activa(),
            "solo_local": priv.solo_local,
            "redactar_pii_nube": priv.redactar_pii_nube,
            "presupuesto_restante_usd": presupuesto_restante,
            "llamadas_restantes": llamadas_restantes,
        },
        "metricas_resumen": _observador().snapshot(),
    }


@app.get("/api/auth/sesion")
def sesion_auth(request: Request):
    seg = _seguridad()
    if not seg.requiere_autenticacion():
        return _respuesta_sesion(seg, None)
    token = extraer_token_peticion(
        authorization=request.headers.get("Authorization"),
        x_api_key=request.headers.get("X-API-Key"),
        cookie_token=request.cookies.get(COOKIE_SESION),
    )
    usuario = seg.autenticar_peticion(token)
    refresh_disp = bool(seg.supabase_auth_activa() and request.cookies.get(COOKIE_REFRESH))
    return _respuesta_sesion(seg, usuario, refresh_disponible=refresh_disp)


@app.post("/api/auth/login")
def login_auth(datos: dict[str, Any], response: Response, request: Request):
    seg = _seguridad()
    if not seg.requiere_autenticacion():
        return _respuesta_sesion(seg, None)

    access_token = str(datos.get("access_token") or "").strip()
    refresh_token = str(datos.get("refresh_token") or "").strip()
    email = str(datos.get("email") or "").strip()
    password = str(datos.get("password") or "")
    token_estatico = str(datos.get("token") or "").strip()

    if not access_token and not token_estatico and not (email and password):
        hdr_tok = extraer_token_peticion(authorization=request.headers.get("Authorization"))
        if hdr_tok:
            access_token = hdr_tok

    if email and password:
        if not seg.supabase_auth_activa():
            raise HTTPException(
                status_code=400,
                detail="El inicio de sesión con correo requiere configurar Supabase Auth.",
            )
        status, sb_resp = _supabase_auth_http(
            seg,
            "/auth/v1/token?grant_type=password",
            {"email": email, "password": password},
        )
        if status >= 400 or not sb_resp.get("access_token"):
            msg = sb_resp.get("error_description") or sb_resp.get("msg") or sb_resp.get("error") or "Credenciales inválidas."
            _observador().registrar_auditoria("auth.login_fallido", actor=email)
            raise HTTPException(status_code=401, detail=str(msg))
        access_token = str(sb_resp["access_token"])
        refresh_token = str(sb_resp.get("refresh_token") or "")

    candidato = access_token or token_estatico
    usuario = seg.autenticar_peticion(candidato)
    if usuario is None:
        _observador().registrar_auditoria("auth.login_fallido", actor="anonimo")
        raise HTTPException(status_code=401, detail="Token o credenciales inválidas.")

    _establecer_cookies_sesion(
        response,
        candidato,
        refresh_token=refresh_token,
        secure=(request.url.scheme == "https"),
    )
    _observador().registrar_auditoria(
        "auth.login_exitoso",
        actor=usuario.email or usuario.user_id or usuario.rol,
        detalle={"origen": usuario.origen, "proveedor": usuario.proveedor},
    )
    return _respuesta_sesion(seg, usuario, refresh_disponible=bool(refresh_token))


@app.post("/api/auth/registro")
def registro_auth(datos: dict[str, Any], response: Response, request: Request):
    seg = _seguridad()
    if not seg.supabase_auth_activa():
        raise HTTPException(
            status_code=400,
            detail="El registro de usuarios requiere configurar Supabase Auth.",
        )
    email = str(datos.get("email") or "").strip()
    password = str(datos.get("password") or "")
    nombre = str(datos.get("nombre") or "").strip()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Ingresa un correo electrónico válido.")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="La contraseña debe tener al menos 6 caracteres.")

    payload: dict[str, Any] = {"email": email, "password": password}
    if nombre:
        payload["data"] = {"full_name": nombre}
    status, sb_resp = _supabase_auth_http(seg, "/auth/v1/signup", payload)
    if status >= 400:
        msg = sb_resp.get("error_description") or sb_resp.get("msg") or sb_resp.get("error") or "No se pudo crear la cuenta."
        raise HTTPException(status_code=400, detail=str(msg))

    sesion_obj = sb_resp.get("session") if isinstance(sb_resp.get("session"), dict) else sb_resp
    access_token = str((sesion_obj or {}).get("access_token") or "").strip()
    refresh_token = str((sesion_obj or {}).get("refresh_token") or "").strip()
    if access_token:
        usuario = seg.autenticar_supabase_jwt(access_token)
        if usuario is not None:
            _establecer_cookies_sesion(
                response,
                access_token,
                refresh_token=refresh_token,
                secure=(request.url.scheme == "https"),
            )
            _observador().registrar_auditoria("auth.registro_exitoso", actor=usuario.email or usuario.user_id)
            return {**_respuesta_sesion(seg, usuario, refresh_disponible=bool(refresh_token)), "confirmacion_requerida": False}

    return {
        "auth_requerida": True,
        "autenticado": False,
        "confirmacion_requerida": True,
        "mensaje": "Cuenta creada. Revisa tu correo para confirmarla antes de iniciar sesión.",
        "supabase_auth": seg.info_supabase_publica(),
    }


@app.post("/api/auth/refresh")
def refresh_auth(request: Request, response: Response, datos: dict[str, Any] = Body(default={})):
    seg = _seguridad()
    if not seg.supabase_auth_activa():
        raise HTTPException(status_code=400, detail="Supabase Auth no está activo.")
    refresh_token = str((datos or {}).get("refresh_token") or request.cookies.get(COOKIE_REFRESH) or "").strip()
    if not refresh_token:
        raise HTTPException(status_code=401, detail="No hay refresh token disponible.")

    status, sb_resp = _supabase_auth_http(
        seg,
        "/auth/v1/token?grant_type=refresh_token",
        {"refresh_token": refresh_token},
    )
    access_token = str(sb_resp.get("access_token") or "").strip()
    nuevo_refresh = str(sb_resp.get("refresh_token") or refresh_token).strip()
    if status >= 400 or not access_token:
        response.delete_cookie(COOKIE_SESION)
        response.delete_cookie(COOKIE_REFRESH)
        raise HTTPException(status_code=401, detail="Sesión expirada. Inicia sesión nuevamente.")

    usuario = seg.autenticar_supabase_jwt(access_token)
    if usuario is None:
        response.delete_cookie(COOKIE_SESION)
        response.delete_cookie(COOKIE_REFRESH)
        raise HTTPException(status_code=401, detail="No se pudo validar el token renovado.")

    _establecer_cookies_sesion(
        response,
        access_token,
        refresh_token=nuevo_refresh,
        secure=(request.url.scheme == "https"),
    )
    return _respuesta_sesion(seg, usuario, refresh_disponible=True)


@app.post("/api/auth/logout")
def logout_auth(response: Response):
    response.delete_cookie(COOKIE_SESION)
    response.delete_cookie(COOKIE_REFRESH)
    return {"autenticado": False}


@app.get("/api/estado")
def estado():
    cfg_dir = _config_actual()
    ia = _ia()
    cfg = getattr(ia, "config", None)
    ia_info = info_ia_segura(ia)
    uso = ia.resumen_uso() if hasattr(ia, "resumen_uso") else {}
    llamadas_ia, gasto_ia = _metricas_ia(ia)

    wh = _webhooks()
    repo = _repositorio()
    hist = wh.obtener_historial(limite=1) if hasattr(wh, "obtener_historial") else {"total_pendientes": 0}
    snap_rt = _centro_eventos_actual().snapshot()
    snap_est = _almacen_estado().obtener_snapshot()

    acciones = repo.listar_acciones(limite=200)
    pendientes_acc = sum(1 for a in acciones if a.get("estado") == "pendiente")
    reversibles_acc = sum(1 for a in acciones if a.get("estado") == "aprobada" and a.get("reversible"))
    trazas = repo.listar_trazas(limite=200)
    entrada_items = repo.listar_entrada()
    revisar_items = repo.listar_revisar()
    resumenes_items = repo.listar_resumenes()

    orq = _orquestador()
    agentes_activos = len(orq.listar_agentes(solo_habilitados=True))
    ejecuciones_total = len(orq.listar_ejecuciones(limite=200))

    vigilante = _obtener_vigilante()
    vig_activa = bool(vigilante.activo or snap_est.get("vigilancia_activa", False))
    usuario = _usuario_actual()

    return {
        "proveedor": ia_info["proveedor"],
        "modelo_texto": ia_info["modelo_texto"],
        "modelo_vision": ia_info["modelo_vision"],
        "modo_demo": ia.estado_demo() if hasattr(ia, "estado_demo") else {"habilitado": False, "activo": False, "motivo": ""},
        "limite_gasto_usd": float(getattr(cfg, "limite_gasto_usd", 1.0)),
        "max_llamadas": int(getattr(cfg, "max_llamadas", 100)),
        "rpm_max": int(getattr(cfg, "rpm_max", 0) or 0),
        "max_tokens_salida": int(getattr(cfg, "max_tokens_salida", 1500) or 1500),
        "proveedor_respaldo": str(getattr(cfg, "proveedor_respaldo", "") or ""),
        "llamadas_realizadas": llamadas_ia,
        "gasto_estimado_usd": gasto_ia,
        "tokens_entrada": uso.get("tokens_entrada", 0),
        "tokens_salida": uso.get("tokens_salida", 0),
        "uso_por_proveedor": uso.get("por_proveedor", {}),
        "entrada_count": len(entrada_items),
        "revisar_count": len(revisar_items),
        "resumenes_count": len(resumenes_items),
        "acciones_pendientes_count": pendientes_acc,
        "acciones_reversibles_count": reversibles_acc,
        "trazas_count": len(trazas),
        "agentes_activos_count": agentes_activos,
        "ejecuciones_count": ejecuciones_total,
        "webhooks": wh.config.resumen_seguro(),
        "webhooks_pendientes": hist.get("total_pendientes", 0),
        "vigilancia_activa": vig_activa,
        "procesando": snap_rt["lote"]["ejecutando"],
        "directorio_datos": str(cfg_dir.raiz),
        "usuario": usuario.resumen_publico() if usuario else None,
        "privacidad": _privacidad().resumen_seguro(),
        "seguridad": _seguridad().resumen_seguro(),
        "persistencia_nube": repo.estado_persistencia(),
    }


@app.post("/api/estado/reiniciar-ia")
def reiniciar_estado_ia():
    snap = _almacen_estado().reiniciar_uso_ia()
    _uso_ia().reiniciar()
    _observador().registrar_auditoria("ia.uso_reiniciado", actor="admin")
    return {
        "ok": True,
        "llamadas_realizadas": snap["ia_llamadas_realizadas"],
        "gasto_estimado_usd": snap["ia_gasto_estimado_usd"],
    }


@app.post("/api/ia/reiniciar-uso")
def reiniciar_uso_ia(request: Request):
    uso = _uso_ia()
    uso.reiniciar()
    _almacen_estado().reiniciar_uso_ia()
    actor = getattr(request.state, "rol", "admin")
    _observador().registrar_auditoria("ia.uso_reiniciado", actor=actor)
    return uso.resumen()


@app.get("/api/actividad")
def listar_actividad():
    return _almacen_estado().obtener_snapshot().get("actividad", [])


@app.get("/api/despliegue")
def diagnostico_despliegue():
    cfg_dir = _config_actual()
    ia = _ia()
    cfg = getattr(ia, "config", None)
    proveedor = getattr(cfg, "proveedor", "ollama")
    if proveedor == "openrouter":
        ia_lista = bool(getattr(cfg, "openrouter_api_key", ""))
    elif proveedor == "dashscope":
        ia_lista = bool(getattr(cfg, "dashscope_api_key", ""))
    else:
        ia_lista = bool(getattr(cfg, "ollama_url", ""))

    info = obtener_info_plataforma(cfg_dir.raiz, RAIZ)
    info["ia_configurada"] = ia_lista
    info["proveedor_ia"] = proveedor
    info["vigilancia_activa"] = bool(
        _obtener_vigilante().activo or _almacen_estado().obtener_snapshot().get("vigilancia_activa", False)
    )
    info["webhooks_activos"] = _webhooks().config.esta_configurado()
    sb_info = _repositorio().estado_persistencia()
    info["supabase"] = sb_info
    info["persistencia"]["supabase_activo"] = sb_info["activo"]
    info["persistencia"]["supabase_config"] = CONFIG.ruta_config_supabase.is_file()
    return info


@app.get("/api/metricas")
def obtener_metricas():
    return {
        "operacion": _observador().snapshot(),
        "uso_ia": _uso_ia().resumen(),
    }


@app.get("/api/metricas/prometheus")
def obtener_metricas_prometheus():
    return PlainTextResponse(
        content=_observador().exportar_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/api/auditoria")
def obtener_auditoria(limite: int = 50):
    return {"eventos": _observador().leer_auditoria(limite=min(max(1, limite), 200))}


@app.get("/api/privacidad")
def obtener_privacidad():
    return _privacidad().resumen_seguro()


@app.post("/api/privacidad")
def guardar_privacidad(datos: dict[str, Any], request: Request):
    cfg = _privacidad()
    for campo in (
        "solo_local",
        "redactar_pii_nube",
        "redactar_pii_local",
        "openrouter_zero_retention",
        "incluir_texto_crudo_en_logs",
        "permitir_redes_privadas_webhooks",
    ):
        if campo in datos:
            setattr(cfg, campo, bool(datos[campo]))
    if "proveedores_permitidos" in datos:
        if not isinstance(datos["proveedores_permitidos"], list) or not datos["proveedores_permitidos"]:
            raise HTTPException(
                status_code=400, detail="proveedores_permitidos debe ser una lista no vacía."
            )
        validos = {"ollama", "openrouter", "dashscope"}
        limpios = tuple(
            str(p).strip().lower()
            for p in datos["proveedores_permitidos"]
            if str(p).strip().lower() in validos
        )
        if not limpios:
            raise HTTPException(
                status_code=400,
                detail="proveedores_permitidos debe incluir al menos uno de: ollama, openrouter, dashscope.",
            )
        cfg.proveedores_permitidos = limpios
    cfg.guardar_en_json(CONFIG.ruta_config_privacidad)
    actor = getattr(request.state, "rol", "admin")
    _observador().registrar_auditoria(
        "privacidad.actualizada", actor=actor, detalle=cfg.resumen_seguro()
    )
    return cfg.resumen_seguro()


# ── Tiempo real (SSE) y Vigilancia ───────────────────────────────────────────


@app.get("/api/progreso")
def obtener_progreso():
    snap = _centro_eventos_actual().snapshot()
    snap["vigilancia_activa"] = _obtener_vigilante().activo
    return snap


@app.get("/api/eventos")
async def stream_eventos(
    request: Request,
    ultimo_id: int = 0,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    una_vez: bool = False,
):
    desde_id = ultimo_id
    if last_event_id and last_event_id.isdigit():
        desde_id = max(desde_id, int(last_event_id))

    centro = _centro_eventos_actual()
    vigilante_activo = _obtener_vigilante().activo
    loop = asyncio.get_running_loop()
    cola = centro.suscribir(loop)

    async def generador():
        try:
            snap = centro.snapshot()
            snap["vigilancia_activa"] = vigilante_activo
            yield formato_sse("snapshot", snap, event_id=snap["ultimo_id"])

            if desde_id > 0:
                for ev in centro.eventos_desde(desde_id):
                    yield formato_sse(str(ev.get("tipo", "mensaje")), ev, event_id=ev.get("id"))

            if una_vez:
                return

            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(cola.get(), timeout=15.0)
                    yield formato_sse(str(ev.get("tipo", "mensaje")), ev, event_id=ev.get("id"))
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            centro.desuscribir(cola)

    return StreamingResponse(
        generador(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/vigilancia")
def obtener_vigilancia():
    vigilante = _obtener_vigilante()
    snap = _almacen_estado().obtener_snapshot()
    activo = bool(vigilante.activo or snap.get("vigilancia_activa", False))
    return {"activo": activo, "activa": activo, "hilo_activo": vigilante.activo}


def estado_vigilancia():
    return obtener_vigilancia()


@app.post("/api/vigilancia")
def configurar_vigilancia(datos: dict[str, Any]):
    if "activo" in datos:
        activo = bool(datos["activo"])
    elif "activa" in datos:
        activo = bool(datos["activa"])
    else:
        activo = True

    vigilante = _obtener_vigilante()
    if activo:
        vigilante.iniciar()
    else:
        vigilante.detener()
    _almacen_estado().establecer_vigilancia(activo)
    return {"activo": vigilante.activo, "activa": activo, "hilo_activo": vigilante.activo}


# ── Entrada y Procesamiento ──────────────────────────────────────────────────


@app.get("/api/entrada")
def listar_entrada():
    return _repositorio().listar_entrada()


@app.post("/api/entrada/subir")
async def subir_archivos(archivos: list[UploadFile] = File(...)):
    cfg = _config_actual()
    cfg.asegurar_directorios()
    seg = _seguridad()
    repo = _repositorio()
    centro = _centro_eventos_actual()
    if len(archivos) > seg.max_archivos_lote:
        raise HTTPException(
            status_code=400,
            detail=f"Se excedió el límite de {seg.max_archivos_lote} archivos por carga.",
        )

    max_bytes = int(seg.max_upload_mb * 1024 * 1024)
    raiz_entrada = cfg.dir_entrada.resolve()
    guardados = []
    errores = []
    for archivo in archivos:
        nombre_raw = archivo.filename or ""
        try:
            nombre = sanitizar_nombre_upload(nombre_raw)
            contenido = await archivo.read()
            if len(contenido) > max_bytes:
                raise ValueError(
                    f"El archivo '{nombre}' excede el límite de {seg.max_upload_mb:g} MB."
                )
            destino = ruta_disponible(cfg.dir_entrada, nombre)
            if destino.resolve().parent != raiz_entrada:
                raise ValueError(f"Ruta destino fuera de entrada/: {nombre_raw!r}")
            escribir_bytes_atomico(destino, contenido)
            repo.registrar_entrada_subida(destino)
            guardados.append(destino.name)
        except Exception as exc:
            errores.append(enmascarar_secretos(str(exc)))

    if guardados:
        usuario = _usuario_actual()
        _observador().registrar_auditoria(
            "entrada.archivos_subidos",
            actor=(usuario.email or usuario.rol) if usuario else "local",
            detalle={"cantidad": len(guardados), "archivos": guardados},
        )
        centro.publicar({"tipo": "entrada_actualizada", "guardados": guardados})
    return {"guardados": guardados, "errores": errores}


def _ejecutar_lote_entrada() -> dict[str, Any]:
    cfg = _config_actual()
    cfg.asegurar_directorios()
    centro = _centro_eventos_actual()
    with _lock_procesamiento_actual():
        ia = _ia()
        prev_llamadas, prev_gasto = _metricas_ia(ia)
        wh = _webhooks()
        obs = _observador()
        archivos = sorted(
            (p for p in cfg.dir_entrada.iterdir() if _es_archivo_procesable(p)),
            key=lambda p: p.name.lower(),
        )
        total = len(archivos)
        centro.publicar(
            {
                "tipo": "lote_iniciado",
                "total": total,
                "archivos": [a.name for a in archivos],
            }
        )
        resultados = []
        trazas = []
        acciones = []
        for idx, archivo in enumerate(archivos, start=1):
            ser, traza, acc = _ejecutar_y_registrar_archivo(
                archivo,
                ia=ia,
                webhooks=wh,
                origen_traza="pipeline",
                progreso_cb=centro.publicar,
                observador=obs,
            )
            resultados.append(ser)
            trazas.append(traza)
            if acc:
                acciones.append(acc)
            centro.publicar(
                {
                    "tipo": "lote_progreso",
                    "procesados": idx,
                    "total": total,
                    "porcentaje": round((idx / total) * 100) if total else 100,
                    "archivo": archivo.name,
                    "estado": ser["estado"],
                    "categoria": ser["categoria"],
                }
            )

        _sincronizar_uso_ia(ia, prev_llamadas, prev_gasto)
        _registrar_actividad_resultados(resultados)
        llamadas, gasto = _metricas_ia(ia)
        centro.publicar(
            {
                "tipo": "lote_completado",
                "total": total,
                "ok": sum(1 for r in resultados if r.get("estado") == "ok"),
                "revisar": sum(1 for r in resultados if r.get("estado") == "revisar"),
                "error": sum(1 for r in resultados if r.get("estado") == "error"),
                "llamadas_realizadas": llamadas,
                "gasto_estimado_usd": gasto,
            }
        )
        return {
            "resultados": resultados,
            "trazas": trazas,
            "acciones": acciones,
            "llamadas_realizadas": llamadas,
            "gasto_estimado_usd": gasto,
        }


@app.post("/api/procesar")
def procesar_todo():
    return _ejecutar_lote_entrada()


@app.post("/api/procesar/iniciar")
def iniciar_procesamiento_fondo():
    cfg = _config_actual()
    centro = _centro_eventos_actual()
    lock = _lock_procesamiento_actual()
    snap = centro.snapshot()
    if snap["lote"]["ejecutando"] or lock.locked():
        return {"iniciado": False, "ya_en_progreso": True, "lote": snap["lote"]}

    pendientes = sorted(
        (p.name for p in cfg.dir_entrada.iterdir() if _es_archivo_procesable(p)),
        key=lambda n: n.lower(),
    )
    if not pendientes:
        return {"iniciado": False, "ya_en_progreso": False, "total": 0, "mensaje": "No hay archivos en entrada/."}

    usuario = _usuario_actual()

    def _runner() -> None:
        tok = _USUARIO_ACTUAL_CTX.set(usuario)
        try:
            _ejecutar_lote_entrada()
        finally:
            _USUARIO_ACTUAL_CTX.reset(tok)

    threading.Thread(target=_runner, name="pipeline-fondo", daemon=True).start()
    return {"iniciado": True, "ya_en_progreso": False, "total": len(pendientes), "archivos": pendientes}


@app.post("/api/entrada/previsualizar")
def previsualizar_entrada(datos: dict[str, Any] = Body(default={})):
    """Previsualiza la clasificación y extracción de `entrada/` sin modificar archivos ni Excel."""
    cfg = _config_actual()
    cfg.asegurar_directorios()
    nombre = str((datos or {}).get("nombre", "") or "").strip()
    if nombre:
        ruta = _resolver_archivo_seguro("entrada", nombre)
        if not ruta.exists():
            raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en entrada/")
        archivos = [ruta]
    else:
        archivos = sorted(
            (p for p in cfg.dir_entrada.iterdir() if _es_archivo_procesable(p)),
            key=lambda p: p.name.lower(),
        )

    repo = _repositorio()
    ia = _ia()
    prev_llamadas, prev_gasto = _metricas_ia(ia)
    wh = _webhooks()
    ia_info = info_ia_segura(ia)
    propuestas = []
    for ruta in archivos:
        entrada_usada = extraer_entrada_usada(ruta, cfg.raiz, max_chars=1500, incluir_imagen=False)
        t0 = time.monotonic()
        prev = previsualizar_archivo(ruta, config=cfg, ia=ia, webhooks=wh)
        duracion_ms = int((time.monotonic() - t0) * 1000)

        traza = repo.registrar_traza(
            {
                "origen": "previsualizacion",
                "archivo": ruta.name,
                "estado": prev.get("estado", "ok"),
                "categoria": prev.get("categoria", "revisar"),
                "mensaje": prev.get("mensaje", ""),
                "duracion_ms": duracion_ms,
                "proveedor_ia": ia_info["proveedor"],
                "pasos": prev.get("pasos", []),
                "entradas_usadas": [entrada_usada],
            }
        )
        prop_datos = prev.get("datos_propuestos", {})
        cambios = [
            {"campo": k, "antes": "-", "despues": str(v)}
            for k, v in prop_datos.items()
            if k not in ("lineas", "preguntas")
        ]
        accion = repo.crear_accion_propuesta(
            tipo="procesar_archivo",
            titulo=f"Procesar {ruta.name} → {prev.get('categoria', 'revisar')}/",
            descripcion=prev.get("mensaje", ""),
            payload={"nombre": ruta.name, "datos": prop_datos},
            previsualizacion={
                "resumen_cambio": f"entrada/{ruta.name} → {prev.get('destino_propuesto', '')}",
                "cambios": cambios,
                "archivos_afectados": [
                    {
                        "accion": "mover",
                        "origen": f"entrada/{ruta.name}",
                        "destino": prev.get("destino_propuesto", ""),
                    }
                ],
                "webhook_se_enviara": bool(prev.get("webhook_se_enviara", False)),
                "validacion": prev.get("validacion", {"valida": False, "mensaje": ""}),
            },
            entradas_usadas=[entrada_usada],
            traza_id=traza["id"],
            origen="previsualizacion",
        )
        propuestas.append({"accion": accion, "previsualizacion": prev, "traza": traza})

    _sincronizar_uso_ia(ia, prev_llamadas, prev_gasto)
    llamadas, gasto = _metricas_ia(ia)
    return {
        "propuestas": propuestas,
        "llamadas_realizadas": llamadas,
        "gasto_estimado_usd": gasto,
    }


# ── Gastos (lectura, descarga y edición) ─────────────────────────────────────


@app.get("/api/gastos")
def listar_gastos():
    return _repositorio().listar_gastos()


@app.get("/api/gastos/descargar")
def descargar_gastos_excel():
    ruta_excel = _repositorio().asegurar_excel_actualizado()
    return FileResponse(
        path=str(ruta_excel),
        filename="gastos.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.put("/api/gastos/{indice}")
def editar_gasto(indice: int, datos: dict[str, Any]):
    repo = _repositorio()
    registros = repo.listar_gastos()
    if indice < 0 or indice >= len(registros):
        raise HTTPException(status_code=404, detail=f"Gasto #{indice} no encontrado.")
    actual = registros[indice]
    try:
        factura = Factura(
            fecha=str(datos.get("fecha", actual.get("fecha", "")) or "").strip(),
            proveedor=str(datos.get("proveedor", actual.get("proveedor", "")) or "").strip(),
            subtotal=float(datos.get("subtotal", actual.get("subtotal", 0))),
            impuestos=float(datos.get("impuestos", actual.get("impuestos", 0))),
            total=float(datos.get("total", actual.get("total", 0))),
            archivo_origen=str(actual.get("archivo_origen", "") or ""),
            categoria=str(datos.get("categoria", actual.get("categoria", "facturas")) or "facturas"),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Datos numéricos inválidos: {exc}") from exc

    valida, motivo = validar_factura(factura)
    if not valida:
        raise HTTPException(status_code=400, detail=motivo)

    cambios = []
    for campo in ("fecha", "proveedor", "subtotal", "impuestos", "total", "categoria"):
        antes_v = actual.get(campo)
        despues_v = getattr(factura, campo)
        if str(antes_v) != str(despues_v):
            cambios.append({"campo": campo, "antes": str(antes_v), "despues": str(despues_v)})

    entrada_gasto = {
        "tipo": "gasto",
        "nombre": f"gastos.xlsx #{indice + 1} · {actual.get('proveedor')}",
        "ruta": "salida/gastos.xlsx",
        "indice": indice,
    }
    previs = {
        "resumen_cambio": f"Editar gasto #{indice + 1}: {factura.proveedor}",
        "cambios": cambios,
        "archivos_afectados": [{"accion": "editar", "ruta": "salida/gastos.xlsx"}],
        "validacion": {"valida": valida, "mensaje": motivo},
    }

    if datos.get("previsualizar"):
        accion = repo.crear_accion_propuesta(
            tipo="actualizar_gasto",
            titulo=f"Editar gasto: {factura.proveedor}",
            descripcion=f"Actualización propuesta para fila #{indice + 1} de gastos.xlsx.",
            payload={
                "indice": indice,
                "fecha": factura.fecha,
                "proveedor": factura.proveedor,
                "subtotal": factura.subtotal,
                "impuestos": factura.impuestos,
                "total": factura.total,
                "categoria": factura.categoria,
            },
            previsualizacion=previs,
            entradas_usadas=[entrada_gasto],
            origen="usuario",
        )
        return {"previsualizado": True, "accion": accion}

    antes, despues = repo.editar_gasto(indice=indice, factura=factura)
    traza = repo.registrar_traza(
        {
            "origen": "edicion_manual",
            "archivo": str(actual.get("archivo_origen") or f"gasto_{indice}"),
            "estado": "ok",
            "categoria": factura.categoria,
            "mensaje": f"Gasto #{indice + 1} editado ({factura.proveedor}).",
            "pasos": [
                {
                    "agente": "editor_gastos",
                    "titulo": "Edición verificada",
                    "estado": "ok",
                    "modelo": "usuario",
                    "origen_decision": "usuario",
                    "confianza": 1.0,
                    "razon": motivo,
                    "detalle": f"{len(cambios)} campo(s) actualizado(s)",
                }
            ],
            "entradas_usadas": [entrada_gasto],
        }
    )
    accion = repo.registrar_accion_ejecutada(
        tipo="actualizar_gasto",
        titulo=f"Gasto editado: {factura.proveedor}",
        descripcion=f"{len(cambios)} campo(s) modificado(s) en gastos.xlsx.",
        snapshot_deshacer={"archivo": actual.get("archivo_origen", ""), "excel_actualizado": {"indice": indice, "antes": antes}},
        previsualizacion=previs,
        entradas_usadas=[entrada_gasto],
        traza_id=traza["id"],
        origen="usuario",
    )
    return {"previsualizado": False, "gasto": {**despues, "indice": indice}, "accion": accion, "traza": traza}


# ── Resúmenes (lectura, descarga y edición) ──────────────────────────────────


@app.get("/api/resumenes")
def listar_resumenes():
    return _repositorio().listar_resumenes()


@app.get("/api/resumenes/{nombre}/descargar")
def descargar_resumen(nombre: str):
    ruta = _resolver_archivo_seguro("resumenes", nombre)
    if not ruta.is_file():
        ruta = _repositorio().asegurar_archivo_local("resumenes", ruta.name)
    if not ruta.is_file() or ruta.suffix.lower() != ".md":
        raise HTTPException(status_code=404, detail=f"No se encontró el resumen {nombre}")
    return FileResponse(
        path=str(ruta),
        filename=ruta.name,
        media_type="text/markdown; charset=utf-8",
    )


@app.put("/api/resumenes/{nombre}")
def editar_resumen(nombre: str, datos: dict[str, Any]):
    repo = _repositorio()
    ruta = _resolver_archivo_seguro("resumenes", nombre)
    if not ruta.exists():
        ruta = repo.asegurar_archivo_local("resumenes", ruta.name)
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en salida/resumenes/")

    contenido_anterior = _leer_texto_seguro(ruta)
    parsed_antes = parsear_resumen_markdown(contenido_anterior, nombre)

    if "contenido" in datos and datos["contenido"] is not None and "titulo" not in datos and "lineas" not in datos:
        contenido_nuevo = str(datos["contenido"]).strip()
        if not contenido_nuevo:
            raise HTTPException(status_code=400, detail="El contenido del resumen no puede estar vacío.")
        contenido_nuevo += "\n"
        parsed_despues = parsear_resumen_markdown(contenido_nuevo, nombre)
    else:
        titulo = str(datos.get("titulo") or parsed_antes["titulo"]).strip()
        lineas_raw = datos.get("lineas")
        if isinstance(lineas_raw, str):
            lineas = [ln.strip() for ln in lineas_raw.splitlines() if ln.strip()]
        elif isinstance(lineas_raw, list):
            lineas = [str(ln).strip() for ln in lineas_raw if str(ln).strip()]
        else:
            lineas = parsed_antes["lineas"]

        preguntas_raw = datos.get("preguntas")
        if isinstance(preguntas_raw, list):
            preguntas = [
                {
                    "pregunta": str(p.get("pregunta", "")).strip(),
                    "respuesta": str(p.get("respuesta", "")).strip(),
                }
                for p in preguntas_raw
                if isinstance(p, dict)
            ]
        else:
            preguntas = parsed_antes["preguntas"]

        resumen_obj = Resumen(
            titulo=titulo,
            resumen="\n".join(lineas),
            preguntas=[PreguntaRespuesta(pregunta=p["pregunta"], respuesta=p["respuesta"]) for p in preguntas],
            archivo_origen=parsed_antes["archivo_origen"],
        )
        valido, motivo = validar_resumen(resumen_obj, preguntas_esperadas=max(1, len(preguntas)))
        if not valido:
            raise HTTPException(status_code=400, detail=motivo)

        contenido_nuevo = formatear_resumen_markdown(
            titulo=titulo,
            archivo_origen=parsed_antes["archivo_origen"],
            lineas=lineas,
            preguntas=preguntas,
        )
        parsed_despues = {
            "titulo": titulo,
            "archivo_origen": parsed_antes["archivo_origen"],
            "lineas": lineas,
            "preguntas": preguntas,
        }

    cambios = []
    if parsed_antes["titulo"] != parsed_despues["titulo"]:
        cambios.append({"campo": "titulo", "antes": parsed_antes["titulo"], "despues": parsed_despues["titulo"]})
    if parsed_antes["lineas"] != parsed_despues["lineas"]:
        cambios.append(
            {
                "campo": "resumen",
                "antes": f"{len(parsed_antes['lineas'])} líneas",
                "despues": f"{len(parsed_despues['lineas'])} líneas",
            }
        )
    if parsed_antes["preguntas"] != parsed_despues["preguntas"]:
        cambios.append(
            {
                "campo": "preguntas",
                "antes": f"{len(parsed_antes['preguntas'])} preguntas",
                "despues": f"{len(parsed_despues['preguntas'])} preguntas",
            }
        )
    if not cambios and contenido_anterior != contenido_nuevo:
        cambios.append({"campo": "markdown", "antes": "anterior", "despues": "actualizado"})

    entrada_res = {
        "tipo": "resumen",
        "nombre": nombre,
        "ruta": f"salida/resumenes/{nombre}",
    }
    previs = {
        "resumen_cambio": f"Editar resumen {nombre}",
        "cambios": cambios,
        "archivos_afectados": [{"accion": "editar", "ruta": f"salida/resumenes/{nombre}"}],
        "validacion": {"valida": True, "mensaje": "Resumen válido."},
    }

    if datos.get("previsualizar"):
        accion = repo.crear_accion_propuesta(
            tipo="actualizar_resumen",
            titulo=f"Editar resumen: {nombre}",
            descripcion=f"Actualización propuesta para {nombre}.",
            payload={
                "nombre": nombre,
                "titulo": parsed_despues["titulo"],
                "lineas": parsed_despues["lineas"],
                "preguntas": parsed_despues["preguntas"],
                "contenido": contenido_nuevo,
            },
            previsualizacion=previs,
            entradas_usadas=[entrada_res],
            origen="usuario",
        )
        return {"previsualizado": True, "accion": accion}

    repo.guardar_resumen_sync(nombre, contenido_nuevo, estructurado=parsed_despues, ruta_local=ruta)
    traza = repo.registrar_traza(
        {
            "origen": "edicion_manual",
            "archivo": nombre,
            "estado": "ok",
            "categoria": "documentos",
            "mensaje": f"Resumen {nombre} actualizado.",
            "pasos": [
                {
                    "agente": "editor_resumenes",
                    "titulo": "Edición de resumen",
                    "estado": "ok",
                    "modelo": "usuario",
                    "origen_decision": "usuario",
                    "confianza": 1.0,
                    "razon": "Edición guardada por el usuario.",
                    "detalle": nombre,
                }
            ],
            "entradas_usadas": [entrada_res],
        }
    )
    accion = repo.registrar_accion_ejecutada(
        tipo="actualizar_resumen",
        titulo=f"Resumen editado: {nombre}",
        descripcion=f"Se actualizaron {len(cambios)} sección(es) de {nombre}.",
        snapshot_deshacer={
            "archivo": nombre,
            "resumen_editado": {"ruta": str(ruta), "contenido_anterior": contenido_anterior},
        },
        previsualizacion=previs,
        entradas_usadas=[entrada_res],
        traza_id=traza["id"],
        origen="usuario",
    )
    return {
        "previsualizado": False,
        "resumen": {
            "nombre": nombre,
            "contenido": contenido_nuevo,
            "tam": ruta.stat().st_size,
            "estructurado": parsed_despues,
        },
        "accion": accion,
        "traza": traza,
    }


# ── Revisión humana ──────────────────────────────────────────────────────────


@app.get("/api/revisar")
def listar_revisar():
    return _repositorio().listar_revisar()


@app.post("/api/revisar/reprocesar-todos")
def reprocesar_todos():
    """Devuelve todos los archivos de revisar/ a entrada/ y los procesa."""
    cfg = _config_actual()
    repo = _repositorio()
    centro = _centro_eventos_actual()
    pendientes = repo.listar_revisar()
    if not pendientes:
        return {"resultados": [], "mensaje": "No hay archivos pendientes en revisar/"}

    with _lock_procesamiento_actual():
        archivos = [
            repo.asegurar_archivo_local("revisar", item["nombre"])
            for item in pendientes
        ]
        archivos = [p for p in archivos if _es_archivo_procesable(p)]
        if not archivos:
            return {"resultados": [], "mensaje": "No hay archivos pendientes en revisar/"}

        ia = _ia()
        prev_llamadas, prev_gasto = _metricas_ia(ia)
        wh = _webhooks()
        obs = _observador()
        resultados = []
        trazas = []
        centro.publicar(
            {
                "tipo": "lote_iniciado",
                "origen": "reprocesar",
                "total": len(archivos),
                "archivos": [a.name for a in archivos],
            }
        )
        for idx, ruta in enumerate(archivos, start=1):
            destino = mover_sin_sobrescribir(ruta, cfg.dir_entrada)
            ser, traza, _ = _ejecutar_y_registrar_archivo(
                destino,
                ia=ia,
                webhooks=wh,
                origen_traza="reprocesar",
                progreso_cb=centro.publicar,
                observador=obs,
            )
            resultados.append(ser)
            trazas.append(traza)
            centro.publicar(
                {
                    "tipo": "lote_progreso",
                    "procesados": idx,
                    "total": len(archivos),
                    "porcentaje": round((idx / len(archivos)) * 100),
                    "archivo": destino.name,
                    "estado": ser.get("estado", "ok"),
                    "categoria": ser.get("categoria", "revisar"),
                }
            )

        _sincronizar_uso_ia(ia, prev_llamadas, prev_gasto)
        _registrar_actividad_resultados(resultados)
        llamadas, gasto = _metricas_ia(ia)
        centro.publicar(
            {
                "tipo": "lote_completado",
                "origen": "reprocesar",
                "total": len(archivos),
                "ok": sum(1 for r in resultados if r.get("estado") == "ok"),
                "revisar": sum(1 for r in resultados if r.get("estado") == "revisar"),
                "error": sum(1 for r in resultados if r.get("estado") == "error"),
                "llamadas_realizadas": llamadas,
                "gasto_estimado_usd": gasto,
            }
        )
        return {
            "resultados": resultados,
            "trazas": trazas,
            "llamadas_realizadas": llamadas,
            "gasto_estimado_usd": gasto,
        }


@app.post("/api/revisar/{nombre}/reenviar")
def reenviar_a_entrada(nombre: str):
    cfg = _config_actual()
    repo = _repositorio()
    centro = _centro_eventos_actual()
    ruta = _resolver_archivo_seguro("revisar", nombre)
    if not ruta.exists():
        ruta = repo.asegurar_archivo_local("revisar", ruta.name)
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en revisar/")
    with _lock_procesamiento_actual():
        destino = mover_sin_sobrescribir(ruta, cfg.dir_entrada)
        ia = _ia()
        prev_llamadas, prev_gasto = _metricas_ia(ia)
        ser, _, _ = _ejecutar_y_registrar_archivo(
            destino,
            ia=ia,
            webhooks=_webhooks(),
            origen_traza="reprocesar",
            progreso_cb=centro.publicar,
            observador=_observador(),
        )
        _sincronizar_uso_ia(ia, prev_llamadas, prev_gasto)
        _registrar_actividad_resultados([ser])
        return ser


@app.post("/api/revisar/{nombre}/registrar")
def registrar_corregida(nombre: str, datos: dict):
    cfg = _config_actual()
    repo = _repositorio()
    ruta = _resolver_archivo_seguro("revisar", nombre)
    if not ruta.exists():
        ruta = repo.asegurar_archivo_local("revisar", ruta.name)
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en revisar/")
    fecha_raw = str(datos.get("fecha", "")).strip() or date.today().isoformat()
    categoria = str(datos.get("categoria", "facturas") or "facturas")
    if categoria not in ("facturas", "tickets"):
        raise HTTPException(status_code=400, detail="categoria debe ser facturas o tickets.")
    factura = Factura(
        fecha=fecha_raw,
        proveedor=str(datos.get("proveedor", "")).strip(),
        subtotal=float(datos.get("subtotal", 0)),
        impuestos=float(datos.get("impuestos", 0)),
        total=float(datos.get("total", 0)),
        archivo_origen=ruta.name,
        categoria=categoria,
    )
    valida, motivo = validar_factura(factura)
    if not valida:
        raise HTTPException(status_code=400, detail=motivo)

    entrada_usada = extraer_entrada_usada(ruta, cfg.raiz, max_chars=1200, incluir_imagen=False)
    previs = {
        "resumen_cambio": f"procesados/revisar/{ruta.name} → procesados/{categoria}/ + gastos.xlsx",
        "cambios": [
            {"campo": "proveedor", "antes": "-", "despues": factura.proveedor},
            {"campo": "fecha", "antes": "-", "despues": factura.fecha},
            {"campo": "total", "antes": "-", "despues": f"{factura.total:.2f}"},
        ],
        "archivos_afectados": [
            {"accion": "mover", "origen": f"procesados/revisar/{ruta.name}", "destino": f"procesados/{categoria}/{ruta.name}"},
            {"accion": "insertar", "ruta": "salida/gastos.xlsx"},
        ],
        "validacion": {"valida": valida, "mensaje": motivo},
    }

    if datos.get("previsualizar"):
        accion = repo.crear_accion_propuesta(
            tipo="aprobar_revision",
            titulo=f"Aprobar revisión: {ruta.name}",
            descripcion=f"Registrar {factura.proveedor} (${factura.total:.2f}) en gastos.xlsx.",
            payload={
                "nombre": ruta.name,
                "fecha": factura.fecha,
                "proveedor": factura.proveedor,
                "subtotal": factura.subtotal,
                "impuestos": factura.impuestos,
                "total": factura.total,
                "categoria": categoria,
            },
            previsualizacion=previs,
            entradas_usadas=[entrada_usada],
            origen="usuario",
        )
        return {"previsualizado": True, "accion": accion}

    with _lock_procesamiento_actual():
        hash_archivo = calcular_hash_archivo(ruta)
        destino = mover_sin_sobrescribir(ruta, cfg.dir_procesados / categoria)
        storage_path = repo.subir_archivo_storage(destino, categoria, destino.name)
        registrado, msg, _ = repo.insertar_gasto(factura, hash_archivo=hash_archivo, storage_path=storage_path)
        repo.resolver_pendiente_revision_sync(ruta.name, estado="resuelto")
        _almacen_estado().registrar_actividad("ok", ruta.name, msg, categoria)

    _observador().registrar_auditoria(
        "revisar.factura_registrada",
        detalle={"archivo": ruta.name, "registrado": registrado, "categoria": categoria},
    )

    webhook_res = None
    if datos.get("enviar_webhook") and registrado:
        wh = _webhooks()
        tipo_ev = "ticket" if categoria == "tickets" else "factura"
        if wh.esta_configurado(tipo_ev):
            try:
                webhook_res = wh.enviar_comprobante(
                    tipo=tipo_ev,
                    ruta_archivo=destino,
                    factura=factura,
                    hash_archivo=hash_archivo,
                )
            except ErrorWebhook as exc:
                webhook_res = {"enviado": False, "webhook_error": enmascarar_secretos(str(exc))}

    traza = repo.registrar_traza(
        {
            "origen": "correccion_revision",
            "archivo": ruta.name,
            "estado": "ok",
            "categoria": categoria,
            "mensaje": msg,
            "pasos": [
                {
                    "agente": "revision_humana",
                    "titulo": "Corrección manual aprobada",
                    "estado": "ok",
                    "modelo": "usuario",
                    "origen_decision": "usuario",
                    "confianza": 1.0,
                    "razon": motivo,
                    "detalle": f"{factura.proveedor} · ${factura.total:.2f}",
                }
            ],
            "entradas_usadas": [entrada_usada],
        }
    )
    snap: dict[str, Any] = {
        "archivo": ruta.name,
        "movimientos": [{"origen": str(ruta), "destino": str(destino)}],
    }
    if registrado:
        snap["excel_insertado"] = {"indice": None, "hash": hash_archivo, "archivo_origen": ruta.name}
    accion = repo.registrar_accion_ejecutada(
        tipo="aprobar_revision",
        titulo=f"Revisión aprobada: {ruta.name}",
        descripcion=msg,
        snapshot_deshacer=snap,
        previsualizacion=previs,
        entradas_usadas=[entrada_usada],
        traza_id=traza["id"],
        origen="usuario",
    )
    return {"registrado": registrado, "mensaje": msg, "webhook": webhook_res, "accion": accion, "traza": traza}


# ── Archivos: vista previa y reclasificación segura ──────────────────────────


@app.get("/api/archivos/vista-previa")
def vista_previa_archivo(
    ubicacion: str = Query(...),
    nombre: str = Query(...),
):
    cfg = _config_actual()
    repo = _repositorio()
    ruta = _resolver_archivo_seguro(ubicacion, nombre)
    if not ruta.exists():
        ruta = repo.asegurar_archivo_local(ubicacion, ruta.name)
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en {ubicacion}/")
    entrada = extraer_entrada_usada(ruta, cfg.raiz, max_chars=6000, incluir_imagen=True)
    traza = repo.obtener_traza_archivo(nombre)
    return {**entrada, "ubicacion": ubicacion, "traza": traza}


@app.get("/api/archivos/descargar")
def descargar_archivo_comprobante(
    ubicacion: str = Query(...),
    nombre: str = Query(...),
):
    repo = _repositorio()
    ruta = _resolver_archivo_seguro(ubicacion, nombre)
    if not ruta.exists():
        ruta = repo.asegurar_archivo_local(ubicacion, ruta.name)
    if not ruta.exists() or not ruta.is_file():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en {ubicacion}/")
    return FileResponse(path=str(ruta), filename=ruta.name)


@app.post("/api/archivos/reclasificar")
def reclasificar_archivo(datos: dict[str, Any]):
    cfg = _config_actual()
    repo = _repositorio()
    nombre = str(datos.get("nombre", "") or "").strip()
    origen_cat = str(datos.get("ubicacion_actual", "revisar") or "revisar")
    destino_cat = str(datos.get("categoria_destino", "") or "")
    if origen_cat not in ("facturas", "tickets", "documentos", "revisar"):
        raise HTTPException(status_code=400, detail="ubicacion_actual inválida.")
    if destino_cat not in ("facturas", "tickets", "documentos", "revisar"):
        raise HTTPException(status_code=400, detail="categoria_destino inválida.")

    ruta = _resolver_archivo_seguro(origen_cat, nombre)
    if not ruta.exists():
        ruta = repo.asegurar_archivo_local(origen_cat, ruta.name)
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en procesados/{origen_cat}/")

    entrada_usada = extraer_entrada_usada(ruta, cfg.raiz, max_chars=800, incluir_imagen=False)
    previs = {
        "resumen_cambio": f"procesados/{origen_cat}/{nombre} → procesados/{destino_cat}/{nombre}",
        "cambios": [{"campo": "carpeta", "antes": origen_cat, "despues": destino_cat}],
        "archivos_afectados": [
            {"accion": "mover", "origen": f"procesados/{origen_cat}/{nombre}", "destino": f"procesados/{destino_cat}/{nombre}"}
        ],
        "validacion": {"valida": True, "mensaje": "Movimiento seguro sin borrar ni sobrescribir."},
    }

    if datos.get("previsualizar"):
        accion = repo.crear_accion_propuesta(
            tipo="reclasificar_archivo",
            titulo=f"Mover {nombre} a {destino_cat}/",
            descripcion=f"Reclasificar desde procesados/{origen_cat}/ hacia procesados/{destino_cat}/.",
            payload={"nombre": nombre, "ubicacion_actual": origen_cat, "categoria_destino": destino_cat},
            previsualizacion=previs,
            entradas_usadas=[entrada_usada],
            origen="usuario",
        )
        return {"previsualizado": True, "accion": accion}

    destino = mover_sin_sobrescribir(ruta, cfg.dir_procesados / destino_cat)
    repo.subir_archivo_storage(destino, destino_cat, destino.name)
    if origen_cat == "revisar" and destino_cat != "revisar":
        repo.resolver_pendiente_revision_sync(nombre, estado="reclasificado")
    elif origen_cat != "revisar":
        repo.eliminar_archivo_storage(origen_cat, nombre)
    if destino_cat == "revisar":
        repo.registrar_pendiente_revision_sync(destino, categoria="revisar", motivo="Movido manualmente a revisión.")

    traza = repo.registrar_traza(
        {
            "origen": "reclasificacion",
            "archivo": nombre,
            "estado": "ok",
            "categoria": destino_cat,
            "mensaje": f"Movido de {origen_cat}/ a {destino_cat}/.",
            "pasos": [
                {
                    "agente": "reclasificador",
                    "titulo": "Reclasificación manual",
                    "estado": "ok",
                    "modelo": "usuario",
                    "origen_decision": "usuario",
                    "confianza": 1.0,
                    "razon": f"Movido hacia procesados/{destino_cat}/.",
                    "detalle": destino.name,
                }
            ],
            "entradas_usadas": [entrada_usada],
        }
    )
    accion = repo.registrar_accion_ejecutada(
        tipo="reclasificar_archivo",
        titulo=f"Reclasificado: {nombre} → {destino_cat}/",
        descripcion=f"Movido de {origen_cat}/ a {destino_cat}/.",
        snapshot_deshacer={"archivo": nombre, "movimientos": [{"origen": str(ruta), "destino": str(destino)}]},
        previsualizacion=previs,
        entradas_usadas=[entrada_usada],
        traza_id=traza["id"],
        origen="usuario",
    )
    return {"previsualizado": False, "destino": str(destino), "accion": accion, "traza": traza}


# ── Asistente conversacional IA ──────────────────────────────────────────────


@app.post("/api/asistente/mensaje")
def asistente_mensaje(datos: dict[str, Any]):
    mensaje = str(datos.get("mensaje", "") or "").strip()
    if not mensaje:
        raise HTTPException(status_code=400, detail="Escribe un mensaje para el asistente.")
    historial = datos.get("historial") if isinstance(datos.get("historial"), list) else None
    contexto_sel = datos.get("contexto_seleccionado") if isinstance(datos.get("contexto_seleccionado"), dict) else None

    cfg = _config_actual()
    ia = _ia()
    prev_llamadas, prev_gasto = _metricas_ia(ia)
    wh = _webhooks()
    repo = _repositorio()
    resultado = conversar_asistente(
        mensaje=mensaje,
        raiz=cfg.raiz,
        ruta_excel=cfg.ruta_excel,
        ia=ia,
        historial=historial,
        contexto_sel=contexto_sel,
        previsualizar_entrada_fn=lambda p: previsualizar_archivo(p, config=cfg, ia=ia, webhooks=wh),
        repositorio=repo,
    )
    _sincronizar_uso_ia(ia, prev_llamadas, prev_gasto)
    llamadas, gasto = _metricas_ia(ia)
    return {
        **resultado,
        "llamadas_realizadas": llamadas,
        "gasto_estimado_usd": gasto,
    }


# ── Trazabilidad y acciones (Previsualizar / Aprobar / Deshacer) ─────────────


@app.get("/api/trazabilidad")
def obtener_trazabilidad(archivo: str | None = None, limite: int = 50):
    return {"trazas": _repositorio().listar_trazas(archivo=archivo, limite=limite)}


@app.get("/api/acciones")
def obtener_acciones(estado: str | None = None, limite: int = 60):
    return {"acciones": _repositorio().listar_acciones(estado=estado, limite=limite)}


@app.post("/api/acciones/{accion_id}/aprobar")
def aprobar_accion(accion_id: str, datos: dict[str, Any] = Body(default={})):
    repo = _repositorio()
    accion = repo.obtener_accion(accion_id)
    if accion is None:
        raise HTTPException(status_code=404, detail=f"Acción {accion_id} no encontrada.")
    if accion.get("estado") != "pendiente":
        raise HTTPException(status_code=400, detail=f"La acción ya está en estado '{accion.get('estado')}'.")

    tipo = str(accion.get("tipo", ""))
    payload = dict(accion.get("payload") or {})
    overrides = (datos or {}).get("datos")
    if isinstance(overrides, dict):
        if tipo == "procesar_archivo":
            datos_proc = dict(payload.get("datos") or {})
            datos_proc.update(overrides)
            payload["datos"] = datos_proc
        else:
            payload.update(overrides)

    snapshot: dict[str, Any] = {}
    resultado_ejecucion: dict[str, Any] = {}

    cfg = _config_actual()
    try:
        if tipo == "procesar_archivo":
            nombre = str(payload.get("nombre", ""))
            ruta = _resolver_archivo_seguro("entrada", nombre)
            if not ruta.exists():
                ruta = repo.asegurar_archivo_local("entrada", ruta.name)
            if not ruta.exists():
                raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en entrada/.")
            resultado_ejecucion = aplicar_archivo_previsualizado(
                ruta_archivo=ruta,
                datos_aprobados=dict(payload.get("datos") or {}),
                config=cfg,
                webhooks=_webhooks(),
            )
            snapshot = resultado_ejecucion["snapshot_deshacer"]
            # Sincronizar hacia Supabase
            if repo.usa_supabase:
                movs = snapshot.get("movimientos") or []
                dest_str = movs[-1]["destino"] if movs else None
                cat_res = str(resultado_ejecucion.get("categoria") or "revisar")
                sp = ""
                if dest_str and Path(dest_str).is_file():
                    ubic_dst = cat_res if cat_res in ("facturas", "tickets", "documentos", "revisar") else "revisar"
                    sp = repo.subir_archivo_storage(Path(dest_str), ubic_dst, Path(dest_str).name)
                    repo.eliminar_archivo_storage("entrada", nombre)
                if cat_res in ("facturas", "tickets") and resultado_ejecucion.get("factura"):
                    fac_d = resultado_ejecucion["factura"]
                    fac_obj = Factura(
                        fecha=fac_d["fecha"],
                        proveedor=fac_d["proveedor"],
                        subtotal=float(fac_d["subtotal"]),
                        impuestos=float(fac_d["impuestos"]),
                        total=float(fac_d["total"]),
                        archivo_origen=nombre,
                        categoria=cat_res,
                    )
                    excel_ins = snapshot.get("excel_insertado") or {}
                    try:
                        _, creado_pg = repo.supabase.insertar_gasto(  # type: ignore[union-attr]
                            fac_obj,
                            hash_archivo=str(excel_ins.get("hash", "")),
                            storage_path=sp,
                        )
                        if creado_pg and creado_pg.get("id") is not None and isinstance(snapshot.get("excel_insertado"), dict):
                            snapshot["excel_insertado"]["gasto_id"] = creado_pg["id"]
                    except ErrorSupabase:
                        pass
                elif cat_res == "documentos" and resultado_ejecucion.get("ruta_salida"):
                    ruta_md_out = Path(str(resultado_ejecucion["ruta_salida"]))
                    if ruta_md_out.is_file():
                        repo.guardar_resumen_sync(ruta_md_out.name, _leer_texto_seguro(ruta_md_out), ruta_local=ruta_md_out)
                elif cat_res == "revisar" and dest_str:
                    repo.registrar_pendiente_revision_sync(Path(dest_str), categoria="revisar", motivo=resultado_ejecucion.get("mensaje", ""))

        elif tipo == "actualizar_gasto":
            indice = int(payload["indice"])
            registros = repo.listar_gastos()
            if indice < 0 or indice >= len(registros):
                raise HTTPException(status_code=404, detail=f"Gasto #{indice} no encontrado.")
            actual = registros[indice]
            factura = Factura(
                fecha=str(payload.get("fecha", actual.get("fecha", ""))).strip(),
                proveedor=str(payload.get("proveedor", actual.get("proveedor", ""))).strip(),
                subtotal=float(payload.get("subtotal", actual.get("subtotal", 0))),
                impuestos=float(payload.get("impuestos", actual.get("impuestos", 0))),
                total=float(payload.get("total", actual.get("total", 0))),
                archivo_origen=str(actual.get("archivo_origen", "") or ""),
                categoria=str(payload.get("categoria", actual.get("categoria", "facturas")) or "facturas"),
            )
            valida, motivo = validar_factura(factura)
            if not valida:
                raise HTTPException(status_code=400, detail=motivo)
            antes, despues = repo.editar_gasto(indice=indice, factura=factura)
            snapshot = {
                "archivo": actual.get("archivo_origen", ""),
                "excel_actualizado": {"indice": indice, "antes": antes},
            }
            resultado_ejecucion = {"mensaje": f"Gasto #{indice + 1} actualizado.", "gasto": despues}

        elif tipo == "actualizar_resumen":
            nombre = str(payload.get("nombre", ""))
            ruta_md = _resolver_archivo_seguro("resumenes", nombre)
            if not ruta_md.exists():
                ruta_md = repo.asegurar_archivo_local("resumenes", ruta_md.name)
            if not ruta_md.exists():
                raise HTTPException(status_code=404, detail=f"Resumen {nombre} no encontrado.")
            contenido_anterior = _leer_texto_seguro(ruta_md)
            parsed_antes = parsear_resumen_markdown(contenido_anterior, nombre)
            if payload.get("contenido") and not (isinstance(overrides, dict) and ("titulo" in overrides or "lineas" in overrides)):
                contenido_nuevo = str(payload["contenido"]).strip() + "\n"
            else:
                titulo = str(payload.get("titulo") or parsed_antes["titulo"]).strip()
                lineas = payload.get("lineas") or parsed_antes["lineas"]
                preguntas = payload.get("preguntas") or parsed_antes["preguntas"]
                contenido_nuevo = formatear_resumen_markdown(
                    titulo=titulo,
                    archivo_origen=parsed_antes["archivo_origen"],
                    lineas=[str(x) for x in lineas],
                    preguntas=preguntas,
                )
            repo.guardar_resumen_sync(nombre, contenido_nuevo, ruta_local=ruta_md)
            snapshot = {
                "archivo": nombre,
                "resumen_editado": {"ruta": str(ruta_md), "contenido_anterior": contenido_anterior},
            }
            resultado_ejecucion = {"mensaje": f"Resumen {nombre} actualizado.", "nombre": nombre}

        elif tipo == "aprobar_revision":
            nombre = str(payload.get("nombre", ""))
            ruta_rev = _resolver_archivo_seguro("revisar", nombre)
            if not ruta_rev.exists():
                ruta_rev = repo.asegurar_archivo_local("revisar", ruta_rev.name)
            if not ruta_rev.exists():
                raise HTTPException(status_code=404, detail=f"Archivo {nombre} no encontrado en revisar/.")
            categoria = str(payload.get("categoria", "facturas") or "facturas")
            if categoria not in ("facturas", "tickets"):
                categoria = "facturas"
            factura = Factura(
                fecha=str(payload.get("fecha", "") or date.today().isoformat()).strip(),
                proveedor=str(payload.get("proveedor", "")).strip(),
                subtotal=float(payload.get("subtotal", 0)),
                impuestos=float(payload.get("impuestos", 0)),
                total=float(payload.get("total", 0)),
                archivo_origen=nombre,
                categoria=categoria,
            )
            valida, motivo = validar_factura(factura)
            if not valida:
                raise HTTPException(status_code=400, detail=motivo)
            hash_archivo = calcular_hash_archivo(ruta_rev)
            destino = mover_sin_sobrescribir(ruta_rev, cfg.dir_procesados / categoria)
            sp = repo.subir_archivo_storage(destino, categoria, destino.name)
            registrado, msg, creado_pg = repo.insertar_gasto(factura, hash_archivo=hash_archivo, storage_path=sp)
            repo.resolver_pendiente_revision_sync(nombre, estado="resuelto")
            snapshot = {
                "archivo": nombre,
                "movimientos": [{"origen": str(ruta_rev), "destino": str(destino)}],
            }
            if registrado:
                snapshot["excel_insertado"] = {
                    "indice": None,
                    "hash": hash_archivo,
                    "archivo_origen": nombre,
                    "gasto_id": creado_pg.get("id") if creado_pg else None,
                }
            resultado_ejecucion = {"mensaje": msg, "registrado": registrado}

        elif tipo == "reclasificar_archivo":
            nombre = str(payload.get("nombre", ""))
            origen_cat = str(payload.get("ubicacion_actual", "revisar"))
            destino_cat = str(payload.get("categoria_destino", "facturas"))
            ruta_act = _resolver_archivo_seguro(origen_cat, nombre)
            if not ruta_act.exists():
                ruta_act = repo.asegurar_archivo_local(origen_cat, ruta_act.name)
            if not ruta_act.exists():
                raise HTTPException(status_code=404, detail=f"Archivo {nombre} no encontrado en {origen_cat}/.")
            destino = mover_sin_sobrescribir(ruta_act, cfg.dir_procesados / destino_cat)
            repo.subir_archivo_storage(destino, destino_cat, destino.name)
            if origen_cat == "revisar" and destino_cat != "revisar":
                repo.resolver_pendiente_revision_sync(nombre, estado="reclasificado")
            elif origen_cat != "revisar":
                repo.eliminar_archivo_storage(origen_cat, nombre)
            if destino_cat == "revisar":
                repo.registrar_pendiente_revision_sync(destino, categoria="revisar", motivo="Movido a revisión.")
            snapshot = {
                "archivo": nombre,
                "movimientos": [{"origen": str(ruta_act), "destino": str(destino)}],
            }
            resultado_ejecucion = {"mensaje": f"Movido a procesados/{destino_cat}/.", "destino": str(destino)}

        else:
            raise HTTPException(status_code=400, detail=f"Tipo de acción no soportado: {tipo}")
    except HTTPException:
        raise
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    accion["payload"] = payload
    accion["estado"] = "aprobada"
    accion["reversible"] = True
    accion["aplicada_en"] = _ahora_iso()
    accion["snapshot_deshacer"] = snapshot
    repo.actualizar_accion(accion)

    traza = repo.registrar_traza(
        {
            "origen": "aprobacion_accion",
            "archivo": str(snapshot.get("archivo") or accion.get("titulo")),
            "estado": "ok",
            "categoria": tipo,
            "mensaje": resultado_ejecucion.get("mensaje") or f"Acción aprobada: {accion.get('titulo')}",
            "pasos": [
                {
                    "agente": "aprobacion_humana",
                    "titulo": "Acción aprobada y aplicada",
                    "estado": "ok",
                    "modelo": "usuario",
                    "origen_decision": "usuario",
                    "confianza": 1.0,
                    "razon": accion.get("titulo", ""),
                    "detalle": resultado_ejecucion.get("mensaje", ""),
                }
            ],
            "entradas_usadas": accion.get("entradas_usadas", []),
        }
    )
    return {"ok": True, "accion": accion, "resultado": resultado_ejecucion, "traza": traza}


@app.post("/api/acciones/{accion_id}/rechazar")
def rechazar_accion_endpoint(accion_id: str, datos: dict[str, Any] = Body(default={})):
    try:
        accion = _repositorio().rechazar_accion(accion_id, motivo=str((datos or {}).get("motivo", "")))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "accion": accion}


@app.post("/api/acciones/deshacer-ultima")
def deshacer_ultima_endpoint():
    try:
        accion = _repositorio().deshacer_ultima_accion()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "accion": accion}


@app.post("/api/acciones/{accion_id}/deshacer")
def deshacer_accion_endpoint(accion_id: str):
    try:
        accion = _repositorio().deshacer_accion(accion_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "accion": accion}


# ── Supabase (PostgreSQL + Storage) ──────────────────────────────────────────


@app.get("/api/supabase")
def obtener_supabase():
    return _supabase().config.resumen_seguro()


@app.get("/api/supabase/schema")
def obtener_supabase_schema():
    return {"sql": SQL_ESQUEMA_SUPABASE}


@app.post("/api/supabase")
def guardar_supabase(datos: dict[str, Any], request: Request):
    actual = _supabase().config
    try:
        url = _validar_url_supabase(datos.get("url", actual.url))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if datos.get("limpiar_clave"):
        key = ""
    elif str(datos.get("key") or "").strip():
        key = str(datos["key"]).strip()
    else:
        key = actual.key

    bucket = str(datos.get("bucket", actual.bucket) or "oficina-automatica").strip()
    if any(c in bucket for c in ("/", "\\", "..", " ")):
        raise HTTPException(status_code=400, detail="El nombre del bucket no es válido.")

    habilitado = bool(datos.get("habilitado", actual.habilitado))
    nueva = ConfiguracionSupabase(
        url=url,
        key=key,
        bucket=bucket,
        schema=actual.schema,
        habilitado=habilitado,
        timeout_segundos=actual.timeout_segundos,
        origen="ui" if (url and key) else "no_configurado",
    )
    nueva.guardar_en_json(CONFIG.ruta_config_supabase)

    cliente = crear_cliente_supabase(env_path=_ruta_env(), config_json_path=CONFIG.ruta_config_supabase)
    diagnostico = cliente.verificar_conexion() if cliente.activo else None

    actor = getattr(request.state, "rol", "admin")
    _observador().registrar_auditoria(
        "supabase.actualizado",
        actor=actor,
        detalle=cliente.config.resumen_seguro(),
    )
    CENTRO_EVENTOS.publicar({"tipo": "supabase_actualizado", "activo": cliente.activo})
    return {**cliente.config.resumen_seguro(), "diagnostico": diagnostico}


@app.post("/api/supabase/probar")
def probar_supabase(datos: dict[str, Any] = Body(default={})):
    actual = _supabase().config
    try:
        url = _validar_url_supabase(datos.get("url", actual.url)) if "url" in datos else actual.url
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    key = str(datos.get("key") or "").strip() or actual.key
    bucket = str(datos.get("bucket") or actual.bucket or "oficina-automatica").strip()
    cfg = ConfiguracionSupabase(
        url=url,
        key=key,
        bucket=bucket,
        schema=actual.schema,
        habilitado=True,
        timeout_segundos=actual.timeout_segundos,
    )
    cliente = crear_cliente_supabase(env_path=_ruta_env(), config_json_path=CONFIG.ruta_config_supabase)
    cliente.config = cfg
    return cliente.verificar_conexion()


@app.post("/api/supabase/sincronizar")
def sincronizar_supabase(request: Request):
    repo = _repositorio()
    if not repo.usa_supabase:
        raise HTTPException(
            status_code=400,
            detail="Configura y habilita Supabase primero antes de sincronizar.",
        )
    try:
        resumen = repo.sincronizar_local_a_supabase()
    except ErrorSupabase as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    actor = getattr(request.state, "rol", "admin")
    _observador().registrar_auditoria("supabase.sincronizado", actor=actor, detalle=resumen)
    return {"ok": True, "sincronizado": resumen}


# ── Webhooks e Integraciones externas ────────────────────────────────────────


@app.get("/api/webhooks")
def obtener_webhooks():
    return _webhooks().config.resumen_seguro()


@app.post("/api/webhooks")
def guardar_webhooks(datos: dict[str, Any]):
    cliente = _webhooks()
    cfg = cliente.config
    if "webhook_permitir_redes_privadas" in datos:
        cfg.webhook_permitir_redes_privadas = bool(datos["webhook_permitir_redes_privadas"])

    for campo in (
        "webhook_facturas_url",
        "webhook_tickets_url",
        "webhook_revisar_url",
        "webhook_documentos_url",
    ):
        valor = str(datos.get(campo, getattr(cfg, campo)) or "").strip()
        valido, motivo = validar_url_webhook(
            valor, permitir_redes_privadas=cfg.webhook_permitir_redes_privadas
        )
        if not valido:
            raise HTTPException(status_code=400, detail=f"{campo}: {motivo}")
        setattr(cfg, campo, valor)

    if datos.get("limpiar_token"):
        cfg.webhook_token = ""
    elif datos.get("webhook_token"):
        cfg.webhook_token = str(datos["webhook_token"]).strip()

    if datos.get("limpiar_hmac"):
        cfg.webhook_hmac_secreto = ""
    elif datos.get("webhook_hmac_secreto"):
        cfg.webhook_hmac_secreto = str(datos["webhook_hmac_secreto"]).strip()

    for campo in ("webhook_incluir_archivo", "webhook_reconfirmar_ia", "webhook_redactar_pii"):
        if campo in datos:
            setattr(cfg, campo, bool(datos[campo]))

    if "webhook_max_mb" in datos:
        try:
            cfg.webhook_max_mb = float(datos["webhook_max_mb"])
            if cfg.webhook_max_mb < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="webhook_max_mb debe ser un número mayor o igual a cero.")

    if "webhook_timeout_segundos" in datos:
        try:
            cfg.webhook_timeout_segundos = int(datos["webhook_timeout_segundos"])
            if cfg.webhook_timeout_segundos < 1:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="webhook_timeout_segundos debe ser al menos 1.")

    if "webhook_reintentos" in datos:
        try:
            cfg.webhook_reintentos = int(datos["webhook_reintentos"])
            if cfg.webhook_reintentos < 0 or cfg.webhook_reintentos > 10:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="webhook_reintentos debe estar entre 0 y 10.")

    if "webhook_backoff_factor" in datos:
        try:
            cfg.webhook_backoff_factor = float(datos["webhook_backoff_factor"])
            if cfg.webhook_backoff_factor < 1.0:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="webhook_backoff_factor debe ser >= 1.0.")

    if "webhook_circuit_breaker_umbral" in datos:
        try:
            cfg.webhook_circuit_breaker_umbral = int(datos["webhook_circuit_breaker_umbral"])
            if cfg.webhook_circuit_breaker_umbral < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="webhook_circuit_breaker_umbral debe ser >= 0.")

    if "destinos" in datos:
        raw_destinos = datos.get("destinos")
        if not isinstance(raw_destinos, list):
            raise HTTPException(status_code=400, detail="destinos debe ser una lista.")
        previos = {d.id: d for d in cfg.destinos}
        nuevos: list[DestinoExterno] = []
        for idx, item in enumerate(raw_destinos):
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail=f"Destino #{idx + 1} inválido.")
            try:
                dest = DestinoExterno.desde_dict(item)
                if item.get("headers_extra") is None and dest.id in previos and not item.get("limpiar_headers"):
                    dest.headers_extra = dict(previos[dest.id].headers_extra)
                else:
                    dest.headers_extra = sanitizar_headers_extra(item.get("headers_extra"))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            valido, motivo = validar_url_webhook(
                dest.url, permitir_redes_privadas=cfg.webhook_permitir_redes_privadas
            )
            if not valido:
                raise HTTPException(status_code=400, detail=f"{dest.nombre}: {motivo}")
            if dest.activo and not dest.url:
                raise HTTPException(status_code=400, detail=f"{dest.nombre}: la URL es obligatoria cuando está activo.")

            anterior = previos.get(dest.id)
            if anterior is not None:
                if item.get("limpiar_token"):
                    dest.token = ""
                elif not dest.token:
                    dest.token = anterior.token
                if item.get("limpiar_hmac"):
                    dest.secreto_hmac = ""
                elif not dest.secreto_hmac:
                    dest.secreto_hmac = anterior.secreto_hmac
            nuevos.append(dest)
        cfg.destinos = nuevos

    cfg.guardar_en_json(CONFIG.ruta_config_webhooks)
    resumen = cfg.resumen_seguro()
    _observador().registrar_auditoria("webhooks.actualizados", detalle=resumen)
    CENTRO_EVENTOS.publicar({"tipo": "webhooks_actualizados", "activo": resumen["activo"]})
    return resumen


@app.post("/api/webhooks/probar")
def probar_webhook(datos: dict[str, Any]):
    tipo = str(datos.get("tipo") or "factura")
    if tipo not in ("factura", "ticket", "documento", "revisar", "error"):
        raise HTTPException(status_code=400, detail="tipo debe ser factura, ticket, documento, revisar o error.")
    url = datos.get("url")
    destino_id = datos.get("destino_id")
    destino_raw = datos.get("destino")
    destino_override = None
    if isinstance(destino_raw, dict):
        try:
            destino_override = DestinoExterno.desde_dict(destino_raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    wh = _webhooks()
    try:
        resultado = wh.probar_webhook(
            tipo=tipo,
            url_override=url,
            destino_id=destino_id,
            destino_override=destino_override,
        )
    except TypeError:
        try:
            resultado = wh.probar_webhook(tipo=tipo, url_override=url)
        except ErrorWebhook as exc:
            status = 400 if (not url and not wh.config.esta_configurado(tipo)) else 502
            raise HTTPException(status_code=status, detail=str(exc)) from exc
    except ErrorWebhook as exc:
        status = 400 if (not url and not destino_id and not destino_override and not wh.config.esta_configurado(tipo)) else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"ok": True, **resultado}


@app.get("/api/webhooks/historial")
def historial_webhooks(limite: int = 40):
    wh = _webhooks()
    if hasattr(wh, "obtener_historial"):
        return wh.obtener_historial(limite=limite)
    return {"historial": [], "cola_pendientes": [], "total_pendientes": 0, "circuitos": []}


@app.post("/api/webhooks/reintentar")
def reintentar_webhooks(datos: dict[str, Any] | None = None):
    wh = _webhooks()
    id_entrega = (datos or {}).get("id_entrega")
    if not hasattr(wh, "reintentar_pendientes"):
        return {"procesados": 0, "exitosos": 0, "fallidos": 0, "pendientes_restantes": 0, "resultados": []}
    resumen = wh.reintentar_pendientes(id_entrega=id_entrega)
    CENTRO_EVENTOS.publicar({"tipo": "webhooks_actualizados", "reintento": resumen})
    return resumen


@app.delete("/api/webhooks/cola/{id_entrega}")
def descartar_webhook_cola(id_entrega: str):
    wh = _webhooks()
    if not hasattr(wh, "descartar_pendiente") or not wh.descartar_pendiente(id_entrega):
        raise HTTPException(status_code=404, detail=f"No se encontró la entrega pendiente '{id_entrega}'.")
    CENTRO_EVENTOS.publicar({"tipo": "webhooks_actualizados"})
    return {"descartado": True, "id_entrega": id_entrega}


# ── Orquestación multiagente ─────────────────────────────────────────────────


@app.get("/api/agentes")
def listar_agentes(solo_habilitados: bool = False, capacidad: str | None = None):
    agentes = _orquestador().listar_agentes(solo_habilitados=solo_habilitados, capacidad=capacidad)
    return [a.to_dict() for a in agentes]


@app.post("/api/agentes")
def crear_agente(datos: dict[str, Any]):
    orq = _orquestador()
    try:
        agente = ConfiguracionAgente.from_dict(datos)
        if orq.obtener_agente(agente.id) is not None:
            raise HTTPException(status_code=409, detail=f"Ya existe un agente con id {agente.id!r}.")
        guardado = orq.registrar_agente(agente)
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return guardado.to_dict()


@app.put("/api/agentes/{agente_id}")
def actualizar_agente(agente_id: str, datos: dict[str, Any]):
    orq = _orquestador()
    try:
        actualizado = orq.actualizar_agente(agente_id, datos)
    except ErrorOrquestacion as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return actualizado.to_dict()


@app.delete("/api/agentes/{agente_id}")
def eliminar_agente(agente_id: str):
    orq = _orquestador()
    try:
        eliminado = orq.eliminar_agente(agente_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not eliminado:
        raise HTTPException(status_code=404, detail=f"No existe el agente {agente_id!r}.")
    return {"ok": True, "id": agente_id}


@app.post("/api/agentes/restablecer")
def restablecer_agentes():
    agentes = _orquestador().restablecer_catalogo()
    return [a.to_dict() for a in agentes]


@app.get("/api/orquestacion/ejecuciones")
def listar_ejecuciones(estado: str | None = None, limite: int = 50):
    ejecuciones = _orquestador().listar_ejecuciones(estado=estado, limite=limite)
    return [e.to_dict() for e in ejecuciones]


@app.post("/api/orquestacion/ejecuciones")
def crear_y_ejecutar_plan(datos: dict[str, Any]):
    orq = _orquestador()
    titulo = str(datos.get("titulo", "")).strip()
    objetivo = str(datos.get("objetivo", "")).strip()
    tipo = str(datos.get("tipo", "plan")).strip() or "plan"
    contexto = datos.get("contexto") if isinstance(datos.get("contexto"), dict) else {}
    tareas = datos.get("tareas") or []
    ejecutar_ahora = bool(datos.get("ejecutar_inmediatamente", True))
    try:
        ejecucion = orq.crear_ejecucion(
            titulo=titulo,
            tareas=tareas,
            objetivo=objetivo,
            tipo=tipo,
            contexto=contexto,
        )
        if ejecutar_ahora:
            ejecucion = orq.ejecutar(ejecucion.id)
    except (ErrorOrquestacion, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    eventos = [ev.to_dict() for ev in orq.listar_eventos(ejecucion.id)]
    return {"ejecucion": ejecucion.to_dict(), "eventos": eventos}


@app.post("/api/orquestacion/archivos")
def orquestar_archivos_entrada():
    with _PROCESAMIENTO_LOCK:
        orq = _orquestador()
        orq.recuperar_interrumpidas()
        ejecuciones = orq.orquestar_entrada()
        llamadas, gasto = _metricas_ia(orq.ia)
        return {
            "ejecuciones": [e.to_dict() for e in ejecuciones],
            "llamadas_realizadas": llamadas,
            "gasto_estimado_usd": gasto,
        }


@app.get("/api/orquestacion/ejecuciones/{ejecucion_id}")
def detalle_ejecucion(ejecucion_id: str):
    orq = _orquestador()
    ejecucion = orq.obtener_ejecucion(ejecucion_id)
    if ejecucion is None:
        raise HTTPException(status_code=404, detail=f"No se encontró la ejecución {ejecucion_id!r}.")
    eventos = [ev.to_dict() for ev in orq.listar_eventos(ejecucion_id)]
    return {"ejecucion": ejecucion.to_dict(), "eventos": eventos}


@app.post("/api/orquestacion/ejecuciones/{ejecucion_id}/ejecutar")
def ejecutar_plan_existente(ejecucion_id: str):
    orq = _orquestador()
    try:
        ejecucion = orq.ejecutar(ejecucion_id)
    except ErrorOrquestacion as exc:
        status = 404 if "No se encontró" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    eventos = [ev.to_dict() for ev in orq.listar_eventos(ejecucion_id)]
    return {"ejecucion": ejecucion.to_dict(), "eventos": eventos}


@app.post("/api/orquestacion/ejecuciones/{ejecucion_id}/reintentar")
def reintentar_ejecucion(ejecucion_id: str, datos: dict[str, Any] | None = None):
    orq = _orquestador()
    solo_tarea_id = datos.get("tarea_id") if isinstance(datos, dict) else None
    try:
        ejecucion = orq.reintentar_ejecucion(ejecucion_id, solo_tarea_id=solo_tarea_id)
    except ErrorOrquestacion as exc:
        status = 404 if "No se encontró" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    eventos = [ev.to_dict() for ev in orq.listar_eventos(ejecucion_id)]
    return {"ejecucion": ejecucion.to_dict(), "eventos": eventos}


@app.post("/api/orquestacion/ejecuciones/{ejecucion_id}/cancelar")
def cancelar_ejecucion(ejecucion_id: str, datos: dict[str, Any] | None = None):
    orq = _orquestador()
    motivo = (
        str(datos.get("motivo") or "Cancelada desde la API.")
        if isinstance(datos, dict)
        else "Cancelada desde la API."
    )
    try:
        ejecucion = orq.cancelar_ejecucion(ejecucion_id, motivo=motivo)
    except ErrorOrquestacion as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    eventos = [ev.to_dict() for ev in orq.listar_eventos(ejecucion_id)]
    return {"ejecucion": ejecucion.to_dict(), "eventos": eventos}


@app.get("/")
def raiz():
    return FileResponse(str(DIR_UI / "index.html"))
