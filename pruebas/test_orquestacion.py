"""Pruebas unitarias y de integración para el subsistema de orquestación multiagente."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

import pytest

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.core.orquestacion import (
    ConfiguracionAgente,
    TareaOrquestacion,
    seleccionar_agente_para_tarea,
    validar_agente,
    validar_grafo_tareas,
)
from src.main import main as cli_main
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen import leer_facturas_excel
from src.servicios.almacen_orquestacion import AlmacenOrquestacion
from src.servicios.ia import ConfiguracionIA, ErrorServicioIA, LimiteGastoExcedidoError
from src.servicios.orquestador import (
    ErrorEjecucionTarea,
    ErrorOrquestacion,
    OrquestadorMultiagente,
)
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"


def _ia_completa() -> FakeClienteIA:
    def manejar_json(prompt: str, ruta_imagen: Path | None, sistema: str) -> dict[str, Any]:
        if "Clasifica el siguiente archivo" in prompt:
            if "factura_" in prompt:
                return {"categoria": "factura", "confianza": 0.98, "razon": "Es factura"}
            if "ticket_" in prompt:
                return {"categoria": "ticket", "confianza": 0.96, "razon": "Es ticket"}
            if "apuntes_" in prompt:
                return {"categoria": "documento", "confianza": 0.97, "razon": "Apuntes"}
            return {"categoria": "revisar", "confianza": 0.25, "razon": "Dudoso"}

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

        if "Resumen" in prompt or "resumen" in prompt.lower() and "preguntas" in prompt.lower():
            return {
                "titulo": "Arquitectura Hexagonal en Python",
                "resumen": [f"Idea clave {i} sobre arquitectura hexagonal." for i in range(1, 11)],
                "preguntas": [
                    {"pregunta": f"¿Pregunta {i}?", "respuesta": f"Respuesta detallada {i}."}
                    for i in range(1, 6)
                ],
            }

        return {
            "resumen": "Análisis completado correctamente.",
            "hallazgos": ["Sin anomalías críticas"],
            "acciones": ["Archivar reporte"],
        }

    return FakeClienteIA(manejador_json=manejar_json)


# ── Pruebas de dominio y validación pura ──────────────────────────────────


def test_validar_agente_campos_y_rangos() -> None:
    valido = ConfiguracionAgente(
        id="auditor_fiscal",
        nombre="Auditor Fiscal",
        rol="auditor",
        capacidades=["auditoria"],
    )
    assert validar_agente(valido) == (True, "")

    casos_invalidos = [
        ConfiguracionAgente(id="Invalido Con Espacios", nombre="X", rol="r", capacidades=["a"]),
        ConfiguracionAgente(id="ok_id", nombre="", rol="r", capacidades=["a"]),
        ConfiguracionAgente(id="ok_id", nombre="X", rol="", capacidades=["a"]),
        ConfiguracionAgente(id="ok_id", nombre="X", rol="r", capacidades=[]),
        ConfiguracionAgente(id="ok_id", nombre="X", rol="r", capacidades=["a"], tipo_ejecutor="desconocido"),
        ConfiguracionAgente(id="ok_id", nombre="X", rol="r", capacidades=["a"], politica_fallo="inventada"),
        ConfiguracionAgente(id="ok_id", nombre="X", rol="r", capacidades=["a"], max_reintentos=-1),
        ConfiguracionAgente(id="ok_id", nombre="X", rol="r", capacidades=["a"], timeout_segundos=0),
    ]
    for ag in casos_invalidos:
        ok, msg = validar_agente(ag)
        assert ok is False
        assert msg


def test_validar_grafo_tareas_ciclos_y_orden_topologico() -> None:
    t1 = TareaOrquestacion(id="a", titulo="Paso A", capacidad_requerida="analisis")
    t2 = TareaOrquestacion(id="b", titulo="Paso B", capacidad_requerida="auditoria", depende_de=["a"])
    t3 = TareaOrquestacion(id="c", titulo="Paso C", capacidad_requerida="sintesis", depende_de=["b"])
    ok, msg, orden = validar_grafo_tareas([t3, t1, t2])
    assert ok is True
    assert msg == ""
    assert orden == ["a", "b", "c"]

    # Ciclo A -> B -> A
    c1 = TareaOrquestacion(id="a", titulo="A", capacidad_requerida="x", depende_de=["b"])
    c2 = TareaOrquestacion(id="b", titulo="B", capacidad_requerida="x", depende_de=["a"])
    ok_ciclo, msg_ciclo, _ = validar_grafo_tareas([c1, c2])
    assert ok_ciclo is False
    assert "ciclo" in msg_ciclo.lower()

    # Dependencia inexistente
    m1 = TareaOrquestacion(id="a", titulo="A", capacidad_requerida="x", depende_de=["fantasma"])
    ok_missing, msg_missing, _ = validar_grafo_tareas([m1])
    assert ok_missing is False
    assert "inexistente" in msg_missing.lower()


def test_seleccion_agente_por_prioridad_y_estado() -> None:
    ag_deshab = ConfiguracionAgente(
        id="primero_apagado", nombre="Apagado", rol="r", capacidades=["analisis"], habilitado=False, prioridad=1
    )
    ag_lento = ConfiguracionAgente(
        id="respaldo", nombre="Respaldo", rol="r", capacidades=["analisis"], habilitado=True, prioridad=30
    )
    ag_rapido = ConfiguracionAgente(
        id="principal", nombre="Principal", rol="r", capacidades=["analisis"], habilitado=True, prioridad=5
    )
    tarea = TareaOrquestacion(id="t1", titulo="Analizar", capacidad_requerida="analisis")
    elegido, motivo = seleccionar_agente_para_tarea(tarea, [ag_deshab, ag_lento, ag_rapido])
    assert elegido is not None
    assert elegido.id == "principal"
    assert motivo == "enrutamiento_capacidad"

    # Si excluimos principal, cae a respaldo
    elegido2, motivo2 = seleccionar_agente_para_tarea(
        tarea, [ag_deshab, ag_lento, ag_rapido], excluir_ids={"principal"}
    )
    assert elegido2 is not None
    assert elegido2.id == "respaldo"
    assert motivo2 == "fallback_capacidad"


# ── Pruebas de catálogo y persistencia SQLite ─────────────────────────────


def test_catalogo_agentes_crud_y_persistencia(entorno_oficina: ConfiguracionOficina) -> None:
    orq = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa())
    agentes = orq.listar_agentes()
    ids = {a.id for a in agentes}
    assert {"organizador", "lector_facturas", "generador_resumenes", "enrutador", "analista_ia"} <= ids

    custom = orq.registrar_agente(
        {
            "id": "auditor_custom",
            "nombre": "Auditor Custom",
            "rol": "auditor",
            "capacidades": ["auditoria", "revision_especial"],
            "prioridad": 5,
            "max_reintentos": 3,
            "politica_fallo": "delegar",
        }
    )
    assert custom.id == "auditor_custom"

    actualizado = orq.actualizar_agente("auditor_custom", {"habilitado": False, "prioridad": 99})
    assert actualizado.habilitado is False
    assert actualizado.prioridad == 99

    # Verificar persistencia abriendo una segunda instancia sobre el mismo archivo SQLite
    orq_reabierto = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa())
    recuperado = orq_reabierto.obtener_agente("auditor_custom")
    assert recuperado is not None
    assert recuperado.habilitado is False
    assert recuperado.prioridad == 99

    # No permite eliminar agentes del sistema
    with pytest.raises(ValueError, match="sistema"):
        orq_reabierto.eliminar_agente("organizador")

    assert orq_reabierto.eliminar_agente("auditor_custom") is True
    assert orq_reabierto.obtener_agente("auditor_custom") is None


# ── Pruebas de coordinación DAG, concurrencia y paso de contexto ──────────


def test_coordinacion_dag_paralela_y_dependencias(entorno_oficina: ConfiguracionOficina) -> None:
    orq = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa(), max_concurrencia=2)
    orq.registrar_agente(
        {
            "id": "extractor_rapido",
            "nombre": "Extractor",
            "rol": "extractor",
            "capacidades": ["extraccion_a", "extraccion_b"],
            "tipo_ejecutor": "personalizado",
            "prioridad": 1,
        }
    )

    ejecutadas: list[str] = []

    def exec_personalizado(tarea: TareaOrquestacion, agente: ConfiguracionAgente, deps: dict[str, Any]) -> dict[str, Any]:
        ejecutadas.append(tarea.id)
        if tarea.id in ("rama_a", "rama_b"):
            time.sleep(0.05)
            return {"valor": 10 if tarea.id == "rama_a" else 25}
        return {"deps_recibidas": deps}

    orq.registrar_ejecutor("extractor_rapido", exec_personalizado)

    ejecucion = orq.crear_ejecucion(
        titulo="Flujo paralelo con consolidación",
        objetivo="Ejecutar ramas A y B en paralelo y consolidar con Analista IA",
        tareas=[
            {"id": "rama_a", "titulo": "Extraer A", "capacidad_requerida": "extraccion_a"},
            {"id": "rama_b", "titulo": "Extraer B", "capacidad_requerida": "extraccion_b"},
            {
                "id": "consolidar",
                "titulo": "Consolidar hallazgos",
                "capacidad_requerida": "analisis",
                "depende_de": ["rama_a", "rama_b"],
                "entrada": {"instruccion": "Consolida las ramas A y B"},
            },
        ],
    )
    resultado = orq.ejecutar(ejecucion.id)

    assert resultado.estado == "completada"
    assert ejecutadas.index("rama_a") < 2 and ejecutadas.index("rama_b") < 2
    t_cons = next(t for t in resultado.tareas if t.id == "consolidar")
    assert t_cons.estado == "completada"
    assert t_cons.agente_id == "analista_ia"
    assert t_cons.resultado is not None
    assert "salida" in t_cons.resultado
    stats = resultado.calcular_estadisticas()
    assert stats["progreso_pct"] == 100.0
    assert stats["por_estado"]["completada"] == 3

    eventos = orq.listar_eventos(ejecucion.id)
    tipos_eventos = [e.tipo_evento for e in eventos]
    assert "ejecucion_creada" in tipos_eventos
    assert "tarea_asignada" in tipos_eventos
    assert "tarea_completada" in tipos_eventos
    assert "ejecucion_finalizada" in tipos_eventos


# ── Pruebas de manejo de fallos: reintentos, timeout, fallback y bloqueo ──


def test_manejo_fallos_reintentos_y_delegacion_a_respaldo(entorno_oficina: ConfiguracionOficina) -> None:
    orq = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa(), espera_reintento=0.0)
    orq.registrar_agente(
        {
            "id": "agente_primario",
            "nombre": "Primario Inestable",
            "rol": "especialista",
            "capacidades": ["auditoria_especial"],
            "tipo_ejecutor": "personalizado",
            "prioridad": 1,
            "max_reintentos": 1,
            "politica_fallo": "delegar",
        }
    )
    orq.registrar_agente(
        {
            "id": "agente_respaldo",
            "nombre": "Respaldo Confiable",
            "rol": "especialista",
            "capacidades": ["auditoria_especial"],
            "tipo_ejecutor": "personalizado",
            "prioridad": 20,
            "max_reintentos": 1,
            "politica_fallo": "fallar",
        }
    )

    llamadas_primario = 0

    def falla_primario(*_: Any) -> dict[str, Any]:
        nonlocal llamadas_primario
        llamadas_primario += 1
        raise ErrorServicioIA("Fallo temporal del primario")

    def exito_respaldo(tarea: TareaOrquestacion, *_: Any) -> dict[str, Any]:
        return {"resuelto_por": "agente_respaldo", "tarea": tarea.id}

    orq.registrar_ejecutor("agente_primario", falla_primario)
    orq.registrar_ejecutor("agente_respaldo", exito_respaldo)

    ej = orq.crear_ejecucion(
        titulo="Prueba de failover",
        tareas=[
            {
                "id": "t_aud",
                "titulo": "Auditoría con fallback",
                "capacidad_requerida": "auditoria_especial",
            }
        ],
    )
    res = orq.ejecutar(ej.id)

    assert llamadas_primario == 2  # 1 intento inicial + 1 reintento
    assert res.estado == "completada"
    t = res.tareas[0]
    assert t.estado == "completada"
    assert t.agente_id == "agente_respaldo"
    assert t.intentos == 3
    assert "agente_primario" in t.agentes_intentados
    assert t.resultado == {"resuelto_por": "agente_respaldo", "tarea": "t_aud"}

    tipos = [e.tipo_evento for e in orq.listar_eventos(ej.id)]
    assert "tarea_reintento" in tipos
    assert "tarea_delegada" in tipos
    assert "tarea_completada" in tipos


def test_manejo_fallos_timeout_bloqueo_y_reintento_selectivo(entorno_oficina: ConfiguracionOficina) -> None:
    orq = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa())
    debe_tardar = True

    orq.registrar_agente(
        {
            "id": "lento_agent",
            "nombre": "Agente Lento",
            "rol": "proceso",
            "capacidades": ["lento"],
            "tipo_ejecutor": "personalizado",
            "prioridad": 1,
            "max_reintentos": 0,
            "timeout_segundos": 0.05,
            "politica_fallo": "fallar",
        }
    )

    def ejec_lento(*_: Any) -> dict[str, Any]:
        if debe_tardar:
            time.sleep(0.25)
        return {"ok": True}

    orq.registrar_ejecutor("lento_agent", ejec_lento)

    ej = orq.crear_ejecucion(
        titulo="Timeout y recuperación",
        tareas=[
            {"id": "t0", "titulo": "Paso previo", "capacidad_requerida": "analisis"},
            {"id": "t1", "titulo": "Paso lento", "capacidad_requerida": "lento", "depende_de": ["t0"]},
            {"id": "t2", "titulo": "Paso dependiente", "capacidad_requerida": "analisis", "depende_de": ["t1"]},
        ],
    )
    res = orq.ejecutar(ej.id)

    assert res.estado == "completada_parcial"
    por_id = {t.id: t for t in res.tareas}
    assert por_id["t0"].estado == "completada"
    assert por_id["t1"].estado == "fallida"
    assert por_id["t1"].tipo_error == "TimeoutError"
    assert por_id["t2"].estado == "bloqueada"

    # Ahora corregimos el problema y reintentamos sin repetir t0
    llamadas_ia_antes = len(orq.ia.llamadas)  # type: ignore[attr-defined]
    debe_tardar = False
    res_reint = orq.reintentar_ejecucion(ej.id)
    assert res_reint.estado == "completada"
    por_id_2 = {t.id: t for t in res_reint.tareas}
    assert por_id_2["t0"].intentos == 1  # No se re-ejecutó t0
    assert por_id_2["t1"].estado == "completada"
    assert por_id_2["t2"].estado == "completada"
    assert len(orq.ia.llamadas) == llamadas_ia_antes + 1  # type: ignore[attr-defined]


def test_limite_gasto_no_reintenta_y_politica_revisar_resguarda_archivo(
    entorno_oficina: ConfiguracionOficina,
) -> None:
    archivo = entorno_oficina.dir_entrada / "comprobante_fallo.pdf"
    archivo.write_bytes(b"%PDF-1.4 contenido")

    def ia_limite(*_: Any) -> dict[str, Any]:
        raise LimiteGastoExcedidoError("Límite de gasto alcanzado")

    orq_lim = OrquestadorMultiagente(
        config=entorno_oficina,
        ia=FakeClienteIA(manejador_json=ia_limite),
    )
    ej = orq_lim.crear_ejecucion(
        titulo="Corte por límite",
        tareas=[{"id": "t1", "titulo": "Analizar", "capacidad_requerida": "analisis"}],
    )
    res = orq_lim.ejecutar(ej.id)
    assert res.estado == "fallida"
    assert res.tareas[0].intentos == 1  # No reintentó al exceder presupuesto
    assert res.tareas[0].tipo_error == "LimiteGastoExcedidoError"

    # Política revisar resguarda archivo sin borrarlo
    orq_rev = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa())
    orq_rev.registrar_agente(
        {
            "id": "clasif_falla",
            "nombre": "Clasificador que falla",
            "rol": "clasificador",
            "capacidades": ["clasif_segura"],
            "tipo_ejecutor": "personalizado",
            "prioridad": 1,
            "max_reintentos": 0,
            "politica_fallo": "revisar",
        }
    )
    orq_rev.registrar_ejecutor(
        "clasif_falla",
        lambda *_: (_ for _ in ()).throw(ErrorEjecucionTarea("Ilegible", recuperable=False)),
    )
    ej_rev = orq_rev.crear_ejecucion(
        titulo="Resguardo ante fallo",
        tareas=[
            {
                "id": "t_rev",
                "titulo": "Clasificar seguro",
                "capacidad_requerida": "clasif_segura",
                "entrada": {"ruta_archivo": str(archivo)},
            }
        ],
    )
    res_rev = orq_rev.ejecutar(ej_rev.id)
    assert res_rev.estado == "revisar"
    assert not archivo.exists()
    assert (entorno_oficina.dir_revisar / "comprobante_fallo.pdf").exists()


# ── Recuperación ante reinicio / crash ────────────────────────────────────


def test_recuperacion_ejecucion_interrumpida_desde_sqlite(entorno_oficina: ConfiguracionOficina) -> None:
    almacen = AlmacenOrquestacion(entorno_oficina.ruta_db_orquestacion)
    orq1 = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa(), almacen=almacen)

    ej = orq1.crear_ejecucion(
        titulo="Ejecución interrumpida",
        tareas=[
            {"id": "paso1", "titulo": "Paso 1", "capacidad_requerida": "analisis"},
            {"id": "paso2", "titulo": "Paso 2", "capacidad_requerida": "auditoria", "depende_de": ["paso1"]},
        ],
    )
    # Simulamos que paso1 terminó y paso2 quedó en_progreso antes de un reinicio abrupto
    almacen.actualizar_ejecucion(ej.id, estado="en_progreso", iniciado_en="2026-12-11T10:00:00+00:00")
    t1, t2 = ej.tareas[0], ej.tareas[1]
    t1.estado = "completada"
    t1.agente_id = "analista_ia"
    t1.intentos = 1
    t1.resultado = {"resumen": "Paso 1 listo"}
    almacen.guardar_tarea(t1)

    t2.estado = "en_progreso"
    t2.agente_id = "analista_ia"
    t2.intentos = 1
    almacen.guardar_tarea(t2)

    # Reinicio con nueva instancia
    orq2 = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa())
    recuperadas = orq2.recuperar_interrumpidas()
    assert ej.id in recuperadas

    ej_rec = orq2.obtener_ejecucion(ej.id)
    assert ej_rec is not None
    assert ej_rec.estado == "pendiente"
    assert ej_rec.tareas[0].estado == "completada"
    assert ej_rec.tareas[1].estado == "pendiente"

    # Al reanudar, solo ejecuta paso2
    ej_final = orq2.ejecutar(ej.id)
    assert ej_final.estado == "completada"
    assert ej_final.tareas[0].intentos == 1
    assert ej_final.tareas[1].intentos == 2


# ── Orquestación punta a punta sobre archivos de entrada/ ─────────────────


def test_orquestar_entrada_punta_a_punta_cinco_archivos(entorno_oficina: ConfiguracionOficina) -> None:
    for archivo in DIR_MUESTRAS.iterdir():
        if archivo.is_file():
            shutil.copy2(archivo, entorno_oficina.dir_entrada / archivo.name)

    webhooks = DespachadorWebhooks(
        config=ConfiguracionWebhooks(webhook_facturas_url="https://hooks.example/facturas"),
        transport=lambda url, payload, headers, timeout: (200, '{"ok":true}'),
        espera_reintento=0,
    )
    orq = OrquestadorMultiagente(config=entorno_oficina, ia=_ia_completa(), webhooks=webhooks)
    ejecuciones = orq.orquestar_entrada()

    assert len(ejecuciones) == 5
    por_archivo = {e.contexto["nombre_archivo"]: e for e in ejecuciones}
    assert por_archivo["factura_texto_real.pdf"].estado == "completada"
    assert por_archivo["factura_escaneada_real.pdf"].estado == "completada"
    assert por_archivo["ticket_cafe_real.png"].estado == "completada"
    assert por_archivo["apuntes_arquitectura_largo.txt"].estado == "completada"
    assert por_archivo["archivo_dudoso.dat"].estado == "revisar"

    # Verificar que factura_texto_real ejecutó clasificar -> extraer_factura -> enrutar
    ids_tareas_factura = [t.id for t in por_archivo["factura_texto_real.pdf"].tareas]
    assert ids_tareas_factura == ["clasificar", "extraer_factura", "enrutar"]
    enr_res = por_archivo["factura_texto_real.pdf"].tareas[2].resultado
    assert enr_res is not None and enr_res["webhook_enviado"] is True

    filas = leer_facturas_excel(entorno_oficina.ruta_excel)
    assert len(filas) == 3
    assert (entorno_oficina.dir_resumenes / "apuntes_arquitectura_largo_resumen.md").exists()


# ── Pruebas de API REST (escritorio/servidor.py) y CLI (--orquestar) ──────


def test_endpoints_api_agentes_y_orquestacion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    def _ia_servidor() -> FakeClienteIA:
        ia = _ia_completa()
        ia.config = ConfiguracionIA(proveedor="ollama")  # type: ignore[attr-defined]
        ia.llamadas_realizadas = 0  # type: ignore[attr-defined]
        ia.gasto_estimado_usd = 0.0  # type: ignore[attr-defined]
        return ia

    monkeypatch.setattr(servidor, "_ia", _ia_servidor)
    monkeypatch.setattr(
        servidor,
        "_webhooks",
        lambda: DespachadorWebhooks(
            config=ConfiguracionWebhooks(),
            transport=lambda url, payload, headers, timeout: (200, "{}"),
            espera_reintento=0,
        ),
    )

    # Estado inicial incluye métricas de orquestación
    est = servidor.estado()
    assert est["agentes_activos_count"] == 5
    assert est["ejecuciones_count"] == 0

    # CRUD de agentes
    nuevo = servidor.crear_agente(
        {
            "id": "auditor_api",
            "nombre": "Auditor API",
            "rol": "auditor",
            "capacidades": ["auditoria_api"],
        }
    )
    assert nuevo["id"] == "auditor_api"

    with pytest.raises(servidor.HTTPException) as exc_dup:
        servidor.crear_agente(
            {
                "id": "auditor_api",
                "nombre": "Duplicado",
                "rol": "auditor",
                "capacidades": ["auditoria_api"],
            }
        )
    assert exc_dup.value.status_code == 409

    editado = servidor.actualizar_agente("auditor_api", {"habilitado": False, "prioridad": 5})
    assert editado["habilitado"] is False
    assert editado["prioridad"] == 5

    assert servidor.eliminar_agente("auditor_api") == {"ok": True, "id": "auditor_api"}

    # Crear y ejecutar plan multiagente vía API
    resp_plan = servidor.crear_y_ejecutar_plan(
        {
            "titulo": "Plan vía API",
            "objetivo": "Probar coordinación",
            "tareas": [
                {"id": "p1", "titulo": "Analizar", "capacidad_requerida": "analisis"},
                {"id": "p2", "titulo": "Auditar", "capacidad_requerida": "auditoria", "depende_de": ["p1"]},
            ],
        }
    )
    ej_id = resp_plan["ejecucion"]["id"]
    assert resp_plan["ejecucion"]["estado"] == "completada"
    assert len(resp_plan["eventos"]) >= 4

    det = servidor.detalle_ejecucion(ej_id)
    assert det["ejecucion"]["id"] == ej_id
    assert len(servidor.listar_ejecuciones()) == 1

    # Orquestar archivos de entrada vía API
    muestra = DIR_MUESTRAS / "factura_texto_real.pdf"
    shutil.copy2(muestra, config.dir_entrada / muestra.name)
    resp_arch = servidor.orquestar_archivos_entrada()
    assert len(resp_arch["ejecuciones"]) == 1
    assert resp_arch["ejecuciones"][0]["estado"] == "completada"


def test_cli_orquestar_procesa_entrada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    archivo = config.dir_entrada / "apuntes_cli.txt"
    archivo.write_text("Documento extenso de prueba sobre sistemas multiagente y tolerancia a fallos.", encoding="utf-8")

    ia = _ia_completa()
    ia.config = ConfiguracionIA(proveedor="ollama")  # type: ignore[attr-defined]
    monkeypatch.setattr("src.main.crear_cliente_ia", lambda env_path=None: ia)

    codigo = cli_main(["--raiz", str(tmp_path), "--orquestar"])
    salida = capsys.readouterr().out

    assert codigo == 0
    assert "Orquestados 1 flujo(s) multiagente" in salida
    assert "apuntes_cli.txt" in salida
    assert (config.dir_resumenes / "apuntes_cli_resumen.md").exists()
    assert config.ruta_db_orquestacion.exists()
