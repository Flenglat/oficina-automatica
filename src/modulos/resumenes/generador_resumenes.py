"""Módulo 3: Generador de resúmenes y material de estudio.

Divide documentos largos en bloques, genera un resumen de 10 líneas + 5 preguntas
con respuesta y guarda el resultado en `salida/resumenes/`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.core.modelos import PreguntaRespuesta, Resultado, Resumen
from src.core.validaciones import validar_resumen
from src.servicios.archivos import mover_sin_sobrescribir
from src.servicios.ia import ClienteIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.lector_pdf import extraer_contenido

MAX_CARACTERES_BLOQUE = 4000
SOLAPAMIENTO_BLOQUE = 200
MIN_CARACTERES_DOCUMENTO = 20


def _dividir_en_bloques(
    texto: str,
    max_chars: int = MAX_CARACTERES_BLOQUE,
    solapamiento: int = SOLAPAMIENTO_BLOQUE,
) -> list[str]:
    limpio = texto.strip()
    if len(limpio) <= max_chars:
        return [limpio]

    bloques: list[str] = []
    inicio = 0
    paso = max(1, max_chars - solapamiento)
    while inicio < len(limpio):
        fin = min(len(limpio), inicio + max_chars)
        bloques.append(limpio[inicio:fin])
        if fin >= len(limpio):
            break
        inicio += paso
    return bloques


def _normalizar_texto_resumen(valor: Any) -> str:
    if isinstance(valor, list):
        lineas = [str(item).strip() for item in valor if str(item).strip()]
    else:
        lineas = [linea.strip() for linea in str(valor or "").splitlines() if linea.strip()]
    return "\n".join(lineas[:10])


def _normalizar_preguntas(valor: Any) -> list[PreguntaRespuesta]:
    if not isinstance(valor, list):
        return []
    resultado: list[PreguntaRespuesta] = []
    for item in valor[:5]:
        if isinstance(item, dict):
            pregunta = str(item.get("pregunta", "")).strip()
            respuesta = str(item.get("respuesta", "")).strip()
            resultado.append(PreguntaRespuesta(pregunta=pregunta, respuesta=respuesta))
    return resultado


def _formatear_markdown(resumen: Resumen) -> str:
    lineas_md = [
        f"# {resumen.titulo}",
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


def generar_resumen(
    ruta_archivo: Path,
    dir_salida: Path,
    ia: ClienteIA,
    dir_revisar: Path | None = None,
) -> Resultado:
    """Única función de entrada del módulo Generador de Resúmenes.

    Resume el documento en 10 líneas, genera 5 preguntas con respuesta y guarda un `.md`.
    """
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        return Resultado(
            estado="error",
            datos=None,
            mensaje=f"No se encontró el documento a resumir: {ruta_archivo}",
        )

    try:
        with extraer_contenido(ruta_archivo) as contenido:
            if contenido.tipo == "texto":
                texto_base = contenido.texto.strip()
            else:
                fragmentos_ocr: list[str] = []
                for ruta_img in contenido.rutas_imagenes[:2]:
                    transcripcion = ia.analizar_imagen(
                        ruta_imagen=ruta_img,
                        prompt="Transcribe de forma fiel el texto legible de esta página.",
                        sistema="Eres un asistente académico preciso.",
                    )
                    if transcripcion.strip():
                        fragmentos_ocr.append(transcripcion.strip())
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
        if len(bloques) > 1:
            subresumenes: list[str] = []
            for indice, bloque in enumerate(bloques, start=1):
                parcial = ia.generar_texto(
                    prompt=(
                        f"Resume los puntos clave del fragmento {indice}/{len(bloques)} "
                        f"en máximo 5 viñetas concisas:\n\n{bloque}"
                    ),
                    sistema="Eres un tutor experto en síntesis de apuntes y documentos.",
                )
                subresumenes.append(parcial.strip())
            texto_para_sintesis = "\n\n".join(subresumenes)
        else:
            texto_para_sintesis = bloques[0]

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

    resumen = Resumen(
        titulo=str(datos_ia.get("titulo", "")).strip(),
        resumen=_normalizar_texto_resumen(datos_ia.get("resumen", "")),
        preguntas=_normalizar_preguntas(datos_ia.get("preguntas", [])),
        archivo_origen=ruta_archivo.name,
    )

    valido, motivo = validar_resumen(resumen, preguntas_esperadas=5)
    if not valido:
        ruta_rev = _enviar_a_revision(ruta_archivo, dir_revisar)
        return Resultado(
            estado="revisar",
            datos={"resumen": resumen, "ruta_revision": ruta_rev},
            mensaje=f"Resumen incompleto -> revisar/: {motivo}",
        )

    dir_salida.mkdir(parents=True, exist_ok=True)
    ruta_md = dir_salida / f"{ruta_archivo.stem}_resumen.md"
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
