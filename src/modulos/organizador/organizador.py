"""Módulo 1: Organizador de archivos.

Clasifica archivos de `entrada/` por extensión + IA y los mueve a
`procesados/{facturas, tickets, documentos, revisar}` sin borrar nunca nada.
"""

from __future__ import annotations

from pathlib import Path

from src.core.modelos import CategoriaOrganizacion, Resultado
from src.servicios.archivos import mover_sin_sobrescribir
from src.servicios.ia import ClienteIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.lector_pdf import (
    EXTENSIONES_IMAGEN,
    EXTENSIONES_TEXTO,
    leer_vista_previa,
)

EXTENSIONES_SOPORTADAS = EXTENSIONES_TEXTO | EXTENSIONES_IMAGEN | {".pdf"}

MAPEO_CATEGORIAS: dict[str, CategoriaOrganizacion] = {
    "factura": "facturas",
    "facturas": "facturas",
    "ticket": "tickets",
    "tickets": "tickets",
    "documento": "documentos",
    "documentos": "documentos",
    "apunte": "documentos",
    "apuntes": "documentos",
    "revisar": "revisar",
    "otro": "revisar",
    "desconocido": "revisar",
}

UMBRAL_CONFIANZA_MINIMA = 0.60


def _normalizar_categoria(raw: str) -> CategoriaOrganizacion:
    clave = raw.strip().lower()
    return MAPEO_CATEGORIAS.get(clave, "revisar")


def _construir_prompt_clasificacion(nombre_archivo: str, texto_previa: str | None) -> str:
    base = (
        f"Clasifica el siguiente archivo de oficina.\n"
        f"Nombre del archivo: {nombre_archivo}\n"
        "Categorías permitidas:\n"
        '- "factura": factura fiscal o comercial con desglose de subtotal, impuestos/IVA y total.\n'
        '- "ticket": recibo de compra rápido, nota de venta o ticket de caja.\n'
        '- "documento": apuntes, artículo, manual, contrato, reporte o texto de estudio.\n'
        '- "revisar": si el contenido es ambiguo, ilegible o no encaja claramente.\n\n'
        'Devuelve JSON con exactamente estas claves: '
        '{"categoria": "...", "confianza": 0.0, "razon": "..."}'
    )
    if texto_previa:
        return f"{base}\n\nExtracto del contenido:\n{texto_previa}"
    return f"{base}\n\nAnaliza la imagen adjunta para decidir la categoría."


def organizar_archivo(
    ruta_archivo: Path,
    dir_procesados: Path,
    ia: ClienteIA,
) -> Resultado:
    """Única función de entrada del módulo Organizador.

    Clasifica `ruta_archivo` y lo mueve sin borrar a `dir_procesados/<categoria>/`.
    """
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        return Resultado(
            estado="error",
            datos=None,
            mensaje=f"No se encontró el archivo a organizar: {ruta_archivo}",
        )

    ext = ruta_archivo.suffix.lower()
    if ext not in EXTENSIONES_SOPORTADAS:
        destino = mover_sin_sobrescribir(ruta_archivo, dir_procesados / "revisar")
        return Resultado(
            estado="revisar",
            datos={"categoria": "revisar", "ruta_destino": str(destino)},
            mensaje=f"Extensión {ext or '(sin extensión)'} no soportada; enviado a revisar/.",
        )

    try:
        with leer_vista_previa(ruta_archivo) as vista:
            if vista.tipo == "texto":
                if not vista.texto.strip():
                    destino = mover_sin_sobrescribir(ruta_archivo, dir_procesados / "revisar")
                    return Resultado(
                        estado="revisar",
                        datos={"categoria": "revisar", "ruta_destino": str(destino)},
                        mensaje="Archivo de texto vacío; enviado a revisar/.",
                    )
                prompt = _construir_prompt_clasificacion(ruta_archivo.name, vista.texto)
                respuesta = ia.extraer_json(
                    prompt=prompt,
                    sistema="Eres un asistente administrativo experto en clasificación documental.",
                )
            else:
                if not vista.rutas_imagenes:
                    destino = mover_sin_sobrescribir(ruta_archivo, dir_procesados / "revisar")
                    return Resultado(
                        estado="revisar",
                        datos={"categoria": "revisar", "ruta_destino": str(destino)},
                        mensaje="No se pudo obtener imagen del archivo; enviado a revisar/.",
                    )
                prompt = _construir_prompt_clasificacion(ruta_archivo.name, None)
                respuesta = ia.extraer_json(
                    prompt=prompt,
                    ruta_imagen=vista.rutas_imagenes[0],
                    sistema="Eres un asistente administrativo experto en clasificación visual de documentos.",
                )
    except (LimiteGastoExcedidoError, ErrorServicioIA) as exc:
        destino = mover_sin_sobrescribir(ruta_archivo, dir_procesados / "revisar")
        return Resultado(
            estado="error",
            datos={"categoria": "revisar", "ruta_destino": str(destino)},
            mensaje=f"Error de IA al organizar ({exc}); resguardado en revisar/.",
        )
    except Exception as exc:
        destino = mover_sin_sobrescribir(ruta_archivo, dir_procesados / "revisar")
        return Resultado(
            estado="revisar",
            datos={"categoria": "revisar", "ruta_destino": str(destino)},
            mensaje=f"No se pudo leer el archivo ({exc}); enviado a revisar/.",
        )

    categoria = _normalizar_categoria(str(respuesta.get("categoria", "revisar")))
    try:
        confianza = float(respuesta.get("confianza", 1.0))
    except (TypeError, ValueError):
        confianza = 0.0
    razon = str(respuesta.get("razon", "")).strip()

    if confianza < UMBRAL_CONFIANZA_MINIMA:
        categoria = "revisar"

    destino = mover_sin_sobrescribir(ruta_archivo, dir_procesados / categoria)
    estado = "revisar" if categoria == "revisar" else "ok"
    mensaje = (
        f"Baja confianza o categoría dudosa ({razon or 'sin detalle'}); enviado a revisar/."
        if estado == "revisar"
        else f"Clasificado como '{categoria}' y movido a {destino}."
    )

    return Resultado(
        estado=estado,
        datos={
            "categoria": categoria,
            "confianza": confianza,
            "razon": razon,
            "ruta_destino": str(destino),
        },
        mensaje=mensaje,
    )
