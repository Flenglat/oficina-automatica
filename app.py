"""Pantalla visual opcional en Streamlit para Oficina Automática (Fase 5)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from src.pipeline import ConfiguracionOficina, _es_archivo_procesable, procesar_entrada
from src.servicios.almacen import leer_facturas_excel
from src.servicios.archivos import ruta_disponible
from src.servicios.ia import crear_cliente_ia

RAIZ_PROYECTO = Path(__file__).resolve().parent
CONFIG = ConfiguracionOficina(raiz=RAIZ_PROYECTO)
CONFIG.asegurar_directorios()


def _contar_archivos(carpeta: Path) -> int:
    if not carpeta.exists():
        return 0
    return sum(1 for p in carpeta.iterdir() if _es_archivo_procesable(p))


def main() -> None:
    st.set_page_config(page_title="Oficina Automática", page_icon="🗂️", layout="wide")
    st.title("🗂️ Oficina Automática")
    st.caption("Organizador de archivos · Lector de facturas · Generador de resúmenes")

    ia = crear_cliente_ia(env_path=RAIZ_PROYECTO / ".env")

    with st.sidebar:
        st.header("Estado del sistema")
        st.write(f"**Proveedor IA:** `{ia.config.proveedor}`")
        st.write(f"**Modelo texto:** `{ia.config.ollama_modelo if ia.config.proveedor == 'ollama' else ia.config.dashscope_modelo}`")
        st.write(f"**Modelo visión:** `{ia.config.ollama_modelo_vision if ia.config.proveedor == 'ollama' else ia.config.dashscope_modelo_vision}`")
        st.divider()
        st.metric("En entrada/", _contar_archivos(CONFIG.dir_entrada))
        st.metric("Por revisar/", _contar_archivos(CONFIG.dir_revisar))
        st.metric("Resúmenes", _contar_archivos(CONFIG.dir_resumenes))

    st.subheader("1. Cargar archivos a entrada/")
    subidos = st.file_uploader(
        "Arrastra facturas, tickets, apuntes o PDFs",
        accept_multiple_files=True,
    )
    if subidos and st.button("Guardar en entrada/"):
        for archivo in subidos:
            destino = ruta_disponible(CONFIG.dir_entrada, archivo.name)
            destino.write_bytes(archivo.getbuffer())
        st.success(f"Se guardaron {len(subidos)} archivo(s) en entrada/.")
        st.rerun()

    col_run, _ = st.columns([1, 3])
    with col_run:
        ejecutar = st.button("▶️ Ejecutar Oficina Automática", type="primary")

    if ejecutar:
        with st.spinner("Procesando archivos con el pipeline..."):
            resultados = procesar_entrada(config=CONFIG, ia=ia)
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

    tab_gastos, tab_resumenes, tab_revisar = st.tabs(
        ["📊 Gastos (Excel)", "📚 Resúmenes", "🔎 Revisión humana"]
    )

    with tab_gastos:
        registros = leer_facturas_excel(CONFIG.ruta_excel)
        if not registros:
            st.info("Aún no hay facturas registradas en `salida/gastos.xlsx`.")
        else:
            df = pd.DataFrame(registros)
            total_acumulado = float(df["total"].fillna(0).sum())
            st.metric("Total acumulado", f"${total_acumulado:,.2f}")
            st.dataframe(df, use_container_width=True)
            st.download_button(
                "⬇️ Descargar gastos.xlsx",
                data=CONFIG.ruta_excel.read_bytes(),
                file_name="gastos.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

    with tab_resumenes:
        archivos_md = sorted(
            (p for p in CONFIG.dir_resumenes.iterdir() if p.is_file() and p.suffix == ".md"),
            key=lambda p: p.name.lower(),
        )
        if not archivos_md:
            st.info("Aún no se han generado resúmenes en `salida/resumenes/`.")
        else:
            seleccionado = st.selectbox(
                "Selecciona un resumen",
                archivos_md,
                format_func=lambda p: p.name,
            )
            if seleccionado:
                st.markdown(seleccionado.read_text(encoding="utf-8"))

    with tab_revisar:
        pendientes = sorted(
            (p for p in CONFIG.dir_revisar.iterdir() if _es_archivo_procesable(p)),
            key=lambda p: p.name.lower(),
        )
        if not pendientes:
            st.success("No hay archivos pendientes de revisión humana.")
        else:
            for ruta_rev in pendientes:
                st.write(f"• `{ruta_rev.name}` ({ruta_rev.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
