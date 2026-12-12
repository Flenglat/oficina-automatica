"""Utilidades multiplataforma de rutas, persistencia atómica y estado del sistema."""

from __future__ import annotations

import json
import os
import platform
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


def resolver_directorio_codigo() -> Path:
    """Devuelve la raíz de código/recursos (soporta ejecución normal y PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)).resolve()
    return Path(__file__).resolve().parent.parent.parent


def _es_bundle_macos(ruta_ejecutable: Path) -> bool:
    return sys.platform == "darwin" and ".app/Contents/MacOS" in ruta_ejecutable.as_posix()


def resolver_directorio_datos(
    raiz_codigo: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resuelve el directorio persistente de datos (`entrada/`, `procesados/`, `salida/`).

    Prioridad:
    1. Variable de entorno `OFICINA_DATA_DIR` o `OFICINA_RAIZ`.
    2. En paquetes macOS `.app`, `~/Oficina Automatica` (evita escribir dentro del bundle).
    3. Directorio del ejecutable (PyInstaller) o raíz del proyecto.
    """
    entorno = os.environ if env is None else env
    personalizado = (
        entorno.get("OFICINA_DATA_DIR", "").strip()
        or entorno.get("OFICINA_RAIZ", "").strip()
    )
    if personalizado:
        return Path(personalizado).expanduser().resolve()

    if getattr(sys, "frozen", False):
        ejecutable = Path(sys.executable).resolve()
        if _es_bundle_macos(ejecutable):
            return (Path.home() / "Oficina Automatica").resolve()
        return ejecutable.parent

    if raiz_codigo is not None:
        return raiz_codigo.resolve()
    return resolver_directorio_codigo()


def resolver_ruta_env(
    raiz_datos: Path,
    raiz_codigo: Path | None = None,
) -> Path:
    """Resuelve la ruta al archivo `.env` priorizando el directorio persistente de datos."""
    env_datos = raiz_datos / ".env"
    if env_datos.is_file():
        return env_datos
    base_codigo = raiz_codigo or resolver_directorio_codigo()
    return base_codigo / ".env"


def sanitizar_nombre_archivo(nombre: str) -> str:
    """Extrae un nombre de archivo seguro multiplataforma (Windows/macOS/Linux)."""
    normalizado = str(nombre or "").replace("\\", "/").strip()
    limpio = Path(normalizado).name.strip()
    if (
        not limpio
        or limpio in (".", "..")
        or limpio.startswith(".")
        or limpio.startswith("~$")
        or limpio.lower().endswith(".tmp")
        or any(ord(ch) < 32 for ch in limpio)
    ):
        raise ValueError(f"Nombre de archivo no válido para procesamiento: {nombre!r}")
    return limpio


def escribir_bytes_atomico(ruta: Path, contenido: bytes) -> None:
    """Escribe bytes mediante archivo temporal + `os.replace` para evitar corrupción."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_raw = tempfile.mkstemp(prefix=".tmp_", suffix=".tmp", dir=str(ruta.parent))
    tmp_path = Path(tmp_raw)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(contenido)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, ruta)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def escribir_texto_atomico(ruta: Path, contenido: str, encoding: str = "utf-8") -> None:
    """Escribe texto UTF-8 de forma atómica."""
    escribir_bytes_atomico(ruta, contenido.encode(encoding))


def detectar_modo_despliegue(env: Mapping[str, str] | None = None) -> str:
    """Identifica el entorno de ejecución actual (docker, render, huggingface, ejecutable o local)."""
    entorno = os.environ if env is None else env
    explicito = entorno.get("OFICINA_MODO_DESPLIEGUE", "").strip().lower()
    if explicito:
        return explicito
    if entorno.get("SPACE_ID") or entorno.get("HF_SPACE_ID"):
        return "huggingface"
    if entorno.get("RENDER") or entorno.get("RENDER_SERVICE_ID"):
        return "render"
    if Path("/.dockerenv").exists() or entorno.get("DOCKER_CONTAINER", "").strip().lower() in ("1", "true"):
        return "docker"
    if getattr(sys, "frozen", False):
        return "ejecutable"
    return "local"


def obtener_info_plataforma(
    raiz_datos: Path,
    raiz_codigo: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Recopila diagnóstico seguro multiplataforma y de persistencia para UI/API."""
    entorno = os.environ if env is None else env
    so_raw = platform.system()
    so_nombre = {"Darwin": "macOS"}.get(so_raw, so_raw or sys.platform)

    carpetas = {
        "entrada": raiz_datos / "entrada",
        "procesados": raiz_datos / "procesados",
        "salida": raiz_datos / "salida",
        "resumenes": raiz_datos / "salida" / "resumenes",
    }
    escribible = all(os.access(p, os.W_OK) for p in carpetas.values() if p.exists())
    return {
        "sistema_operativo": so_nombre,
        "arquitectura": platform.machine() or "desconocida",
        "python_version": platform.python_version(),
        "modo_despliegue": detectar_modo_despliegue(entorno),
        "empaquetado": bool(getattr(sys, "frozen", False)),
        "directorio_datos": str(raiz_datos),
        "directorio_codigo": str(raiz_codigo or resolver_directorio_codigo()),
        "data_dir_personalizado": bool(
            entorno.get("OFICINA_DATA_DIR", "").strip()
            or entorno.get("OFICINA_RAIZ", "").strip()
        ),
        "directorios_escribibles": escribible,
        "persistencia": {
            "gastos_excel": (raiz_datos / "salida" / "gastos.xlsx").is_file(),
            "webhooks_json": (raiz_datos / "salida" / "webhooks_config.json").is_file(),
            "estado_sistema_json": (raiz_datos / "salida" / "estado_sistema.json").is_file(),
            "archivo_env": resolver_ruta_env(raiz_datos, raiz_codigo).is_file(),
        },
        "puerto": str(entorno.get("PORT") or entorno.get("OFICINA_PUERTO") or "8765"),
    }


class AlmacenEstadoSistema:
    """Persiste de forma atómica el estado operativo (`estado_sistema.json`).

    Guarda contadores acumulados de IA, estado de vigilancia e historial reciente
    de actividad entre reinicios y entre clientes (escritorio, tablet, móvil).
    """

    MAX_ACTIVIDAD = 50

    def __init__(self, ruta_archivo: Path) -> None:
        self.ruta_archivo = ruta_archivo
        self._lock = threading.RLock()

    def _estado_defecto(self) -> dict[str, Any]:
        return {
            "ia_llamadas_realizadas": 0,
            "ia_gasto_estimado_usd": 0.0,
            "vigilancia_activa": False,
            "actividad": [],
            "actualizado_en": "",
        }

    def _leer_unlocked(self) -> dict[str, Any]:
        base = self._estado_defecto()
        if not self.ruta_archivo.is_file():
            return base
        try:
            datos = json.loads(self.ruta_archivo.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return base
        if not isinstance(datos, dict):
            return base

        base["ia_llamadas_realizadas"] = max(0, int(datos.get("ia_llamadas_realizadas", 0) or 0))
        base["ia_gasto_estimado_usd"] = max(0.0, float(datos.get("ia_gasto_estimado_usd", 0.0) or 0.0))
        base["vigilancia_activa"] = bool(datos.get("vigilancia_activa", False))
        act = datos.get("actividad", [])
        base["actividad"] = [x for x in act if isinstance(x, dict)][: self.MAX_ACTIVIDAD] if isinstance(act, list) else []
        base["actualizado_en"] = str(datos.get("actualizado_en", ""))
        return base

    def _guardar_unlocked(self, datos: dict[str, Any]) -> None:
        datos["actualizado_en"] = datetime.now(timezone.utc).isoformat()
        escribir_texto_atomico(
            self.ruta_archivo,
            json.dumps(datos, ensure_ascii=False, indent=2),
        )

    def obtener_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._leer_unlocked()

    def registrar_uso_ia(self, delta_llamadas: int, delta_gasto_usd: float) -> dict[str, Any]:
        with self._lock:
            datos = self._leer_unlocked()
            if delta_llamadas > 0:
                datos["ia_llamadas_realizadas"] += int(delta_llamadas)
            if delta_gasto_usd > 0:
                datos["ia_gasto_estimado_usd"] = round(
                    datos["ia_gasto_estimado_usd"] + float(delta_gasto_usd), 6
                )
            self._guardar_unlocked(datos)
            return datos

    def reiniciar_uso_ia(self) -> dict[str, Any]:
        with self._lock:
            datos = self._leer_unlocked()
            datos["ia_llamadas_realizadas"] = 0
            datos["ia_gasto_estimado_usd"] = 0.0
            self._guardar_unlocked(datos)
            return datos

    def establecer_vigilancia(self, activa: bool) -> dict[str, Any]:
        with self._lock:
            datos = self._leer_unlocked()
            datos["vigilancia_activa"] = bool(activa)
            self._guardar_unlocked(datos)
            return datos

    def registrar_actividad(
        self,
        tipo: str,
        titulo: str,
        mensaje: str,
        categoria: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            datos = self._leer_unlocked()
            evento = {
                "tipo": tipo,
                "titulo": titulo,
                "mensaje": mensaje,
                "cat": categoria,
                "cuando": datetime.now(timezone.utc).isoformat(),
            }
            datos["actividad"] = [evento, *datos["actividad"]][: self.MAX_ACTIVIDAD]
            self._guardar_unlocked(datos)
            return datos
