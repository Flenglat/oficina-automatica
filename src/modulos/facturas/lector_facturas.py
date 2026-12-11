"""Módulo 2: Lector de facturas y tickets.

Extrae fecha, proveedor, subtotal, impuestos y total (vía texto o visión Qwen-VL),
valida que las cuentas cuadren (±$0.01) y guarda en `gastos.xlsx` sin duplicados.
"""

from __future__ import annotations

import math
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


def _normalizar_separadores(cuerpo: str, valor_original: Any) -> str:
    """Normaliza separadores decimales y de miles en una cadena numérica."""
    if "," in cuerpo and "." in cuerpo:
        if cuerpo.count(",") == 1 and cuerpo.rfind(",") > cuerpo.rfind("."):
            return cuerpo.replace(".", "").replace(",", ".")
        if cuerpo.count(".") == 1 and cuerpo.rfind(".") > cuerpo.rfind(","):
            return cuerpo.replace(",", "")
        raise ValueError(f"Formato de monto inválido: {valor_original!r}")

    if "," in cuerpo:
        partes = cuerpo.split(",")
        if not partes[-1]:
            raise ValueError(f"Formato de monto inválido: {valor_original!r}")
        es_miles = 1 <= len(partes[0]) <= 3 and not partes[0].startswith("0")
        if len(partes) == 2:
            if len(partes[1]) == 3 and es_miles:
                return cuerpo.replace(",", "")
            return cuerpo.replace(",", ".")
        if es_miles and all(len(p) == 3 for p in partes[1:]):
            return cuerpo.replace(",", "")
        if es_miles and all(len(p) == 3 for p in partes[1:-1]) and len(partes[-1]) in (1, 2):
            return "".join(partes[:-1]) + "." + partes[-1]
        raise ValueError(f"Formato de monto inválido: {valor_original!r}")

    if "." in cuerpo:
        partes = cuerpo.split(".")
        if len(partes) == 2:
            return cuerpo
        es_miles = 1 <= len(partes[0]) <= 3 and not partes[0].startswith("0")
        if es_miles and all(len(p) == 3 for p in partes[1:]):
            return cuerpo.replace(".", "")
        raise ValueError(f"Formato de monto inválido: {valor_original!r}")

    return cuerpo


def _limpiar_monto(valor: Any) -> float:
    """Convierte un valor numérico o textual con moneda/separadores a float finito."""
    if isinstance(valor, bool):
        raise ValueError(f"Monto booleano inválido: {valor!r}")
    if isinstance(valor, (int, float)):
        numero = float(valor)
        if not math.isfinite(numero):
            raise ValueError(f"Monto no finito: {valor!r}")
        return numero
    if not isinstance(valor, str):
        raise ValueError(f"Tipo inválido para monto: {type(valor).__name__}")

    texto = valor.strip()
    if not texto or texto.lower() in {
        "nan",
        "+nan",
        "-nan",
        "inf",
        "+inf",
        "-inf",
        "infinity",
        "+infinity",
        "-infinity",
    }:
        raise ValueError(f"Monto vacío o inválido: {valor!r}")

    limpio = re.sub(r"[^\d.,-]", "", texto)
    if not limpio or not any(ch.isdigit() for ch in limpio):
        raise ValueError(f"Monto vacío o inválido: {valor!r}")
    if "-" in limpio[1:]:
        raise ValueError(f"Signo negativo inválido en monto: {valor!r}")

    signo = "-" if limpio.startswith("-") else ""
    cuerpo = limpio[1:] if signo else limpio
    normalizado = _normalizar_separadores(cuerpo, valor)
    numero = float(f"{signo}{normalizado}")
    if not math.isfinite(numero):
        raise ValueError(f"Monto no finito: {valor!r}")
    return numero


def _extraer_texto_campo(datos: dict[str, Any], clave: str) -> str:
    valor = datos.get(clave)
    if valor is None:
        return ""
    if isinstance(valor, bool) or not isinstance(valor, str):
        raise ValueError(f"El campo '{clave}' debe ser texto, se recibió {type(valor).__name__}.")
    return valor.strip()


def _construir_factura(datos: Any, archivo_origen: str) -> Factura:
    if not isinstance(datos, dict):
        raise ValueError(
            f"Se esperaba un objeto JSON (dict), se recibió {type(datos).__name__}."
        )

    valor_impuestos = datos.get("impuestos")
    if valor_impuestos is None or (
        isinstance(valor_impuestos, str) and not valor_impuestos.strip()
    ):
        impuestos = 0.0
    else:
        impuestos = _limpiar_monto(valor_impuestos)

    return Factura(
        fecha=_extraer_texto_campo(datos, "fecha"),
        proveedor=_extraer_texto_campo(datos, "proveedor"),
        subtotal=_limpiar_monto(datos.get("subtotal")),
        impuestos=impuestos,
        total=_limpiar_monto(datos.get("total")),
        archivo_origen=archivo_origen,
    )


def _enviar_a_revision_si_aplica(ruta_archivo: Path, dir_revisar: Path | None) -> str | None:
    if dir_revisar is not None and ruta_archivo.exists():
        if ruta_archivo.parent.resolve() == dir_revisar.resolve():
            return str(ruta_archivo)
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

    try:
        hash_archivo = calcular_hash_archivo(ruta_archivo)
    except OSError as exc:
        ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
        return Resultado(
            estado="error",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"No se pudo calcular el hash de la factura ({exc}).",
        )

    try:
        with extraer_contenido(ruta_archivo) as contenido:
            if contenido.tipo == "texto":
                if not contenido.texto.strip():
                    ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
                    return Resultado(
                        estado="revisar",
                        datos={"ruta_revision": ruta_rev},
                        mensaje="El archivo no contiene texto legible para extraer factura.",
                    )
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

    try:
        registrado, mensaje_excel = guardar_factura_excel(
            factura=factura,
            ruta_excel=ruta_excel,
            hash_archivo=hash_archivo,
        )
    except Exception as exc:
        ruta_rev = _enviar_a_revision_si_aplica(ruta_archivo, dir_revisar)
        return Resultado(
            estado="error",
            datos={"factura": factura, "ruta_revision": ruta_rev},
            mensaje=f"Error al guardar la factura en Excel ({exc}).",
        )

    return Resultado(
        estado="ok",
        datos={"factura": factura, "registrado": registrado, "hash": hash_archivo},
        mensaje=mensaje_excel,
    )
