"""Servicio de asistente conversacional de IA con trazabilidad y acciones previsualizables.

Coordina el contexto del workspace (entrada, gastos, resúmenes, revisión y trazas),
consulta a `ClienteIA` (Regla de oro #3) y materializa propuestas de edición/acción
como borradores previsualizables que requieren aprobación explícita del usuario.
"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable

from src.core.modelos import Factura, PreguntaRespuesta, Resumen
from src.core.validaciones import validar_factura, validar_resumen
from src.servicios.almacen import leer_facturas_excel
from src.servicios.ia import ClienteIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.lector_pdf import leer_vista_previa
from src.servicios.trazabilidad import (
    crear_accion_propuesta,
    extraer_entrada_usada,
    formatear_resumen_markdown,
    info_ia_segura,
    listar_acciones,
    listar_trazas,
    obtener_traza_archivo,
    parsear_resumen_markdown,
    registrar_traza,
)

CATEGORIAS_PROCESADOS = ("facturas", "tickets", "documentos", "revisar")


def _listar_nombres(carpeta: Path, solo_ext: str | None = None) -> list[Path]:
    if not carpeta.exists():
        return []
    salida = []
    for p in sorted(carpeta.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file():
            continue
        if p.name.startswith(".") or p.name.startswith("~$") or p.name.lower().endswith(".tmp"):
            continue
        if solo_ext and p.suffix.lower() != solo_ext:
            continue
        salida.append(p)
    return salida


def _buscar_archivo_por_nombre(raiz: Path, nombre: str) -> Path | None:
    if not nombre:
        return None
    objetivo = Path(nombre).name.lower()
    carpetas = [
        raiz / "entrada",
        raiz / "procesados" / "revisar",
        raiz / "procesados" / "facturas",
        raiz / "procesados" / "tickets",
        raiz / "procesados" / "documentos",
        raiz / "salida" / "resumenes",
    ]
    for carpeta in carpetas:
        for p in _listar_nombres(carpeta):
            if p.name.lower() == objetivo:
                return p
    return None


def _recopilar_contexto(
    raiz: Path,
    ruta_excel: Path,
    mensaje: str,
    contexto_sel: dict[str, Any] | None,
    repositorio: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], Path | None]:
    """Recopila contexto estructurado del workspace y registra las entradas usadas."""
    entradas_usadas: list[dict[str, Any]] = []
    ruta_imagen_contexto: Path | None = None

    if repositorio is not None:
        entrada_meta = repositorio.listar_entrada()
        entrada_files = [raiz / "entrada" / e["nombre"] for e in entrada_meta if (raiz / "entrada" / e["nombre"]).is_file()]
        revisar_lista = repositorio.listar_revisar()
        resumenes_lista = repositorio.listar_resumenes()
        gastos = repositorio.listar_gastos()
        revisar_files = [repositorio.asegurar_archivo_local("revisar", r["nombre"]) for r in revisar_lista]
        resumen_files = [raiz / "salida" / "resumenes" / r["nombre"] for r in resumenes_lista]
    else:
        entrada_files = _listar_nombres(raiz / "entrada")
        revisar_files = _listar_nombres(raiz / "procesados" / "revisar")
        resumen_files = _listar_nombres(raiz / "salida" / "resumenes", solo_ext=".md")
        gastos = leer_facturas_excel(ruta_excel)

    gastos_con_idx = [{**g, "indice": g.get("indice", idx)} for idx, g in enumerate(gastos)]

    revisar_info = []
    if repositorio is not None:
        for r in revisar_lista:
            traza_rev = r.get("traza") or repositorio.obtener_traza_archivo(r["nombre"])
            revisar_info.append(
                {
                    "nombre": r["nombre"],
                    "tamano": r.get("tam", 0),
                    "motivo_traza": r.get("motivo") or (traza_rev.get("mensaje") if traza_rev else ""),
                    "factura_parcial": r.get("datos_sugeridos") or (traza_rev.get("factura_extraida") if traza_rev else None),
                }
            )
    else:
        for p in revisar_files:
            traza_rev = obtener_traza_archivo(raiz, p.name)
            revisar_info.append(
                {
                    "nombre": p.name,
                    "tamano": p.stat().st_size,
                    "motivo_traza": traza_rev.get("mensaje") if traza_rev else "",
                    "factura_parcial": traza_rev.get("factura_extraida") if traza_rev else None,
                }
            )

    resumenes_meta = []
    if repositorio is not None:
        for r in resumenes_lista:
            resumenes_meta.append({"nombre": r["nombre"], "tamano": r.get("tam", 0)})
    else:
        for p in resumen_files:
            resumenes_meta.append({"nombre": p.name, "tamano": p.stat().st_size})

    # Entradas específicas por selección o mención en el mensaje
    archivos_objetivo: list[Path] = []
    sel = contexto_sel or {}
    sel_tipo = str(sel.get("tipo", "")).strip()
    sel_nombre = str(sel.get("nombre", "")).strip()
    sel_indice = sel.get("indice")

    if sel_tipo == "gasto" and sel_indice is not None:
        try:
            idx_int = int(sel_indice)
            if 0 <= idx_int < len(gastos_con_idx):
                g_sel = gastos_con_idx[idx_int]
                entradas_usadas.append(
                    {
                        "tipo": "gasto",
                        "nombre": f"gastos.xlsx #{idx_int + 1} · {g_sel.get('proveedor')}",
                        "ruta": "salida/gastos.xlsx",
                        "indice": idx_int,
                        "extracto": (
                            f"Fecha: {g_sel.get('fecha')} | Proveedor: {g_sel.get('proveedor')} | "
                            f"Subtotal: {g_sel.get('subtotal')} | Impuestos: {g_sel.get('impuestos')} | "
                            f"Total: {g_sel.get('total')} | Archivo: {g_sel.get('archivo_origen')}"
                        ),
                    }
                )
                if g_sel.get("archivo_origen"):
                    encontrado = _buscar_archivo_por_nombre(raiz, str(g_sel["archivo_origen"]))
                    if encontrado is None and repositorio is not None:
                        ubic_g = "tickets" if g_sel.get("categoria") == "tickets" else "facturas"
                        cand = repositorio.asegurar_archivo_local(ubic_g, str(g_sel["archivo_origen"]))
                        if cand.is_file():
                            encontrado = cand
                    if encontrado:
                        archivos_objetivo.append(encontrado)
        except (TypeError, ValueError):
            pass

    if sel_tipo == "resumen" and sel_nombre:
        ruta_res = raiz / "salida" / "resumenes" / Path(sel_nombre).name
        if ruta_res.exists():
            archivos_objetivo.append(ruta_res)

    if sel_tipo in ("entrada", "revisar") and sel_nombre:
        sub = raiz / "entrada" if sel_tipo == "entrada" else raiz / "procesados" / "revisar"
        ruta_item = sub / Path(sel_nombre).name
        if ruta_item.exists():
            archivos_objetivo.append(ruta_item)

    # También detectar archivos mencionados en el mensaje del usuario
    msg_lower = mensaje.lower()
    for p in [*entrada_files, *revisar_files, *resumen_files]:
        if p.name.lower() in msg_lower and p not in archivos_objetivo:
            archivos_objetivo.append(p)

    # Si no se seleccionó ninguno pero hay gastos en consulta general, registrar referencia a gastos.xlsx
    if gastos_con_idx and (
        sel_tipo == "gasto"
        or any(k in msg_lower for k in ("gasto", "factura", "ticket", "total", "iva", "proveedor", "monto"))
    ):
        if not any(e.get("ruta") == "salida/gastos.xlsx" for e in entradas_usadas):
            entradas_usadas.append(
                {
                    "tipo": "tabla_gastos",
                    "nombre": f"gastos.xlsx ({len(gastos_con_idx)} registros)",
                    "ruta": "salida/gastos.xlsx",
                    "extracto": f"Contiene {len(gastos_con_idx)} comprobantes registrados.",
                }
            )

    extractos_archivos: list[dict[str, Any]] = []
    for p in archivos_objetivo[:3]:
        info = extraer_entrada_usada(p, raiz=raiz, max_chars=2500, incluir_imagen=False)
        entradas_usadas.append(info)
        extractos_archivos.append(
            {
                "nombre": info["nombre"],
                "ruta": info["ruta"],
                "metodo_lectura": info["metodo_lectura"],
                "extracto": info["extracto"],
            }
        )
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and ruta_imagen_contexto is None:
            ruta_imagen_contexto = p

    if not entradas_usadas:
        entradas_usadas.append(
            {
                "tipo": "estado_oficina",
                "nombre": "Resumen del workspace",
                "ruta": "salida/",
                "extracto": (
                    f"entrada/: {len(entrada_files)}, gastos: {len(gastos_con_idx)}, "
                    f"resumenes: {len(resumen_files)}, revisar/: {len(revisar_files)}"
                ),
            }
        )

    acciones_pend_src = (
        repositorio.listar_acciones(estado="pendiente", limite=10)
        if repositorio is not None
        else listar_acciones(raiz, estado="pendiente", limite=10)
    )
    trazas_rec_src = (
        repositorio.listar_trazas(limite=8)
        if repositorio is not None
        else listar_trazas(raiz, limite=8)
    )
    contexto_prompt = {
        "entrada": [{"nombre": p.name, "tamano": p.stat().st_size} for p in entrada_files],
        "gastos": gastos_con_idx[-25:],
        "resumenes": resumenes_meta,
        "revisar": revisar_info,
        "archivos_inspeccionados": extractos_archivos,
        "acciones_pendientes": [
            {"id": a["id"], "tipo": a["tipo"], "titulo": a["titulo"]}
            for a in acciones_pend_src
        ],
        "trazas_recientes": [
            {"archivo": t.get("archivo"), "estado": t.get("estado"), "mensaje": t.get("mensaje")}
            for t in trazas_rec_src
        ],
        "seleccion_actual": contexto_sel,
    }
    return contexto_prompt, entradas_usadas, ruta_imagen_contexto


def _construir_prompt_asistente(
    mensaje: str,
    contexto_prompt: dict[str, Any],
    historial: list[dict[str, str]] | None,
) -> str:
    hist_txt = ""
    if historial:
        ultimos = historial[-6:]
        hist_txt = "\n".join(
            f"- {t.get('rol', 'usuario')}: {str(t.get('texto', ''))[:500]}"
            for t in ultimos
        )

    return (
        "Eres el Asistente de Oficina Automática. Ayudas al usuario a entender, revisar y editar "
        "facturas/tickets, resúmenes, archivos en entrada/ y elementos en revisión humana.\n"
        "REGLAS IMPORTANTES:\n"
        "1. Responde siempre en español claro y conciso, citando exactamente los datos reales del contexto.\n"
        "2. Nunca inventes archivos, montos ni resultados que no estén en el contexto.\n"
        "3. Si el usuario pide modificar un gasto, editar un resumen, aprobar un archivo en revisar/, "
        "reclasificar un archivo o previsualizar uno de entrada/, propón acciones estructuradas en "
        "`acciones_propuestas` para que el usuario las previsualice y apruebe (nunca se aplican sin aprobación).\n"
        "4. Esquema de `acciones_propuestas` permitidas:\n"
        '   - tipo "actualizar_gasto": {"indice": int, "fecha": "YYYY-MM-DD", "proveedor": str, "subtotal": float, "impuestos": float, "total": float, "categoria": "facturas"|"tickets"}\n'
        '   - tipo "actualizar_resumen": {"nombre": "archivo_resumen.md", "titulo": str, "lineas": [str, ...], "preguntas": [{"pregunta": str, "respuesta": str}, ...]}\n'
        '   - tipo "aprobar_revision": {"nombre": "archivo_en_revisar", "fecha": "YYYY-MM-DD", "proveedor": str, "subtotal": float, "impuestos": float, "total": float, "categoria": "facturas"|"tickets"}\n'
        '   - tipo "reclasificar_archivo": {"ubicacion_actual": "revisar"|"facturas"|"tickets"|"documentos", "nombre": str, "categoria_destino": "facturas"|"tickets"|"documentos"|"revisar"}\n'
        '   - tipo "previsualizar_entrada": {"nombre": "archivo_en_entrada"}\n\n'
        "Devuelve EXCLUSIVAMENTE un objeto JSON válido con esta forma:\n"
        "{\n"
        '  "respuesta": "Texto claro para el usuario",\n'
        '  "razonamiento": "Pasos breves de trazabilidad del agente",\n'
        '  "acciones_propuestas": [ {"tipo": "...", "titulo": "...", "descripcion": "...", "datos": {...}} ],\n'
        '  "resultado_enfocado": {"vista": "gastos|resumenes|revisar|entrada", "indice": null, "nombre": null}\n'
        "}\n\n"
        f"CONTEXTO ACTUAL DE LA OFICINA (JSON):\n{contexto_prompt}\n\n"
        + (f"HISTORIAL RECIENTE:\n{hist_txt}\n\n" if hist_txt else "")
        + f"MENSAJE DEL USUARIO:\n{mensaje}"
    )


def _materializar_propuesta(
    prop: dict[str, Any],
    raiz: Path,
    ruta_excel: Path,
    entradas_usadas: list[dict[str, Any]],
    traza_id: str,
    previsualizar_entrada_fn: Callable[[Path], dict[str, Any]] | None = None,
    repositorio: Any = None,
) -> dict[str, Any] | None:
    """Valida una acción propuesta por la IA y genera su diff de previsualización."""
    if not isinstance(prop, dict):
        return None
    tipo = str(prop.get("tipo", "")).strip()
    datos = prop.get("datos") if isinstance(prop.get("datos"), dict) else {}
    titulo = str(prop.get("titulo") or f"Acción: {tipo}").strip()
    descripcion = str(prop.get("descripcion") or "").strip()

    def _crear_propuesta(**kwargs: Any) -> dict[str, Any]:
        if repositorio is not None:
            return repositorio.crear_accion_propuesta(**kwargs)
        return crear_accion_propuesta(raiz=raiz, **kwargs)

    if tipo == "actualizar_gasto":
        gastos = repositorio.listar_gastos() if repositorio is not None else leer_facturas_excel(ruta_excel)
        try:
            indice = int(datos.get("indice"))
        except (TypeError, ValueError):
            return None
        if indice < 0 or indice >= len(gastos):
            return None
        actual = gastos[indice]
        try:
            factura = Factura(
                fecha=str(datos.get("fecha", actual.get("fecha", ""))).strip(),
                proveedor=str(datos.get("proveedor", actual.get("proveedor", ""))).strip(),
                subtotal=float(datos.get("subtotal", actual.get("subtotal", 0))),
                impuestos=float(datos.get("impuestos", actual.get("impuestos", 0))),
                total=float(datos.get("total", actual.get("total", 0))),
                archivo_origen=str(actual.get("archivo_origen", "")),
                categoria=str(datos.get("categoria", actual.get("categoria", "facturas")) or "facturas"),
            )
        except (TypeError, ValueError):
            return None
        valida, motivo = validar_factura(factura)
        cambios = []
        for campo in ("fecha", "proveedor", "subtotal", "impuestos", "total", "categoria"):
            antes_v = actual.get(campo)
            despues_v = getattr(factura, campo)
            if str(antes_v) != str(despues_v):
                cambios.append({"campo": campo, "antes": str(antes_v), "despues": str(despues_v)})
        return _crear_propuesta(
            tipo="actualizar_gasto",
            titulo=titulo,
            descripcion=descripcion or f"Editar fila #{indice + 1} de gastos.xlsx",
            payload={
                "indice": indice,
                "fecha": factura.fecha,
                "proveedor": factura.proveedor,
                "subtotal": factura.subtotal,
                "impuestos": factura.impuestos,
                "total": factura.total,
                "categoria": factura.categoria,
            },
            previsualizacion={
                "resumen_cambio": f"Actualizar gasto #{indice + 1} ({factura.proveedor})",
                "cambios": cambios,
                "archivos_afectados": [{"accion": "editar", "ruta": "salida/gastos.xlsx"}],
                "validacion": {"valida": valida, "mensaje": motivo},
            },
            entradas_usadas=entradas_usadas,
            traza_id=traza_id,
            origen="asistente",
        )

    if tipo == "actualizar_resumen":
        nombre = Path(str(datos.get("nombre", "")).strip()).name
        ruta_md = raiz / "salida" / "resumenes" / nombre
        if not nombre or not ruta_md.exists():
            return None
        actual_md = ruta_md.read_text(encoding="utf-8")
        actual_parsed = parsear_resumen_markdown(actual_md, nombre)
        titulo_nuevo = str(datos.get("titulo") or actual_parsed["titulo"]).strip()
        lineas_nuevas = datos.get("lineas")
        if not isinstance(lineas_nuevas, list) or not lineas_nuevas:
            lineas_nuevas = actual_parsed["lineas"]
        preguntas_nuevas = datos.get("preguntas")
        if not isinstance(preguntas_nuevas, list) or not preguntas_nuevas:
            preguntas_nuevas = actual_parsed["preguntas"]

        nuevo_md = formatear_resumen_markdown(
            titulo=titulo_nuevo,
            archivo_origen=actual_parsed["archivo_origen"],
            lineas=[str(x) for x in lineas_nuevas],
            preguntas=preguntas_nuevas,
        )
        res_obj = Resumen(
            titulo=titulo_nuevo,
            resumen="\n".join(str(x).strip() for x in lineas_nuevas if str(x).strip()),
            preguntas=[
                PreguntaRespuesta(
                    pregunta=str(p.get("pregunta", "")).strip(),
                    respuesta=str(p.get("respuesta", "")).strip(),
                )
                for p in preguntas_nuevas
                if isinstance(p, dict)
            ],
            archivo_origen=actual_parsed["archivo_origen"],
        )
        valido, motivo = validar_resumen(res_obj, preguntas_esperadas=max(1, len(res_obj.preguntas)))
        return _crear_propuesta(
            tipo="actualizar_resumen",
            titulo=titulo,
            descripcion=descripcion or f"Editar resumen {nombre}",
            payload={
                "nombre": nombre,
                "titulo": titulo_nuevo,
                "lineas": [str(x) for x in lineas_nuevas],
                "preguntas": preguntas_nuevas,
                "contenido": nuevo_md,
            },
            previsualizacion={
                "resumen_cambio": f"Actualizar {nombre}",
                "cambios": [
                    {"campo": "titulo", "antes": actual_parsed["titulo"], "despues": titulo_nuevo},
                    {
                        "campo": "lineas",
                        "antes": f"{len(actual_parsed['lineas'])} líneas",
                        "despues": f"{len(lineas_nuevas)} líneas",
                    },
                ],
                "archivos_afectados": [{"accion": "editar", "ruta": f"salida/resumenes/{nombre}"}],
                "validacion": {"valida": valido, "mensaje": motivo},
            },
            entradas_usadas=entradas_usadas,
            traza_id=traza_id,
            origen="asistente",
        )

    if tipo == "aprobar_revision":
        nombre = Path(str(datos.get("nombre", "")).strip()).name
        ruta_rev = raiz / "procesados" / "revisar" / nombre
        if not nombre or not ruta_rev.exists():
            return None
        categoria = str(datos.get("categoria", "facturas") or "facturas")
        if categoria not in ("facturas", "tickets"):
            categoria = "facturas"
        try:
            factura = Factura(
                fecha=str(datos.get("fecha", "")).strip(),
                proveedor=str(datos.get("proveedor", "")).strip(),
                subtotal=float(datos.get("subtotal", 0)),
                impuestos=float(datos.get("impuestos", 0)),
                total=float(datos.get("total", 0)),
                archivo_origen=nombre,
                categoria=categoria,
            )
        except (TypeError, ValueError):
            return None
        valida, motivo = validar_factura(factura)
        return _crear_propuesta(
            tipo="aprobar_revision",
            titulo=titulo,
            descripcion=descripcion or f"Registrar {nombre} en gastos.xlsx y mover a {categoria}/",
            payload={
                "nombre": nombre,
                "fecha": factura.fecha,
                "proveedor": factura.proveedor,
                "subtotal": factura.subtotal,
                "impuestos": factura.impuestos,
                "total": factura.total,
                "categoria": categoria,
            },
            previsualizacion={
                "resumen_cambio": f"Aprobar {nombre} -> {categoria}/ y registrar en gastos.xlsx",
                "cambios": [
                    {"campo": "ubicacion", "antes": f"procesados/revisar/{nombre}", "despues": f"procesados/{categoria}/{nombre}"},
                    {"campo": "proveedor", "antes": "-", "despues": factura.proveedor},
                    {"campo": "total", "antes": "-", "despues": f"{factura.total:.2f}"},
                ],
                "archivos_afectados": [
                    {"accion": "mover", "origen": f"procesados/revisar/{nombre}", "destino": f"procesados/{categoria}/{nombre}"},
                    {"accion": "insertar", "ruta": "salida/gastos.xlsx"},
                ],
                "validacion": {"valida": valida, "mensaje": motivo},
            },
            entradas_usadas=entradas_usadas,
            traza_id=traza_id,
            origen="asistente",
        )

    if tipo == "reclasificar_archivo":
        nombre = Path(str(datos.get("nombre", "")).strip()).name
        origen_cat = str(datos.get("ubicacion_actual", "revisar") or "revisar")
        destino_cat = str(datos.get("categoria_destino", "facturas") or "facturas")
        if origen_cat not in CATEGORIAS_PROCESADOS or destino_cat not in CATEGORIAS_PROCESADOS:
            return None
        ruta_act = raiz / "procesados" / origen_cat / nombre
        if not nombre or not ruta_act.exists():
            return None
        return _crear_propuesta(
            tipo="reclasificar_archivo",
            titulo=titulo,
            descripcion=descripcion or f"Mover {nombre} de {origen_cat}/ a {destino_cat}/",
            payload={
                "nombre": nombre,
                "ubicacion_actual": origen_cat,
                "categoria_destino": destino_cat,
            },
            previsualizacion={
                "resumen_cambio": f"Mover procesados/{origen_cat}/{nombre} -> procesados/{destino_cat}/{nombre}",
                "cambios": [
                    {
                        "campo": "carpeta",
                        "antes": f"procesados/{origen_cat}/",
                        "despues": f"procesados/{destino_cat}/",
                    }
                ],
                "archivos_afectados": [
                    {
                        "accion": "mover",
                        "origen": f"procesados/{origen_cat}/{nombre}",
                        "destino": f"procesados/{destino_cat}/{nombre}",
                    }
                ],
                "validacion": {"valida": True, "mensaje": "Movimiento seguro sin sobrescribir."},
            },
            entradas_usadas=entradas_usadas,
            traza_id=traza_id,
            origen="asistente",
        )

    if tipo == "previsualizar_entrada" and previsualizar_entrada_fn is not None:
        nombre = Path(str(datos.get("nombre", "")).strip()).name
        ruta_ent = raiz / "entrada" / nombre
        if not nombre or not ruta_ent.exists():
            return None
        prev = previsualizar_entrada_fn(ruta_ent)
        prop_datos = prev.get("datos_propuestos", {})
        return _crear_propuesta(
            tipo="procesar_archivo",
            titulo=titulo or f"Procesar {nombre}",
            descripcion=descripcion or prev.get("mensaje", ""),
            payload={"nombre": nombre, "datos": prop_datos},
            previsualizacion={
                "resumen_cambio": f"entrada/{nombre} -> {prev.get('destino_propuesto')}",
                "cambios": [
                    {"campo": k, "antes": "-", "despues": str(v)}
                    for k, v in prop_datos.items()
                    if k not in ("lineas", "preguntas")
                ],
                "archivos_afectados": [
                    {"accion": "mover", "origen": f"entrada/{nombre}", "destino": prev.get("destino_propuesto", "")}
                ],
                "validacion": prev.get("validacion", {"valida": True, "mensaje": ""}),
            },
            entradas_usadas=entradas_usadas,
            traza_id=traza_id,
            origen="asistente",
        )

    return None


def conversar_asistente(
    mensaje: str,
    raiz: Path,
    ruta_excel: Path,
    ia: ClienteIA,
    historial: list[dict[str, str]] | None = None,
    contexto_sel: dict[str, Any] | None = None,
    previsualizar_entrada_fn: Callable[[Path], dict[str, Any]] | None = None,
    repositorio: Any = None,
) -> dict[str, Any]:
    """Ejecuta un turno conversacional del asistente IA con trazabilidad y acciones propuestas."""
    t0 = time.monotonic()
    contexto_prompt, entradas_usadas, ruta_img = _recopilar_contexto(
        raiz=raiz,
        ruta_excel=ruta_excel,
        mensaje=mensaje,
        contexto_sel=contexto_sel,
        repositorio=repositorio,
    )
    prompt = _construir_prompt_asistente(mensaje, contexto_prompt, historial)
    ia_info = info_ia_segura(ia)
    sistema = (
        "Eres un asistente administrativo inteligente para Oficina Automática. "
        "Siempre explicas tus fuentes y propones cambios editables antes de aplicarlos."
    )

    respuesta_txt = ""
    razonamiento = ""
    acciones_raw: list[dict[str, Any]] = []
    resultado_enfocado: dict[str, Any] | None = None
    estado_traza = "ok"

    try:
        if ruta_img is not None:
            with leer_vista_previa(ruta_img) as vista:
                img_para_ia = vista.rutas_imagenes[0] if vista.rutas_imagenes else None
                raw = ia.extraer_json(prompt=prompt, ruta_imagen=img_para_ia, sistema=sistema)
        else:
            raw = ia.extraer_json(prompt=prompt, sistema=sistema)

        if isinstance(raw, dict):
            respuesta_txt = str(raw.get("respuesta") or raw.get("mensaje") or "").strip()
            razonamiento = str(raw.get("razonamiento") or "").strip()
            if isinstance(raw.get("acciones_propuestas"), list):
                acciones_raw = raw["acciones_propuestas"]
            if isinstance(raw.get("resultado_enfocado"), dict):
                resultado_enfocado = raw["resultado_enfocado"]
        if not respuesta_txt:
            respuesta_txt = str(raw)
    except (ErrorServicioIA, LimiteGastoExcedidoError) as exc:
        err_msg = str(exc)
        # Si el modelo devolvió texto libre en vez de JSON, intentar extraer texto legible
        if "JSON" in err_msg or "json" in err_msg:
            try:
                respuesta_txt = ia.generar_texto(prompt=prompt, sistema=sistema).strip()
                razonamiento = "Respuesta textual directa del modelo (sin acciones JSON)."
            except Exception as exc2:
                estado_traza = "error"
                respuesta_txt = (
                    f"No se pudo completar la consulta con el proveedor de IA ({exc2}). "
                    "Puedes seguir editando resultados o previsualizando acciones manualmente."
                )
                razonamiento = str(exc2)
        else:
            estado_traza = "error"
            respuesta_txt = (
                f"No se pudo conectar con la IA configurada ({err_msg}). "
                f"Se inspeccionaron {len(entradas_usadas)} entrada(s) locales; puedes editar directamente en el panel derecho."
            )
            razonamiento = err_msg

    duracion_ms = int((time.monotonic() - t0) * 1000)

    traza_datos = {
        "origen": "asistente",
        "archivo": (contexto_sel or {}).get("nombre") or "consulta",
        "estado": estado_traza,
        "categoria": "asistente",
        "mensaje": respuesta_txt[:180],
        "duracion_ms": duracion_ms,
        "proveedor_ia": ia_info["proveedor"],
        "pasos": [
            {
                "agente": "recolector_contexto",
                "titulo": "1 · Lectura de entradas",
                "estado": "ok",
                "modelo": "local",
                "origen_decision": "reglas",
                "confianza": 1.0,
                "razon": f"{len(entradas_usadas)} entrada(s) consultadas.",
                "detalle": ", ".join(e.get("nombre", "") for e in entradas_usadas[:4]),
            },
            {
                "agente": "asistente_ia",
                "titulo": "2 · Razonamiento IA",
                "estado": estado_traza,
                "modelo": ia_info["modelo_vision"] if ruta_img else ia_info["modelo_texto"],
                "origen_decision": "ia",
                "confianza": None,
                "razon": razonamiento or "Análisis contextual de consulta y resultados.",
                "detalle": f"{duracion_ms} ms",
            },
        ],
        "entradas_usadas": entradas_usadas,
    }
    traza = repositorio.registrar_traza(traza_datos) if repositorio is not None else registrar_traza(raiz, traza_datos)

    acciones_propuestas: list[dict[str, Any]] = []
    for prop in acciones_raw:
        mat = _materializar_propuesta(
            prop=prop,
            raiz=raiz,
            ruta_excel=ruta_excel,
            entradas_usadas=entradas_usadas,
            traza_id=traza["id"],
            previsualizar_entrada_fn=previsualizar_entrada_fn,
            repositorio=repositorio,
        )
        if mat is not None:
            acciones_propuestas.append(mat)

    return {
        "respuesta": respuesta_txt,
        "razonamiento": razonamiento,
        "traza": traza,
        "entradas_usadas": entradas_usadas,
        "acciones_propuestas": acciones_propuestas,
        "resultado_enfocado": resultado_enfocado,
    }
