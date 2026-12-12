"""Servicio de persistencia en Excel (`salida/gastos.xlsx`) con control de duplicados."""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from src.core.modelos import Factura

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


def guardar_factura_excel(
    factura: Factura,
    ruta_excel: Path,
    hash_archivo: str = "",
) -> tuple[bool, str]:
    """Guarda una factura en `gastos.xlsx` evitando duplicados.

    Retorna `(True, mensaje)` si se insertó o `(False, mensaje)` si ya existía.
    """
    wb = _asegurar_libro(ruta_excel)
    ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active

    if _es_duplicado(ws, factura, hash_archivo):
        wb.close()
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

    wb.save(ruta_excel)
    wb.close()
    return True, f"Factura guardada en {ruta_excel.name}."


def leer_facturas_excel(ruta_excel: Path) -> list[dict[str, Any]]:
    """Lee todas las filas registradas en `gastos.xlsx` como lista de diccionarios."""
    if not ruta_excel.exists():
        return []

    wb = load_workbook(ruta_excel, read_only=True, data_only=True)
    ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active
    registros: list[dict[str, Any]] = []
    for fila in ws.iter_rows(min_row=2, values_only=True):
        if not any(fila):
            continue
        registros.append(
            {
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
        )
    wb.close()
    return registros
