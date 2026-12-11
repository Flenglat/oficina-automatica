"""Módulo 2: Lector de facturas y tickets.

Extrae fecha, proveedor, subtotal, impuestos y total (vía texto o visión Qwen-VL),
valida que las cuentas cuadren (±$0.01) y guarda en `gastos.xlsx` sin duplicados.
"""

from __future__ import annotations

from datetime import date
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
    "Reglas importantes:\n"
    "- Para \"fecha\", busca la fecha de emisión, fecha de timbrado o fecha de compra en cualquier "
    "formato (ej. 10/12/2026, 10-dic-2026, 10 de diciembre de 2026, 2026-12-10T14:30:00) y "
    "conviértela siempre a formato ISO \"YYYY-MM-DD\" (sin hora). Si realmente no existe ninguna "
    "fecha en el documento, devuelve \"\". Nunca devuelvas el texto literal \"YYYY-MM-DD\".\n"
    "- Si no aparecen impuestos desglosados (por ejemplo en un ticket simple), coloca 0.00 en impuestos "
    "y el mismo importe en subtotal y total."
)

_MESES_MAPA: dict[str, int] = {
    # Español
    "ene": 1, "enero": 1,
    "feb": 2, "febrero": 2,
    "mar": 3, "marzo": 3,
    "abr": 4, "abril": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "junio": 6,
    "jul": 7, "julio": 7,
    "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "septiembre": 9, "set": 9, "setiembre": 9,
    "oct": 10, "octubre": 10,
    "nov": 11, "noviembre": 11,
    "dic": 12, "diciembre": 12,
    # Inglés
    "jan": 1, "january": 1,
    "february": 2,
    "march": 3,
    "apr": 4, "april": 4,
    "june": 6,
    "july": 7,
    "aug": 8, "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "dec": 12, "december": 12,
}

_CLAVES_FECHA_ALTERNATIVAS = (
    "fecha_emision",
    "fecha_expedicion",
    "fecha_timbrado",
    "fecha_factura",
    "fecha_compra",
    "date",
    "issue_date",
)


def _construir_iso_seguro(anio: int, mes: int, dia: int) -> str:
    """Valida año/mes/día en calendario real y devuelve YYYY-MM-DD o cadena vacía."""
    if anio < 100:
        anio += 2000 if anio <= 69 else 1900
    if not (1900 <= anio <= 2100):
        return ""
    try:
        return date(anio, mes, dia).isoformat()
    except ValueError:
        return ""


def _normalizar_fecha(valor: Any) -> str:
    """Normaliza distintos formatos de fecha (ISO, DD/MM/YYYY, texto ES/EN) a YYYY-MM-DD."""
    if valor is None:
        return ""
    if isinstance(valor, bool) or not isinstance(valor, str):
        raise ValueError(f"El campo 'fecha' debe ser texto, se recibió {type(valor).__name__}.")

    texto = valor.strip()
    if not texto:
        return ""

    bajo = texto.lower()
    if bajo in {"yyyy-mm-dd", "aaaa-mm-dd", "n/a", "na", "null", "none", "sin fecha", "desconocida"}:
        return ""

    # 1. ISO o YYYY/MM/DD (con o sin hora: 2026-12-10T14:30:00, 2026/12/10 09:15)
    m_iso = re.search(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", texto)
    if m_iso:
        return _construir_iso_seguro(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))

    # 2. Numérico DD/MM/YYYY, DD-MM-YYYY, DD.MM.YY (si mes > 12 asume MM/DD/YYYY)
    m_dmy = re.search(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})(?!\d)", texto)
    if m_dmy:
        p1, p2, anio = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if p2 > 12 and p1 <= 12:
            mes, dia = p1, p2
        else:
            dia, mes = p1, p2
        return _construir_iso_seguro(anio, mes, dia)

    # 3. Texto con mes en español o inglés: "10 de diciembre de 2026", "10-dic-2026", "10 Dec 2026"
    m_txt_dmy = re.search(
        r"\b(\d{1,2})\s*(?:de\s+|[-/.]\s*)?([a-záéíóúñ]+)\.?\s*(?:de(?:l)?\s+|[-/.,]\s*)?(\d{2,4})\b",
        bajo,
    )
    if m_txt_dmy:
        mes_num = _MESES_MAPA.get(m_txt_dmy.group(2))
        if mes_num:
            return _construir_iso_seguro(int(m_txt_dmy.group(3)), mes_num, int(m_txt_dmy.group(1)))

    # 4. Formato mes primero: "diciembre 10, 2026", "Dec 10, 2026"
    m_txt_mdy = re.search(
        r"\b([a-záéíóúñ]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s*,\s*|\s+de\s+|\s+)(\d{2,4})\b",
        bajo,
    )
    if m_txt_mdy:
        mes_num = _MESES_MAPA.get(m_txt_mdy.group(1))
        if mes_num:
            return _construir_iso_seguro(int(m_txt_mdy.group(3)), mes_num, int(m_txt_mdy.group(2)))

    return ""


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


def _extraer_fecha_desde_nombre(nombre_archivo: str) -> str:
    """Intenta extraer una fecha válida desde el nombre del archivo (ej. factura_2026-12-10.pdf o 20261210)."""
    if not nombre_archivo:
        return ""
    candidata = _normalizar_fecha(nombre_archivo)
    if candidata:
        return candidata
    m_compacto = re.search(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", nombre_archivo)
    if m_compacto:
        return _construir_iso_seguro(
            int(m_compacto.group(1)),
            int(m_compacto.group(2)),
            int(m_compacto.group(3)),
        )
    return ""


def _resolver_fecha_automatica(
    datos_ia: Any,
    texto_documento: str,
    nombre_archivo: str,
) -> str:
    """Resuelve la fecha con intervención humana mínima: texto -> nombre de archivo -> fecha de hoy."""
    if not isinstance(datos_ia, dict):
        return ""
    # Si el JSON trajo explícitamente un tipo inválido (ej. None o bool), no ocultar el error de tipo
    if "fecha" in datos_ia and datos_ia["fecha"] is None:
        return ""

    fecha_texto = _extraer_fecha_desde_texto(texto_documento)
    if fecha_texto:
        return fecha_texto

    fecha_nombre = _extraer_fecha_desde_nombre(nombre_archivo)
    if fecha_nombre:
        return fecha_nombre

    return date.today().isoformat()


def _extraer_fecha_desde_texto(texto: str) -> str:
    """Respaldo por regex para recuperar la fecha directamente del texto del documento."""
    if not texto:
        return ""
    for linea in texto.splitlines():
        if re.search(r"\b(fecha|emisi[oó]n|expedici[oó]n|timbrado|date|issued)\b", linea, re.IGNORECASE):
            candidata = _normalizar_fecha(linea)
            if candidata:
                return candidata
    return _normalizar_fecha(texto)


def _obtener_valor_fecha(datos: dict[str, Any]) -> Any:
    if "fecha" in datos:
        return datos["fecha"]
    for clave_alt in _CLAVES_FECHA_ALTERNATIVAS:
        if clave_alt in datos and datos[clave_alt] not in (None, ""):
            return datos[clave_alt]
    return None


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
        fecha=_normalizar_fecha(_obtener_valor_fecha(datos)),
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

    texto_documento = ""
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
                texto_documento = contenido.texto
                prompt = f"{PROMPT_EXTRACCION_FACTURA}\n\nTexto del documento:\n{contenido.texto}"
                datos_ia = ia.extraer_json(
                    prompt=prompt,
                    sistema=(
                        "Eres un contador preciso. Extrae la fecha de emisión en formato YYYY-MM-DD "
                        "y montos numéricos exactos sin redondear."
                    ),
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
                        "Extrae la fecha de emisión en formato YYYY-MM-DD y distingue sellos/logos de los montos reales."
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

    if not factura.fecha:
        fecha_auto = _resolver_fecha_automatica(
            datos_ia=datos_ia,
            texto_documento=texto_documento,
            nombre_archivo=ruta_archivo.name,
        )
        if fecha_auto:
            factura.fecha = fecha_auto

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
