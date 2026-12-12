"""Servicio de persistencia en Excel (`salida/gastos.xlsx`) con control de duplicados."""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from src.core.modelos import Factura

_EXCEL_LOCK = threading.RLock()

ENCABEZADOS_GASTOS = [
    "Fecha",
    "Proveedor",
    "Subtotal",
    "Impuestos",
    "Total",
    "Archivo Origen",
    "Hash",
    "Registrado En",
    "Categoria",
]


def calcular_hash_archivo(ruta_archivo: Path) -> str:
    """Calcula el hash SHA-256 de un archivo para detectar duplicados exactos."""
    sha256 = hashlib.sha256()
    with ruta_archivo.open("rb") as fh:
        for bloque in iter(lambda: fh.read(65536), b""):
            sha256.update(bloque)
    return sha256.hexdigest()


def _asegurar_libro(ruta_excel: Path) -> Workbook:
    if ruta_excel.exists():
        return load_workbook(ruta_excel)

    ruta_excel.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Gastos"
    ws.append(ENCABEZADOS_GASTOS)

    fuente_encabezado = Font(bold=True)
    anchos = [14, 30, 14, 14, 14, 28, 20, 22, 16]
    for idx, ancho in enumerate(anchos, start=1):
        celda = ws.cell(row=1, column=idx)
        celda.font = fuente_encabezado
        col_letra = celda.column_letter
        ws.column_dimensions[col_letra].width = ancho

    return wb


def _es_duplicado(ws: Any, factura: Factura, hash_archivo: str) -> bool:
    proveedor_norm = factura.proveedor.strip().lower()
    total_norm = round(float(factura.total), 2)

    for fila in ws.iter_rows(min_row=2, values_only=True):
        if not any(fila):
            continue
        fecha_ex, prov_ex, _, _, total_ex, archivo_ex, hash_ex = fila[:7]
        if hash_archivo and hash_ex and str(hash_ex) == hash_archivo:
            return True
        if (
            str(fecha_ex or "").strip() == factura.fecha.strip()
            and str(prov_ex or "").strip().lower() == proveedor_norm
            and round(float(total_ex or 0.0), 2) == total_norm
            and str(archivo_ex or "").strip() == factura.archivo_origen.strip()
        ):
            return True
    return False


def _guardar_libro_atomico(wb: Workbook, ruta_excel: Path) -> None:
    """Guarda el libro Excel mediante archivo temporal + `os.replace`."""
    ruta_excel.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(prefix=".tmp_", suffix=".tmp", dir=str(ruta_excel.parent))
    tmp_path = Path(tmp_raw)
    try:
        with os.fdopen(fd, "wb") as fh:
            wb.save(fh)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, ruta_excel)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _fila_a_diccionario(fila: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "fecha": fila[0],
        "proveedor": fila[1],
        "subtotal": fila[2],
        "impuestos": fila[3],
        "total": fila[4],
        "archivo_origen": fila[5],
        "hash": fila[6],
        "registrado_en": fila[7] if len(fila) > 7 else "",
        "categoria": fila[8] if len(fila) > 8 and fila[8] else "facturas",
    }


def _indices_filas_datos(ws: Any) -> list[int]:
    """Devuelve los números de fila Excel (base 1, >=2) que contienen datos."""
    return [
        idx
        for idx, fila in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2)
        if any(fila)
    ]


def guardar_factura_excel(
    factura: Factura,
    ruta_excel: Path,
    hash_archivo: str = "",
) -> tuple[bool, str]:
    """Guarda una factura en `gastos.xlsx` evitando duplicados.

    Retorna `(True, mensaje)` si se insertó o `(False, mensaje)` si ya existía.
    """
    with _EXCEL_LOCK:
        wb = _asegurar_libro(ruta_excel)
        try:
            ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active

            if _es_duplicado(ws, factura, hash_archivo):
                return False, f"Factura duplicada detectada ({factura.archivo_origen}); no se registró nuevamente."

            marca_tiempo = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ws.append(
                [
                    factura.fecha.strip(),
                    factura.proveedor.strip(),
                    round(float(factura.subtotal), 2),
                    round(float(factura.impuestos), 2),
                    round(float(factura.total), 2),
                    factura.archivo_origen,
                    hash_archivo,
                    marca_tiempo,
                    getattr(factura, "categoria", "facturas") or "facturas",
                ]
            )

            fila_actual = ws.max_row
            for col_moneda in (3, 4, 5):
                ws.cell(row=fila_actual, column=col_moneda).number_format = "$#,##0.00"

            _guardar_libro_atomico(wb, ruta_excel)
            return True, f"Factura guardada en {ruta_excel.name}."
        finally:
            wb.close()


def leer_facturas_excel(ruta_excel: Path) -> list[dict[str, Any]]:
    """Lee todas las filas registradas en `gastos.xlsx` como lista de diccionarios."""
    with _EXCEL_LOCK:
        if not ruta_excel.exists():
            return []

        wb = load_workbook(ruta_excel, read_only=True, data_only=True)
        try:
            ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active
            registros: list[dict[str, Any]] = []
            for fila in ws.iter_rows(min_row=2, values_only=True):
                if not any(fila):
                    continue
                registros.append(_fila_a_diccionario(fila))
            return registros
        finally:
            wb.close()


def actualizar_factura_excel(
    ruta_excel: Path,
    indice: int,
    factura: Factura,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Actualiza una fila existente (índice base 0) en `gastos.xlsx` y devuelve (antes, después)."""
    with _EXCEL_LOCK:
        if not ruta_excel.exists():
            raise FileNotFoundError(f"No existe {ruta_excel}")

        wb = load_workbook(ruta_excel)
        try:
            ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active
            filas_datos = _indices_filas_datos(ws)
            if indice < 0 or indice >= len(filas_datos):
                raise IndexError(f"Índice de gasto fuera de rango: {indice}")

            fila_excel = filas_datos[indice]
            valores_actuales = tuple(ws.cell(row=fila_excel, column=c).value for c in range(1, 10))
            antes = _fila_a_diccionario(valores_actuales)

            ws.cell(row=fila_excel, column=1, value=factura.fecha.strip())
            ws.cell(row=fila_excel, column=2, value=factura.proveedor.strip())
            ws.cell(row=fila_excel, column=3, value=round(float(factura.subtotal), 2))
            ws.cell(row=fila_excel, column=4, value=round(float(factura.impuestos), 2))
            ws.cell(row=fila_excel, column=5, value=round(float(factura.total), 2))
            if factura.archivo_origen:
                ws.cell(row=fila_excel, column=6, value=factura.archivo_origen)
            ws.cell(row=fila_excel, column=9, value=getattr(factura, "categoria", "facturas") or "facturas")
            for col_moneda in (3, 4, 5):
                ws.cell(row=fila_excel, column=col_moneda).number_format = "$#,##0.00"

            despues = _fila_a_diccionario(tuple(ws.cell(row=fila_excel, column=c).value for c in range(1, 10)))
            _guardar_libro_atomico(wb, ruta_excel)
            return antes, despues
        finally:
            wb.close()


def eliminar_fila_excel(
    ruta_excel: Path,
    indice: int | None = None,
    hash_archivo: str = "",
    archivo_origen: str = "",
) -> dict[str, Any] | None:
    """Elimina una fila de `gastos.xlsx` (usado al deshacer) y devuelve sus datos previos."""
    with _EXCEL_LOCK:
        if not ruta_excel.exists():
            return None

        wb = load_workbook(ruta_excel)
        try:
            ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active
            filas_datos = _indices_filas_datos(ws)

            fila_objetivo: int | None = None
            if indice is not None and 0 <= indice < len(filas_datos):
                fila_objetivo = filas_datos[indice]
            else:
                for fila_excel in reversed(filas_datos):
                    valores = tuple(ws.cell(row=fila_excel, column=c).value for c in range(1, 10))
                    if hash_archivo and str(valores[6] or "") == hash_archivo:
                        fila_objetivo = fila_excel
                        break
                    if not hash_archivo and archivo_origen and str(valores[5] or "") == archivo_origen:
                        fila_objetivo = fila_excel
                        break

            if fila_objetivo is None:
                return None

            antes = _fila_a_diccionario(tuple(ws.cell(row=fila_objetivo, column=c).value for c in range(1, 10)))
            ws.delete_rows(fila_objetivo, 1)
            _guardar_libro_atomico(wb, ruta_excel)
            return antes
        finally:
            wb.close()


def restaurar_fila_excel(
    ruta_excel: Path,
    fila_dict: dict[str, Any],
    indice: int | None = None,
) -> None:
    """Restaura una fila en `gastos.xlsx` (en el índice indicado o al final)."""
    with _EXCEL_LOCK:
        wb = _asegurar_libro(ruta_excel)
        try:
            ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active
            filas_datos = _indices_filas_datos(ws)
            valores = [
                str(fila_dict.get("fecha", "") or ""),
                str(fila_dict.get("proveedor", "") or ""),
                round(float(fila_dict.get("subtotal", 0.0) or 0.0), 2),
                round(float(fila_dict.get("impuestos", 0.0) or 0.0), 2),
                round(float(fila_dict.get("total", 0.0) or 0.0), 2),
                str(fila_dict.get("archivo_origen", "") or ""),
                str(fila_dict.get("hash", "") or ""),
                str(fila_dict.get("registrado_en", "") or ""),
                str(fila_dict.get("categoria", "facturas") or "facturas"),
            ]
            if indice is not None and 0 <= indice < len(filas_datos):
                fila_excel = filas_datos[indice]
                for col, val in enumerate(valores, start=1):
                    ws.cell(row=fila_excel, column=col, value=val)
            else:
                ws.append(valores)
                fila_excel = ws.max_row

            for col_moneda in (3, 4, 5):
                ws.cell(row=fila_excel, column=col_moneda).number_format = "$#,##0.00"

            _guardar_libro_atomico(wb, ruta_excel)
        finally:
            wb.close()
