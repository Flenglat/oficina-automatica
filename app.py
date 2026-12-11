"""Pantalla visual integrada en Streamlit para Oficina Automática."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from src.core.modelos import Factura
from src.core.validaciones import validar_factura
from src.pipeline import (
    ConfiguracionOficina,
    _es_archivo_procesable,
    procesar_archivo,
    procesar_entrada,
)
from src.servicios.almacen import (
    calcular_hash_archivo,
    guardar_factura_excel,
    leer_facturas_excel,
)
from src.servicios.archivos import mover_sin_sobrescribir, ruta_disponible
from src.servicios.ia import crear_cliente_ia

RAIZ_PROYECTO = Path(__file__).resolve().parent
CONFIG = ConfiguracionOficina(raiz=RAIZ_PROYECTO)


def _sanitizar_nombre_archivo(nombre: str) -> str:
    """Extrae el nombre base seguro y rechaza nombres ocultos, vacíos o temporales."""
    normalizado = str(nombre or "").replace("\\", "/").strip()
    limpio = Path(normalizado).name.strip()
    if (
        not limpio
        or limpio in (".", "..")
        or limpio.startswith(".")
        or limpio.startswith("~$")
        or limpio.endswith(".tmp")
    ):
        raise ValueError(f"Nombre de archivo no válido para procesamiento: {nombre!r}")
    return limpio


def _guardar_archivos_subidos(
    subidos: list[Any],
    dir_entrada: Path,
) -> tuple[list[Path], list[str]]:
    """Guarda archivos cargados en `dir_entrada` sin sobrescribir ni permitir path traversal."""
    dir_entrada.mkdir(parents=True, exist_ok=True)
    raiz_entrada = dir_entrada.resolve()
    guardados: list[Path] = []
    errores: list[str] = []

    for archivo in subidos:
        nombre_original = getattr(archivo, "name", "")
        try:
            nombre_seguro = _sanitizar_nombre_archivo(nombre_original)
            destino = ruta_disponible(dir_entrada, nombre_seguro)
            if destino.resolve().parent != raiz_entrada:
                raise ValueError(f"Ruta destino fuera de entrada/: {nombre_original!r}")
            contenido = bytes(archivo.getbuffer())
            destino.write_bytes(contenido)
            guardados.append(destino)
        except Exception as exc:
            errores.append(f"{nombre_original or '(sin nombre)'}: {exc}")

    return guardados, errores


def _contar_archivos(carpeta: Path, solo_extension: str | None = None) -> int:
    if not carpeta.exists():
        return 0
    ext_esperada = solo_extension.lower() if solo_extension else None
    return sum(
        1
        for p in carpeta.iterdir()
        if _es_archivo_procesable(p)
        and (ext_esperada is None or p.suffix.lower() == ext_esperada)
    )


def _listar_archivos_carpeta(carpeta: Path) -> list[Path]:
    if not carpeta.exists():
        return []
    return sorted(
        (p for p in carpeta.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )


def _cargar_datos_gastos(
    ruta_excel: Path,
) -> tuple[pd.DataFrame | None, float, str | None]:
    """Carga los registros de `gastos.xlsx` tolerando archivo faltante, corrupto o montos inválidos."""
    if not ruta_excel.exists():
        return None, 0.0, None
    try:
        registros = leer_facturas_excel(ruta_excel)
    except Exception as exc:
        return None, 0.0, f"No se pudo leer `{ruta_excel.name}`: {exc}"

    if not registros:
        return pd.DataFrame(), 0.0, None

    df = pd.DataFrame(registros)
    totales = (
        pd.to_numeric(df["total"], errors="coerce").fillna(0.0)
        if "total" in df.columns
        else pd.Series(dtype=float)
    )
    total_acumulado = float(totales.sum()) if not totales.empty else 0.0
    return df, total_acumulado, None


def _filtrar_gastos(df: pd.DataFrame, busqueda: str) -> pd.DataFrame:
    """Filtra el DataFrame de gastos por proveedor o archivo origen."""
    termino = busqueda.strip().lower()
    if not termino or df.empty:
        return df
    mascara = pd.Series(False, index=df.index)
    for col in ("proveedor", "archivo_origen", "fecha"):
        if col in df.columns:
            mascara = mascara | df[col].astype(str).str.lower().str.contains(
                termino, na=False, regex=False
            )
    return df[mascara]


def _listar_resumenes_md(dir_resumenes: Path) -> list[Path]:
    if not dir_resumenes.exists():
        return []
    return sorted(
        (
            p
            for p in dir_resumenes.iterdir()
            if _es_archivo_procesable(p) and p.suffix.lower() == ".md"
        ),
        key=lambda p: p.name.lower(),
    )


def _listar_pendientes_revision(dir_revisar: Path) -> list[Path]:
    return _listar_archivos_carpeta(dir_revisar)


def _leer_texto_seguro(ruta: Path) -> str:
    try:
        return ruta.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ruta.read_text(encoding="latin-1")


def _resumen_config_ia(ia: Any) -> tuple[str, str, str]:
    config_ia = getattr(ia, "config", None)
    if config_ia is None:
        return "desconocido", "n/a", "n/a"
    proveedor = str(getattr(config_ia, "proveedor", "ollama"))
    if proveedor == "ollama":
        modelo_texto = str(getattr(config_ia, "ollama_modelo", "n/a"))
        modelo_vision = str(getattr(config_ia, "ollama_modelo_vision", "n/a"))
    else:
        modelo_texto = str(getattr(config_ia, "dashscope_modelo", "n/a"))
        modelo_vision = str(getattr(config_ia, "dashscope_modelo_vision", "n/a"))
    return proveedor, modelo_texto, modelo_vision


def _metricas_presupuesto_ia(ia: Any) -> dict[str, float | int]:
    config_ia = getattr(ia, "config", None)
    llamadas = int(getattr(ia, "llamadas_realizadas", 0) or 0)
    max_llamadas = int(getattr(config_ia, "max_llamadas", 100) or 100)
    gasto = float(getattr(ia, "gasto_estimado_usd", 0.0) or 0.0)
    limite = float(getattr(config_ia, "limite_gasto_usd", 1.0) or 1.0)
    return {
        "llamadas": llamadas,
        "max_llamadas": max(1, max_llamadas),
        "gasto_usd": gasto,
        "limite_usd": max(0.01, limite),
    }


def _registrar_factura_corregida(
    ruta_revision: Path,
    fecha: str,
    proveedor: str,
    subtotal: float,
    impuestos: float,
    total: float,
    config: ConfiguracionOficina,
    categoria_destino: str = "facturas",
) -> tuple[bool, str]:
    """Valida una corrección manual desde `revisar/`, la guarda en Excel y mueve el archivo sin borrarlo."""
    factura = Factura(
        fecha=fecha.strip(),
        proveedor=proveedor.strip(),
        subtotal=round(float(subtotal), 2),
        impuestos=round(float(impuestos), 2),
        total=round(float(total), 2),
        archivo_origen=ruta_revision.name,
    )
    es_valida, motivo = validar_factura(factura)
    if not es_valida:
        return False, f"La corrección aún no es válida: {motivo}"

    if not ruta_revision.exists():
        return False, f"No se encontró el archivo en revisión: `{ruta_revision.name}`."

    try:
        hash_archivo = calcular_hash_archivo(ruta_revision)
        _, msg_excel = guardar_factura_excel(
            factura, config.ruta_excel, hash_archivo=hash_archivo
        )
        carpeta_dest = (
            config.dir_procesados / "tickets"
            if categoria_destino == "tickets"
            else config.dir_procesados / "facturas"
        )
        destino = mover_sin_sobrescribir(ruta_revision, carpeta_dest)
    except Exception as exc:
        return False, f"Error al registrar la factura corregida: {exc}"

    return True, f"{msg_excel} Archivo movido a `procesados/{carpeta_dest.name}/{destino.name}`."


def _reenviar_a_entrada(
    ruta_revision: Path,
    config: ConfiguracionOficina,
) -> tuple[bool, Path | None, str]:
    """Devuelve un archivo de `procesados/revisar/` a `entrada/` sin sobrescribir nada."""
    if not ruta_revision.exists():
        return False, None, f"No se encontró `{ruta_revision.name}` en `revisar/`."
    try:
        destino = mover_sin_sobrescribir(ruta_revision, config.dir_entrada)
    except OSError as exc:
        return False, None, f"No se pudo mover a `entrada/`: {exc}"
    return True, destino, f"`{ruta_revision.name}` devuelto a `entrada/{destino.name}`."


def main() -> None:
    st.set_page_config(page_title="Oficina Automática", page_icon="🗂️", layout="wide")
    CONFIG.asegurar_directorios()

    st.title("🗂️ Oficina Automática")
    st.caption(
        "Panel integrado · Organizador de archivos · Lector de facturas · Generador de resúmenes"
    )

    try:
        ia = crear_cliente_ia(env_path=RAIZ_PROYECTO / ".env")
    except Exception as exc:
        st.error(f"Error en la configuración del cliente de IA (`.env`): {exc}")
        return

    if aviso := st.session_state.pop("aviso_accion", None):
        tipo_aviso, texto_aviso = aviso
        if tipo_aviso == "ok":
            st.success(texto_aviso)
        elif tipo_aviso == "warn":
            st.warning(texto_aviso)
        else:
            st.error(texto_aviso)

    st.subheader("1. Bandeja de entrada y ejecución del pipeline")
    subidos = st.file_uploader(
        "Arrastra facturas, tickets, apuntes o PDFs (nunca se sobrescriben ni borran archivos)",
        accept_multiple_files=True,
    )
    if subidos and st.button("Guardar en entrada/"):
        guardados, errores = _guardar_archivos_subidos(subidos, CONFIG.dir_entrada)
        if guardados:
            st.session_state["mensaje_subida"] = (
                f"Se guardaron {len(guardados)} archivo(s) en entrada/."
            )
        if errores:
            st.session_state["errores_subida"] = errores
        if guardados:
            st.rerun()

    if mensaje_subida := st.session_state.pop("mensaje_subida", None):
        st.success(mensaje_subida)
    if errores_subida := st.session_state.pop("errores_subida", None):
        for err in errores_subida:
            st.warning(f"Archivo omitido ({err})")

    colas_entrada = _listar_archivos_carpeta(CONFIG.dir_entrada)
    if colas_entrada:
        with st.expander(
            f"📥 Cola actual en `entrada/` ({len(colas_entrada)} archivo(s) listos)",
            expanded=False,
        ):
            for arch in colas_entrada:
                try:
                    tam_kb = arch.stat().st_size / 1024.0
                except OSError:
                    tam_kb = 0.0
                st.write(f"• `{arch.name}` ({tam_kb:.1f} KB)")

    col_run, col_info = st.columns([1, 3])
    with col_run:
        ejecutar = st.button("▶️ Ejecutar Oficina Automática", type="primary")
    with col_info:
        st.caption(
            "Flujo: `entrada/` → `organizar_archivo` → `procesar_factura` / `generar_resumen` → `salida/` o `procesados/revisar/`"
        )

    if ejecutar:
        try:
            with st.spinner("Procesando archivos con el pipeline..."):
                resultados = procesar_entrada(config=CONFIG, ia=ia)
        except Exception as exc:
            st.error(f"Error inesperado al ejecutar el pipeline: {exc}")
        else:
            st.session_state["historial_ejecucion"] = resultados
            if not resultados:
                st.info("No hay archivos pendientes en `entrada/`.")
            else:
                for item in resultados:
                    estado = item["estado"]
                    org = item.get("organizacion")
                    datos_org = getattr(org, "datos", None)
                    conf_txt = ""
                    if isinstance(datos_org, dict) and datos_org.get("confianza") is not None:
                        try:
                            conf_txt = f" · confianza {float(datos_org['confianza']):.2f}"
                        except (TypeError, ValueError):
                            conf_txt = ""
                    texto = (
                        f"**{item['archivo']}** (`{item['categoria']}`{conf_txt}) — {item['mensaje']}"
                    )
                    if estado == "ok":
                        st.success(texto)
                    elif estado == "revisar":
                        st.warning(texto)
                    else:
                        st.error(texto)

    with st.sidebar:
        proveedor_ia, modelo_texto, modelo_vision = _resumen_config_ia(ia)
        presupuesto = _metricas_presupuesto_ia(ia)
        st.header("Estado del sistema")
        st.write(f"**Proveedor IA:** `{proveedor_ia}`")
        st.write(f"**Modelo texto:** `{modelo_texto}`")
        st.write(f"**Modelo visión:** `{modelo_vision}`")
        st.progress(
            min(1.0, float(presupuesto["llamadas"]) / float(presupuesto["max_llamadas"])),
            text=f"Llamadas IA: {presupuesto['llamadas']} / {presupuesto['max_llamadas']}",
        )
        st.caption(
            f"Presupuesto: ${float(presupuesto['gasto_usd']):.3f} / ${float(presupuesto['limite_usd']):.2f} USD"
        )
        st.divider()
        st.metric("En entrada/", _contar_archivos(CONFIG.dir_entrada))
        st.metric("Por revisar/", _contar_archivos(CONFIG.dir_revisar))
        st.metric("Resúmenes", _contar_archivos(CONFIG.dir_resumenes, solo_extension=".md"))
        st.divider()
        st.caption(
            "🛡️ Regla de seguridad: ningún archivo se borra; todo caso dudoso o descuadrado va a `procesados/revisar/`."
        )

    df_gastos, total_acumulado, error_excel = _cargar_datos_gastos(CONFIG.ruta_excel)
    archivos_md = _listar_resumenes_md(CONFIG.dir_resumenes)
    pendientes_rev = _listar_pendientes_revision(CONFIG.dir_revisar)

    tab_panel, tab_gastos, tab_resumenes, tab_revisar = st.tabs(
        [
            "🧭 Panel general",
            "📊 Gastos (Excel)",
            "📚 Resúmenes",
            f"🔎 Revisión humana ({len(pendientes_rev)})",
        ]
    )

    with tab_panel:
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Gasto registrado", f"${total_acumulado:,.2f}")
        k2.metric(
            "Facturas / Tickets",
            _contar_archivos(CONFIG.dir_procesados / "facturas")
            + _contar_archivos(CONFIG.dir_procesados / "tickets"),
        )
        k3.metric("Documentos resumidos", len(archivos_md))
        k4.metric("Pendientes de revisión", len(pendientes_rev))

        st.markdown(
            "#### Flujo conectado por `src/pipeline.py`\n"
            "1. **Organizador** (`organizar_archivo`): clasifica en `facturas`, `tickets`, `documentos` o `revisar` (umbral de confianza `0.60`).\n"
            "2. **Lector de facturas** (`procesar_factura`): extrae texto o visión Qwen-VL, valida `subtotal + impuestos = total` (±$0.01) y registra sin duplicados en `salida/gastos.xlsx`.\n"
            "3. **Generador de resúmenes** (`generar_resumen`): divide documentos largos y crea resumen de 10 líneas + 5 preguntas de estudio en `salida/resumenes/`."
        )

        historial = st.session_state.get("historial_ejecucion", [])
        if historial:
            st.markdown("#### Última corrida en esta sesión")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Archivo": r["archivo"],
                            "Categoría": r["categoria"],
                            "Estado": r["estado"],
                            "Detalle": r["mensaje"],
                        }
                        for r in historial
                    ]
                ),
                width="stretch",
            )

    with tab_gastos:
        if error_excel:
            st.error(error_excel)
        elif df_gastos is None or df_gastos.empty:
            st.info("Aún no hay facturas registradas en `salida/gastos.xlsx`.")
        else:
            impuestos_series = (
                pd.to_numeric(df_gastos["impuestos"], errors="coerce").fillna(0.0)
                if "impuestos" in df_gastos.columns
                else pd.Series(dtype=float)
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("Total acumulado", f"${total_acumulado:,.2f}")
            m2.metric("Impuestos acumulados", f"${float(impuestos_series.sum()):,.2f}")
            m3.metric("Comprobantes", len(df_gastos))

            busqueda = st.text_input(
                "Filtrar por proveedor, fecha o archivo origen",
                placeholder="Ej. Papelería, 2026-12, factura_...",
            )
            df_filtrado = _filtrar_gastos(df_gastos, busqueda)
            st.dataframe(df_filtrado, width="stretch")

            if CONFIG.ruta_excel.exists():
                try:
                    bytes_excel = CONFIG.ruta_excel.read_bytes()
                except OSError as exc:
                    st.warning(f"No se pudo preparar la descarga de `gastos.xlsx`: {exc}")
                else:
                    st.download_button(
                        "⬇️ Descargar gastos.xlsx",
                        data=bytes_excel,
                        file_name="gastos.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )

    with tab_resumenes:
        if not archivos_md:
            st.info("Aún no se han generado resúmenes en `salida/resumenes/`.")
        else:
            seleccionado = st.selectbox(
                "Selecciona un resumen",
                archivos_md,
                format_func=lambda p: p.name,
            )
            if seleccionado:
                try:
                    contenido_md = _leer_texto_seguro(seleccionado)
                except OSError as exc:
                    st.error(f"No se pudo leer `{seleccionado.name}`: {exc}")
                else:
                    st.download_button(
                        f"⬇️ Descargar {seleccionado.name}",
                        data=contenido_md.encode("utf-8"),
                        file_name=seleccionado.name,
                        mime="text/markdown",
                    )
                    st.markdown(contenido_md)

    with tab_revisar:
        if not pendientes_rev:
            st.success("No hay archivos pendientes de revisión humana.")
        else:
            st.caption(
                "Corrige montos descuadrados para registrarlos en `gastos.xlsx` o devuelve un archivo a `entrada/` para reintentar."
            )
            for idx, ruta_rev in enumerate(pendientes_rev):
                try:
                    tamano = ruta_rev.stat().st_size
                except OSError:
                    tamano = 0
                with st.expander(f"📄 `{ruta_rev.name}` ({tamano} bytes)", expanded=(idx == 0)):
                    c_reint, _ = st.columns([1, 2])
                    with c_reint:
                        if st.button(
                            "🔄 Devolver a entrada/ y reprocesar",
                            key=f"reproc_{idx}_{ruta_rev.name}",
                        ):
                            ok_mov, destino, msg_mov = _reenviar_a_entrada(ruta_rev, CONFIG)
                            if ok_mov and destino is not None:
                                res = procesar_archivo(destino, config=CONFIG, ia=ia)
                                tipo = "ok" if res["estado"] == "ok" else "warn"
                                st.session_state["aviso_accion"] = (
                                    tipo,
                                    f"**{res['archivo']}** → `{res['estado']}`: {res['mensaje']}",
                                )
                            else:
                                st.session_state["aviso_accion"] = ("err", msg_mov)
                            st.rerun()

                    with st.form(key=f"form_corr_{idx}_{ruta_rev.name}"):
                        st.markdown("**Registrar manualmente como factura o ticket corregido**")
                        f1, f2, f3 = st.columns([1, 2, 1])
                        fecha_in = f1.text_input("Fecha (AAAA-MM-DD)", value=date.today().isoformat())
                        prov_in = f2.text_input("Proveedor")
                        cat_in = f3.selectbox("Mover a", ["facturas", "tickets"])
                        n1, n2, n3 = st.columns(3)
                        sub_in = n1.number_input("Subtotal", min_value=0.0, step=1.0, format="%.2f")
                        imp_in = n2.number_input("Impuestos", min_value=0.0, step=1.0, format="%.2f")
                        tot_in = n3.number_input("Total", min_value=0.01, value=0.01, step=1.0, format="%.2f")
                        guardar_corr = st.form_submit_button("✅ Validar cuadre y guardar en gastos.xlsx")
                        if guardar_corr:
                            ok_reg, msg_reg = _registrar_factura_corregida(
                                ruta_revision=ruta_rev,
                                fecha=fecha_in,
                                proveedor=prov_in,
                                subtotal=sub_in,
                                impuestos=imp_in,
                                total=tot_in,
                                config=CONFIG,
                                categoria_destino=cat_in,
                            )
                            st.session_state["aviso_accion"] = (
                                "ok" if ok_reg else "warn",
                                msg_reg,
                            )
                            if ok_reg:
                                st.rerun()


if __name__ == "__main__":
    main()
