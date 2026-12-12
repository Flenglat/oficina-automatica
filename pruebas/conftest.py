"""Fixtures compartidas e IA falsa determinista (cero costo, cero red)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pytest

from src.pipeline import ConfiguracionOficina


@dataclass
class FakeClienteIA:
    """Implementación falsa de ClienteIA para pruebas unitarias y punta a punta."""

    manejador_json: Callable[[str, Path | None, str], dict[str, Any]] | None = None
    manejador_texto: Callable[[str, str], str] | None = None
    manejador_imagen: Callable[[Path, str, str], str] | None = None
    llamadas: list[dict[str, Any]] = field(default_factory=list)

    def generar_texto(self, prompt: str, sistema: str = "") -> str:
        self.llamadas.append({"metodo": "generar_texto", "prompt": prompt, "sistema": sistema})
        if self.manejador_texto is not None:
            return self.manejador_texto(prompt, sistema)
        return "- Punto clave del fragmento analizado."

    def analizar_imagen(self, ruta_imagen: Path, prompt: str, sistema: str = "") -> str:
        self.llamadas.append(
            {
                "metodo": "analizar_imagen",
                "ruta_imagen": str(ruta_imagen),
                "prompt": prompt,
                "sistema": sistema,
            }
        )
        if self.manejador_imagen is not None:
            return self.manejador_imagen(ruta_imagen, prompt, sistema)
        return "Texto transcrito desde imagen."

    def extraer_json(
        self,
        prompt: str,
        ruta_imagen: Path | None = None,
        sistema: str = "",
    ) -> dict[str, Any]:
        self.llamadas.append(
            {
                "metodo": "extraer_json",
                "ruta_imagen": str(ruta_imagen) if ruta_imagen else None,
                "prompt": prompt,
                "sistema": sistema,
            }
        )
        if self.manejador_json is not None:
            return self.manejador_json(prompt, ruta_imagen, sistema)
        return {}


@pytest.fixture
def entorno_oficina(tmp_path: Path) -> ConfiguracionOficina:
    """Crea un workspace temporal aislado con la estructura completa de carpetas."""
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    return config


@pytest.fixture(autouse=True)
def _aislar_supabase_en_pruebas(monkeypatch: pytest.MonkeyPatch) -> None:
    """Evita que pruebas locales carguen credenciales reales de Supabase desde `.env`."""
    for var in (
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_SECRET_KEY",
        "SUPABASE_KEY",
        "SUPABASE_PUBLISHABLE_KEY",
        "SUPABASE_ANON_KEY",
        "SUPABASE_JWKS_URL",
        "SUPABASE_JWT_SECRET",
    ):
        monkeypatch.setenv(var, "")
