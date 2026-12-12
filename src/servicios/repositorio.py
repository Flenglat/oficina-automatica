"""Repositorio unificado de persistencia: Supabase (PostgreSQL + Storage) con respaldo local."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.core.modelos import Factura
from src.pipeline import ConfiguracionOficina, _es_archivo_procesable
from src.servicios.almacen import (
    _asegurar_libro,
    _guardar_libro_atomico,
    actualizar_factura_excel,
    calcular_hash_archivo,
    eliminar_fila_excel,
    guardar_factura_excel,
    leer_facturas_excel,
    restaurar_fila_excel,
)
from src.servicios.almacen_supabase import ClienteSupabase, ErrorSupabase
from src.servicios.observabilidad import obtener_logger
from src.servicios.persistencia import escribir_bytes_atomico, escribir_texto_atomico
from src.servicios.privacidad import enmascarar_secretos
from src.servicios.trazabilidad import (
    actualizar_accion_en_almacen,
    crear_accion_propuesta,
    deshacer_accion,
    deshacer_ultima_accion,
    listar_acciones,
    listar_trazas,
    obtener_accion,
    obtener_traza_archivo,
    parsear_resumen_markdown,
    rechazar_accion,
    registrar_accion_ejecutada,
    registrar_traza,
)

_LOGGER = obtener_logger()

UBICACION_A_PREFIJO_STORAGE = {
    "entrada": "entrada",
    "facturas": "procesados/facturas",
    "tickets": "procesados/tickets",
    "documentos": "procesados/documentos",
    "revisar": "procesados/revisar",
    "resumenes": "salida/resumenes",
}


def _leer_texto_seguro(ruta: Path) -> str:
    try:
        return ruta.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ruta.read_text(encoding="latin-1")


class RepositorioOficina:
    """Coordina persistencia en Supabase (PostgreSQL + Storage) con respaldo local."""

    def __init__(
        self,
        config: ConfiguracionOficina,
        supabase: ClienteSupabase | None = None,
        user_id: str | None = None,
    ) -> None:
        self.config = config
        self.supabase = supabase
        self.user_id = str(user_id or (supabase.user_id if supabase else "") or "").strip() or None

    @property
    def usa_supabase(self) -> bool:
        return bool(self.supabase is not None and self.supabase.activo)

    def estado_persistencia(self) -> dict[str, Any]:
        if self.supabase is None:
            return {
                "modo": "local",
                "activo": False,
                "configurado": False,
                "bucket": "oficina-automatica",
                "origen": "no_configurado",
                "multiusuario": False,
                "carpeta_usuario": "",
            }
        res = self.supabase.config.resumen_seguro()
        res["multiusuario"] = bool(self.user_id or res.get("multiusuario"))
        res["carpeta_usuario"] = f"{self.user_id}/" if self.user_id else ""
        return res

    def _carpeta_local(self, ubicacion: str) -> Path:
        mapa = {
            "entrada": self.config.dir_entrada,
            "facturas": self.config.dir_procesados / "facturas",
            "tickets": self.config.dir_procesados / "tickets",
            "documentos": self.config.dir_procesados / "documentos",
            "revisar": self.config.dir_revisar,
            "resumenes": self.config.dir_resumenes,
        }
        if ubicacion not in mapa:
            raise ValueError(f"Ubicación no válida: {ubicacion}")
        return mapa[ubicacion]

    def prefijo_storage(self, ubicacion: str) -> str:
        prefijo = UBICACION_A_PREFIJO_STORAGE.get(ubicacion)
        if not prefijo:
            raise ValueError(f"Ubicación no válida para Storage: {ubicacion}")
        if self.user_id:
            return f"{self.user_id}/{prefijo}"
        return prefijo

    def ruta_storage_para(self, ubicacion: str, nombre: str) -> str:
        prefijo = self.prefijo_storage(ubicacion)
        limpio = Path(nombre).name
        return f"{prefijo}/{limpio}"

    # ── Storage helpers ──────────────────────────────────────────────────────

    def subir_archivo_storage(self, ruta_local: Path, ubicacion: str, nombre: str | None = None) -> str:
        if not self.usa_supabase or not ruta_local.is_file():
            return ""
        assert self.supabase is not None
        clave = self.ruta_storage_para(ubicacion, nombre or ruta_local.name)
        try:
            return self.supabase.subir_archivo_local(ruta_local, clave)
        except ErrorSupabase as exc:
            _LOGGER.warning(f"No se pudo subir {clave} a Supabase Storage: {enmascarar_secretos(str(exc))}")
            return ""

    def eliminar_archivo_storage(self, ubicacion: str, nombre: str) -> None:
        if not self.usa_supabase:
            return
        assert self.supabase is not None
        clave = self.ruta_storage_para(ubicacion, nombre)
        try:
            self.supabase.eliminar_archivo(clave)
        except ErrorSupabase as exc:
            _LOGGER.warning(f"No se pudo limpiar staging {clave} en Storage: {enmascarar_secretos(str(exc))}")

    def asegurar_archivo_local(self, ubicacion: str, nombre: str) -> Path:
        """Garantiza disponibilidad local descargando desde Supabase Storage si falta en disco."""
        carpeta = self._carpeta_local(ubicacion)
        ruta_local = carpeta / Path(nombre).name
        if ruta_local.is_file():
            return ruta_local
        if self.usa_supabase:
            assert self.supabase is not None
            clave = self.ruta_storage_para(ubicacion, ruta_local.name)
            try:
                contenido = self.supabase.descargar_archivo(clave)
                escribir_bytes_atomico(ruta_local, contenido)
                return ruta_local
            except ErrorSupabase as exc:
                _LOGGER.warning(
                    f"No se pudo descargar {clave} desde Supabase Storage: {enmascarar_secretos(str(exc))}"
                )
        return ruta_local

    # ── Entrada ──────────────────────────────────────────────────────────────

    def registrar_entrada_subida(self, ruta_local: Path) -> str:
        return self.subir_archivo_storage(ruta_local, "entrada", ruta_local.name)

    def listar_entrada(self) -> list[dict[str, Any]]:
        locales: dict[str, dict[str, Any]] = {}
        if self.config.dir_entrada.exists():
            for p in self.config.dir_entrada.iterdir():
                if _es_archivo_procesable(p):
                    locales[p.name] = {"nombre": p.name, "tam": p.stat().st_size, "origen": "local"}

        if self.usa_supabase:
            assert self.supabase is not None
            try:
                for obj in self.supabase.listar_objetos(self.prefijo_storage("entrada")):
                    nombre = str(obj.get("name") or "").strip()
                    if not nombre or nombre.startswith(".") or nombre.endswith("/"):
                        continue
                    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
                    tam = int(meta.get("size", 0) or 0)
                    if nombre not in locales:
                        ruta_local = self.config.dir_entrada / Path(nombre).name
                        try:
                            datos = self.supabase.descargar_archivo(
                                self.ruta_storage_para("entrada", nombre)
                            )
                            escribir_bytes_atomico(ruta_local, datos)
                            tam = len(datos)
                        except ErrorSupabase:
                            pass
                        locales[nombre] = {"nombre": nombre, "tam": tam, "origen": "supabase"}
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Fallo al listar entrada/ en Supabase Storage: {enmascarar_secretos(str(exc))}")

        return sorted(locales.values(), key=lambda x: x["nombre"].lower())

    # ── Gastos ───────────────────────────────────────────────────────────────

    def listar_gastos(self) -> list[dict[str, Any]]:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                filas = self.supabase.listar_gastos()
                return [{**f, "origen_persistencia": "supabase"} for f in filas]
            except ErrorSupabase as exc:
                _LOGGER.warning(
                    f"Fallo al leer gastos desde Supabase, usando respaldo local: {enmascarar_secretos(str(exc))}"
                )
        registros = leer_facturas_excel(self.config.ruta_excel)
        return [{**r, "indice": idx, "origen_persistencia": "local"} for idx, r in enumerate(registros)]

    def asegurar_excel_actualizado(self) -> Path:
        """Construye/actualiza `gastos.xlsx` local desde PostgreSQL si Supabase está activo."""
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                filas_pg = self.supabase.listar_gastos()
                if filas_pg or not self.config.ruta_excel.exists():
                    wb = _asegurar_libro(self.config.ruta_excel)
                    try:
                        ws = wb["Gastos"] if "Gastos" in wb.sheetnames else wb.active
                        if ws.max_row > 1:
                            ws.delete_rows(2, ws.max_row - 1)
                        for f in filas_pg:
                            ws.append(
                                [
                                    str(f.get("fecha", "")),
                                    str(f.get("proveedor", "")),
                                    round(float(f.get("subtotal", 0.0) or 0.0), 2),
                                    round(float(f.get("impuestos", 0.0) or 0.0), 2),
                                    round(float(f.get("total", 0.0) or 0.0), 2),
                                    str(f.get("archivo_origen", "")),
                                    str(f.get("hash", "")),
                                    str(f.get("registrado_en", ""))[:19].replace("T", " "),
                                    str(f.get("categoria", "facturas") or "facturas"),
                                ]
                            )
                            row_idx = ws.max_row
                            for col_m in (3, 4, 5):
                                ws.cell(row=row_idx, column=col_m).number_format = "$#,##0.00"
                        _guardar_libro_atomico(wb, self.config.ruta_excel)
                    finally:
                        wb.close()
            except ErrorSupabase as exc:
                _LOGGER.warning(f"No se pudo reconstruir Excel desde Supabase: {enmascarar_secretos(str(exc))}")

        if not self.config.ruta_excel.exists():
            wb = _asegurar_libro(self.config.ruta_excel)
            try:
                _guardar_libro_atomico(wb, self.config.ruta_excel)
            finally:
                wb.close()
        return self.config.ruta_excel

    def insertar_gasto(
        self,
        factura: Factura,
        hash_archivo: str = "",
        storage_path: str = "",
    ) -> tuple[bool, str, dict[str, Any] | None]:
        registrado_local, msg = guardar_factura_excel(factura, self.config.ruta_excel, hash_archivo)
        creado_pg: dict[str, Any] | None = None
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                reg_pg, creado_pg = self.supabase.insertar_gasto(
                    factura,
                    hash_archivo=hash_archivo,
                    storage_path=storage_path,
                )
                if reg_pg and not registrado_local:
                    msg = f"Factura guardada en Supabase PostgreSQL ({factura.proveedor})."
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Error al insertar gasto en Supabase: {enmascarar_secretos(str(exc))}")
        return registrado_local or bool(creado_pg), msg, creado_pg

    def editar_gasto(self, indice: int, factura: Factura) -> tuple[dict[str, Any], dict[str, Any]]:
        registros = self.listar_gastos()
        if indice < 0 or indice >= len(registros):
            raise IndexError(f"Gasto #{indice} no encontrado.")
        actual = registros[indice]
        despues_dict = {
            "id": actual.get("id"),
            "fecha": factura.fecha,
            "proveedor": factura.proveedor,
            "subtotal": round(float(factura.subtotal), 2),
            "impuestos": round(float(factura.impuestos), 2),
            "total": round(float(factura.total), 2),
            "archivo_origen": actual.get("archivo_origen", ""),
            "hash": actual.get("hash", ""),
            "registrado_en": actual.get("registrado_en", ""),
            "categoria": factura.categoria,
            "storage_path": actual.get("storage_path", ""),
        }

        if self.usa_supabase and actual.get("id") is not None:
            assert self.supabase is not None
            try:
                act_pg = self.supabase.actualizar_gasto(int(actual["id"]), factura)
                despues_dict.update(
                    {
                        "fecha": act_pg.get("fecha", factura.fecha),
                        "proveedor": act_pg.get("proveedor", factura.proveedor),
                        "subtotal": float(act_pg.get("subtotal", factura.subtotal)),
                        "impuestos": float(act_pg.get("impuestos", factura.impuestos)),
                        "total": float(act_pg.get("total", factura.total)),
                        "categoria": act_pg.get("categoria", factura.categoria),
                    }
                )
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Error al actualizar gasto en Supabase: {enmascarar_secretos(str(exc))}")

        # Sincronizar respaldo local Excel
        try:
            locales = leer_facturas_excel(self.config.ruta_excel)
            if 0 <= indice < len(locales):
                actualizar_factura_excel(self.config.ruta_excel, indice=indice, factura=factura)
            else:
                self.asegurar_excel_actualizado()
        except Exception:
            pass

        return actual, despues_dict

    # ── Resúmenes ────────────────────────────────────────────────────────────

    def listar_resumenes(self) -> list[dict[str, Any]]:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                items = self.supabase.listar_resumenes()
                for it in items:
                    nombre = it.get("nombre", "")
                    contenido = it.get("contenido", "")
                    if nombre and contenido:
                        ruta_local = self.config.dir_resumenes / Path(nombre).name
                        if not ruta_local.exists():
                            escribir_texto_atomico(ruta_local, contenido)
                        if not it.get("estructurado"):
                            it["estructurado"] = parsear_resumen_markdown(contenido, nombre)
                return items
            except ErrorSupabase as exc:
                _LOGGER.warning(
                    f"Fallo al leer resúmenes desde Supabase, usando respaldo local: {enmascarar_secretos(str(exc))}"
                )

        if not self.config.dir_resumenes.exists():
            return []
        archivos = sorted(
            (p for p in self.config.dir_resumenes.iterdir() if _es_archivo_procesable(p) and p.suffix.lower() == ".md"),
            key=lambda p: p.name.lower(),
        )
        result = []
        for p in archivos:
            try:
                contenido = _leer_texto_seguro(p)
            except Exception:
                contenido = ""
            result.append(
                {
                    "nombre": p.name,
                    "contenido": contenido,
                    "tam": p.stat().st_size,
                    "estructurado": parsear_resumen_markdown(contenido, p.name),
                }
            )
        return result

    def guardar_resumen_sync(
        self,
        nombre: str,
        contenido: str,
        estructurado: dict[str, Any] | None = None,
        ruta_local: Path | None = None,
        traza_id: str | None = None,
    ) -> None:
        ruta_target = ruta_local or (self.config.dir_resumenes / Path(nombre).name)
        escribir_texto_atomico(ruta_target, contenido)
        if not self.usa_supabase:
            return
        assert self.supabase is not None
        parsed = estructurado or parsear_resumen_markdown(contenido, nombre)
        storage_path = self.subir_archivo_storage(ruta_target, "resumenes", ruta_target.name)
        try:
            self.supabase.guardar_resumen(
                nombre=ruta_target.name,
                titulo=str(parsed.get("titulo") or ruta_target.stem),
                archivo_origen=str(parsed.get("archivo_origen") or ""),
                contenido=contenido,
                estructurado=parsed,
                tamano=len(contenido.encode("utf-8")),
                storage_path=storage_path,
                traza_id=traza_id or None,
            )
        except ErrorSupabase as exc:
            _LOGGER.warning(f"No se pudo guardar resumen {nombre} en Supabase: {enmascarar_secretos(str(exc))}")

    # ── Revisión humana ──────────────────────────────────────────────────────

    def listar_revisar(self) -> list[dict[str, Any]]:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                pendientes = self.supabase.listar_pendientes_revision()
                por_nombre: dict[str, dict[str, Any]] = {}
                for item in pendientes:
                    nombre = item["nombre"]
                    traza = self.obtener_traza_archivo(nombre)
                    por_nombre[nombre] = {
                        "nombre": nombre,
                        "tam": item.get("tam", 0),
                        "motivo": item.get("motivo") or (traza.get("mensaje") if traza else ""),
                        "datos_sugeridos": item.get("datos_sugeridos") or (traza.get("factura_extraida") if traza else None),
                        "traza": traza,
                        "storage_path": item.get("storage_path", ""),
                    }
                if self.config.dir_revisar.exists():
                    for p in self.config.dir_revisar.iterdir():
                        if _es_archivo_procesable(p) and p.name not in por_nombre:
                            traza = self.obtener_traza_archivo(p.name)
                            por_nombre[p.name] = {
                                "nombre": p.name,
                                "tam": p.stat().st_size,
                                "motivo": traza.get("mensaje") if traza else "",
                                "datos_sugeridos": traza.get("factura_extraida") if traza else None,
                                "traza": traza,
                            }
                return [por_nombre[k] for k in sorted(por_nombre.keys(), key=str.lower)]
            except ErrorSupabase as exc:
                _LOGGER.warning(
                    f"Fallo al leer revisar/ desde Supabase, usando respaldo local: {enmascarar_secretos(str(exc))}"
                )

        if not self.config.dir_revisar.exists():
            return []
        archivos = sorted(
            (p for p in self.config.dir_revisar.iterdir() if _es_archivo_procesable(p)),
            key=lambda p: p.name.lower(),
        )
        salida = []
        for p in archivos:
            traza = self.obtener_traza_archivo(p.name)
            salida.append(
                {
                    "nombre": p.name,
                    "tam": p.stat().st_size,
                    "motivo": traza.get("mensaje") if traza else "",
                    "datos_sugeridos": traza.get("factura_extraida") if traza else None,
                    "traza": traza,
                }
            )
        return salida

    def registrar_pendiente_revision_sync(
        self,
        ruta_local: Path,
        categoria: str = "revisar",
        motivo: str = "",
        datos_sugeridos: dict[str, Any] | None = None,
        traza_id: str | None = None,
    ) -> None:
        if not self.usa_supabase:
            return
        assert self.supabase is not None
        storage_path = self.subir_archivo_storage(ruta_local, "revisar", ruta_local.name)
        try:
            self.supabase.guardar_pendiente_revision(
                nombre=ruta_local.name,
                tamano=ruta_local.stat().st_size if ruta_local.is_file() else 0,
                categoria=categoria,
                motivo=motivo,
                datos_sugeridos=datos_sugeridos,
                storage_path=storage_path,
                traza_id=traza_id,
            )
        except ErrorSupabase as exc:
            _LOGGER.warning(f"No se pudo registrar pendiente de revisión en Supabase: {enmascarar_secretos(str(exc))}")

    def resolver_pendiente_revision_sync(self, nombre: str, estado: str = "resuelto") -> None:
        if not self.usa_supabase:
            return
        assert self.supabase is not None
        try:
            self.supabase.resolver_pendiente_revision(Path(nombre).name, estado=estado)
            self.eliminar_archivo_storage("revisar", Path(nombre).name)
        except ErrorSupabase as exc:
            _LOGGER.warning(f"No se pudo resolver pendiente en Supabase: {enmascarar_secretos(str(exc))}")

    # ── Trazas ───────────────────────────────────────────────────────────────

    def registrar_traza(self, traza: dict[str, Any]) -> dict[str, Any]:
        reg = registrar_traza(self.config.raiz, traza)
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                self.supabase.registrar_traza(reg)
            except ErrorSupabase as exc:
                _LOGGER.warning(f"No se pudo guardar traza en Supabase: {enmascarar_secretos(str(exc))}")
        return reg

    def listar_trazas(self, archivo: str | None = None, limite: int = 50) -> list[dict[str, Any]]:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                return self.supabase.listar_trazas(archivo=archivo, limite=limite)
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Fallo al leer trazas desde Supabase: {enmascarar_secretos(str(exc))}")
        return listar_trazas(self.config.raiz, archivo=archivo, limite=limite)

    def obtener_traza_archivo(self, nombre: str) -> dict[str, Any] | None:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                t = self.supabase.obtener_traza_archivo(nombre)
                if t is not None:
                    return t
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Fallo al leer traza de {nombre} en Supabase: {enmascarar_secretos(str(exc))}")
        return obtener_traza_archivo(self.config.raiz, nombre)

    # ── Acciones (Previsualizar / Aprobar / Deshacer) ────────────────────────

    def _sync_accion(self, accion: dict[str, Any]) -> None:
        if not self.usa_supabase:
            return
        assert self.supabase is not None
        try:
            self.supabase.guardar_accion(accion)
        except ErrorSupabase as exc:
            _LOGGER.warning(f"No se pudo guardar acción en Supabase: {enmascarar_secretos(str(exc))}")

    def crear_accion_propuesta(self, **kwargs: Any) -> dict[str, Any]:
        acc = crear_accion_propuesta(self.config.raiz, **kwargs)
        self._sync_accion(acc)
        return acc

    def registrar_accion_ejecutada(self, **kwargs: Any) -> dict[str, Any]:
        acc = registrar_accion_ejecutada(self.config.raiz, **kwargs)
        self._sync_accion(acc)
        return acc

    def actualizar_accion(self, accion_actualizada: dict[str, Any]) -> None:
        actualizar_accion_en_almacen(self.config.raiz, accion_actualizada)
        self._sync_accion(accion_actualizada)

    def listar_acciones(self, estado: str | None = None, limite: int = 60) -> list[dict[str, Any]]:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                return self.supabase.listar_acciones(estado=estado, limite=limite)
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Fallo al leer acciones desde Supabase: {enmascarar_secretos(str(exc))}")
        return listar_acciones(self.config.raiz, estado=estado, limite=limite)

    def obtener_accion(self, accion_id: str) -> dict[str, Any] | None:
        if self.usa_supabase:
            assert self.supabase is not None
            try:
                acc = self.supabase.obtener_accion(accion_id)
                if acc is not None:
                    return acc
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Fallo al leer acción {accion_id} en Supabase: {enmascarar_secretos(str(exc))}")
        return obtener_accion(self.config.raiz, accion_id)

    def rechazar_accion(self, accion_id: str, motivo: str = "") -> dict[str, Any]:
        if self.usa_supabase and obtener_accion(self.config.raiz, accion_id) is None:
            remota = self.obtener_accion(accion_id)
            if remota is not None:
                from src.servicios.trazabilidad import _cargar_acciones, _guardar_acciones

                locales = _cargar_acciones(self.config.raiz)
                locales.insert(0, remota)
                _guardar_acciones(self.config.raiz, locales)
        acc = rechazar_accion(self.config.raiz, accion_id, motivo=motivo)
        self._sync_accion(acc)
        return acc

    def deshacer_accion(self, accion_id: str) -> dict[str, Any]:
        # Si la acción solo estaba en Supabase (tras reinicio), hidratar localmente primero
        if self.usa_supabase and obtener_accion(self.config.raiz, accion_id) is None:
            remota = self.obtener_accion(accion_id)
            if remota is not None:
                from src.servicios.trazabilidad import _cargar_acciones, _guardar_acciones

                locales = _cargar_acciones(self.config.raiz)
                locales.insert(0, remota)
                _guardar_acciones(self.config.raiz, locales)

        acc_antes = self.obtener_accion(accion_id)
        snap = (acc_antes or {}).get("snapshot_deshacer") or {}
        # Asegurar archivos en disco si el contenedor se reinició
        for mov in snap.get("movimientos") or []:
            dest = Path(str(mov.get("destino", "")))
            if not dest.exists():
                for ubic in ("facturas", "tickets", "documentos", "revisar", "entrada"):
                    carpeta = self._carpeta_local(ubic)
                    if dest.parent == carpeta:
                        self.asegurar_archivo_local(ubic, dest.name)
                        break

        acc = deshacer_accion(self.config.raiz, self.config.ruta_excel, accion_id)
        self._sync_accion(acc)

        if self.usa_supabase:
            assert self.supabase is not None
            try:
                excel_ins = snap.get("excel_insertado")
                if isinstance(excel_ins, dict):
                    self.supabase.eliminar_gasto(
                        gasto_id=excel_ins.get("gasto_id"),
                        hash_archivo=str(excel_ins.get("hash", "")),
                        archivo_origen=str(excel_ins.get("archivo_origen", "")),
                    )
                excel_act = snap.get("excel_actualizado")
                if isinstance(excel_act, dict) and isinstance(excel_act.get("antes"), dict):
                    self.supabase.restaurar_gasto(excel_act["antes"])
                res_edit = snap.get("resumen_editado")
                if isinstance(res_edit, dict) and res_edit.get("ruta"):
                    ruta_md = Path(str(res_edit["ruta"]))
                    if ruta_md.exists():
                        self.guardar_resumen_sync(ruta_md.name, _leer_texto_seguro(ruta_md), ruta_local=ruta_md)
                res_creado = snap.get("resumen_creado")
                if isinstance(res_creado, dict) and res_creado.get("ruta"):
                    nombre_md = Path(str(res_creado["ruta"])).name
                    self.supabase.eliminar_resumen(nombre_md)
                    self.eliminar_archivo_storage("resumenes", nombre_md)
                for mov in reversed(snap.get("movimientos") or []):
                    origen = Path(str(mov["origen"]))
                    destino = Path(str(mov["destino"]))
                    for ubic_dst in ("facturas", "tickets", "documentos", "revisar"):
                        if destino.parent == self._carpeta_local(ubic_dst):
                            self.eliminar_archivo_storage(ubic_dst, destino.name)
                            if ubic_dst == "revisar":
                                self.supabase.resolver_pendiente_revision(destino.name, estado="deshecho")
                    for ubic_org in ("entrada", "revisar", "facturas", "tickets", "documentos"):
                        if origen.parent == self._carpeta_local(ubic_org) and origen.is_file():
                            self.subir_archivo_storage(origen, ubic_org, origen.name)
                            if ubic_org == "revisar":
                                self.registrar_pendiente_revision_sync(origen)
            except ErrorSupabase as exc:
                _LOGGER.warning(f"Error al sincronizar deshacer con Supabase: {enmascarar_secretos(str(exc))}")

        return acc

    def deshacer_ultima_accion(self) -> dict[str, Any]:
        for acc in self.listar_acciones(limite=60):
            if acc.get("estado") == "aprobada" and acc.get("reversible"):
                return self.deshacer_accion(acc["id"])
        return deshacer_ultima_accion(self.config.raiz, self.config.ruta_excel)

    # ── Sincronización pipeline -> Supabase ──────────────────────────────────

    def sincronizar_resultado_pipeline(
        self,
        res: dict[str, Any],
        ruta_origen: Path,
        destino_final: str | None,
        traza: dict[str, Any],
    ) -> str:
        """Sincroniza archivos procesados, gastos, resúmenes y revisión hacia Supabase."""
        if not self.usa_supabase:
            return ""
        assert self.supabase is not None

        nombre = str(res.get("archivo") or ruta_origen.name)
        categoria = str(res.get("categoria") or "revisar")
        estado = str(res.get("estado") or "revisar")
        storage_path = ""

        if destino_final and Path(destino_final).is_file():
            ruta_dest = Path(destino_final)
            ubic_dest = categoria if categoria in ("facturas", "tickets", "documentos", "revisar") else "revisar"
            storage_path = self.subir_archivo_storage(ruta_dest, ubic_dest, ruta_dest.name)
            if ruta_origen.parent == self.config.dir_entrada:
                self.eliminar_archivo_storage("entrada", ruta_origen.name)
            if ruta_origen.parent == self.config.dir_revisar and ubic_dest != "revisar":
                self.resolver_pendiente_revision_sync(ruta_origen.name, estado="resuelto")

        proc = res.get("procesamiento")
        proc_datos = proc.datos if proc and isinstance(proc.datos, dict) else {}

        traza_id = str(traza.get("id") or "") or None if isinstance(traza, dict) else None
        if traza_id:
            try:
                self.supabase.registrar_traza(traza)
            except ErrorSupabase as exc:
                _LOGGER.warning(f"No se pudo registrar traza previa en Supabase: {enmascarar_secretos(str(exc))}")

        if proc and proc.estado == "ok" and proc_datos.get("registrado") and proc_datos.get("factura"):
            fac = proc_datos["factura"]
            try:
                self.supabase.insertar_gasto(
                    fac,
                    hash_archivo=str(proc_datos.get("hash", "")),
                    storage_path=storage_path,
                    traza_id=traza_id,
                )
            except ErrorSupabase as exc:
                _LOGGER.warning(f"No se pudo sincronizar gasto en Supabase: {enmascarar_secretos(str(exc))}")

        if proc and proc.estado == "ok" and proc_datos.get("ruta_salida"):
            ruta_md = Path(str(proc_datos["ruta_salida"]))
            if ruta_md.is_file():
                self.guardar_resumen_sync(
                    ruta_md.name,
                    _leer_texto_seguro(ruta_md),
                    ruta_local=ruta_md,
                    traza_id=traza_id,
                )

        if estado != "ok" or categoria == "revisar":
            ruta_rev = Path(destino_final) if destino_final else (self.config.dir_revisar / nombre)
            fac_obj = proc_datos.get("factura")
            fac_dict = None
            if fac_obj is not None:
                fac_dict = {
                    "fecha": getattr(fac_obj, "fecha", ""),
                    "proveedor": getattr(fac_obj, "proveedor", ""),
                    "subtotal": getattr(fac_obj, "subtotal", 0.0),
                    "impuestos": getattr(fac_obj, "impuestos", 0.0),
                    "total": getattr(fac_obj, "total", 0.0),
                    "categoria": getattr(fac_obj, "categoria", "facturas"),
                }
            self.registrar_pendiente_revision_sync(
                ruta_rev,
                categoria=categoria,
                motivo=str(res.get("mensaje", "")),
                datos_sugeridos=fac_dict or traza.get("factura_extraida"),
                traza_id=traza.get("id"),
            )

        return storage_path

    def sincronizar_local_a_supabase(self) -> dict[str, int]:
        """Empuja datos locales existentes (gastos, resúmenes, revisión, trazas, archivos) a Supabase."""
        if not self.usa_supabase:
            raise ErrorSupabase("Supabase no está configurado o está deshabilitado.")
        assert self.supabase is not None

        conteo = {
            "archivos_storage": 0,
            "gastos": 0,
            "resumenes": 0,
            "pendientes_revision": 0,
            "trazas": 0,
            "acciones": 0,
        }

        # 1. Subir archivos de entrada y procesados a Storage
        mapa_archivos: dict[str, str] = {}
        for ubic in ("entrada", "facturas", "tickets", "documentos", "revisar"):
            carpeta = self._carpeta_local(ubic)
            if not carpeta.exists():
                continue
            for p in carpeta.iterdir():
                if _es_archivo_procesable(p):
                    sp = self.subir_archivo_storage(p, ubic, p.name)
                    if sp:
                        conteo["archivos_storage"] += 1
                        mapa_archivos[p.name] = sp

        # 2. Trazas primero para respetar llaves foráneas (traza_id)
        for t in reversed(listar_trazas(self.config.raiz, limite=200)):
            self.supabase.registrar_traza(t)
            conteo["trazas"] += 1

        # 3. Gastos locales
        for g in leer_facturas_excel(self.config.ruta_excel):
            fac = Factura(
                fecha=str(g.get("fecha", "")),
                proveedor=str(g.get("proveedor", "")),
                subtotal=float(g.get("subtotal", 0.0) or 0.0),
                impuestos=float(g.get("impuestos", 0.0) or 0.0),
                total=float(g.get("total", 0.0) or 0.0),
                archivo_origen=str(g.get("archivo_origen", "")),
                categoria=str(g.get("categoria", "facturas") or "facturas"),
            )
            sp = mapa_archivos.get(fac.archivo_origen, "")
            traza_g = obtener_traza_archivo(self.config.raiz, fac.archivo_origen) if fac.archivo_origen else None
            reg, _ = self.supabase.insertar_gasto(
                fac,
                hash_archivo=str(g.get("hash", "")),
                storage_path=sp,
                traza_id=(traza_g.get("id") if traza_g else None),
            )
            if reg:
                conteo["gastos"] += 1

        # 4. Resúmenes
        if self.config.dir_resumenes.exists():
            for p in self.config.dir_resumenes.iterdir():
                if _es_archivo_procesable(p) and p.suffix.lower() == ".md":
                    parsed = parsear_resumen_markdown(_leer_texto_seguro(p), p.name)
                    orig = str(parsed.get("archivo_origen") or "")
                    traza_r = obtener_traza_archivo(self.config.raiz, orig) if orig else None
                    self.guardar_resumen_sync(
                        p.name,
                        _leer_texto_seguro(p),
                        ruta_local=p,
                        traza_id=(traza_r.get("id") if traza_r else None),
                    )
                    conteo["resumenes"] += 1

        # 5. Revisión humana
        if self.config.dir_revisar.exists():
            for p in self.config.dir_revisar.iterdir():
                if _es_archivo_procesable(p):
                    traza = obtener_traza_archivo(self.config.raiz, p.name)
                    self.registrar_pendiente_revision_sync(
                        p,
                        categoria="revisar",
                        motivo=traza.get("mensaje", "") if traza else "",
                        datos_sugeridos=traza.get("factura_extraida") if traza else None,
                        traza_id=traza.get("id") if traza else None,
                    )
                    conteo["pendientes_revision"] += 1

        # 6. Acciones
        for acc in reversed(listar_acciones(self.config.raiz, limite=200)):
            self.supabase.guardar_accion(acc)
            conteo["acciones"] += 1

        return conteo
