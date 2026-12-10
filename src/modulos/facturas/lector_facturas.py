"""Módulo 2: Lector de facturas y tickets.

Extrae fecha, proveedor, subtotal, impuestos y total (vía texto o visión Qwen-VL),
valida que las cuentas cuadren (±$0.01) y guarda en `gastos.xlsx` sin duplicados.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.core.modelos import Factura, Resultado
from src.core.validaciones import validar_factura
from src.servicios.almacen import calcular_hash_archivo, guardar_factura_excel
from src.servicios.archivos import mover_sin_sobrescribir
from src.servicios.ia import ClienteIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.lector_pdf import extraer_contenido

PROMPT_EXTRACCION_FACTURA = (
    "Extrae los datos contables de esta factura o ticket.\n"
    "Devuelve exclusivamente un objeto JSON con exactamente estas claves:\n"
    "{\n"
    '  "fecha": "YYYY-MM-DD",\n'
    '  "proveedor": "Nombre comercial o razón social",\n'
    '  "subtotal": 0.00,\n'
    '  "impuestos": 0.00,\n'
    '  "total": 0.00\n'
    "}\n"
    "Si no aparecen impuestos desglosados (por ejemplo en un ticket simple), coloca 0.00 en impuestos "
    "y el mismo importe en subtotal y total."
)


def _limpiar_monto(valor: Any) -> float:
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return float(valor)
    texto = str(valor or "").strip()
    limpio = re.sub(r"[^\d.,-]", "", texto)
    if not limpio:
        raise ValueError(f"Monto vacío o inválido: {valor!r}")
    if "," in limpio and "." in limpio:
        if limpio.rfind(",") > limpio.rfind("."):
            limpio = limpio.replace(".", "").replace(",", ".")
        else:
            limpio = limpio.replace(",", "")
    elif "," in limpio:
        partes = limpio.split(",")
        if len(partes[-1]) == 2:
            limpio = limpio.replace(",", ".")
        else:
            limpio = limpio.replace(",", "")
    return float(limpio)


def _construir_factura(datos: dict[str, Any], archivo_origen: str) -> Factura:
    return Factura(
        fecha=str(datos.get("fecha", "")).strip(),
        proveedor=str(datos.get("proveedor", "")).strip(),
        subtotal=_limpiar_monto(datos.get("subtotal")),
        impuestos=_limpiar_monto(datos.get("impuestos", 0.0)),
        total=_limpiar_monto(datos.get("total")),
        archivo_origen=archivo_origen,
    )


def _enviar_a_revision_si_aplica(ruta_archivo: Path, dir_revisar: Path | None) -> str | None:
    if dir_revisar is not None and ruta_archivo.exists():
        destino = mover_sin_sobrescribir(ruta_archivo, dir_revisar)
        return str(destino)
    return None


def procesar_factura(
    ruta_archivo: Path,
    ruta_excel: Path,
    ia: ClienteIA,
    dir_revisar: Path | None = None,
) -> Resultado:
    """Única función de entrada del módulo Lector de Facturas.

    Lee `ruta_archivo`, valida el cuadre contable y registra la factura en `ruta_excel`.
    """
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        return Resultado(
            estado="error",
            datos=None,
            mensaje=f"No se encontró la factura: {ruta_archivo}",
        )

    hash_archivo = calcular_hash_archivo(ruta_archivo)

    try:
        with extraer_contenido(ruta_archivo) as contenido:
            if contenido.tipo == "texto":
                prompt = f"{PROMPT_EXTRACCION_FACTURA}\n\nTexto del documento:\n{contenido.texto}"
                datos_ia = ia.extraer_json(
                    prompt=prompt,
                    sistema="Eres un contador preciso. Extrae montos numéricos exactos sin redondear.",
                )
            else:
                if not contenido.rutas_imagenes:
                    ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
                    return Resultado(
                        estado="revisar",
                        datos={"ruta_revision": ruta_rev},
                        mensaje="No se generaron imágenes legibles de la factura.",
                    )
                datos_ia = ia.extraer_json(
                    prompt=PROMPT_EXTRACCION_FACTURA,
                    ruta_imagen=contenido.rutas_imagenes[0],
                    sistema=(
                        "Eres un contador experto en OCR visual de facturas y tickets. "
                        "Distingue sellos/logos de los montos reales."
                    ),
                )
    except (LimiteGastoExcedidoError, ErrorServicioIA) as exc:
        ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
        return Resultado(
            estado="error",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"Error de IA al leer factura ({exc}).",
        )
    except Exception as exc:
        ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"Archivo ilegible para extracción de factura ({exc}).",
        )

    try:
        factura = _construir_factura(datos_ia, archivo_origen=ruta_archivo.name)
    except ValueError as exc:
        ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"datos_crudos": datos_ia, "ruta_revision": ruta_rev},
            mensaje=f"No se pudieron interpretar los montos extraídos ({exc}).",
        )

    es_valida, motivo = validar_factura(factura, tolerancia=0.01)
    if not es_valida:
        ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"factura": factura, "ruta_revision": ruta_rev},
            mensaje=f"Validación fallida -> revisar/: {motivo}",
        )

    registrado, mensaje_excel = guardar_factura_excel(
        factura=factura,
        ruta_excel=ruta_excel,
        hash_archivo=hash_archivo,
    )
    return Resultado(
        estado="ok",
        datos={"factura": factura, "registrado": registrado, "hash": hash_archivo},
        mensaje=mensaje_excel,
    )
