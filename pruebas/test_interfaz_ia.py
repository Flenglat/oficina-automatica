"""Pruebas integrales para la interfaz intuitiva de IA:
- Conversación junto con resultados editables
- Trazabilidad del agente y entradas usadas
- Previsualizar / aprobar / rechazar / deshacer acciones
- Flujos mejorados (vista previa, edición de gastos/resúmenes, revisión y reclasificación)
"""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen import leer_facturas_excel
from src.servicios.ia import ErrorServicioIA
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


@pytest.fixture
def entorno_servidor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    ia = FakeClienteIA()

    def responder(prompt: str, ruta_imagen: Path | None, sistema: str):
        if "Clasifica el siguiente archivo" in prompt:
            if "factura_" in prompt:
                return {"categoria": "factura", "confianza": 0.96, "razon": "Contiene RFC y desglose fiscal."}
            if "apuntes_" in prompt:
                return {"categoria": "documento", "confianza": 0.95, "razon": "Texto largo de apuntes."}
            return {"categoria": "revisar", "confianza": 0.35, "razon": "Contenido ambiguo."}

        if "Extrae los datos contables" in prompt:
            return {
                "fecha": "2026-12-05",
                "proveedor": "Papelería Lumen S.A. de C.V.",
                "subtotal": 100.0,
                "impuestos": 16.0,
                "total": 116.0,
            }

        if "A partir del siguiente contenido, genera material de estudio" in prompt:
            return {
                "titulo": "Resumen de Arquitectura",
                "resumen": [f"Idea clave número {i}." for i in range(1, 11)],
                "preguntas": [
                    {"pregunta": f"¿Pregunta {i}?", "respuesta": f"Respuesta {i}."}
                    for i in range(1, 6)
                ],
            }

        if "Eres el Asistente de Oficina Automática" in prompt:
            return {
                "respuesta": "Revisé el gasto #1 y propongo corregir el total para que cuadre con subtotal + IVA.",
                "razonamiento": "Comparé subtotal (100.00) + impuestos (16.00) = 116.00.",
                "acciones_propuestas": [
                    {
                        "tipo": "actualizar_gasto",
                        "titulo": "Ajustar proveedor del gasto #1",
                        "descripcion": "Actualiza nombre comercial completo.",
                        "datos": {
                            "indice": 0,
                            "fecha": "2026-12-05",
                            "proveedor": "Papelería Lumen Editada S.A.",
                            "subtotal": 100.0,
                            "impuestos": 16.0,
                            "total": 116.0,
                            "categoria": "facturas",
                        },
                    }
                ],
                "resultado_enfocado": {"vista": "gastos", "indice": 0, "nombre": None},
            }
        return {}

    ia.manejador_json = responder
    monkeypatch.setattr(servidor, "_ia", lambda: ia)

    def wh_factory():
        cfg = ConfiguracionWebhooks.desde_entorno(
            env_path=tmp_path / ".env",
            config_json_path=config.ruta_config_webhooks,
        )
        return DespachadorWebhooks(
            config=cfg,
            transport=lambda url, payload, headers, timeout: (200, '{"ok":true}'),
            espera_reintento=0,
        )

    monkeypatch.setattr(servidor, "_webhooks", wh_factory)
    return config, ia


def test_previsualizar_aprobar_editar_y_deshacer_entrada(entorno_servidor):
    config, _ = entorno_servidor
    muestra = DIR_MUESTRAS / "factura_texto_real.pdf"
    shutil.copy2(muestra, config.dir_entrada / muestra.name)

    # 1. Previsualizar no mueve archivos ni escribe en gastos.xlsx
    prev_res = servidor.previsualizar_entrada({})
    assert len(prev_res["propuestas"]) == 1
    propuesta = prev_res["propuestas"][0]
    accion = propuesta["accion"]
    assert accion["estado"] == "pendiente"
    assert accion["tipo"] == "procesar_archivo"
    assert (config.dir_entrada / muestra.name).exists()
    assert leer_facturas_excel(config.ruta_excel) == []
    assert len(accion["entradas_usadas"]) == 1
    assert accion["entradas_usadas"][0]["nombre"] == muestra.name
    assert len(propuesta["traza"]["pasos"]) >= 2

    # 2. Aprobar con edición previa del usuario (override de proveedor)
    aprob = servidor.aprobar_accion(
        accion["id"],
        {"datos": {"proveedor": "Proveedor Verificado por Usuario"}},
    )
    assert aprob["ok"] is True
    assert aprob["accion"]["estado"] == "aprobada"
    assert aprob["accion"]["reversible"] is True
    assert not (config.dir_entrada / muestra.name).exists()
    assert (config.dir_procesados / "facturas" / muestra.name).exists()

    gastos = leer_facturas_excel(config.ruta_excel)
    assert len(gastos) == 1
    assert gastos[0]["proveedor"] == "Proveedor Verificado por Usuario"

    # 3. Deshacer devuelve el archivo a entrada/ y elimina la fila recién insertada en gastos.xlsx
    desh = servidor.deshacer_accion_endpoint(accion["id"])
    assert desh["ok"] is True
    assert desh["accion"]["estado"] == "deshecha"
    assert (config.dir_entrada / muestra.name).exists()
    assert not (config.dir_procesados / "facturas" / muestra.name).exists()
    assert leer_facturas_excel(config.ruta_excel) == []


def test_asistente_conversacional_propone_acciones_con_traza_y_entradas(entorno_servidor):
    config, _ = entorno_servidor
    muestra = DIR_MUESTRAS / "factura_texto_real.pdf"
    shutil.copy2(muestra, config.dir_entrada / muestra.name)
    servidor.procesar_todo()

    # Consultar al asistente con el gasto #0 seleccionado
    resp = servidor.asistente_mensaje(
        {
            "mensaje": "Revisa el gasto de Papelería Lumen y corrige el nombre del proveedor.",
            "contexto_seleccionado": {"tipo": "gasto", "indice": 0},
        }
    )
    assert "cuadre" in resp["respuesta"].lower() or "gasto #1" in resp["respuesta"].lower()
    assert len(resp["entradas_usadas"]) >= 1
    assert any("gastos.xlsx" in e.get("ruta", "") for e in resp["entradas_usadas"])
    assert resp["traza"]["origen"] == "asistente"
    assert len(resp["traza"]["pasos"]) == 2
    assert len(resp["acciones_propuestas"]) == 1

    prop = resp["acciones_propuestas"][0]
    assert prop["estado"] == "pendiente"
    assert prop["tipo"] == "actualizar_gasto"
    assert any(c["campo"] == "proveedor" for c in prop["previsualizacion"]["cambios"])

    # Antes de aprobar, el Excel conserva el nombre original
    assert leer_facturas_excel(config.ruta_excel)[0]["proveedor"] == "Papelería Lumen S.A. de C.V."

    # Aprobar y luego deshacer desde el endpoint de última acción
    servidor.aprobar_accion(prop["id"], {})
    assert leer_facturas_excel(config.ruta_excel)[0]["proveedor"] == "Papelería Lumen Editada S.A."

    servidor.deshacer_ultima_endpoint()
    assert leer_facturas_excel(config.ruta_excel)[0]["proveedor"] == "Papelería Lumen S.A. de C.V."


def test_asistente_maneja_error_ia_sin_romper(entorno_servidor):
    config, ia = entorno_servidor

    def fallar(*_args, **_kwargs):
        raise ErrorServicioIA("Ollama no disponible")

    ia.manejador_json = fallar
    resp = servidor.asistente_mensaje({"mensaje": "¿Qué hay en entrada?"})
    assert "No se pudo conectar" in resp["respuesta"]
    assert resp["traza"]["estado"] == "error"
    assert len(resp["entradas_usadas"]) >= 1


def test_edicion_directa_y_deshacer_resumen_sin_borrar_archivos(entorno_servidor):
    config, _ = entorno_servidor
    doc = DIR_MUESTRAS / "apuntes_arquitectura_largo.txt"
    shutil.copy2(doc, config.dir_entrada / doc.name)
    servidor.procesar_todo()

    resumenes = servidor.listar_resumenes()
    assert len(resumenes) == 1
    nombre_md = resumenes[0]["nombre"]
    contenido_original = resumenes[0]["contenido"]

    # Editar resumen directamente
    editado = servidor.editar_resumen(
        nombre_md,
        {
            "titulo": "Arquitectura Editada",
            "lineas": [f"Línea editada {i}" for i in range(1, 11)],
            "preguntas": [
                {"pregunta": f"¿P{i} editada?", "respuesta": f"R{i} editada."}
                for i in range(1, 6)
            ],
        },
    )
    assert editado["previsualizado"] is False
    assert "Arquitectura Editada" in (config.dir_resumenes / nombre_md).read_text(encoding="utf-8")

    # Deshacer restaura contenido anterior y respalda la versión editada sin borrar
    servidor.deshacer_accion_endpoint(editado["accion"]["id"])
    assert (config.dir_resumenes / nombre_md).read_text(encoding="utf-8") == contenido_original
    respaldos = list((config.raiz / "salida" / ".respaldo_deshacer").iterdir())
    assert len(respaldos) == 1


def test_revisar_muestra_traza_y_reclasificar_es_reversible(entorno_servidor):
    config, ia = entorno_servidor

    def responder_descuadre(prompt: str, ruta_imagen: Path | None, sistema: str):
        if "Clasifica el siguiente archivo" in prompt:
            return {"categoria": "factura", "confianza": 0.95, "razon": "Parece factura"}
        if "Extrae los datos contables" in prompt:
            return {
                "fecha": "2026-12-08",
                "proveedor": "Imprenta Descuadrada",
                "subtotal": 100.0,
                "impuestos": 16.0,
                "total": 150.0,
            }
        return {}

    ia.manejador_json = responder_descuadre
    archivo = config.dir_entrada / "descuadre.txt"
    archivo.write_text("Factura Subtotal 100 IVA 16 Total 150", encoding="utf-8")
    servidor.procesar_todo()

    pendientes = servidor.listar_revisar()
    assert len(pendientes) == 1
    assert pendientes[0]["nombre"] == "descuadre.txt"
    assert "Validación fallida" in pendientes[0]["motivo"]
    assert pendientes[0]["datos_sugeridos"]["proveedor"] == "Imprenta Descuadrada"

    # Reclasificar a documentos y rechazar una acción propuesta
    recl = servidor.reclasificar_archivo(
        {
            "nombre": "descuadre.txt",
            "ubicacion_actual": "revisar",
            "categoria_destino": "documentos",
            "previsualizar": True,
        }
    )
    assert recl["previsualizado"] is True
    rej = servidor.rechazar_accion_endpoint(recl["accion"]["id"], {"motivo": "No corresponde"})
    assert rej["accion"]["estado"] == "rechazada"
    assert (config.dir_revisar / "descuadre.txt").exists()


def test_endpoints_http_testclient_vista_previa_y_ui(entorno_servidor):
    config, _ = entorno_servidor
    muestra = DIR_MUESTRAS / "factura_texto_real.pdf"
    shutil.copy2(muestra, config.dir_entrada / muestra.name)

    client = TestClient(servidor.app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Asistente IA" in r_home.text

    r_est = client.get("/api/estado")
    assert r_est.status_code == 200
    assert "acciones_pendientes_count" in r_est.json()

    r_prev = client.get("/api/archivos/vista-previa", params={"ubicacion": "entrada", "nombre": muestra.name})
    assert r_prev.status_code == 200
    body_prev = r_prev.json()
    assert body_prev["nombre"] == muestra.name
    assert len(body_prev["extracto"]) > 10

    # Protección contra path traversal
    r_bad = client.get("/api/archivos/vista-previa", params={"ubicacion": "entrada", "nombre": "../app.py"})
    assert r_bad.status_code == 400
