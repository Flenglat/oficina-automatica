"""Pantalla visual opcional en Streamlit para Oficina Automática (Fase 5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from src.pipeline import ConfiguracionOficina, _es_archivo_procesable, procesar_entrada
from src.servicios.almacen import leer_facturas_excel
from src.servicios.archivos import ruta_disponible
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
    if not dir_revisar.exists():
        return []
    return sorted(
        (p for p in dir_revisar.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )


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


def main() -> None:
    st.set_page_config(page_title="Oficina Automática", page_icon="🗂️", layout="wide")
    CONFIG.asegurar_directorios()

    st.title("🗂️ Oficina Automática")
    st.caption("Organizador de archivos · Lector de facturas · Generador de resúmenes")

    try:
        ia = crear_cliente_ia(env_path=RAIZ_PROYECTO / ".env")
    except Exception as exc:
        st.error(f"Error en la configuración del cliente de IA (`.env`): {exc}")
        return

    st.subheader("1. Cargar archivos a entrada/")
    subidos = st.file_uploader(
        "Arrastra facturas, tickets, apuntes o PDFs",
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

    col_run, _ = st.columns([1, 3])
    with col_run:
        ejecutar = st.button("▶️ Ejecutar Oficina Automática", type="primary")

    if ejecutar:
        try:
            with st.spinner("Procesando archivos con el pipeline..."):
                resultados = procesar_entrada(config=CONFIG, ia=ia)
        except Exception as exc:
            st.error(f"Error inesperado al ejecutar el pipeline: {exc}")
        else:
            if not resultados:
                st.info("No hay archivos pendientes en `entrada/`.")
            else:
                for item in resultados:
                    estado = item["estado"]
                    texto = f"**{item['archivo']}** ({item['categoria']}) — {item['mensaje']}"
                    if estado == "ok":
                        st.success(texto)
                    elif estado == "revisar":
                        st.warning(texto)
                    else:
                        st.error(texto)

    with st.sidebar:
        proveedor_ia, modelo_texto, modelo_vision = _resumen_config_ia(ia)
        st.header("Estado del sistema")
        st.write(f"**Proveedor IA:** `{proveedor_ia}`")
        st.write(f"**Modelo texto:** `{modelo_texto}`")
        st.write(f"**Modelo visión:** `{modelo_vision}`")
        st.divider()
        st.metric("En entrada/", _contar_archivos(CONFIG.dir_entrada))
        st.metric("Por revisar/", _contar_archivos(CONFIG.dir_revisar))
        st.metric("Resúmenes", _contar_archivos(CONFIG.dir_resumenes, solo_extension=".md"))

    tab_gastos, tab_resumenes, tab_revisar = st.tabs(
        ["📊 Gastos (Excel)", "📚 Resúmenes", "🔎 Revisión humana"]
    )

    with tab_gastos:
        df, total_acumulado, error_excel = _cargar_datos_gastos(CONFIG.ruta_excel)
        if error_excel:
            st.error(error_excel)
        elif df is None or df.empty:
            st.info("Aún no hay facturas registradas en `salida/gastos.xlsx`.")
        else:
            st.metric("Total acumulado", f"${total_acumulado:,.2f}")
            st.dataframe(df, width="stretch")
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
        archivos_md = _listar_resumenes_md(CONFIG.dir_resumenes)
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
                    st.markdown(_leer_texto_seguro(seleccionado))
                except OSError as exc:
                    st.error(f"No se pudo leer `{seleccionado.name}`: {exc}")

    with tab_revisar:
        pendientes = _listar_pendientes_revision(CONFIG.dir_revisar)
        if not pendientes:
            st.success("No hay archivos pendientes de revisión humana.")
        else:
            for ruta_rev in pendientes:
                try:
                    tamano = ruta_rev.stat().st_size
                except OSError:
                    tamano = 0
                st.write(f"• `{ruta_rev.name}` ({tamano} bytes)")


if __name__ == "__main__":
    main()
