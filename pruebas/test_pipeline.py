"""Prueba punta a punta del pipeline completo con los 5 archivos reales de muestra."""

import shutil
from pathlib import Path

from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina, procesar_archivo, procesar_entrada
from src.servicios.almacen import leer_facturas_excel
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks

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


def test_pipeline_procesar_archivo_inexistente_retorna_error(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    ia = FakeClienteIA()
    res = procesar_archivo(
        entorno_oficina.dir_entrada / "fantasma.pdf",
        config=entorno_oficina,
        ia=ia,
    )
    assert res["estado"] == "error"
    assert res["categoria"] == "revisar"
    assert res["procesamiento"] is None
    assert len(ia.llamadas) == 0


def test_pipeline_ignora_ocultos_temporales_y_subcarpetas(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    (entorno_oficina.dir_entrada / ".gitkeep").write_text("", encoding="utf-8")
    (entorno_oficina.dir_entrada / ".DS_Store").write_bytes(b"\x00\x01")
    (entorno_oficina.dir_entrada / "~$factura.xlsx").write_bytes(b"temp")
    (entorno_oficina.dir_entrada / "descarga.tmp").write_text("parcial", encoding="utf-8")
    (entorno_oficina.dir_entrada / "PARCIAL.TMP").write_text("parcial", encoding="utf-8")
    (entorno_oficina.dir_entrada / "subcarpeta").mkdir()

    ia = FakeClienteIA()
    resultados = procesar_entrada(config=entorno_oficina, ia=ia)
    assert resultados == []
    assert len(ia.llamadas) == 0
    assert (entorno_oficina.dir_entrada / ".gitkeep").exists()
    assert (entorno_oficina.dir_entrada / "~$factura.xlsx").exists()
    assert (entorno_oficina.dir_entrada / "descarga.tmp").exists()
    assert (entorno_oficina.dir_entrada / "PARCIAL.TMP").exists()
    assert (entorno_oficina.dir_entrada / "subcarpeta").is_dir()


def test_pipeline_revisar_en_organizador_no_invoca_modulos_posteriores(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "desconocido.bin"
    archivo.write_bytes(b"0101")

    ia = FakeClienteIA()
    res = procesar_archivo(archivo, config=entorno_oficina, ia=ia)

    assert res["estado"] == "revisar"
    assert res["categoria"] == "revisar"
    assert res["procesamiento"] is None
    assert (entorno_oficina.dir_revisar / "desconocido.bin").exists()
    assert len(ia.llamadas) == 0


def test_pipeline_factura_descuadrada_termina_en_revisar_sin_excel(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "factura_mala.txt"
    archivo.write_text("Factura Subtotal 100 Impuestos 16 Total 999", encoding="utf-8")

    def manejar_json(prompt: str, *_: object) -> dict:
        if "Clasifica" in prompt:
            return {"categoria": "factura", "confianza": 0.99, "razon": "Es factura"}
        return {
            "fecha": "2026-12-10",
            "proveedor": "Proveedor Test",
            "subtotal": 100.0,
            "impuestos": 16.0,
            "total": 999.0,
        }

    ia = FakeClienteIA(manejador_json=manejar_json)
    res = procesar_archivo(archivo, config=entorno_oficina, ia=ia)

    assert res["estado"] == "revisar"
    assert res["categoria"] == "facturas"
    assert res["procesamiento"] is not None
    assert res["procesamiento"].estado == "revisar"
    assert (entorno_oficina.dir_revisar / "factura_mala.txt").exists()
    assert not (entorno_oficina.dir_procesados / "facturas" / "factura_mala.txt").exists()
    assert leer_facturas_excel(entorno_oficina.ruta_excel) == []


def test_pipeline_aisla_excepcion_inesperada_y_continua_lote(
    entorno_oficina: ConfiguracionOficina,
    monkeypatch,
) -> None:
    f1 = entorno_oficina.dir_entrada / "a_factura_falla.txt"
    f1.write_text("Factura con datos suficientes.", encoding="utf-8")
    f2 = entorno_oficina.dir_entrada / "b_apunte_ok.txt"
    f2.write_text("Apuntes claros sobre sistemas distribuidos en Python.", encoding="utf-8")

    def fallar_factura(*_: object, **__: object):
        raise RuntimeError("Fallo inesperado en lector")

    monkeypatch.setattr("src.pipeline.procesar_factura", fallar_factura)

    def manejar_json(prompt: str, *_: object) -> dict:
        if "Clasifica" in prompt:
            if "a_factura_falla" in prompt:
                return {"categoria": "factura", "confianza": 0.98, "razon": "Factura"}
            return {"categoria": "documento", "confianza": 0.98, "razon": "Documento"}
        return {
            "titulo": "Sistemas Distribuidos",
            "resumen": [f"Punto {i}" for i in range(1, 11)],
            "preguntas": [
                {"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)
            ],
        }

    ia = FakeClienteIA(manejador_json=manejar_json)
    resultados = procesar_entrada(config=entorno_oficina, ia=ia)

    assert len(resultados) == 2
    por_nombre = {r["archivo"]: r for r in resultados}
    assert por_nombre["a_factura_falla.txt"]["estado"] == "error"
    assert (entorno_oficina.dir_revisar / "a_factura_falla.txt").exists()
    assert not (entorno_oficina.dir_procesados / "facturas" / "a_factura_falla.txt").exists()

    assert por_nombre["b_apunte_ok.txt"]["estado"] == "ok"
    assert (entorno_oficina.dir_resumenes / "b_apunte_ok_resumen.md").exists()


def test_pipeline_webhook_facturas_y_tickets(entorno_oficina: ConfiguracionOficina) -> None:
    # Configuración aislada para verificar destinos y adjunto sin red.
    factura_path = entorno_oficina.dir_entrada / "factura.txt"
    ticket_path = entorno_oficina.dir_entrada / "ticket.txt"
    factura_path.write_text("CFDI folio fiscal RFC ABCD123456XYZ Factura", encoding="utf-8")
    ticket_path.write_text("Ticket caja de venta", encoding="utf-8")
    llamadas = []
    hooks = DespachadorWebhooks(ConfiguracionWebhooks(webhook_facturas_url="https://fact.test", webhook_tickets_url="https://ticket.test"), lambda url,payload,headers,timeout: (llamadas.append((url,payload)) or (200,"ok")))
    def manejar(prompt, ruta_imagen=None, sistema=""):
        if "Clasifica el siguiente archivo" in prompt:
            return {"categoria":"factura" if "factura.txt" in prompt else "ticket", "confianza":.99,"razon":"clasificado"}
        return {"fecha":"2026-12-01","proveedor":"Test","subtotal":100,"impuestos":0,"total":100}
    ia=FakeClienteIA(manejador_json=manejar)
    procesar_archivo(factura_path, entorno_oficina, ia, hooks)
    procesar_archivo(ticket_path, entorno_oficina, ia, hooks)
    assert [x[0] for x in llamadas] == ["https://fact.test", "https://ticket.test"]
    assert llamadas[1][1]["archivo"]["incluido"] is True
    assert llamadas[1][1]["comprobante"]["categoria"] == "tickets"


def test_pipeline_error_webhook_resguarda(entorno_oficina: ConfiguracionOficina) -> None:
    p=entorno_oficina.dir_entrada/"factura.txt"
    p.write_text("CFDI folio fiscal RFC ABCD123456XYZ Factura", encoding="utf-8")
    hooks=DespachadorWebhooks(ConfiguracionWebhooks(webhook_facturas_url="https://fact.test",webhook_reintentos=0),lambda *a:(400,"no"))
    def manejar(prompt,*_):
        if "Clasifica el siguiente archivo" in prompt: return {"categoria":"factura","confianza":.99,"razon":"factura"}
        return {"fecha":"2026-12-01","proveedor":"Test","subtotal":100,"impuestos":0,"total":100}
    resultado=procesar_archivo(p,entorno_oficina,FakeClienteIA(manejador_json=manejar),hooks)
    assert resultado["estado"]=="revisar"
    assert (entorno_oficina.dir_revisar/"factura.txt").exists()
