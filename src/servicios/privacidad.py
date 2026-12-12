"""Servicios de privacidad, redacción de PII y políticas de datos para Oficina Automática."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


class ErrorPrivacidad(RuntimeError):
    """Se lanza cuando una operación viola la política de privacidad configurada."""


_PATRON_TARJETA = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PATRON_CLABE = re.compile(r"(?<!\d)\d{18}(?!\d)")
_PATRON_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_PATRON_CURP = re.compile(
    r"\b[A-Z][AEIOUX][A-Z]{2}\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[HM]"
    r"(?:AS|BC|BS|CC|CL|CM|CS|CH|DF|DG|GT|GR|HG|JC|MC|MN|MS|NT|NL|OC|PL|QT|QR|SP|SL|SR|TC|TS|TL|VZ|YN|ZS|NE)"
    r"[B-DF-HJ-NP-TV-Z]{3}[A-Z\d]\d\b",
    re.IGNORECASE,
)
_PATRON_EMAIL = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
_PATRON_TELEFONO = re.compile(
    r"(?:(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{3,4}[\s.-]\d{4}(?![\s.-]?\d)|"
    r"(?:\b(?:tel|tel[eé]fono|cel|celular|whatsapp|m[oó]vil)[:\s]*\+?\d{10,13}(?!\d)))",
    re.IGNORECASE,
)
_PATRON_SECRETOS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE),
    re.compile(r"\bsk-(?:or-v1-)?[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bsb_secret_[A-Za-z0-9_\-]{12,}\b"),
    re.compile(
        r"((?:api[_-]?key|token|secret|password|clave|authorization)\s*[=:]\s*['\"]?)([^\s'\",;]{6,})",
        re.IGNORECASE,
    ),
]


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def _luhn_valido(digitos: str) -> bool:
    """Valida secuencias numéricas de tarjeta mediante el algoritmo de Luhn."""
    if not (13 <= len(digitos) <= 19) or len(set(digitos)) == 1:
        return False
    total = 0
    reverso = digitos[::-1]
    for idx, ch in enumerate(reverso):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def enmascarar_secretos(texto: str) -> str:
    """Oculta llaves API, tokens Bearer y credenciales antes de registrar en logs o errores."""
    if not texto:
        return ""
    resultado = str(texto)
    resultado = _PATRON_SECRETOS[0].sub(r"\1[SECRETO_REDACTADO]", resultado)
    resultado = _PATRON_SECRETOS[1].sub("[SECRETO_REDACTADO]", resultado)
    resultado = _PATRON_SECRETOS[2].sub("[SECRETO_REDACTADO]", resultado)
    resultado = _PATRON_SECRETOS[3].sub(r"\1[SECRETO_REDACTADO]", resultado)
    return resultado


def redactar_pii(texto: str) -> tuple[str, dict[str, int]]:
    """Enmascara datos personales y financieros sensibles sin alterar montos ni fechas."""
    if not texto:
        return "", {}

    conteos: dict[str, int] = {}
    actual = str(texto)

    def _contar(clave: str, n: int) -> None:
        if n > 0:
            conteos[clave] = conteos.get(clave, 0) + n

    actual = enmascarar_secretos(actual)
    if "[SECRETO_REDACTADO]" in actual:
        conteos["secretos"] = actual.count("[SECRETO_REDACTADO]")

    def _reemplazar_tarjeta(match: re.Match[str]) -> str:
        bruto = match.group(0)
        digitos = re.sub(r"\D", "", bruto)
        if _luhn_valido(digitos):
            _contar("tarjetas", 1)
            return "[TARJETA_REDACTADA]"
        return bruto

    actual = _PATRON_TARJETA.sub(_reemplazar_tarjeta, actual)

    actual, n_clabe = _PATRON_CLABE.subn("[CUENTA_REDACTADA]", actual)
    _contar("cuentas", n_clabe)

    actual, n_iban = _PATRON_IBAN.subn("[CUENTA_REDACTADA]", actual)
    _contar("cuentas", n_iban)

    actual, n_curp = _PATRON_CURP.subn("[CURP_REDACTADA]", actual)
    _contar("curp", n_curp)

    actual, n_email = _PATRON_EMAIL.subn("[EMAIL_REDACTADO]", actual)
    _contar("emails", n_email)

    actual, n_tel = _PATRON_TELEFONO.subn("[TELEFONO_REDACTADO]", actual)
    _contar("telefonos", n_tel)

    return actual, conteos


@dataclass
class ConfiguracionPrivacidad:
    """Política operativa de privacidad para proveedores de IA, webhooks y logs."""

    solo_local: bool = False
    proveedores_permitidos: tuple[str, ...] = ("ollama", "openrouter", "dashscope", "gemini")
    redactar_pii_nube: bool = True
    redactar_pii_local: bool = False
    openrouter_zero_retention: bool = True
    incluir_texto_crudo_en_logs: bool = False
    permitir_redes_privadas_webhooks: bool = False

    @classmethod
    def desde_entorno(
        cls,
        env_path: Path | None = None,
        config_json_path: Path | None = None,
    ) -> ConfiguracionPrivacidad:
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        elif env_path is None:
            load_dotenv(override=False)

        raw_prov = os.getenv(
            "PRIVACIDAD_PROVEEDORES_PERMITIDOS", "ollama,openrouter,dashscope,gemini"
        )
        proveedores = tuple(
            p.strip().lower() for p in raw_prov.split(",") if p.strip()
        ) or ("ollama",)

        valores: dict[str, Any] = {
            "solo_local": _parse_bool(os.getenv("PRIVACIDAD_SOLO_LOCAL"), False),
            "proveedores_permitidos": proveedores,
            "redactar_pii_nube": _parse_bool(os.getenv("PRIVACIDAD_REDACTAR_PII_NUBE"), True),
            "redactar_pii_local": _parse_bool(os.getenv("PRIVACIDAD_REDACTAR_PII_LOCAL"), False),
            "openrouter_zero_retention": _parse_bool(
                os.getenv("PRIVACIDAD_ZERO_RETENTION"), True
            ),
            "incluir_texto_crudo_en_logs": _parse_bool(
                os.getenv("PRIVACIDAD_LOGS_CRUDOS"), False
            ),
            "permitir_redes_privadas_webhooks": _parse_bool(
                os.getenv("WEBHOOK_PERMITIR_REDES_PRIVADAS"), False
            ),
        }

        if config_json_path is not None and config_json_path.is_file():
            try:
                override = json.loads(config_json_path.read_text(encoding="utf-8"))
                if isinstance(override, dict):
                    for campo in (
                        "solo_local",
                        "redactar_pii_nube",
                        "redactar_pii_local",
                        "openrouter_zero_retention",
                        "incluir_texto_crudo_en_logs",
                        "permitir_redes_privadas_webhooks",
                    ):
                        if campo in override:
                            valores[campo] = bool(override[campo])
                    if "proveedores_permitidos" in override and isinstance(
                        override["proveedores_permitidos"], list
                    ):
                        valores["proveedores_permitidos"] = tuple(
                            str(x).strip().lower()
                            for x in override["proveedores_permitidos"]
                            if str(x).strip()
                        ) or ("ollama",)
            except (OSError, json.JSONDecodeError):
                pass

        return cls(**valores)

    def guardar_en_json(self, ruta_json: Path) -> None:
        ruta_json.parent.mkdir(parents=True, exist_ok=True)
        datos = asdict(self)
        datos["proveedores_permitidos"] = list(self.proveedores_permitidos)
        ruta_json.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")

    def resumen_seguro(self) -> dict[str, Any]:
        return {
            "solo_local": self.solo_local,
            "proveedores_permitidos": list(self.proveedores_permitidos),
            "redactar_pii_nube": self.redactar_pii_nube,
            "redactar_pii_local": self.redactar_pii_local,
            "openrouter_zero_retention": self.openrouter_zero_retention,
            "incluir_texto_crudo_en_logs": self.incluir_texto_crudo_en_logs,
            "permitir_redes_privadas_webhooks": self.permitir_redes_privadas_webhooks,
        }


def validar_proveedor_privacidad(proveedor: str, config: ConfiguracionPrivacidad) -> None:
    """Verifica que el proveedor de IA cumpla la política de privacidad activa."""
    prov = (proveedor or "").strip().lower()
    if config.solo_local and prov != "ollama":
        raise ErrorPrivacidad(
            f"Política solo-local activa: el proveedor en la nube {prov!r} está bloqueado. "
            "Usa 'ollama' o desactiva PRIVACIDAD_SOLO_LOCAL."
        )
    if prov not in config.proveedores_permitidos:
        raise ErrorPrivacidad(
            f"El proveedor {prov!r} no está autorizado por la política de privacidad "
            f"(permitidos: {', '.join(config.proveedores_permitidos)})."
        )
