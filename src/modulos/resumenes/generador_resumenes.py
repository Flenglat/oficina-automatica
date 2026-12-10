"""Módulo 3: Generador de resúmenes y material de estudio.

Divide documentos largos en bloques, genera un resumen de 10 líneas + 5 preguntas
con respuesta y guarda el resultado en `salida/resumenes/`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.core.modelos import PreguntaRespuesta, Resultado, Resumen
from src.core.validaciones import validar_resumen
from src.servicios.archivos import mover_sin_sobrescribir, ruta_disponible
from src.servicios.ia import ClienteIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.lector_pdf import extraer_contenido

MAX_CARACTERES_BLOQUE = 4000
SOLAPAMIENTO_BLOQUE = 200
MIN_CARACTERES_DOCUMENTO = 20
MAX_PAGINAS_OCR = 2
MAX_LINEAS_RESUMEN = 10
MAX_PREGUNTAS = 5


def _dividir_en_bloques(
    texto: str,
    max_chars: int = MAX_CARACTERES_BLOQUE,
    solapamiento: int = SOLAPAMIENTO_BLOQUE,
) -> list[str]:
    if max_chars <= 0:
        raise ValueError("max_chars debe ser mayor que cero.")
    if solapamiento < 0:
        raise ValueError("solapamiento no puede ser negativo.")
    if solapamiento >= max_chars:
        raise ValueError("solapamiento debe ser menor que max_chars.")

    limpio = texto.strip()
    if not limpio:
        return []
    if len(limpio) <= max_chars:
        return [limpio]

    bloques: list[str] = []
    inicio = 0
    paso = max_chars - solapamiento
    while inicio < len(limpio):
        fin = min(len(limpio), inicio + max_chars)
        bloques.append(limpio[inicio:fin])
        if fin >= len(limpio):
            break
        inicio += paso
    return bloques


def _texto_escalar(valor: Any) -> str:
    """Convierte un valor escalar de IA en texto limpio sin aceptar None ni contenedores."""
    if valor is None or isinstance(valor, (bool, dict, list)):
        return ""
    return str(valor).strip()


def _normalizar_texto_resumen(valor: Any) -> str:
    if isinstance(valor, list):
        lineas: list[str] = []
        for item in valor:
            texto_item = _texto_escalar(item)
            if texto_item:
                lineas.extend(
                    linea.strip() for linea in texto_item.splitlines() if linea.strip()
                )
    elif isinstance(valor, str):
        lineas = [linea.strip() for linea in valor.splitlines() if linea.strip()]
    else:
        lineas = []
    return "\n".join(lineas[:MAX_LINEAS_RESUMEN])


def _normalizar_preguntas(valor: Any) -> list[PreguntaRespuesta]:
    if not isinstance(valor, list):
        return []
    resultado: list[PreguntaRespuesta] = []
    for item in valor[:MAX_PREGUNTAS]:
        if isinstance(item, dict):
            pregunta = _texto_escalar(item.get("pregunta"))
            respuesta = _texto_escalar(item.get("respuesta"))
            resultado.append(PreguntaRespuesta(pregunta=pregunta, respuesta=respuesta))
    return resultado


def _formatear_markdown(resumen: Resumen) -> str:
    titulo_limpio = " ".join(resumen.titulo.splitlines()).strip()
    lineas_md = [
        f"# {titulo_limpio}",
        "",
        f"> Archivo origen: `{resumen.archivo_origen}`",
        "",
        "## Resumen (10 líneas)",
        "",
        resumen.resumen,
        "",
        "## 5 Preguntas de estudio y respuestas",
        "",
    ]
    for idx, item in enumerate(resumen.preguntas, start=1):
        lineas_md.append(f"**{idx}. {item.pregunta}**")
        lineas_md.append(f"Respuesta: {item.respuesta}")
        lineas_md.append("")
    return "\n".join(lineas_md).strip() + "\n"


def _enviar_a_revision(ruta_archivo: Path, dir_revisar: Path | None) -> str | None:
    if dir_revisar is not None and ruta_archivo.exists():
        return str(mover_sin_sobrescribir(ruta_archivo, dir_revisar))
    return None


def _sintetizar_bloques(bloques: list[str], ia: ClienteIA) -> str:
    """Resume múltiples bloques y aplica reducción jerárquica si el resultado sigue siendo muy largo."""
    if len(bloques) == 1:
        return bloques[0]

    actual = "\n\n".join(
        parcial_limpio
        for indice, bloque in enumerate(bloques, start=1)
        if (
            parcial_limpio := _texto_escalar(
                ia.generar_texto(
                    prompt=(
                        f"Resume los puntos clave del fragmento {indice}/{len(bloques)} "
                        f"en máximo 5 viñetas concisas:\n\n{bloque}"
                    ),
                    sistema="Eres un tutor experto en síntesis de apuntes y documentos.",
                )
            )
        )
    ).strip()

    while len(actual) > MAX_CARACTERES_BLOQUE:
        sub_bloques = _dividir_en_bloques(actual)
        if len(sub_bloques) <= 1:
            break
        nuevo = "\n\n".join(
            parcial_limpio
            for indice, bloque in enumerate(sub_bloques, start=1)
            if (
                parcial_limpio := _texto_escalar(
                    ia.generar_texto(
                        prompt=(
                            f"Consolida los puntos clave del bloque {indice}/{len(sub_bloques)} "
                            f"en máximo 5 viñetas concisas:\n\n{bloque}"
                        ),
                        sistema="Eres un tutor experto en síntesis de apuntes y documentos.",
                    )
                )
            )
        ).strip()
        if not nuevo or len(nuevo) >= len(actual):
            break
        actual = nuevo

    return actual


def generar_resumen(
    ruta_archivo: Path,
    dir_salida: Path,
    ia: ClienteIA,
    dir_revisar: Path | None = None,
) -> Resultado:
    """Única función de entrada del módulo Generador de Resúmenes.

    Resume el documento en hasta 10 líneas, genera 5 preguntas con respuesta y guarda un `.md`.
    """
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        return Resultado(
            estado="error",
            datos=None,
            mensaje=f"No se encontró el documento a resumir: {ruta_archivo}",
        )

    try:
        with extraer_contenido(ruta_archivo, max_paginas_imagen=MAX_PAGINAS_OCR) as contenido:
            if contenido.tipo == "texto":
                texto_base = contenido.texto.strip()
            else:
                if not contenido.rutas_imagenes:
                    ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
                    return Resultado(
                        estado="revisar",
                        datos={"ruta_revision": ruta_rev},
                        mensaje="No se pudieron generar imágenes legibles del documento.",
                    )
                fragmentos_ocr: list[str] = []
                for ruta_img in contenido.rutas_imagenes[:MAX_PAGINAS_OCR]:
                    transcripcion = _texto_escalar(
                        ia.analizar_imagen(
                            ruta_imagen=ruta_img,
                            prompt="Transcribe de forma fiel el texto legible de esta página.",
                            sistema="Eres un asistente académico preciso.",
                        )
                    )
                    if transcripcion:
                        fragmentos_ocr.append(transcripcion)
                texto_base = "\n\n".join(fragmentos_ocr).strip()
    except (LimiteGastoExcedidoError, ErrorServicioIA) as exc:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="error",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"Error de IA al leer documento ({exc}).",
        )
    except Exception as exc:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"No se pudo leer el documento ({exc}).",
        )

    if len(texto_base) < MIN_CARACTERES_DOCUMENTO:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"ruta_revision": ruta_rev},
            mensaje="El documento no contiene suficiente texto legible para generar un resumen.",
        )

    try:
        bloques = _dividir_en_bloques(texto_base)
        texto_para_sintesis = _sintetizar_bloques(bloques, ia)
        if not texto_para_sintesis.strip():
            ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
            return Resultado(
                estado="revisar",
                datos={"ruta_revision": ruta_rev},
                mensaje="La IA no generó puntos clave suficientes para construir el resumen.",
            )

        datos_ia = ia.extraer_json(
            prompt=(
                "A partir del siguiente contenido, genera material de estudio en español.\n"
                "Devuelve exclusivamente un objeto JSON con:\n"
                "{\n"
                '  "titulo": "Título claro del documento",\n'
                '  "resumen": "Resumen de exactamente 10 líneas separadas por salto de línea",\n'
                '  "preguntas": [\n'
                '    {"pregunta": "...", "respuesta": "..."},\n'
                '    {"pregunta": "...", "respuesta": "..."},\n'
                '    {"pregunta": "...", "respuesta": "..."},\n'
                '    {"pregunta": "...", "respuesta": "..."},\n'
                '    {"pregunta": "...", "respuesta": "..."}\n'
                "  ]\n"
                "}\n\n"
                f"Contenido:\n{texto_para_sintesis}"
            ),
            sistema="Eres un profesor universitario creando guías de estudio claras y exactas.",
        )
    except (LimiteGastoExcedidoError, ErrorServicioIA) as exc:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="error",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"Error de IA al generar resumen ({exc}).",
        )
    except Exception as exc:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"ruta_revision": ruta_rev},
            mensaje=f"Error inesperado al sintetizar resumen ({exc}).",
        )

    if not isinstance(datos_ia, dict):
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"ruta_revision": ruta_rev},
            mensaje="La IA devolvió una estructura inesperada en lugar de un objeto JSON.",
        )

    resumen = Resumen(
        titulo=_texto_escalar(datos_ia.get("titulo")),
        resumen=_normalizar_texto_resumen(datos_ia.get("resumen")),
        preguntas=_normalizar_preguntas(datos_ia.get("preguntas")),
        archivo_origen=ruta_archivo.name,
    )

    valido, motivo = validar_resumen(resumen, preguntas_esperadas=MAX_PREGUNTAS)
    if not valido:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"resumen": resumen, "ruta_revision": ruta_rev},
            mensaje=f"Resumen incompleto -> revisar/: {motivo}",
        )

    ruta_md = ruta_disponible(dir_salida, f"{ruta_archivo.stem}_resumen.md")
    ruta_md.write_text(_formatear_markdown(resumen), encoding="utf-8")

    return Resultado(
        estado="ok",
        datos={
            "resumen": resumen,
            "ruta_salida": str(ruta_md),
            "bloques_procesados": len(bloques),
        },
        mensaje=f"Resumen guardado en {ruta_md.name}.",
    )
