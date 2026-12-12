"""Cliente y repositorio de persistencia en Supabase (PostgreSQL REST + Storage).

Si faltan credenciales (`SUPABASE_URL` y `SUPABASE_SERVICE_ROLE_KEY` / `SUPABASE_KEY`),
el sistema opera automáticamente en modo local de respaldo sin errores.
"""

from __future__ import annotations

import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from src.core.modelos import Factura
from src.servicios.observabilidad import obtener_logger
from src.servicios.persistencia import escribir_texto_atomico
from src.servicios.privacidad import enmascarar_secretos

_LOGGER = obtener_logger()

TABLAS_REQUERIDAS = (
    "gastos",
    "resumenes",
    "pendientes_revision",
    "trazas",
    "acciones",
)

SQL_ESQUEMA_SUPABASE = Path(__file__).resolve().parent.parent.parent.joinpath("supabase_schema.sql").read_text(encoding="utf-8") if Path(__file__).resolve().parent.parent.parent.joinpath("supabase_schema.sql").is_file() else ""


class ErrorSupabase(RuntimeError):
    """Error de configuración o comunicación HTTP con Supabase."""


TransportSupabase = Callable[
    [str, str, dict[str, str], bytes | None, int],
    tuple[int, bytes],
]


def _ahora_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validar_url_supabase(url: str) -> str:
    limpia = str(url or "").strip().rstrip("/")
    if not limpia:
        return ""
    partes = urllib.parse.urlparse(limpia)
    if partes.scheme.lower() not in ("http", "https") or not partes.netloc:
        raise ValueError("La URL de Supabase debe iniciar con https:// (ej. https://tu-proyecto.supabase.co).")
    return limpia


def _enmascarar_clave(clave: str) -> str:
    limpia = str(clave or "").strip()
    if not limpia:
        return ""
    if len(limpia) <= 10:
        return "*" * len(limpia)
    return f"{limpia[:6]}…{limpia[-4:]}"


def _parse_bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "si", "sí", "on")


@dataclass
class ConfiguracionSupabase:
    """Configuración segura de Supabase (entorno + overrides guardados desde UI)."""

    url: str = ""
    key: str = ""
    bucket: str = "oficina-automatica"
    schema: str = "public"
    habilitado: bool = True
    timeout_segundos: int = 20
    origen: str = "no_configurado"
    publishable_key: str = ""
    secret_key: str = ""
    jwks_url: str = ""

    @classmethod
    def desde_entorno(
        cls,
        env_path: Path | None = None,
        config_json_path: Path | None = None,
    ) -> ConfiguracionSupabase:
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        elif env_path is None:
            load_dotenv(override=False)

        url = str(os.getenv("SUPABASE_URL", "") or "").strip().rstrip("/")
        secret_key = str(
            os.getenv("SUPABASE_SERVICE_ROLE_KEY")
            or os.getenv("SUPABASE_SECRET_KEY")
            or os.getenv("SUPABASE_KEY")
            or ""
        ).strip()
        publishable_key = str(
            os.getenv("SUPABASE_PUBLISHABLE_KEY")
            or os.getenv("SUPABASE_ANON_KEY")
            or ""
        ).strip()
        key = secret_key or publishable_key
        jwks_url = str(os.getenv("SUPABASE_JWKS_URL", "") or "").strip()
        if not jwks_url and url and publishable_key:
            jwks_url = f"{url}/auth/v1/.well-known/jwks.json"
        bucket = str(os.getenv("SUPABASE_BUCKET", "oficina-automatica") or "oficina-automatica").strip()
        schema = str(os.getenv("SUPABASE_SCHEMA", "public") or "public").strip()
        habilitado = _parse_bool(os.getenv("SUPABASE_HABILITADO"), True)
        try:
            timeout = max(3, int(os.getenv("SUPABASE_TIMEOUT_SEGUNDOS", "20") or 20))
        except ValueError:
            timeout = 20

        origen = "entorno" if (url and key) else "no_configurado"

        if config_json_path is not None and config_json_path.is_file():
            try:
                override = json.loads(config_json_path.read_text(encoding="utf-8"))
                if isinstance(override, dict):
                    if str(override.get("url") or "").strip():
                        url = str(override["url"]).strip().rstrip("/")
                        origen = "ui"
                    if str(override.get("key") or "").strip():
                        key = str(override["key"]).strip()
                        if not secret_key:
                            secret_key = key
                        origen = "ui"
                    if str(override.get("publishable_key") or "").strip():
                        publishable_key = str(override["publishable_key"]).strip()
                    if str(override.get("jwks_url") or "").strip():
                        jwks_url = str(override["jwks_url"]).strip()
                    if str(override.get("bucket") or "").strip():
                        bucket = str(override["bucket"]).strip()
                    if str(override.get("schema") or "").strip():
                        schema = str(override["schema"]).strip()
                    if "habilitado" in override:
                        habilitado = bool(override["habilitado"])
                    if "timeout_segundos" in override:
                        try:
                            timeout = max(3, int(override["timeout_segundos"]))
                        except (TypeError, ValueError):
                            pass
            except (OSError, json.JSONDecodeError):
                pass

        if not (url and key):
            origen = "no_configurado"

        return cls(
            url=url,
            key=key,
            bucket=bucket or "oficina-automatica",
            schema=schema or "public",
            habilitado=habilitado,
            timeout_segundos=timeout,
            origen=origen,
            publishable_key=publishable_key,
            secret_key=secret_key,
            jwks_url=jwks_url,
        )

    def esta_configurado(self) -> bool:
        return bool(self.habilitado and self.url and (self.key or self.publishable_key))

    def guardar_en_json(self, config_json_path: Path) -> None:
        datos = {
            "url": self.url,
            "key": self.key,
            "publishable_key": self.publishable_key,
            "jwks_url": self.jwks_url,
            "bucket": self.bucket,
            "schema": self.schema,
            "habilitado": self.habilitado,
            "timeout_segundos": self.timeout_segundos,
        }
        escribir_texto_atomico(
            config_json_path,
            json.dumps(datos, ensure_ascii=False, indent=2),
        )

    def resumen_seguro(self) -> dict[str, Any]:
        return {
            "activo": self.esta_configurado(),
            "habilitado": self.habilitado,
            "configurado": bool(self.url and (self.key or self.publishable_key)),
            "url": self.url,
            "bucket": self.bucket,
            "schema": self.schema,
            "key_configurada": bool(self.key),
            "key_preview": _enmascarar_clave(self.key),
            "publishable_key_configurada": bool(self.publishable_key),
            "secret_key_configurada": bool(self.secret_key),
            "jwks_url": self.jwks_url,
            "multiusuario": bool(self.url and self.publishable_key and self.jwks_url),
            "origen": self.origen,
            "modo": "supabase" if self.esta_configurado() else "local",
        }


def _transport_urllib(
    metodo: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: int,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=metodo.upper())
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            return int(resp.status), bytes(resp.read())
    except urllib.error.HTTPError as exc:
        return int(exc.code), bytes(exc.read() or b"")
    except urllib.error.URLError as exc:
        raise ErrorSupabase(f"Error de red al conectar con Supabase: {exc.reason}") from exc


class ClienteSupabase:
    """Cliente HTTP ligero sobre Supabase PostgREST y Storage API."""

    def __init__(
        self,
        config: ConfiguracionSupabase,
        transport: TransportSupabase | None = None,
        user_id: str | None = None,
        user_token: str | None = None,
    ) -> None:
        self.config = config
        self._transport = transport or _transport_urllib
        self.user_id = str(user_id or "").strip() or None
        self.user_token = str(user_token or "").strip() or None

    @property
    def activo(self) -> bool:
        return self.config.esta_configurado()

    def _headers_base(
        self,
        extra: dict[str, str] | None = None,
        *,
        usar_secret_admin: bool = False,
    ) -> dict[str, str]:
        if usar_secret_admin and self.config.secret_key:
            headers = {
                "apikey": self.config.secret_key,
                "Authorization": f"Bearer {self.config.secret_key}",
            }
        elif self.user_token:
            apikey = self.config.publishable_key or self.config.key
            headers = {
                "apikey": apikey,
                "Authorization": f"Bearer {self.user_token}",
            }
        else:
            clave = self.config.key or self.config.publishable_key
            headers = {
                "apikey": clave,
                "Authorization": f"Bearer {clave}",
            }
        if extra:
            headers.update(extra)
        return headers

    def _con_user_params(self, params: dict[str, str] | None = None) -> dict[str, str]:
        salida = dict(params or {})
        if self.user_id:
            salida["user_id"] = f"eq.{self.user_id}"
        return salida

    def _con_user_fila(self, fila: dict[str, Any]) -> dict[str, Any]:
        if self.user_id:
            fila["user_id"] = self.user_id
        return fila

    def _request(
        self,
        metodo: str,
        ruta: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
        usar_secret_admin: bool = False,
    ) -> tuple[int, bytes]:
        clave_disponible = self.config.key or self.config.publishable_key or self.user_token
        if not self.config.url or not clave_disponible:
            raise ErrorSupabase("Faltan credenciales de Supabase (SUPABASE_URL y clave).")

        url = f"{self.config.url}{ruta}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        req_headers = self._headers_base(headers, usar_secret_admin=usar_secret_admin)
        body = raw_body
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

        try:
            return self._transport(metodo, url, req_headers, body, self.config.timeout_segundos)
        except ErrorSupabase:
            raise
        except Exception as exc:
            raise ErrorSupabase(enmascarar_secretos(str(exc))) from exc

    def _rest_json(
        self,
        metodo: str,
        tabla: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        prefer: str = "return=representation",
    ) -> Any:
        headers = {"Accept": "application/json"}
        if prefer:
            headers["Prefer"] = prefer
        if self.config.schema and self.config.schema != "public":
            headers["Accept-Profile"] = self.config.schema
            headers["Content-Profile"] = self.config.schema

        status, contenido = self._request(
            metodo,
            f"/rest/v1/{urllib.parse.quote(tabla)}",
            params=params,
            json_body=json_body,
            headers=headers,
        )
        if status >= 400:
            detalle = enmascarar_secretos(contenido.decode("utf-8", errors="replace"))
            raise ErrorSupabase(f"PostgreSQL/{tabla} HTTP {status}: {detalle[:240]}")
        if not contenido:
            return []
        try:
            return json.loads(contenido.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ErrorSupabase(f"Respuesta JSON inválida desde {tabla}: {exc}") from exc

    # ── Diagnóstico y Storage Bucket ─────────────────────────────────────────

    def asegurar_bucket(self) -> tuple[bool, bool, str]:
        """Verifica que el bucket exista en Supabase Storage y lo crea si falta.

        Retorna `(ok, creado_ahora, mensaje)`.
        """
        bucket = self.config.bucket
        usar_admin = bool(self.config.secret_key)
        status, body = self._request(
            "GET",
            f"/storage/v1/bucket/{urllib.parse.quote(bucket)}",
            usar_secret_admin=usar_admin,
        )
        if status == 200:
            return True, False, f"Bucket '{bucket}' disponible."

        if status in (400, 404) and (usar_admin or not self.user_token):
            c_status, c_body = self._request(
                "POST",
                "/storage/v1/bucket",
                json_body={"id": bucket, "name": bucket, "public": False},
                usar_secret_admin=usar_admin,
            )
            if c_status in (200, 201):
                return True, True, f"Bucket '{bucket}' creado automáticamente."
            msg = enmascarar_secretos(c_body.decode("utf-8", errors="replace"))
            return False, False, f"No se pudo crear el bucket '{bucket}' (HTTP {c_status}): {msg[:180]}"

        if self.user_token:
            pref = self.user_id or ""
            l_status, _ = self._request(
                "POST",
                f"/storage/v1/object/list/{urllib.parse.quote(bucket)}",
                json_body={"prefix": pref, "limit": 1, "offset": 0},
            )
            if l_status == 200:
                return True, False, f"Bucket '{bucket}' disponible."

        msg = enmascarar_secretos(body.decode("utf-8", errors="replace"))
        return False, False, f"Error verificando bucket '{bucket}' (HTTP {status}): {msg[:180]}"

    def verificar_conexion(self) -> dict[str, Any]:
        """Prueba conexión a Storage y a cada tabla requerida en PostgreSQL."""
        if not self.config.url or not (self.config.key or self.config.publishable_key):
            return {
                "ok": False,
                "configurado": False,
                "bucket": self.config.bucket,
                "bucket_ok": False,
                "bucket_creado": False,
                "tablas": {t: {"ok": False, "error": "Sin credenciales"} for t in TABLAS_REQUERIDAS},
                "faltan_tablas": list(TABLAS_REQUERIDAS),
                "mensaje": "Configura SUPABASE_URL y la clave API para conectar.",
            }

        bucket_ok, bucket_creado, bucket_msg = self.asegurar_bucket()
        tablas_estado: dict[str, dict[str, Any]] = {}
        faltantes: list[str] = []

        for tabla in TABLAS_REQUERIDAS:
            try:
                self._rest_json(
                    "GET",
                    tabla,
                    params=self._con_user_params({"select": "*", "limit": "1"}),
                    prefer="",
                )
                tablas_estado[tabla] = {"ok": True, "error": ""}
            except ErrorSupabase as exc:
                tablas_estado[tabla] = {"ok": False, "error": str(exc)}
                faltantes.append(tabla)

        todo_ok = bucket_ok and not faltantes
        if todo_ok:
            mensaje = (
                f"Conexión verificada: PostgreSQL ({len(TABLAS_REQUERIDAS)} tablas) "
                f"y Storage ('{self.config.bucket}') listos."
            )
        elif bucket_ok and faltantes:
            mensaje = (
                f"{bucket_msg} Faltan {len(faltantes)} tabla(s) en PostgreSQL: {', '.join(faltantes)}. "
                "Copia el SQL de creación y ejecútalo en Supabase SQL Editor."
            )
        else:
            mensaje = bucket_msg

        return {
            "ok": todo_ok,
            "configurado": True,
            "url": self.config.url,
            "bucket": self.config.bucket,
            "bucket_ok": bucket_ok,
            "bucket_creado": bucket_creado,
            "bucket_mensaje": bucket_msg,
            "tablas": tablas_estado,
            "faltan_tablas": faltantes,
            "mensaje": mensaje,
        }

    # ── Storage: comprobantes y archivos procesados ──────────────────────────

    def _ruta_storage_encoded(self, ruta_storage: str) -> str:
        limpia = str(ruta_storage or "").lstrip("/")
        return urllib.parse.quote(limpia, safe="/")

    def subir_archivo(
        self,
        ruta_storage: str,
        contenido: bytes,
        content_type: str | None = None,
    ) -> str:
        mime = content_type or mimetypes.guess_type(ruta_storage)[0] or "application/octet-stream"
        bucket = urllib.parse.quote(self.config.bucket)
        objeto = self._ruta_storage_encoded(ruta_storage)
        status, body = self._request(
            "POST",
            f"/storage/v1/object/{bucket}/{objeto}",
            raw_body=contenido,
            headers={"Content-Type": mime, "x-upsert": "true"},
        )
        if status >= 400:
            detalle = enmascarar_secretos(body.decode("utf-8", errors="replace"))
            raise ErrorSupabase(f"Storage upload HTTP {status} ({ruta_storage}): {detalle[:180]}")
        return ruta_storage.lstrip("/")

    def subir_archivo_local(self, ruta_local: Path, ruta_storage: str) -> str:
        return self.subir_archivo(ruta_storage, ruta_local.read_bytes())

    def descargar_archivo(self, ruta_storage: str) -> bytes:
        bucket = urllib.parse.quote(self.config.bucket)
        objeto = self._ruta_storage_encoded(ruta_storage)
        status, body = self._request(
            "GET",
            f"/storage/v1/object/{bucket}/{objeto}",
        )
        if status >= 400:
            detalle = enmascarar_secretos(body.decode("utf-8", errors="replace"))
            raise ErrorSupabase(f"Storage download HTTP {status} ({ruta_storage}): {detalle[:180]}")
        return body

    def eliminar_archivo(self, ruta_storage: str) -> bool:
        bucket = urllib.parse.quote(self.config.bucket)
        objeto = self._ruta_storage_encoded(ruta_storage)
        status, _ = self._request(
            "DELETE",
            f"/storage/v1/object/{bucket}/{objeto}",
        )
        return status < 400

    def listar_objetos(self, prefijo: str = "") -> list[dict[str, Any]]:
        bucket = urllib.parse.quote(self.config.bucket)
        status, body = self._request(
            "POST",
            f"/storage/v1/object/list/{bucket}",
            json_body={
                "prefix": prefijo.strip("/"),
                "limit": 200,
                "offset": 0,
                "sortBy": {"column": "name", "order": "asc"},
            },
        )
        if status >= 400:
            return []
        try:
            datos = json.loads(body.decode("utf-8"))
            return datos if isinstance(datos, list) else []
        except json.JSONDecodeError:
            return []

    # ── PostgreSQL: Gastos ───────────────────────────────────────────────────

    def listar_gastos(self) -> list[dict[str, Any]]:
        filas = self._rest_json(
            "GET",
            "gastos",
            params=self._con_user_params({"select": "*", "order": "id.asc"}),
            prefer="",
        )
        resultado: list[dict[str, Any]] = []
        for idx, f in enumerate(filas if isinstance(filas, list) else []):
            resultado.append(
                {
                    "id": f.get("id"),
                    "indice": idx,
                    "fecha": str(f.get("fecha", "") or ""),
                    "proveedor": str(f.get("proveedor", "") or ""),
                    "subtotal": round(float(f.get("subtotal", 0.0) or 0.0), 2),
                    "impuestos": round(float(f.get("impuestos", 0.0) or 0.0), 2),
                    "total": round(float(f.get("total", 0.0) or 0.0), 2),
                    "archivo_origen": str(f.get("archivo_origen", "") or ""),
                    "hash": str(f.get("hash", "") or ""),
                    "registrado_en": str(f.get("registrado_en", "") or ""),
                    "categoria": str(f.get("categoria", "facturas") or "facturas"),
                    "storage_bucket": str(f.get("storage_bucket", "") or ""),
                    "storage_path": str(f.get("storage_path", "") or ""),
                }
            )
        return resultado

    def insertar_gasto(
        self,
        factura: Factura,
        hash_archivo: str = "",
        storage_path: str = "",
        traza_id: str | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        existentes = self.listar_gastos()
        prov_norm = factura.proveedor.strip().lower()
        total_norm = round(float(factura.total), 2)
        for ex in existentes:
            if hash_archivo and ex.get("hash") == hash_archivo:
                return False, ex
            if (
                str(ex.get("fecha", "")).strip() == factura.fecha.strip()
                and str(ex.get("proveedor", "")).strip().lower() == prov_norm
                and round(float(ex.get("total", 0.0) or 0.0), 2) == total_norm
                and str(ex.get("archivo_origen", "")).strip() == factura.archivo_origen.strip()
            ):
                return False, ex

        ahora = _ahora_utc_iso()
        fila = self._con_user_fila(
            {
                "fecha": factura.fecha.strip(),
                "proveedor": factura.proveedor.strip(),
                "subtotal": round(float(factura.subtotal), 2),
                "impuestos": round(float(factura.impuestos), 2),
                "total": round(float(factura.total), 2),
                "archivo_origen": factura.archivo_origen,
                "hash": hash_archivo,
                "categoria": getattr(factura, "categoria", "facturas") or "facturas",
                "storage_bucket": self.config.bucket if storage_path else "",
                "storage_path": storage_path,
                "registrado_en": ahora,
                "actualizado_en": ahora,
            }
        )
        if traza_id:
            fila["traza_id"] = traza_id
        insertados = self._rest_json("POST", "gastos", json_body=fila)
        creado = insertados[0] if isinstance(insertados, list) and insertados else fila
        return True, creado

    def actualizar_gasto(self, gasto_id: int, factura: Factura) -> dict[str, Any]:
        datos = {
            "fecha": factura.fecha.strip(),
            "proveedor": factura.proveedor.strip(),
            "subtotal": round(float(factura.subtotal), 2),
            "impuestos": round(float(factura.impuestos), 2),
            "total": round(float(factura.total), 2),
            "categoria": getattr(factura, "categoria", "facturas") or "facturas",
            "actualizado_en": _ahora_utc_iso(),
        }
        actualizados = self._rest_json(
            "PATCH",
            "gastos",
            params=self._con_user_params({"id": f"eq.{int(gasto_id)}"}),
            json_body=datos,
        )
        if not actualizados:
            raise ErrorSupabase(f"No se encontró gasto id={gasto_id} en Supabase.")
        return actualizados[0]

    def eliminar_gasto(
        self,
        gasto_id: int | None = None,
        hash_archivo: str = "",
        archivo_origen: str = "",
    ) -> dict[str, Any] | None:
        if gasto_id is not None:
            params = {"id": f"eq.{int(gasto_id)}"}
        elif hash_archivo:
            params = {"hash": f"eq.{hash_archivo}"}
        elif archivo_origen:
            params = {"archivo_origen": f"eq.{archivo_origen}"}
        else:
            return None

        eliminados = self._rest_json("DELETE", "gastos", params=self._con_user_params(params))
        return eliminados[0] if isinstance(eliminados, list) and eliminados else None

    def restaurar_gasto(self, fila_dict: dict[str, Any]) -> dict[str, Any]:
        if fila_dict.get("id") is not None:
            try:
                gasto_id = int(fila_dict["id"])
                actual = self._rest_json(
                    "GET",
                    "gastos",
                    params=self._con_user_params({"id": f"eq.{gasto_id}"}),
                    prefer="",
                )
                if actual:
                    res = self._rest_json(
                        "PATCH",
                        "gastos",
                        params=self._con_user_params({"id": f"eq.{gasto_id}"}),
                        json_body={
                            "fecha": str(fila_dict.get("fecha", "") or ""),
                            "proveedor": str(fila_dict.get("proveedor", "") or ""),
                            "subtotal": round(float(fila_dict.get("subtotal", 0.0) or 0.0), 2),
                            "impuestos": round(float(fila_dict.get("impuestos", 0.0) or 0.0), 2),
                            "total": round(float(fila_dict.get("total", 0.0) or 0.0), 2),
                            "categoria": str(fila_dict.get("categoria", "facturas") or "facturas"),
                            "actualizado_en": _ahora_utc_iso(),
                        },
                    )
                    return res[0]
            except (TypeError, ValueError):
                pass

        factura = Factura(
            fecha=str(fila_dict.get("fecha", "") or ""),
            proveedor=str(fila_dict.get("proveedor", "") or ""),
            subtotal=float(fila_dict.get("subtotal", 0.0) or 0.0),
            impuestos=float(fila_dict.get("impuestos", 0.0) or 0.0),
            total=float(fila_dict.get("total", 0.0) or 0.0),
            archivo_origen=str(fila_dict.get("archivo_origen", "") or ""),
            categoria=str(fila_dict.get("categoria", "facturas") or "facturas"),
        )
        _, creado = self.insertar_gasto(
            factura,
            hash_archivo=str(fila_dict.get("hash", "") or ""),
            storage_path=str(fila_dict.get("storage_path", "") or ""),
        )
        return creado or {}

    # ── PostgreSQL: Resúmenes ────────────────────────────────────────────────

    def listar_resumenes(self) -> list[dict[str, Any]]:
        filas = self._rest_json(
            "GET",
            "resumenes",
            params=self._con_user_params({"select": "*", "order": "nombre.asc"}),
            prefer="",
        )
        return [
            {
                "nombre": str(r.get("nombre", "")),
                "contenido": str(r.get("contenido", "")),
                "tam": int(r.get("tamano", 0) or len(str(r.get("contenido", "")).encode("utf-8"))),
                "estructurado": r.get("estructurado") or {},
                "storage_bucket": str(r.get("storage_bucket", "") or ""),
                "storage_path": str(r.get("storage_path", "") or ""),
            }
            for r in (filas if isinstance(filas, list) else [])
        ]

    def guardar_resumen(
        self,
        nombre: str,
        titulo: str,
        archivo_origen: str,
        contenido: str,
        estructurado: dict[str, Any],
        tamano: int,
        storage_path: str = "",
        traza_id: str | None = None,
    ) -> dict[str, Any]:
        fila = self._con_user_fila(
            {
                "nombre": nombre,
                "titulo": titulo,
                "archivo_origen": archivo_origen,
                "contenido": contenido,
                "estructurado": estructurado,
                "tamano": int(tamano),
                "storage_bucket": self.config.bucket if storage_path else "",
                "storage_path": storage_path,
                "actualizado_en": _ahora_utc_iso(),
            }
        )
        if traza_id:
            fila["traza_id"] = traza_id
        conflict_cols = "user_id,nombre" if self.user_id else "nombre"
        res = self._rest_json(
            "POST",
            "resumenes",
            params={"on_conflict": conflict_cols},
            json_body=fila,
            prefer="resolution=merge-duplicates,return=representation",
        )
        return res[0] if isinstance(res, list) and res else fila

    def eliminar_resumen(self, nombre: str) -> None:
        self._rest_json(
            "DELETE",
            "resumenes",
            params=self._con_user_params({"nombre": f"eq.{nombre}"}),
        )

    # ── PostgreSQL: Revisión humana ──────────────────────────────────────────

    def listar_pendientes_revision(self) -> list[dict[str, Any]]:
        filas = self._rest_json(
            "GET",
            "pendientes_revision",
            params=self._con_user_params({"select": "*", "estado": "eq.pendiente", "order": "nombre.asc"}),
            prefer="",
        )
        return [
            {
                "nombre": str(r.get("nombre", "")),
                "tam": int(r.get("tamano", 0) or 0),
                "categoria": str(r.get("categoria", "revisar") or "revisar"),
                "motivo": str(r.get("motivo", "") or ""),
                "datos_sugeridos": r.get("datos_sugeridos"),
                "storage_bucket": str(r.get("storage_bucket", "") or ""),
                "storage_path": str(r.get("storage_path", "") or ""),
                "traza_id": r.get("traza_id"),
            }
            for r in (filas if isinstance(filas, list) else [])
        ]

    def guardar_pendiente_revision(
        self,
        nombre: str,
        tamano: int,
        categoria: str = "revisar",
        motivo: str = "",
        datos_sugeridos: dict[str, Any] | None = None,
        storage_path: str = "",
        traza_id: str | None = None,
    ) -> dict[str, Any]:
        fila = self._con_user_fila(
            {
                "nombre": nombre,
                "tamano": int(tamano),
                "categoria": categoria or "revisar",
                "motivo": motivo,
                "datos_sugeridos": datos_sugeridos,
                "estado": "pendiente",
                "storage_bucket": self.config.bucket if storage_path else "",
                "storage_path": storage_path,
                "traza_id": traza_id or None,
                "actualizado_en": _ahora_utc_iso(),
            }
        )
        conflict_cols = "user_id,nombre" if self.user_id else "nombre"
        res = self._rest_json(
            "POST",
            "pendientes_revision",
            params={"on_conflict": conflict_cols},
            json_body=fila,
            prefer="resolution=merge-duplicates,return=representation",
        )
        return res[0] if isinstance(res, list) and res else fila

    def resolver_pendiente_revision(self, nombre: str, estado: str = "resuelto") -> None:
        self._rest_json(
            "PATCH",
            "pendientes_revision",
            params=self._con_user_params({"nombre": f"eq.{nombre}"}),
            json_body={"estado": estado, "actualizado_en": _ahora_utc_iso()},
        )

    # ── PostgreSQL: Trazas ───────────────────────────────────────────────────

    def registrar_traza(self, traza: dict[str, Any]) -> dict[str, Any]:
        fila = self._con_user_fila(
            {
                "id": str(traza.get("id", "")),
                "origen": str(traza.get("origen", "pipeline") or "pipeline"),
                "archivo": str(traza.get("archivo", "") or ""),
                "estado": str(traza.get("estado", "ok") or "ok"),
                "categoria": str(traza.get("categoria", "") or ""),
                "mensaje": str(traza.get("mensaje", "") or ""),
                "duracion_ms": int(traza.get("duracion_ms", 0) or 0),
                "proveedor_ia": str(traza.get("proveedor_ia", "") or ""),
                "pasos": traza.get("pasos") or [],
                "entradas_usadas": traza.get("entradas_usadas") or [],
                "factura_extraida": traza.get("factura_extraida"),
                "ruta_salida": str(traza.get("ruta_salida", "") or ""),
                "ruta_revision": str(traza.get("ruta_revision", "") or ""),
                "timestamp": str(traza.get("timestamp", "") or _ahora_utc_iso()),
            }
        )
        res = self._rest_json(
            "POST",
            "trazas",
            params={"on_conflict": "id"},
            json_body=fila,
            prefer="resolution=merge-duplicates,return=representation",
        )
        return res[0] if isinstance(res, list) and res else fila

    def listar_trazas(self, archivo: str | None = None, limite: int = 50) -> list[dict[str, Any]]:
        params: dict[str, str] = self._con_user_params(
            {
                "select": "*",
                "order": "timestamp.desc",
                "limit": str(max(1, int(limite))),
            }
        )
        if archivo:
            params["archivo"] = f"ilike.{archivo.strip()}"
        filas = self._rest_json("GET", "trazas", params=params, prefer="")
        return filas if isinstance(filas, list) else []

    def obtener_traza_archivo(self, nombre: str) -> dict[str, Any] | None:
        filas = self.listar_trazas(archivo=nombre, limite=1)
        return filas[0] if filas else None

    # ── PostgreSQL: Acciones ─────────────────────────────────────────────────

    def guardar_accion(self, accion: dict[str, Any]) -> dict[str, Any]:
        fila = self._con_user_fila(
            {
                "id": str(accion.get("id", "")),
                "tipo": str(accion.get("tipo", "")),
                "titulo": str(accion.get("titulo", "") or ""),
                "descripcion": str(accion.get("descripcion", "") or ""),
                "origen": str(accion.get("origen", "usuario") or "usuario"),
                "estado": str(accion.get("estado", "pendiente") or "pendiente"),
                "reversible": bool(accion.get("reversible", False)),
                "creada_en": str(accion.get("creada_en", "") or ""),
                "aplicada_en": accion.get("aplicada_en"),
                "deshecha_en": accion.get("deshecha_en"),
                "rechazada_en": accion.get("rechazada_en"),
                "motivo_rechazo": accion.get("motivo_rechazo"),
                "resumen_deshacer": accion.get("resumen_deshacer"),
                "payload": accion.get("payload") or {},
                "previsualizacion": accion.get("previsualizacion") or {},
                "entradas_usadas": accion.get("entradas_usadas") or [],
                "traza_id": accion.get("traza_id") or None,
                "snapshot_deshacer": accion.get("snapshot_deshacer"),
            }
        )
        res = self._rest_json(
            "POST",
            "acciones",
            params={"on_conflict": "id"},
            json_body=fila,
            prefer="resolution=merge-duplicates,return=representation",
        )
        return res[0] if isinstance(res, list) and res else fila

    def listar_acciones(self, estado: str | None = None, limite: int = 60) -> list[dict[str, Any]]:
        params: dict[str, str] = self._con_user_params(
            {
                "select": "*",
                "order": "creada_en.desc",
                "limit": str(max(1, int(limite))),
            }
        )
        if estado:
            params["estado"] = f"eq.{estado}"
        filas = self._rest_json("GET", "acciones", params=params, prefer="")
        return filas if isinstance(filas, list) else []

    def obtener_accion(self, accion_id: str) -> dict[str, Any] | None:
        filas = self._rest_json(
            "GET",
            "acciones",
            params=self._con_user_params({"select": "*", "id": f"eq.{accion_id}", "limit": "1"}),
            prefer="",
        )
        return filas[0] if isinstance(filas, list) and filas else None


def obtener_jwks_supabase(url: str, timeout: int = 10) -> dict[str, Any]:
    """Descarga el documento JWKS público de Supabase Auth."""
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            datos = json.loads(resp.read().decode("utf-8"))
            if not isinstance(datos, dict) or not isinstance(datos.get("keys"), list):
                raise ErrorSupabase("El endpoint JWKS no devolvió un conjunto de claves válido.")
            return datos
    except ErrorSupabase:
        raise
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError) as exc:
        raise ErrorSupabase(f"No se pudo obtener JWKS desde Supabase: {exc}") from exc


def crear_cliente_supabase(
    env_path: Path | None = None,
    config_json_path: Path | None = None,
    transport: TransportSupabase | None = None,
    user_id: str | None = None,
    user_token: str | None = None,
) -> ClienteSupabase:
    """Construye un `ClienteSupabase` desde variables de entorno y config UI."""
    cfg = ConfiguracionSupabase.desde_entorno(
        env_path=env_path,
        config_json_path=config_json_path,
    )
    return ClienteSupabase(
        config=cfg,
        transport=transport,
        user_id=user_id,
        user_token=user_token,
    )
