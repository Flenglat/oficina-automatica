"""Pipeline principal que conecta los 3 módulos independientes (Regla de oro #2)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.core.modelos import Resultado
from src.modulos.facturas import procesar_factura
from src.modulos.organizador import organizar_archivo
from src.modulos.enrutador import enrutar_comprobante
from src.modulos.resumenes import generar_resumen
from src.servicios.archivos import mover_sin_sobrescribir
from src.servicios.ia import ClienteIA
from src.servicios.webhooks import ClienteWebhooks, crear_cliente_webhooks


@dataclass
class ConfiguracionOficina:
    """Rutas de trabajo de la oficina automática."""

    raiz: Path

    @property
    def dir_entrada(self) -> Path:
        return self.raiz / "entrada"

    @property
    def dir_procesados(self) -> Path:
        return self.raiz / "procesados"

    @property
    def dir_revisar(self) -> Path:
        return self.dir_procesados / "revisar"

    @property
    def ruta_excel(self) -> Path:
        return self.raiz / "salida" / "gastos.xlsx"

    @property
    def ruta_config_webhooks(self) -> Path:
        return self.raiz / "salida" / "webhooks_config.json"

    @property
    def dir_resumenes(self) -> Path:
        return self.raiz / "salida" / "resumenes"

    def asegurar_directorios(self) -> None:
        """Garantiza que toda la estructura de carpetas exista antes de ejecutar."""
        for carpeta in (
            self.dir_entrada,
            self.dir_procesados / "facturas",
            self.dir_procesados / "tickets",
            self.dir_procesados / "documentos",
            self.dir_revisar,
            self.dir_resumenes,
        ):
            carpeta.mkdir(parents=True, exist_ok=True)


def _es_archivo_procesable(ruta: Path) -> bool:
    if not ruta.is_file():
        return False
    nombre = ruta.name
    if nombre.startswith(".") or nombre.startswith("~$") or nombre.lower().endswith(".tmp"):
        return False
    return True


def _resguardar_si_existe(ruta: Path, dir_revisar: Path) -> str | None:
    if ruta.exists() and ruta.is_file():
        try:
            return str(mover_sin_sobrescribir(ruta, dir_revisar))
        except OSError:
            return None
    return None


def procesar_archivo(
    ruta_archivo: Path,
    config: ConfiguracionOficina,
    ia: ClienteIA,
    webhooks: ClienteWebhooks | None = None,
) -> dict[str, Any]:
    """Ejecuta el flujo completo para un archivo individual de `entrada/`."""
    config.asegurar_directorios()
    if webhooks is None:
        webhooks = crear_cliente_webhooks(env_path=config.raiz / ".env", config_json_path=config.ruta_config_webhooks)
    nombre_original = ruta_archivo.name

    try:
        res_org = organizar_archivo(
            ruta_archivo=ruta_archivo,
            dir_procesados=config.dir_procesados,
            ia=ia,
        )
    except Exception as exc:
        _resguardar_si_existe(ruta_archivo, config.dir_revisar)
        return {
            "archivo": nombre_original,
            "estado": "error",
            "categoria": "revisar",
            "organizacion": None,
            "procesamiento": None,
            "mensaje": f"Error inesperado al organizar archivo ({exc}); resguardado en revisar/.",
            "enrutamiento": None,
        }

    if res_org.estado != "ok":
        return {
            "archivo": nombre_original,
            "estado": res_org.estado,
            "categoria": "revisar",
            "organizacion": res_org,
            "procesamiento": None,
            "mensaje": res_org.mensaje,
            "enrutamiento": None,
        }

    datos_org = res_org.datos if isinstance(res_org.datos, dict) else {}
    categoria = str(datos_org.get("categoria", "revisar"))
    ruta_destino_raw = datos_org.get("ruta_destino")
    if not ruta_destino_raw:
        _resguardar_si_existe(ruta_archivo, config.dir_revisar)
        return {
            "archivo": nombre_original,
            "estado": "error",
            "categoria": "revisar",
            "organizacion": res_org,
            "procesamiento": None,
            "mensaje": "El organizador no devolvió ruta_destino válida; resguardado en revisar/.",
            "enrutamiento": None,
        }

    ruta_clasificada = Path(str(ruta_destino_raw))
    res_proc: Resultado | None = None

    try:
        if categoria in ("facturas", "tickets"):
            res_proc = procesar_factura(
                ruta_archivo=ruta_clasificada,
                ruta_excel=config.ruta_excel,
                ia=ia,
                dir_revisar=config.dir_revisar,
                categoria=categoria,
            )
        elif categoria == "documentos":
            res_proc = generar_resumen(
                ruta_archivo=ruta_clasificada,
                dir_salida=config.dir_resumenes,
                ia=ia,
                dir_revisar=config.dir_revisar,
            )
    except Exception as exc:
        _resguardar_si_existe(ruta_clasificada, config.dir_revisar)
        return {
            "archivo": nombre_original,
            "estado": "error",
            "categoria": categoria,
            "organizacion": res_org,
            "procesamiento": None,
            "mensaje": f"Error inesperado al procesar '{categoria}' ({exc}); resguardado en revisar/.",
            "enrutamiento": None,
        }

    res_enrut = None
    if res_proc is not None and res_proc.estado == "ok" and categoria in ("facturas", "tickets"):
        datos_proc = res_proc.datos if isinstance(res_proc.datos, dict) else {}
        res_enrut = enrutar_comprobante(ruta_archivo=ruta_clasificada, ia=ia, webhooks=webhooks,
            categoria_sugerida=categoria, factura=datos_proc.get("factura") if isinstance(datos_proc.get("factura"), object) else None,
            dir_procesados=config.dir_procesados, dir_revisar=config.dir_revisar,
            hash_archivo=str(datos_proc.get("hash", "")))
        datos_enrut = res_enrut.datos if isinstance(res_enrut.datos, dict) else {}
        if datos_enrut.get("categoria") in ("facturas", "tickets", "revisar"):
            categoria = datos_enrut["categoria"]
        estado_final = res_enrut.estado
        mensaje_final = res_enrut.mensaje
        if res_enrut.estado == "ok" and datos_enrut.get("webhook_enviado"):
            mensaje_final += f" Webhook enviado (HTTP {datos_enrut.get('webhook_status')})."
    else:
        estado_final = res_proc.estado if res_proc is not None else res_org.estado
        mensaje_final = res_proc.mensaje if res_proc is not None else res_org.mensaje
        if res_proc is not None and res_proc.estado == "revisar" and webhooks.esta_configurado("revisar"):
            datos_proc = res_proc.datos if isinstance(res_proc.datos, dict) else {}
            try:
                webhooks.enviar_comprobante("revisar", Path(str(datos_proc.get("ruta_revision") or ruta_clasificada)), factura=datos_proc.get("factura"), hash_archivo=str(datos_proc.get("hash", "")))
            except Exception:
                pass

    return {
        "archivo": nombre_original,
        "estado": estado_final,
        "categoria": categoria,
        "organizacion": res_org,
        "procesamiento": res_proc,
        "mensaje": mensaje_final,
        "enrutamiento": res_enrut,
    }


def procesar_entrada(
    config: ConfiguracionOficina,
    ia: ClienteIA,
    webhooks: ClienteWebhooks | None = None,
) -> list[dict[str, Any]]:
    """Procesa en lote todos los archivos pendientes dentro de `entrada/`."""
    config.asegurar_directorios()
    archivos = sorted(
        (p for p in config.dir_entrada.iterdir() if _es_archivo_procesable(p)),
        key=lambda p: p.name.lower(),
    )
    return [procesar_archivo(archivo, config=config, ia=ia, webhooks=webhooks) for archivo in archivos]
