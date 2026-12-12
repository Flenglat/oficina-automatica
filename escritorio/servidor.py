"""Backend FastAPI para la app de escritorio de Oficina Automática.

Expone el pipeline Python como API REST que el frontend HTML consume.
"""

from __future__ import annotations

from datetime import date
import shutil
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src.pipeline import ConfiguracionOficina, procesar_entrada, procesar_archivo, _es_archivo_procesable
from src.servicios.almacen import leer_facturas_excel
from src.servicios.archivos import ruta_disponible, mover_sin_sobrescribir
from src.servicios.ia import crear_cliente_ia
from src.core.modelos import Factura
from src.core.validaciones import validar_factura
from src.servicios.almacen import calcular_hash_archivo, guardar_factura_excel
from src.servicios.webhooks import ErrorWebhook, crear_cliente_webhooks, validar_url_webhook

if getattr(sys, "frozen", False):
    RAIZ = Path(sys.executable).resolve().parent
    DIR_UI = Path(getattr(sys, "_MEIPASS", RAIZ)) / "escritorio" / "ui"
else:
    RAIZ = Path(__file__).resolve().parent.parent
    DIR_UI = RAIZ / "escritorio" / "ui"

CONFIG = ConfiguracionOficina(raiz=RAIZ)
CONFIG.asegurar_directorios()

app = FastAPI(title="Oficina Automática")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Sirve el HTML/CSS/JS del escritorio directamente desde la raíz
app.mount("/static", StaticFiles(directory=str(DIR_UI)), name="ui")


def _ia():
    return crear_cliente_ia(env_path=RAIZ / ".env")


def _webhooks():
    return crear_cliente_webhooks(env_path=RAIZ / ".env", config_json_path=CONFIG.ruta_config_webhooks)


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
    enrutamiento = None if enr is None else {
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
    }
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
    }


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
    }


# ── Endpoints ──────────────────────────────────────────────────────────────

@app.get("/api/salud")
def salud():
    return {"ok": True, "servicio": "oficina-automatica"}


@app.get("/api/estado")
def estado():
    ia = _ia()
    return {
        "proveedor": ia.config.proveedor,
        "modelo_texto": ia.config.openrouter_modelo if ia.config.proveedor == "openrouter" else (
            ia.config.ollama_modelo if ia.config.proveedor == "ollama" else ia.config.dashscope_modelo
        ),
        "modelo_vision": ia.config.openrouter_modelo_vision if ia.config.proveedor == "openrouter" else (
            ia.config.ollama_modelo_vision if ia.config.proveedor == "ollama" else ia.config.dashscope_modelo_vision
        ),
        "limite_gasto_usd": ia.config.limite_gasto_usd,
        "max_llamadas": ia.config.max_llamadas,
        "llamadas_realizadas": ia.llamadas_realizadas,
        "gasto_estimado_usd": ia.gasto_estimado_usd,
        "entrada_count": sum(1 for p in CONFIG.dir_entrada.iterdir() if _es_archivo_procesable(p)),
        "revisar_count": sum(1 for p in CONFIG.dir_revisar.iterdir() if _es_archivo_procesable(p)),
        "resumenes_count": sum(1 for p in CONFIG.dir_resumenes.iterdir() if p.suffix == ".md"),
        "webhooks": _webhooks().config.resumen_seguro(),
    }


@app.get("/api/entrada")
def listar_entrada():
    archivos = sorted(
        (p for p in CONFIG.dir_entrada.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )
    return [{"nombre": p.name, "tam": p.stat().st_size} for p in archivos]


@app.post("/api/entrada/subir")
async def subir_archivos(archivos: list[UploadFile] = File(...)):
    guardados = []
    errores = []
    for archivo in archivos:
        try:
            nombre = Path(archivo.filename).name
            destino = ruta_disponible(CONFIG.dir_entrada, nombre)
            destino.write_bytes(await archivo.read())
            guardados.append(nombre)
        except Exception as exc:
            errores.append(str(exc))
    return {"guardados": guardados, "errores": errores}


@app.post("/api/procesar")
def procesar_todo():
    ia = _ia()
    resultados = procesar_entrada(config=CONFIG, ia=ia, webhooks=_webhooks())
    return {
        "resultados": [_serializar_resultado(r) for r in resultados],
        "llamadas_realizadas": ia.llamadas_realizadas,
        "gasto_estimado_usd": ia.gasto_estimado_usd,
    }


@app.get("/api/gastos")
def listar_gastos():
    registros = leer_facturas_excel(CONFIG.ruta_excel)
    return registros


@app.get("/api/resumenes")
def listar_resumenes():
    if not CONFIG.dir_resumenes.exists():
        return []
    archivos = sorted(
        (p for p in CONFIG.dir_resumenes.iterdir() if p.suffix == ".md"),
        key=lambda p: p.name.lower(),
    )
    result = []
    for p in archivos:
        try:
            contenido = p.read_text(encoding="utf-8")
        except Exception:
            contenido = ""
        result.append({"nombre": p.name, "contenido": contenido, "tam": p.stat().st_size})
    return result


@app.get("/api/revisar")
def listar_revisar():
    archivos = sorted(
        (p for p in CONFIG.dir_revisar.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )
    return [{"nombre": p.name, "tam": p.stat().st_size} for p in archivos]


@app.post("/api/revisar/reprocesar-todos")
def reprocesar_todos():
    """Devuelve todos los archivos de revisar/ a entrada/ y los procesa."""
    archivos = sorted(
        (p for p in CONFIG.dir_revisar.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )
    if not archivos:
        return {"resultados": [], "mensaje": "No hay archivos pendientes en revisar/"}

    ia = _ia()
    resultados = []
    for ruta in archivos:
        destino = mover_sin_sobrescribir(ruta, CONFIG.dir_entrada)
        resultado = procesar_archivo(destino, config=CONFIG, ia=ia, webhooks=_webhooks())
        resultados.append(_serializar_resultado(resultado))

    return {
        "resultados": resultados,
        "llamadas_realizadas": ia.llamadas_realizadas,
        "gasto_estimado_usd": ia.gasto_estimado_usd,
    }


@app.post("/api/revisar/{nombre}/reenviar")
def reenviar_a_entrada(nombre: str):
    ruta = CONFIG.dir_revisar / nombre
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en revisar/")
    destino = mover_sin_sobrescribir(ruta, CONFIG.dir_entrada)
    ia = _ia()
    resultado = procesar_archivo(destino, config=CONFIG, ia=ia, webhooks=_webhooks())
    return _serializar_resultado(resultado)


@app.post("/api/revisar/{nombre}/registrar")
def registrar_corregida(nombre: str, datos: dict):
    ruta = CONFIG.dir_revisar / nombre
    if not ruta.exists():
        raise HTTPException(status_code=404, detail=f"No se encontró {nombre} en revisar/")
    fecha_raw = str(datos.get("fecha", "")).strip() or date.today().isoformat()
    factura = Factura(
        fecha=fecha_raw,
        proveedor=str(datos.get("proveedor", "")).strip(),
        subtotal=float(datos.get("subtotal", 0)),
        impuestos=float(datos.get("impuestos", 0)),
        total=float(datos.get("total", 0)),
        archivo_origen=nombre,
        categoria=str(datos.get("categoria", "facturas") or "facturas"),
    )
    valida, motivo = validar_factura(factura)
    if not valida:
        raise HTTPException(status_code=400, detail=motivo)
    hash_archivo = calcular_hash_archivo(ruta)
    registrado, msg = guardar_factura_excel(factura, CONFIG.ruta_excel, hash_archivo)
    categoria = str(datos.get("categoria", "facturas") or "facturas")
    mover_sin_sobrescribir(ruta, CONFIG.dir_procesados / categoria)
    return {"registrado": registrado, "mensaje": msg}


@app.get("/api/webhooks")
def obtener_webhooks():
    return _webhooks().config.resumen_seguro()


@app.post("/api/webhooks")
def guardar_webhooks(datos: dict[str, Any]):
    cliente = _webhooks()
    cfg = cliente.config
    for campo in ("webhook_facturas_url", "webhook_tickets_url", "webhook_revisar_url"):
        valor = str(datos.get(campo, getattr(cfg, campo)) or "").strip()
        valido, motivo = validar_url_webhook(valor)
        if not valido:
            raise HTTPException(status_code=400, detail=f"{campo}: {motivo}")
        setattr(cfg, campo, valor)
    if datos.get("limpiar_token"):
        cfg.webhook_token = ""
    elif datos.get("webhook_token"):
        cfg.webhook_token = str(datos["webhook_token"])
    for campo in ("webhook_incluir_archivo", "webhook_reconfirmar_ia"):
        if campo in datos:
            setattr(cfg, campo, bool(datos[campo]))
    if "webhook_max_mb" in datos:
        try:
            cfg.webhook_max_mb = float(datos["webhook_max_mb"])
            if cfg.webhook_max_mb < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="webhook_max_mb debe ser un número mayor o igual a cero.")
    cfg.guardar_en_json(CONFIG.ruta_config_webhooks)
    return cfg.resumen_seguro()


@app.post("/api/webhooks/probar")
def probar_webhook(datos: dict[str, Any]):
    tipo = str(datos.get("tipo", ""))
    if tipo not in ("factura", "ticket", "revisar"):
        raise HTTPException(status_code=400, detail="tipo debe ser factura, ticket o revisar.")
    url = datos.get("url")
    try:
        resultado = _webhooks().probar_webhook(tipo=tipo, url_override=url)
    except ErrorWebhook as exc:
        status = 400 if (not url and not _webhooks().config.esta_configurado(tipo)) else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"ok": True, **resultado}


@app.get("/")
def raiz():
    return FileResponse(str(DIR_UI / "index.html"))
