"""Modelos de datos de dominio para Oficina Automática.

Regla de oro #1: este módulo no importa nada de `servicios/` ni `modulos/`.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

EstadoResultado = Literal["ok", "revisar", "error"]
CategoriaOrganizacion = Literal["facturas", "tickets", "documentos", "revisar"]
TipoComprobante = Literal["factura", "ticket", "revisar"]


@dataclass
class DecisionComprobante:
    tipo: TipoComprobante
    confianza: float
    razon: str = ""
    senales: list[str] = field(default_factory=list)
    origen_decision: str = "reglas"


@dataclass
class Resultado:
    """Contrato estándar de respuesta para todos los módulos del pipeline."""

    estado: EstadoResultado
    datos: Any = None
    mensaje: str = ""

    def __post_init__(self) -> None:
        if self.estado not in ("ok", "revisar", "error"):
            raise ValueError(f"Estado inválido para Resultado: {self.estado!r}")


@dataclass
class Factura:
    """Representa los datos contables extraídos de una factura o ticket."""

    fecha: str
    proveedor: str
    subtotal: float
    impuestos: float
    total: float
    archivo_origen: str = ""
    categoria: str = "facturas"


@dataclass
class PreguntaRespuesta:
    """Par pregunta/respuesta generado como material de estudio."""

    pregunta: str
    respuesta: str


@dataclass
class Resumen:
    """Representa el resumen estructurado y cuestionario de un documento."""

    titulo: str
    resumen: str
    preguntas: list[PreguntaRespuesta] = field(default_factory=list)
    archivo_origen: str = ""
