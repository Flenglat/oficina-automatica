"""Autenticación, autorización (RBAC), validación JWT (Supabase JWKS) y sanitización de entradas."""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from dotenv import load_dotenv

from src.servicios.almacen_supabase import ErrorSupabase, obtener_jwks_supabase

ROL_NIVEL: dict[str, int] = {
    "lector": 1,
    "operador": 2,
    "admin": 3,
}

ORIGENES_CORS_LOCALES = [
    "http://localhost:7860",
    "http://127.0.0.1:7860",
    "http://localhost:8765",
    "http://127.0.0.1:8765",
]

COOKIE_SESION = "oficina_token"
COOKIE_REFRESH = "oficina_refresh_token"

_RE_USER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
JwksFetcher = Callable[[str, int], dict[str, Any]]


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def _b64url_decode(segmento: str) -> bytes:
    pad = "=" * (-len(segmento) % 4)
    return base64.urlsafe_b64decode(segmento + pad)


def sanitizar_user_id(user_id: str | None) -> str:
    """Valida que el identificador de usuario sea seguro para rutas de disco y Storage."""
    limpio = str(user_id or "").strip()
    if not limpio or not _RE_USER_ID.match(limpio):
        raise ValueError(f"Identificador de usuario inválido: {user_id!r}")
    return limpio


def sanitizar_nombre_archivo(nombre: str) -> str:
    """Valida y normaliza un nombre de archivo evitando path traversal y archivos ocultos/temporales."""
    bruto = str(nombre or "").strip()
    if not bruto or "/" in bruto or "\\" in bruto or "\x00" in bruto:
        raise ValueError(f"Nombre de archivo inválido: {nombre!r}")
    if any(ord(c) < 32 for c in bruto):
        raise ValueError(f"Nombre de archivo contiene caracteres de control: {nombre!r}")
    limpio = Path(bruto).name.strip()
    if (
        not limpio
        or limpio in (".", "..")
        or limpio.startswith(".")
        or limpio.startswith("~$")
        or limpio.lower().endswith(".tmp")
        or re.search(r"[:*?\"<>|]", limpio)
    ):
        raise ValueError(f"Nombre de archivo no permitido: {nombre!r}")
    return limpio


def resolver_ruta_segura(base_dir: Path, nombre: str) -> Path:
    """Resuelve `base_dir / nombre` garantizando que permanezca dentro de `base_dir`."""
    limpio = sanitizar_nombre_archivo(nombre)
    raiz = base_dir.resolve()
    destino = (raiz / limpio).resolve()
    if destino.parent != raiz:
        raise ValueError(f"Ruta fuera del directorio permitido: {nombre!r}")
    return destino


def extraer_token_peticion(
    authorization: str | None = None,
    x_api_key: str | None = None,
    cookie_token: str | None = None,
) -> str:
    """Extrae credenciales de `Authorization: Bearer ...`, `X-API-Key` o cookie de sesión."""
    if authorization:
        partes = authorization.strip().split(None, 1)
        if len(partes) == 2 and partes[0].lower() == "bearer":
            return partes[1].strip()
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return ""


@dataclass
class UsuarioAutenticado:
    """Identidad autenticada en la petición actual (local, token estático o Supabase Auth)."""

    user_id: str | None = None
    email: str = ""
    nombre: str = ""
    avatar_url: str = ""
    proveedor: str = ""
    rol: str = "local-admin"
    origen: str = "local"  # "local" | "token" | "supabase"
    access_token: str = ""

    def resumen_publico(self) -> dict[str, Any] | None:
        if not self.user_id and not self.email:
            return None
        return {
            "id": self.user_id or "",
            "email": self.email,
            "nombre": self.nombre or self.email,
            "avatar_url": self.avatar_url,
            "proveedor": self.proveedor or "email",
        }


class ErrorTokenJWT(ValueError):
    """Error de formato, firma o vigencia al validar un JWT de Supabase."""


def _fetch_jwks_urllib(url: str, timeout: int = 10) -> dict[str, Any]:
    try:
        return obtener_jwks_supabase(url, timeout=timeout)
    except ErrorSupabase as exc:
        raise ErrorTokenJWT(str(exc)) from exc


_JWKS_GLOBAL_LOCK = threading.Lock()
_JWKS_GLOBAL_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


class VerificadorJWTSupabase:
    """Validador criptográfico de JWT de Supabase Auth usando JWKS (ES256/RS256) o secreto HS256."""

    def __init__(
        self,
        jwks_url: str = "",
        supabase_url: str = "",
        jwt_secret: str = "",
        jwks_fetcher: JwksFetcher | None = None,
        cache_ttl_segundos: int = 300,
    ) -> None:
        self.jwks_url = str(jwks_url or "").strip()
        self.supabase_url = str(supabase_url or "").strip().rstrip("/")
        self.jwt_secret = str(jwt_secret or "").strip()
        self._custom_fetcher = jwks_fetcher is not None
        self._fetcher = jwks_fetcher or _fetch_jwks_urllib
        self._cache_ttl = max(10, int(cache_ttl_segundos))
        self._lock = threading.Lock()
        self._keys_cache: list[dict[str, Any]] = []
        self._cache_expira: float = 0.0

    def _obtener_keys(self, forzar: bool = False) -> list[dict[str, Any]]:
        if not self.jwks_url:
            return []
        ahora = time.monotonic()
        if not self._custom_fetcher:
            with _JWKS_GLOBAL_LOCK:
                cached = _JWKS_GLOBAL_CACHE.get(self.jwks_url)
                if not forzar and cached and ahora < cached[0]:
                    return list(cached[1])
                datos = self._fetcher(self.jwks_url, 10)
                keys = [k for k in datos.get("keys", []) if isinstance(k, dict)]
                _JWKS_GLOBAL_CACHE[self.jwks_url] = (time.monotonic() + self._cache_ttl, keys)
                return list(keys)

        with self._lock:
            if not forzar and self._keys_cache and ahora < self._cache_expira:
                return list(self._keys_cache)
            datos = self._fetcher(self.jwks_url, 10)
            keys = [k for k in datos.get("keys", []) if isinstance(k, dict)]
            self._keys_cache = keys
            self._cache_expira = time.monotonic() + self._cache_ttl
            return list(keys)

    @staticmethod
    def _ec_curve_y_hash(crv: str, alg: str) -> tuple[ec.EllipticCurve, hashes.HashAlgorithm, int]:
        if crv == "P-256" or alg == "ES256":
            return ec.SECP256R1(), hashes.SHA256(), 32
        if crv == "P-384" or alg == "ES384":
            return ec.SECP384R1(), hashes.SHA384(), 48
        if crv == "P-521" or alg == "ES512":
            return ec.SECP521R1(), hashes.SHA512(), 66
        raise ErrorTokenJWT(f"Curva EC no soportada en JWK: {crv or alg}")

    @staticmethod
    def _rsa_hash(alg: str) -> hashes.HashAlgorithm:
        if alg == "RS256":
            return hashes.SHA256()
        if alg == "RS384":
            return hashes.SHA384()
        if alg == "RS512":
            return hashes.SHA512()
        raise ErrorTokenJWT(f"Algoritmo RSA no soportado: {alg}")

    @classmethod
    def _verificar_con_jwk(
        cls,
        jwk: dict[str, Any],
        alg: str,
        signing_input: bytes,
        signature: bytes,
    ) -> None:
        kty = str(jwk.get("kty") or "").upper()
        if kty == "EC":
            crv = str(jwk.get("crv") or "")
            curva, hash_alg, coord_len = cls._ec_curve_y_hash(crv, alg)
            if len(signature) != coord_len * 2:
                raise ErrorTokenJWT("Firma ECDSA con longitud inválida.")
            x = int.from_bytes(_b64url_decode(str(jwk["x"])), "big")
            y = int.from_bytes(_b64url_decode(str(jwk["y"])), "big")
            pub = ec.EllipticCurvePublicNumbers(x, y, curva).public_key()
            r = int.from_bytes(signature[:coord_len], "big")
            s = int.from_bytes(signature[coord_len:], "big")
            der_sig = encode_dss_signature(r, s)
            pub.verify(der_sig, signing_input, ec.ECDSA(hash_alg))
            return

        if kty == "RSA":
            hash_alg = cls._rsa_hash(alg)
            n = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
            e = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
            pub_rsa = rsa.RSAPublicNumbers(e, n).public_key()
            pub_rsa.verify(signature, signing_input, padding.PKCS1v15(), hash_alg)
            return

        raise ErrorTokenJWT(f"Tipo de clave JWK no soportado: {kty}")

    def verificar(self, token: str, ahora_epoch: float | None = None) -> dict[str, Any]:
        """Valida firma, vigencia y claims básicos de un JWT y devuelve su payload."""
        limpio = str(token or "").strip()
        partes = limpio.split(".")
        if len(partes) != 3 or not all(partes):
            raise ErrorTokenJWT("El token no tiene formato JWT válido.")

        try:
            header = json.loads(_b64url_decode(partes[0]).decode("utf-8"))
            payload = json.loads(_b64url_decode(partes[1]).decode("utf-8"))
            signature = _b64url_decode(partes[2])
        except Exception as exc:
            raise ErrorTokenJWT("No se pudo decodificar el JWT.") from exc

        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise ErrorTokenJWT("Cabecera o payload JWT inválidos.")

        alg = str(header.get("alg") or "").upper()
        kid = str(header.get("kid") or "")
        signing_input = f"{partes[0]}.{partes[1]}".encode("ascii")

        if alg in ("HS256", "HS384", "HS512"):
            if not self.jwt_secret:
                raise ErrorTokenJWT("Token HS256 recibido pero SUPABASE_JWT_SECRET no está configurado.")
            hash_fn = {"HS256": "sha256", "HS384": "sha384", "HS512": "sha512"}[alg]
            esperado = hmac.new(self.jwt_secret.encode("utf-8"), signing_input, hash_fn).digest()
            if not hmac.compare_digest(signature, esperado):
                raise ErrorTokenJWT("Firma HMAC inválida en el token.")
        elif alg in ("ES256", "ES384", "ES512", "RS256", "RS384", "RS512"):
            keys = self._obtener_keys(forzar=False)
            candidatas = [k for k in keys if (not kid or str(k.get("kid") or "") == kid)]
            if not candidatas and self.jwks_url:
                keys = self._obtener_keys(forzar=True)
                candidatas = [k for k in keys if (not kid or str(k.get("kid") or "") == kid)]
            if not candidatas:
                raise ErrorTokenJWT("No se encontró una clave pública coincidente en JWKS.")

            verificado = False
            ultimo_error: Exception | None = None
            for jwk in candidatas:
                try:
                    self._verificar_con_jwk(jwk, alg, signing_input, signature)
                    verificado = True
                    break
                except Exception as exc:
                    ultimo_error = exc
            if not verificado:
                raise ErrorTokenJWT(f"Firma JWT inválida: {ultimo_error}")
        else:
            raise ErrorTokenJWT(f"Algoritmo JWT no permitido: {alg or 'ninguno'}")

        ahora = time.time() if ahora_epoch is None else float(ahora_epoch)
        leeway = 30.0
        exp = payload.get("exp")
        if exp is None:
            raise ErrorTokenJWT("El token no contiene fecha de expiración (exp).")
        try:
            if ahora > float(exp) + leeway:
                raise ErrorTokenJWT("La sesión ha expirado. Inicia sesión nuevamente.")
        except (TypeError, ValueError) as exc:
            raise ErrorTokenJWT("Claim exp inválido en el token.") from exc

        nbf = payload.get("nbf")
        if nbf is not None:
            try:
                if ahora + leeway < float(nbf):
                    raise ErrorTokenJWT("El token aún no es válido (nbf).")
            except (TypeError, ValueError) as exc:
                raise ErrorTokenJWT("Claim nbf inválido en el token.") from exc

        if self.supabase_url:
            iss = str(payload.get("iss") or "").rstrip("/")
            esperado_iss = f"{self.supabase_url}/auth/v1"
            if iss and iss != esperado_iss and not iss.startswith(self.supabase_url):
                raise ErrorTokenJWT("Emisor (iss) de JWT no corresponde al proyecto Supabase configurado.")

        sub = str(payload.get("sub") or "").strip()
        role_claim = str(payload.get("role") or "").strip().lower()
        if not sub or role_claim == "anon":
            raise ErrorTokenJWT("El token no corresponde a un usuario autenticado.")
        sanitizar_user_id(sub)

        return payload


@dataclass
class ConfiguracionSeguridad:
    """Parámetros de autenticación por token, Supabase Auth (JWT/JWKS), RBAC, CORS y límites."""

    auth_requerida: bool = False
    token_admin: str = ""
    token_operador: str = ""
    token_lector: str = ""
    cors_origins: list[str] = field(default_factory=lambda: list(ORIGENES_CORS_LOCALES))
    max_upload_mb: float = 20.0
    max_archivos_lote: int = 50
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_jwks_url: str = ""
    supabase_jwt_secret: str = ""
    supabase_habilitado: bool = True
    supabase_auth_habilitado: bool = True
    supabase_admin_emails: tuple[str, ...] = ()
    supabase_rol_defecto: str = "operador"
    jwks_fetcher: JwksFetcher | None = None

    @classmethod
    def desde_entorno(
        cls,
        env_path: Path | None = None,
        jwks_fetcher: JwksFetcher | None = None,
    ) -> ConfiguracionSeguridad:
        if env_path is not None and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)
        elif env_path is None:
            load_dotenv(override=False)

        token_admin = os.getenv("OFICINA_API_TOKEN", "").strip()
        token_operador = os.getenv("OFICINA_OPERADOR_TOKEN", "").strip()
        token_lector = os.getenv("OFICINA_LECTOR_TOKEN", "").strip()
        hay_tokens = bool(token_admin or token_operador or token_lector)

        sb_url = str(os.getenv("SUPABASE_URL", "") or "").strip().rstrip("/")
        sb_pub = str(
            os.getenv("SUPABASE_PUBLISHABLE_KEY")
            or os.getenv("SUPABASE_ANON_KEY")
            or ""
        ).strip()
        sb_jwks = str(os.getenv("SUPABASE_JWKS_URL", "") or "").strip()
        if not sb_jwks and sb_url and sb_pub:
            sb_jwks = f"{sb_url}/auth/v1/.well-known/jwks.json"
        sb_jwt_secret = str(os.getenv("SUPABASE_JWT_SECRET", "") or "").strip()
        sb_habilitado = _parse_bool(os.getenv("SUPABASE_HABILITADO"), True)
        sb_auth_hab = _parse_bool(os.getenv("SUPABASE_AUTH_HABILITADO"), True)

        raw_admins = str(os.getenv("SUPABASE_ADMIN_EMAILS", "") or "").strip()
        admin_emails = tuple(e.strip().lower() for e in raw_admins.split(",") if e.strip())
        rol_def = str(os.getenv("OFICINA_SUPABASE_ROL_DEFECTO", "operador") or "operador").strip().lower()
        if rol_def not in ROL_NIVEL:
            rol_def = "operador"

        sb_auth_listo = bool(sb_habilitado and sb_auth_hab and sb_url and sb_pub and (sb_jwks or sb_jwt_secret))
        auth_req = _parse_bool(os.getenv("OFICINA_AUTH_REQUERIDA"), hay_tokens or sb_auth_listo)

        raw_cors = os.getenv("CORS_ORIGINS", "").strip()
        if raw_cors:
            cors = [o.strip() for o in raw_cors.split(",") if o.strip()]
        else:
            cors = list(ORIGENES_CORS_LOCALES)

        try:
            max_upload = max(0.1, float(os.getenv("OFICINA_MAX_UPLOAD_MB", "20.0")))
        except ValueError:
            max_upload = 20.0
        try:
            max_lote = max(1, int(os.getenv("OFICINA_MAX_ARCHIVOS_LOTE", "50")))
        except ValueError:
            max_lote = 50

        return cls(
            auth_requerida=auth_req,
            token_admin=token_admin,
            token_operador=token_operador,
            token_lector=token_lector,
            cors_origins=cors,
            max_upload_mb=max_upload,
            max_archivos_lote=max_lote,
            supabase_url=sb_url,
            supabase_publishable_key=sb_pub,
            supabase_jwks_url=sb_jwks,
            supabase_jwt_secret=sb_jwt_secret,
            supabase_habilitado=sb_habilitado,
            supabase_auth_habilitado=sb_auth_hab,
            supabase_admin_emails=admin_emails,
            supabase_rol_defecto=rol_def,
            jwks_fetcher=jwks_fetcher,
        )

    def supabase_auth_activa(self) -> bool:
        return bool(
            self.supabase_habilitado
            and self.supabase_auth_habilitado
            and self.supabase_url
            and self.supabase_publishable_key
            and (self.supabase_jwks_url or self.supabase_jwt_secret)
        )

    def requiere_autenticacion(self) -> bool:
        return self.auth_requerida or self.tokens_configurados() or self.supabase_auth_activa()

    def tokens_configurados(self) -> bool:
        return bool(self.token_admin or self.token_operador or self.token_lector)

    def verificador_jwt(self) -> VerificadorJWTSupabase:
        return VerificadorJWTSupabase(
            jwks_url=self.supabase_jwks_url,
            supabase_url=self.supabase_url,
            jwt_secret=self.supabase_jwt_secret,
            jwks_fetcher=self.jwks_fetcher,
        )

    def autenticar_token(self, token: str | None) -> str | None:
        """Valida un token estático en tiempo constante y devuelve su rol o `None`."""
        candidato = (token or "").strip()
        if not candidato:
            return None
        pares = (
            ("admin", self.token_admin),
            ("operador", self.token_operador),
            ("lector", self.token_lector),
        )
        rol_encontrado: str | None = None
        for rol, secreto in pares:
            if secreto and hmac.compare_digest(candidato, secreto):
                if rol_encontrado is None:
                    rol_encontrado = rol
        return rol_encontrado

    def autenticar_supabase_jwt(
        self,
        token: str | None,
        *,
        verificador: VerificadorJWTSupabase | None = None,
    ) -> UsuarioAutenticado | None:
        """Valida un JWT de Supabase Auth y devuelve el `UsuarioAutenticado` o `None`."""
        candidato = (token or "").strip()
        if not candidato or not self.supabase_auth_activa():
            return None
        if candidato.count(".") != 2:
            return None
        verif = verificador or self.verificador_jwt()
        try:
            claims = verif.verificar(candidato)
        except ErrorTokenJWT:
            return None

        user_id = sanitizar_user_id(str(claims["sub"]))
        email = str(claims.get("email") or "").strip()
        user_meta = claims.get("user_metadata") if isinstance(claims.get("user_metadata"), dict) else {}
        app_meta = claims.get("app_metadata") if isinstance(claims.get("app_metadata"), dict) else {}
        nombre = str(
            user_meta.get("full_name")
            or user_meta.get("name")
            or user_meta.get("user_name")
            or email
            or user_id
        ).strip()
        avatar_url = str(user_meta.get("avatar_url") or user_meta.get("picture") or "").strip()
        proveedor = str(app_meta.get("provider") or "email").strip().lower()

        rol_meta = str(app_meta.get("oficina_rol") or app_meta.get("role") or "").strip().lower()
        if rol_meta in ROL_NIVEL:
            rol = rol_meta
        elif email and email.lower() in self.supabase_admin_emails:
            rol = "admin"
        else:
            rol = self.supabase_rol_defecto

        return UsuarioAutenticado(
            user_id=user_id,
            email=email,
            nombre=nombre,
            avatar_url=avatar_url,
            proveedor=proveedor,
            rol=rol,
            origen="supabase",
            access_token=candidato,
        )

    def autenticar_peticion(
        self,
        token: str | None,
        *,
        verificador: VerificadorJWTSupabase | None = None,
    ) -> UsuarioAutenticado | None:
        """Autentica por token estático RBAC o por JWT de Supabase Auth."""
        rol_estatico = self.autenticar_token(token)
        if rol_estatico is not None:
            return UsuarioAutenticado(
                user_id=None,
                rol=rol_estatico,
                origen="token",
            )
        return self.autenticar_supabase_jwt(token, verificador=verificador)

    @staticmethod
    def tiene_permiso(rol_actual: str, rol_requerido: str) -> bool:
        return ROL_NIVEL.get(rol_actual, 0) >= ROL_NIVEL.get(rol_requerido, 99)

    def info_supabase_publica(self) -> dict[str, Any]:
        if not self.supabase_auth_activa():
            return {"habilitado": False}
        return {
            "habilitado": True,
            "url": self.supabase_url,
            "publishable_key": self.supabase_publishable_key,
            "google_habilitado": True,
            "email_habilitado": True,
        }

    def resumen_seguro(self) -> dict[str, Any]:
        return {
            "auth_requerida": self.requiere_autenticacion(),
            "tokens_configurados": self.tokens_configurados(),
            "supabase_auth_activa": self.supabase_auth_activa(),
            "multiusuario": self.supabase_auth_activa(),
            "roles_activos": [
                r
                for r, t in (
                    ("admin", self.token_admin),
                    ("operador", self.token_operador),
                    ("lector", self.token_lector),
                )
                if t
            ],
            "cors_origins": list(self.cors_origins),
            "max_upload_mb": self.max_upload_mb,
            "max_archivos_lote": self.max_archivos_lote,
        }
