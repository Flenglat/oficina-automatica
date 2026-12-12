"""Servicio de trazabilidad del agente, entradas usadas y acciones (previsualizar/aprobar/deshacer).

Regla de oro #5: nunca se borran archivos del usuario; toda operación es auditable
y reversible usando snapshots en `salida/`.
"""

from __future__ import annotations

import base64
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
from typing import Any
import uuid

from src.core.modelos import Factura, PreguntaRespuesta, Resumen
from src.servicios.almacen import (
    calcular_hash_archivo,
    eliminar_fila_excel,
    restaurar_fila_excel,
)
from src.servicios.archivos import mover_sin_sobrescribir, ruta_disponible
from src.servicios.lector_pdf import leer_vista_previa

MAX_TRAZAS = 200
MAX_ACCIONES = 200


def _ahora_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ruta_trazas(raiz: Path) -> Path:
    return raiz / "salida" / "trazabilidad.json"


def _ruta_acciones(raiz: Path) -> Path:
    return raiz / "salida" / "acciones.json"


def _dir_respaldo_deshacer(raiz: Path) -> Path:
    d = raiz / "salida" / ".respaldo_deshacer"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _leer_json(ruta: Path, defecto: Any) -> Any:
    if not ruta.exists():
        return defecto
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except Exception:
        return defecto


def _escribir_json(ruta: Path, datos: Any) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")


def _ruta_relativa(ruta: Path, raiz: Path) -> str:
    try:
        return str(ruta.resolve().relative_to(raiz.resolve())).replace("\\", "/")
    except Exception:
        return str(ruta).replace("\\", "/")


def extraer_entrada_usada(
    ruta: Path,
    raiz: Path,
    max_chars: int = 1200,
    incluir_imagen: bool = False,
) -> dict[str, Any]:
    """Inspecciona un archivo de forma segura y devuelve metadatos + extracto."""
    if not ruta.exists() or not ruta.is_file():
        return {
            "tipo": "archivo",
            "nombre": ruta.name,
            "ruta": _ruta_relativa(ruta, raiz),
            "existe": False,
            "tamano": 0,
            "hash": "",
            "metodo_lectura": "no_encontrado",
            "extracto": "",
        }

    tamano = ruta.stat().st_size
    try:
        hash_archivo = calcular_hash_archivo(ruta)
    except OSError:
        hash_archivo = ""

    metodo = "binario"
    extracto = ""
    imagen_b64 = ""
    imagen_mime = ""
    paginas = 0

    try:
        with leer_vista_previa(ruta, max_caracteres=max_chars) as vista:
            paginas = vista.paginas_totales
            if vista.tipo == "texto":
                metodo = "texto_pdf" if ruta.suffix.lower() == ".pdf" else "texto"
                extracto = vista.texto
            else:
                metodo = "imagen_vision"
                if incluir_imagen and vista.rutas_imagenes:
                    img_path = vista.rutas_imagenes[0]
                    ext = img_path.suffix.lower().lstrip(".") or "png"
                    mime = "jpeg" if ext in ("jpg", "jpeg") else ext
                    imagen_mime = f"image/{mime}"
                    imagen_b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
    except Exception as exc:
        metodo = "binario"
        extracto = f"(Sin vista previa textual: {exc})"

    info: dict[str, Any] = {
        "tipo": "archivo",
        "nombre": ruta.name,
        "ruta": _ruta_relativa(ruta, raiz),
        "existe": True,
        "tamano": tamano,
        "hash": hash_archivo,
        "paginas": paginas,
        "metodo_lectura": metodo,
        "extracto": extracto,
    }
    if incluir_imagen and imagen_b64:
        info["imagen_data_url"] = f"data:{imagen_mime};base64,{imagen_b64}"
    return info


def info_ia_segura(ia: Any) -> dict[str, str]:
    """Obtiene proveedor y modelos de `ClienteQwen` o de un doble `FakeClienteIA`."""
    cfg = getattr(ia, "config", None)
    if cfg is None:
        return {
            "proveedor": "fake",
            "modelo_texto": "fake-ia",
            "modelo_vision": "fake-ia-vision",
        }
    prov = str(getattr(cfg, "proveedor", "desconocido"))
    if prov == "openrouter":
        mt = getattr(cfg, "openrouter_modelo", "")
        mv = getattr(cfg, "openrouter_modelo_vision", "")
    elif prov == "dashscope":
        mt = getattr(cfg, "dashscope_modelo", "")
        mv = getattr(cfg, "dashscope_modelo_vision", "")
    elif prov == "gemini":
        mt = getattr(cfg, "gemini_modelo", "")
        mv = getattr(cfg, "gemini_modelo_vision", "")
    else:
        mt = getattr(cfg, "ollama_modelo", "")
        mv = getattr(cfg, "ollama_modelo_vision", "")
    return {"proveedor": prov, "modelo_texto": str(mt), "modelo_vision": str(mv)}


# ── Trazabilidad ─────────────────────────────────────────────────────────────


def registrar_traza(raiz: Path, traza: dict[str, Any]) -> dict[str, Any]:
    """Persiste una traza de ejecución y actualiza el índice por archivo."""
    registro = dict(traza)
    registro.setdefault("id", f"traza_{uuid.uuid4().hex[:8]}")
    registro.setdefault("timestamp", _ahora_iso())

    almacen = _leer_json(_ruta_trazas(raiz), {"trazas": [], "por_archivo": {}})
    if not isinstance(almacen, dict):
        almacen = {"trazas": [], "por_archivo": {}}
    trazas: list[dict[str, Any]] = list(almacen.get("trazas", []))
    por_archivo: dict[str, Any] = dict(almacen.get("por_archivo", {}))

    trazas.insert(0, registro)
    trazas = trazas[:MAX_TRAZAS]

    archivo = str(registro.get("archivo") or "").strip()
    if archivo and archivo not in ("lote", "consulta"):
        por_archivo[archivo] = registro

    _escribir_json(_ruta_trazas(raiz), {"trazas": trazas, "por_archivo": por_archivo})
    return registro


def listar_trazas(raiz: Path, archivo: str | None = None, limite: int = 50) -> list[dict[str, Any]]:
    almacen = _leer_json(_ruta_trazas(raiz), {"trazas": [], "por_archivo": {}})
    trazas = almacen.get("trazas", []) if isinstance(almacen, dict) else []
    if archivo:
        archivo_norm = archivo.strip().lower()
        trazas = [
            t
            for t in trazas
            if str(t.get("archivo", "")).lower() == archivo_norm
            or any(str(e.get("nombre", "")).lower() == archivo_norm for e in t.get("entradas_usadas", []))
        ]
    return trazas[:limite]


def obtener_traza_archivo(raiz: Path, nombre: str) -> dict[str, Any] | None:
    almacen = _leer_json(_ruta_trazas(raiz), {"trazas": [], "por_archivo": {}})
    if not isinstance(almacen, dict):
        return None
    por_archivo = almacen.get("por_archivo", {})
    if nombre in por_archivo:
        return por_archivo[nombre]
    nombre_norm = nombre.strip().lower()
    for k, v in por_archivo.items():
        if str(k).lower() == nombre_norm:
            return v
    return None


def construir_traza_pipeline(
    res: dict[str, Any],
    raiz: Path,
    ruta_origen: Path | None = None,
    entrada_usada: dict[str, Any] | None = None,
    ia: Any = None,
    duracion_ms: int = 0,
    origen: str = "pipeline",
) -> dict[str, Any]:
    """Construye una traza estructurada desde el resultado de `procesar_archivo()`."""
    org = res.get("organizacion")
    proc = res.get("procesamiento")
    enr = res.get("enrutamiento")
    ia_info = info_ia_segura(ia) if ia is not None else {"proveedor": "", "modelo_texto": "", "modelo_vision": ""}

    pasos: list[dict[str, Any]] = []

    # Paso 1: Organizador
    if org is not None:
        org_datos = org.datos if isinstance(org.datos, dict) else {}
        pasos.append(
            {
                "agente": "organizador",
                "titulo": "1 · Organizador",
                "estado": org.estado,
                "modelo": ia_info["modelo_texto"],
                "origen_decision": "ia",
                "confianza": org_datos.get("confianza"),
                "razon": org_datos.get("razon") or org.mensaje,
                "detalle": f"Categoría: {org_datos.get('categoria', res.get('categoria'))}",
            }
        )
    else:
        pasos.append(
            {
                "agente": "organizador",
                "titulo": "1 · Organizador",
                "estado": res.get("estado", "error"),
                "modelo": ia_info["modelo_texto"],
                "origen_decision": "reglas",
                "confianza": None,
                "razon": res.get("mensaje", ""),
                "detalle": "No completado",
            }
        )

    # Paso 2/3: Lector de facturas o Generador de resúmenes
    if proc is not None:
        proc_datos = proc.datos if isinstance(proc.datos, dict) else {}
        cat = res.get("categoria", "")
        es_doc = cat == "documentos" or "ruta_salida" in proc_datos
        agente_proc = "generador_resumenes" if es_doc else "lector_facturas"
        titulo_proc = "3 · Resúmenes" if es_doc else "2 · Lector de facturas"
        factura = proc_datos.get("factura")
        detalle = proc.mensaje
        if factura is not None:
            detalle = (
                f"{getattr(factura, 'proveedor', '')} · "
                f"{getattr(factura, 'fecha', '')} · "
                f"${getattr(factura, 'total', 0):.2f}"
            )
        pasos.append(
            {
                "agente": agente_proc,
                "titulo": titulo_proc,
                "estado": proc.estado,
                "modelo": ia_info["modelo_vision"]
                if (entrada_usada or {}).get("metodo_lectura") == "imagen_vision"
                else ia_info["modelo_texto"],
                "origen_decision": "ia+validacion",
                "confianza": None,
                "razon": proc.mensaje,
                "detalle": detalle,
            }
        )
    else:
        pasos.append(
            {
                "agente": "procesador",
                "titulo": "2/3 · Extracción",
                "estado": "saltado",
                "modelo": "",
                "origen_decision": "reglas",
                "confianza": None,
                "razon": "El organizador envió el archivo directo a revisar/.",
                "detalle": "Omitido",
            }
        )

    # Paso 4: Enrutador
    if enr is not None:
        enr_datos = enr.datos if isinstance(enr.datos, dict) else {}
        dec = enr_datos.get("decision")
        dec_val = (lambda c: dec.get(c)) if isinstance(dec, dict) else (lambda c: getattr(dec, c, None))
        pasos.append(
            {
                "agente": "enrutador",
                "titulo": "4 · Enrutador",
                "estado": enr.estado,
                "modelo": ia_info["modelo_texto"] if dec_val("origen_decision") == "ia" else "reglas",
                "origen_decision": dec_val("origen_decision") or "reglas",
                "confianza": dec_val("confianza"),
                "razon": dec_val("razon") or enr.mensaje,
                "senales": dec_val("senales") or [],
                "detalle": (
                    f"Tipo: {dec_val('tipo')} · Webhook: "
                    f"{'enviado' if enr_datos.get('webhook_enviado') else 'no enviado'}"
                ),
            }
        )

    entradas = [entrada_usada] if entrada_usada else []
    if not entradas and ruta_origen is not None:
        entradas = [
            {
                "tipo": "archivo",
                "nombre": res.get("archivo", ruta_origen.name),
                "ruta": _ruta_relativa(ruta_origen, raiz),
                "metodo_lectura": "desconocido",
                "extracto": "",
            }
        ]

    factura_res = None
    proc_datos = proc.datos if proc and isinstance(proc.datos, dict) else {}
    fac = proc_datos.get("factura")
    if fac is not None:
        factura_res = {
            "fecha": getattr(fac, "fecha", ""),
            "proveedor": getattr(fac, "proveedor", ""),
            "subtotal": getattr(fac, "subtotal", 0.0),
            "impuestos": getattr(fac, "impuestos", 0.0),
            "total": getattr(fac, "total", 0.0),
            "categoria": getattr(fac, "categoria", res.get("categoria", "facturas")),
        }

    return {
        "origen": origen,
        "archivo": res.get("archivo", ""),
        "estado": res.get("estado", "ok"),
        "categoria": res.get("categoria", ""),
        "mensaje": res.get("mensaje", ""),
        "duracion_ms": duracion_ms,
        "proveedor_ia": ia_info["proveedor"],
        "pasos": pasos,
        "entradas_usadas": entradas,
        "factura_extraida": factura_res,
        "ruta_salida": str(proc_datos.get("ruta_salida", "")) if proc_datos else "",
        "ruta_revision": str(proc_datos.get("ruta_revision", "")) if proc_datos else "",
    }


# ── Resumenes Markdown (lectura y edición estructurada) ───────────────────────


def parsear_resumen_markdown(contenido: str, nombre_archivo: str = "") -> dict[str, Any]:
    """Extrae título, líneas del resumen y lista de 5 preguntas/respuestas de un `.md`."""
    titulo = ""
    archivo_origen = nombre_archivo
    lineas_resumen: list[str] = []
    preguntas: list[dict[str, str]] = []

    seccion = ""
    pregunta_actual: str | None = None
    for linea_raw in contenido.splitlines():
        linea = linea_raw.strip()
        if linea.startswith("# ") and not titulo:
            titulo = linea[2:].strip()
            continue
        if linea.startswith("> Archivo origen:"):
            m = re.search(r"`([^`]+)`", linea)
            if m:
                archivo_origen = m.group(1)
            continue
        if linea.startswith("## Resumen"):
            seccion = "resumen"
            continue
        if linea.startswith("## ") and "Pregunta" in linea:
            seccion = "preguntas"
            continue
        if not linea:
            continue

        if seccion == "resumen":
            lineas_resumen.append(linea)
        elif seccion == "preguntas":
            m_q = re.match(r"^\*\*\d+\.\s*(.+?)\*\*$", linea)
            if m_q:
                pregunta_actual = m_q.group(1).strip()
                preguntas.append({"pregunta": pregunta_actual, "respuesta": ""})
            elif linea.lower().startswith("respuesta:") and preguntas:
                preguntas[-1]["respuesta"] = linea.split(":", 1)[1].strip()
            elif preguntas:
                prev = preguntas[-1]["respuesta"]
                preguntas[-1]["respuesta"] = f"{prev}\n{linea}".strip() if prev else linea

    return {
        "titulo": titulo or Path(nombre_archivo).stem,
        "archivo_origen": archivo_origen,
        "lineas": lineas_resumen,
        "preguntas": preguntas,
    }


def formatear_resumen_markdown(
    titulo: str,
    archivo_origen: str,
    lineas: list[str],
    preguntas: list[dict[str, str]],
) -> str:
    """Construye el Markdown estándar de `salida/resumenes/` desde datos editados."""
    resumen_obj = Resumen(
        titulo=" ".join(str(titulo or "").splitlines()).strip(),
        resumen="\n".join(str(x).strip() for x in lineas if str(x).strip()),
        preguntas=[
            PreguntaRespuesta(
                pregunta=str(p.get("pregunta", "")).strip(),
                respuesta=str(p.get("respuesta", "")).strip(),
            )
            for p in preguntas
        ],
        archivo_origen=str(archivo_origen or "").strip(),
    )
    lineas_md = [
        f"# {resumen_obj.titulo}",
        "",
        f"> Archivo origen: `{resumen_obj.archivo_origen}`",
        "",
        "## Resumen (10 líneas)",
        "",
        resumen_obj.resumen,
        "",
        "## 5 Preguntas de estudio y respuestas",
        "",
    ]
    for idx, item in enumerate(resumen_obj.preguntas, start=1):
        lineas_md.append(f"**{idx}. {item.pregunta}**")
        lineas_md.append(f"Respuesta: {item.respuesta}")
        lineas_md.append("")
    return "\n".join(lineas_md).strip() + "\n"


# ── Acciones: Previsualizar / Aprobar / Deshacer ─────────────────────────────


def _cargar_acciones(raiz: Path) -> list[dict[str, Any]]:
    datos = _leer_json(_ruta_acciones(raiz), [])
    return datos if isinstance(datos, list) else []


def _guardar_acciones(raiz: Path, acciones: list[dict[str, Any]]) -> None:
    _escribir_json(_ruta_acciones(raiz), acciones[:MAX_ACCIONES])


def crear_accion_propuesta(
    raiz: Path,
    tipo: str,
    titulo: str,
    descripcion: str,
    payload: dict[str, Any],
    previsualizacion: dict[str, Any],
    entradas_usadas: list[dict[str, Any]] | None = None,
    traza_id: str | None = None,
    origen: str = "asistente",
) -> dict[str, Any]:
    """Crea una acción en estado `pendiente` lista para previsualizar y aprobar."""
    accion = {
        "id": f"act_{uuid.uuid4().hex[:8]}",
        "tipo": tipo,
        "titulo": titulo,
        "descripcion": descripcion,
        "origen": origen,
        "estado": "pendiente",
        "reversible": False,
        "creada_en": _ahora_iso(),
        "aplicada_en": None,
        "deshecha_en": None,
        "payload": payload,
        "previsualizacion": previsualizacion,
        "entradas_usadas": entradas_usadas or [],
        "traza_id": traza_id,
        "snapshot_deshacer": None,
    }
    acciones = _cargar_acciones(raiz)
    acciones.insert(0, accion)
    _guardar_acciones(raiz, acciones)
    return accion


def registrar_accion_ejecutada(
    raiz: Path,
    tipo: str,
    titulo: str,
    descripcion: str,
    snapshot_deshacer: dict[str, Any],
    previsualizacion: dict[str, Any] | None = None,
    entradas_usadas: list[dict[str, Any]] | None = None,
    traza_id: str | None = None,
    origen: str = "usuario",
) -> dict[str, Any]:
    """Registra una acción ya ejecutada para que pueda deshacerse."""
    ahora = _ahora_iso()
    accion = {
        "id": f"act_{uuid.uuid4().hex[:8]}",
        "tipo": tipo,
        "titulo": titulo,
        "descripcion": descripcion,
        "origen": origen,
        "estado": "aprobada",
        "reversible": True,
        "creada_en": ahora,
        "aplicada_en": ahora,
        "deshecha_en": None,
        "payload": {},
        "previsualizacion": previsualizacion or {},
        "entradas_usadas": entradas_usadas or [],
        "traza_id": traza_id,
        "snapshot_deshacer": snapshot_deshacer,
    }
    acciones = _cargar_acciones(raiz)
    acciones.insert(0, accion)
    _guardar_acciones(raiz, acciones)
    return accion


def listar_acciones(
    raiz: Path,
    estado: str | None = None,
    limite: int = 50,
) -> list[dict[str, Any]]:
    acciones = _cargar_acciones(raiz)
    if estado:
        acciones = [a for a in acciones if a.get("estado") == estado]
    return acciones[:limite]


def obtener_accion(raiz: Path, accion_id: str) -> dict[str, Any] | None:
    for a in _cargar_acciones(raiz):
        if a.get("id") == accion_id:
            return a
    return None


def actualizar_accion_en_almacen(raiz: Path, accion_actualizada: dict[str, Any]) -> None:
    acciones = _cargar_acciones(raiz)
    for idx, a in enumerate(acciones):
        if a.get("id") == accion_actualizada.get("id"):
            acciones[idx] = accion_actualizada
            break
    _guardar_acciones(raiz, acciones)


def rechazar_accion(raiz: Path, accion_id: str, motivo: str = "") -> dict[str, Any]:
    accion = obtener_accion(raiz, accion_id)
    if accion is None:
        raise KeyError(f"Acción no encontrada: {accion_id}")
    if accion.get("estado") != "pendiente":
        raise ValueError(f"Solo se pueden rechazar acciones pendientes (estado actual: {accion.get('estado')}).")
    accion["estado"] = "rechazada"
    accion["motivo_rechazo"] = motivo
    accion["rechazada_en"] = _ahora_iso()
    actualizar_accion_en_almacen(raiz, accion)
    return accion


def _mover_restaurando_ruta(destino_actual: Path, origen_deseado: Path) -> Path:
    """Devuelve un archivo a su ruta original exacta si está libre, o usa ruta disponible."""
    origen_deseado.parent.mkdir(parents=True, exist_ok=True)
    if not origen_deseado.exists():
        shutil.move(str(destino_actual), str(origen_deseado))
        return origen_deseado
    return mover_sin_sobrescribir(destino_actual, origen_deseado.parent)


def deshacer_accion(raiz: Path, ruta_excel: Path, accion_id: str) -> dict[str, Any]:
    """Revierte una acción aprobada/ejecutada sin borrar archivos del usuario."""
    accion = obtener_accion(raiz, accion_id)
    if accion is None:
        raise KeyError(f"Acción no encontrada: {accion_id}")
    if accion.get("estado") != "aprobada" or not accion.get("reversible"):
        raise ValueError("Esta acción no se puede deshacer en su estado actual.")

    snap = accion.get("snapshot_deshacer") or {}
    detalles_deshacer: list[str] = []

    # 1. Revertir fila insertada en Excel (si aplica)
    excel_ins = snap.get("excel_insertado")
    if isinstance(excel_ins, dict):
        eliminada = eliminar_fila_excel(
            ruta_excel,
            indice=excel_ins.get("indice"),
            hash_archivo=str(excel_ins.get("hash", "")),
            archivo_origen=str(excel_ins.get("archivo_origen", "")),
        )
        if eliminada is not None:
            detalles_deshacer.append(f"Fila removida de gastos.xlsx ({eliminada.get('proveedor')}).")

    # 2. Revertir fila editada en Excel (si aplica)
    excel_act = snap.get("excel_actualizado")
    if isinstance(excel_act, dict) and isinstance(excel_act.get("antes"), dict):
        restaurar_fila_excel(ruta_excel, excel_act["antes"], indice=excel_act.get("indice"))
        detalles_deshacer.append("Valores anteriores restaurados en gastos.xlsx.")

    # 3. Revertir edición de resumen existente (respaldando la versión editada)
    res_edit = snap.get("resumen_editado")
    if isinstance(res_edit, dict) and res_edit.get("ruta"):
        ruta_md = Path(str(res_edit["ruta"]))
        if ruta_md.exists():
            respaldo = ruta_disponible(_dir_respaldo_deshacer(raiz), ruta_md.name)
            shutil.copy2(str(ruta_md), str(respaldo))
        ruta_md.parent.mkdir(parents=True, exist_ok=True)
        ruta_md.write_text(str(res_edit.get("contenido_anterior", "")), encoding="utf-8")
        detalles_deshacer.append(f"Resumen restaurado: {ruta_md.name}.")

    # 4. Revertir creación de resumen nuevo (mover a respaldo, nunca borrar)
    res_creado = snap.get("resumen_creado")
    if isinstance(res_creado, dict) and res_creado.get("ruta"):
        ruta_md = Path(str(res_creado["ruta"]))
        if ruta_md.exists():
            mover_sin_sobrescribir(ruta_md, _dir_respaldo_deshacer(raiz))
            detalles_deshacer.append(f"Resumen generado resguardado en respaldo: {ruta_md.name}.")

    # 5. Revertir movimientos de archivos (en orden inverso)
    movimientos = snap.get("movimientos") or []
    for mov in reversed(movimientos):
        origen = Path(str(mov["origen"]))
        destino = Path(str(mov["destino"]))
        if destino.exists() and destino.is_file():
            restaurado = _mover_restaurando_ruta(destino, origen)
            detalles_deshacer.append(
                f"Archivo devuelto: {_ruta_relativa(destino, raiz)} → {_ruta_relativa(restaurado, raiz)}."
            )

    accion["estado"] = "deshecha"
    accion["reversible"] = False
    accion["deshecha_en"] = _ahora_iso()
    accion["resumen_deshacer"] = " ".join(detalles_deshacer) or "Estado restaurado."
    actualizar_accion_en_almacen(raiz, accion)

    registrar_traza(
        raiz,
        {
            "origen": "deshacer",
            "archivo": str(snap.get("archivo") or accion.get("titulo") or "accion"),
            "estado": "ok",
            "categoria": "deshacer",
            "mensaje": accion["resumen_deshacer"],
            "pasos": [
                {
                    "agente": "sistema_deshacer",
                    "titulo": "Deshacer acción",
                    "estado": "ok",
                    "modelo": "local",
                    "origen_decision": "usuario",
                    "confianza": 1.0,
                    "razon": f"Se revirtió '{accion.get('titulo')}'.",
                    "detalle": accion["resumen_deshacer"],
                }
            ],
            "entradas_usadas": accion.get("entradas_usadas", []),
        },
    )
    return accion


def deshacer_ultima_accion(raiz: Path, ruta_excel: Path) -> dict[str, Any]:
    for a in _cargar_acciones(raiz):
        if a.get("estado") == "aprobada" and a.get("reversible"):
            return deshacer_accion(raiz, ruta_excel, a["id"])
    raise ValueError("No hay acciones recientes para deshacer.")
