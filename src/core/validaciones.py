"""Validaciones puras de negocio.

Regla de oro #1: este módulo no importa nada de `servicios/` ni `modulos/`.
"""

from datetime import datetime
import math
from src.core.modelos import Factura, Resumen


def _es_fecha_iso_valida(fecha: str) -> bool:
    texto = fecha.strip()
    if len(texto) != 10:
        return False
    try:
        datetime.strptime(texto, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _es_numero_finito(valor: float) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)


def validar_factura(factura: Factura, tolerancia: float = 0.01) -> tuple[bool, str]:
    """Valida campos obligatorios y cuadre aritmético de una factura.

    Comprueba que `subtotal + impuestos` sea igual a `total` dentro de la
    tolerancia permitida (por defecto $0.01).
    """
    if not factura.fecha or not _es_fecha_iso_valida(factura.fecha):
        return False, "La factura no tiene una fecha válida (se espera formato YYYY-MM-DD)."

    if not factura.proveedor or not factura.proveedor.strip():
        return False, "La factura no tiene proveedor válido."

    for nombre, valor in (
        ("subtotal", factura.subtotal),
        ("impuestos", factura.impuestos),
        ("total", factura.total),
    ):
        if not _es_numero_finito(valor):
            return False, f"El campo '{nombre}' no es un número válido."

    if factura.subtotal < 0:
        return False, "El subtotal no puede ser negativo."

    if factura.impuestos < 0:
        return False, "Los impuestos no pueden ser negativos."

    if factura.total <= 0:
        return False, "El total de la factura debe ser mayor a cero."

    calculado = round(factura.subtotal + factura.impuestos, 4)
    diferencia = abs(calculado - factura.total)
    if diferencia > tolerancia + 1e-9:
        return (
            False,
            f"La suma no cuadra: {factura.subtotal:.2f} + {factura.impuestos:.2f} = "
            f"{calculado:.2f} != {factura.total:.2f} (diferencia {diferencia:.2f}).",
        )

    return True, "Factura válida y cuadrada."


def validar_resumen(resumen: Resumen, preguntas_esperadas: int = 5) -> tuple[bool, str]:
    """Valida que el resumen tenga título, cuerpo y exactamente 5 preguntas con respuesta."""
    if not resumen.titulo or not resumen.titulo.strip():
        return False, "El resumen no tiene título."

    lineas = [linea.strip() for linea in resumen.resumen.splitlines() if linea.strip()]
    if not lineas:
        return False, "El cuerpo del resumen está vacío."

    if len(resumen.preguntas) != preguntas_esperadas:
        return (
            False,
            f"Se esperaban {preguntas_esperadas} preguntas y se obtuvieron {len(resumen.preguntas)}.",
        )

    for idx, item in enumerate(resumen.preguntas, start=1):
        if not item.pregunta or not item.pregunta.strip():
            return False, f"La pregunta #{idx} está vacía."
        if not item.respuesta or not item.respuesta.strip():
            return False, f"La respuesta de la pregunta #{idx} está vacía."

    return True, "Resumen válido."
