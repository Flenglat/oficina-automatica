"""Prueba punta a punta del pipeline completo con los 5 archivos reales de muestra."""

import shutil
from pathlib import Path

from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina, procesar_entrada
from src.servicios.almacen import leer_facturas_excel

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


def _ia_punta_a_punta() -> FakeClienteIA:
    def manejar_json(prompt: str, ruta_imagen: Path | None, sistema: str) -> dict:
        if "Clasifica el siguiente archivo" in prompt:
            if "factura_" in prompt:
                return {"categoria": "factura", "confianza": 0.98, "razon": "Es factura"}
            if "ticket_" in prompt:
                return {"categoria": "ticket", "confianza": 0.96, "razon": "Es ticket"}
            if "apuntes_" in prompt:
                return {"categoria": "documento", "confianza": 0.97, "razon": "Apuntes"}
            return {"categoria": "revisar", "confianza": 0.30, "razon": "Dudoso"}

        if "Extrae los datos contables" in prompt:
            if ruta_imagen is not None and "ticket_cafe" in str(ruta_imagen):
                return {
                    "fecha": "2026-12-03",
                    "proveedor": "Cafe Central",
                    "subtotal": 86.21,
                    "impuestos": 13.79,
                    "total": 100.00,
                }
            if ruta_imagen is not None:
                return {
                    "fecha": "2026-12-02",
                    "proveedor": "Ferreteria Norte",
                    "subtotal": 500.00,
                    "impuestos": 80.00,
                    "total": 580.00,
                }
            return {
                "fecha": "2026-12-01",
                "proveedor": "Papeleria El Sol S.A. de C.V.",
                "subtotal": 1000.00,
                "impuestos": 160.00,
                "total": 1160.00,
            }

        return {
            "titulo": "Arquitectura Hexagonal en Python",
            "resumen": [f"Idea clave {i} sobre arquitectura hexagonal." for i in range(1, 11)],
            "preguntas": [
                {"pregunta": f"¿Pregunta {i}?", "respuesta": f"Respuesta detallada {i}."}
                for i in range(1, 6)
            ],
        }

    return FakeClienteIA(manejador_json=manejar_json)


def test_pipeline_punta_a_punta_cinco_archivos(entorno_oficina: ConfiguracionOficina) -> None:
    for archivo in DIR_MUESTRAS.iterdir():
        if archivo.is_file():
            shutil.copy2(archivo, entorno_oficina.dir_entrada / archivo.name)

    ia = _ia_punta_a_punta()
    resultados = procesar_entrada(config=entorno_oficina, ia=ia)

    assert len(resultados) == 5
    estados = {r["archivo"]: r["estado"] for r in resultados}
    assert estados["factura_texto_real.pdf"] == "ok"
    assert estados["factura_escaneada_real.pdf"] == "ok"
    assert estados["ticket_cafe_real.png"] == "ok"
    assert estados["apuntes_arquitectura_largo.txt"] == "ok"
    assert estados["archivo_dudoso.dat"] == "revisar"

    # Verificar que entrada/ quedó vacía y cada archivo fue movido a su destino
    restantes_entrada = [p for p in entorno_oficina.dir_entrada.iterdir() if not p.name.startswith(".")]
    assert restantes_entrada == []

    assert (entorno_oficina.dir_procesados / "facturas" / "factura_texto_real.pdf").exists()
    assert (entorno_oficina.dir_procesados / "facturas" / "factura_escaneada_real.pdf").exists()
    assert (entorno_oficina.dir_procesados / "tickets" / "ticket_cafe_real.png").exists()
    assert (entorno_oficina.dir_procesados / "documentos" / "apuntes_arquitectura_largo.txt").exists()
    assert (entorno_oficina.dir_revisar / "archivo_dudoso.dat").exists()

    # Verificar gastos.xlsx (2 facturas + 1 ticket = 3 filas)
    filas = leer_facturas_excel(entorno_oficina.ruta_excel)
    assert len(filas) == 3
    total_acumulado = round(sum(float(f["total"]) for f in filas), 2)
    assert total_acumulado == 1840.00

    # Verificar resumen generado
    ruta_resumen = entorno_oficina.dir_resumenes / "apuntes_arquitectura_largo_resumen.md"
    assert ruta_resumen.exists()
    texto_md = ruta_resumen.read_text(encoding="utf-8")
    assert "## Resumen (10 líneas)" in texto_md
    assert "## 5 Preguntas de estudio y respuestas" in texto_md
    assert "**5. ¿Pregunta 5?**" in texto_md
