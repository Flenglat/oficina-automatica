"""Pruebas de soporte multiusuario, Supabase Auth (Google/email JWT+JWKS), aislamiento y respaldo local."""

from __future__ import annotations

import base64
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi.testclient import TestClient

import escritorio.servidor as servidor
from pruebas.conftest import FakeClienteIA
from src.pipeline import ConfiguracionOficina
from src.servicios.almacen_supabase import (
    ClienteSupabase,
    ConfiguracionSupabase,
    SQL_ESQUEMA_SUPABASE,
    TABLAS_REQUERIDAS,
)
from src.servicios.seguridad import (
    ConfiguracionSeguridad,
    ErrorTokenJWT,
    VerificadorJWTSupabase,
)

DIR_MUESTRAS = Path(__file__).resolve().parent / "archivos_prueba"
DIR_UI = Path(__file__).resolve().parent.parent / "escritorio" / "ui"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _generar_ec_keypair() -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    nums = priv.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "alg": "ES256",
        "kid": "test-ec-kid-1",
        "use": "sig",
        "x": _b64url(nums.x.to_bytes(32, "big")),
        "y": _b64url(nums.y.to_bytes(32, "big")),
    }
    return priv, jwk


def _generar_rsa_keypair() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nums = priv.public_key().public_numbers()
    n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
    e_bytes = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
    jwk = {
        "kty": "RSA",
        "alg": "RS256",
        "kid": "test-rsa-kid-1",
        "use": "sig",
        "n": _b64url(n_bytes),
        "e": _b64url(e_bytes),
    }
    return priv, jwk


def _firmar_jwt_es256(priv: ec.EllipticCurvePrivateKey, claims: dict[str, Any], kid: str = "test-ec-kid-1") -> str:
    hdr = _b64url(json.dumps({"alg": "ES256", "typ": "JWT", "kid": kid}).encode("utf-8"))
    pld = _b64url(json.dumps(claims).encode("utf-8"))
    signing_input = f"{hdr}.{pld}".encode("ascii")
    der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{hdr}.{pld}.{_b64url(raw_sig)}"


def _firmar_jwt_rs256(priv: rsa.RSAPrivateKey, claims: dict[str, Any], kid: str = "test-rsa-kid-1") -> str:
    hdr = _b64url(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}).encode("utf-8"))
    pld = _b64url(json.dumps(claims).encode("utf-8"))
    signing_input = f"{hdr}.{pld}".encode("ascii")
    sig = priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{hdr}.{pld}.{_b64url(sig)}"


class FakeSupabaseMultiUsuario:
    """Simula PostgREST + Storage con RLS por `user_id` y validación de token por usuario."""

    def __init__(self, verificador: VerificadorJWTSupabase) -> None:
        self.verificador = verificador
        self.tablas: dict[str, list[dict[str, Any]]] = {t: [] for t in TABLAS_REQUERIDAS}
        self.buckets: set[str] = {"oficina-automatica"}
        self.objetos: dict[str, dict[str, bytes]] = {"oficina-automatica": {}}
        self.next_gasto_id = 1
        self.headers_vistos: list[dict[str, str]] = []

    def _uid_desde_headers(self, headers: dict[str, str]) -> str | None:
        auth = headers.get("Authorization") or headers.get("authorization") or ""
        if auth.startswith("Bearer "):
            tok = auth[7:].strip()
            try:
                claims = self.verificador.verificar(tok)
                return str(claims["sub"])
            except ErrorTokenJWT:
                return None
        return None

    def transport(
        self,
        metodo: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: int,
    ) -> tuple[int, bytes]:
        self.headers_vistos.append(dict(headers))
        parsed = urllib.parse.urlparse(url)
        ruta = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        metodo = metodo.upper()

        uid = self._uid_desde_headers(headers)
        if not uid:
            return 401, b'{"error":"invalid_jwt"}'

        if ruta.startswith("/storage/v1/bucket/"):
            return 403, b'{"error":"publishable_key_cannot_read_bucket_admin"}'

        if ruta.startswith("/storage/v1/object/list/") and metodo == "POST":
            b = urllib.parse.unquote(ruta.split("/storage/v1/object/list/", 1)[1])
            datos = json.loads((body or b"{}").decode("utf-8"))
            pref = str(datos.get("prefix", "")).strip("/")
            if not pref.startswith(uid):
                return 403, b'{"error":"rls_denied"}'
            pref_slash = f"{pref}/"
            salida = []
            for key, raw in sorted(self.objetos.get(b, {}).items()):
                if key.startswith(pref_slash):
                    nombre = key[len(pref_slash) :]
                    if "/" not in nombre and nombre:
                        salida.append({"name": nombre, "metadata": {"size": len(raw)}})
            return 200, json.dumps(salida).encode("utf-8")

        if ruta.startswith("/storage/v1/object/"):
            resto = ruta.split("/storage/v1/object/", 1)[1]
            b_enc, obj_enc = resto.split("/", 1)
            b = urllib.parse.unquote(b_enc)
            obj = urllib.parse.unquote(obj_enc)
            if not obj.startswith(f"{uid}/"):
                return 403, b'{"error":"storage_rls_denied"}'
            store = self.objetos.setdefault(b, {})
            if metodo == "POST":
                store[obj] = body or b""
                return 200, json.dumps({"Key": f"{b}/{obj}"}).encode("utf-8")
            if metodo == "GET":
                if obj not in store:
                    return 404, b'{"error":"not_found"}'
                return 200, store[obj]
            if metodo == "DELETE":
                store.pop(obj, None)
                return 200, b'{"deleted":true}'

        if ruta.startswith("/rest/v1/"):
            tabla = urllib.parse.unquote(ruta.split("/rest/v1/", 1)[1])
            if tabla not in self.tablas:
                return 404, b'{"code":"PGRST205"}'
            filas = self.tablas[tabla]

            def _filtrar(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                # RLS: solo filas del usuario autenticado
                res = [x for x in items if str(x.get("user_id")) == uid]
                for k, vals in qs.items():
                    if k in ("select", "order", "limit", "on_conflict"):
                        continue
                    v = vals[0]
                    if v.startswith("eq."):
                        esperado = v[3:]
                        res = [x for x in res if str(x.get(k)) == esperado]
                    elif v.startswith("ilike."):
                        esperado = v[6:].lower()
                        res = [x for x in res if str(x.get(k, "")).lower() == esperado]
                return res

            if metodo == "GET":
                res = _filtrar(filas)
                order = qs.get("order", [""])[0]
                if order:
                    col, _, direction = order.partition(".")
                    res.sort(key=lambda x: str(x.get(col, "")), reverse=(direction == "desc"))
                if "limit" in qs:
                    res = res[: int(qs["limit"][0])]
                return 200, json.dumps(res).encode("utf-8")

            if metodo == "POST":
                dato = json.loads((body or b"{}").decode("utf-8"))
                if str(dato.get("user_id") or "") != uid:
                    return 403, b'{"error":"rls_insert_denied"}'
                conflict = qs.get("on_conflict", [""])[0]
                if tabla == "gastos" and "id" not in dato:
                    dato["id"] = self.next_gasto_id
                    self.next_gasto_id += 1
                if conflict:
                    cols = [c.strip() for c in conflict.split(",") if c.strip()]
                    idx = next(
                        (i for i, x in enumerate(filas) if all(str(x.get(c)) == str(dato.get(c)) for c in cols)),
                        None,
                    )
                    if idx is not None:
                        filas[idx] = {**filas[idx], **dato}
                        return 200, json.dumps([filas[idx]]).encode("utf-8")
                filas.append(dato)
                return 201, json.dumps([dato]).encode("utf-8")

            if metodo == "PATCH":
                dato = json.loads((body or b"{}").decode("utf-8"))
                act = []
                for i, x in enumerate(filas):
                    if x in _filtrar([x]):
                        filas[i] = {**x, **dato}
                        act.append(filas[i])
                return 200, json.dumps(act).encode("utf-8")

            if metodo == "DELETE":
                coinciden = _filtrar(filas)
                self.tablas[tabla] = [x for x in filas if x not in coinciden]
                return 200, json.dumps(coinciden).encode("utf-8")

        return 404, b'{"error":"unknown"}'


def test_verificador_jwt_jwks_es256_rs256_y_rechazos() -> None:
    ec_priv, ec_jwk = _generar_ec_keypair()
    rsa_priv, rsa_jwk = _generar_rsa_keypair()
    jwks = {"keys": [ec_jwk, rsa_jwk]}

    llamadas_jwks = 0

    def fetcher(url: str, timeout: int) -> dict[str, Any]:
        nonlocal llamadas_jwks
        llamadas_jwks += 1
        return jwks

    verif = VerificadorJWTSupabase(
        jwks_url="https://demo.supabase.co/auth/v1/.well-known/jwks.json",
        supabase_url="https://demo.supabase.co",
        jwks_fetcher=fetcher,
    )
    ahora = 1_700_000_000.0
    claims_ok = {
        "sub": "11111111-1111-4111-8111-111111111111",
        "email": "ana@gmail.com",
        "role": "authenticated",
        "iss": "https://demo.supabase.co/auth/v1",
        "exp": int(ahora + 3600),
    }

    tok_ec = _firmar_jwt_es256(ec_priv, claims_ok)
    tok_rsa = _firmar_jwt_rs256(rsa_priv, claims_ok)
    assert verif.verificar(tok_ec, ahora_epoch=ahora)["sub"] == claims_ok["sub"]
    assert verif.verificar(tok_rsa, ahora_epoch=ahora)["email"] == "ana@gmail.com"
    assert llamadas_jwks == 1  # caché JWKS funciona

    # Token expirado
    tok_exp = _firmar_jwt_es256(ec_priv, {**claims_ok, "exp": int(ahora - 120)})
    with pytest.raises(ErrorTokenJWT):
        verif.verificar(tok_exp, ahora_epoch=ahora)

    # Token con role anon rechazado
    tok_anon = _firmar_jwt_es256(ec_priv, {**claims_ok, "role": "anon"})
    with pytest.raises(ErrorTokenJWT):
        verif.verificar(tok_anon, ahora_epoch=ahora)

    # Emisor incorrecto rechazado
    tok_iss = _firmar_jwt_es256(ec_priv, {**claims_ok, "iss": "https://otro.supabase.co/auth/v1"})
    with pytest.raises(ErrorTokenJWT):
        verif.verificar(tok_iss, ahora_epoch=ahora)

    # Firma alterada rechazada
    partes = tok_ec.split(".")
    tok_malo = f"{partes[0]}.{partes[1]}.{'A' * len(partes[2])}"
    with pytest.raises(ErrorTokenJWT):
        verif.verificar(tok_malo, ahora_epoch=ahora)


def test_aislamiento_multiusuario_cinco_tablas_storage_y_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ec_priv, ec_jwk = _generar_ec_keypair()
    jwks = {"keys": [ec_jwk]}

    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)

    sb_url = "https://bxlddfejxzkhcsbuyxrh.supabase.co"
    sb_pub = "sb_publishable_demo_key_123"
    sb_jwks = f"{sb_url}/auth/v1/.well-known/jwks.json"

    monkeypatch.setenv("SUPABASE_URL", sb_url)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", sb_pub)
    monkeypatch.setenv("SUPABASE_JWKS_URL", sb_jwks)
    monkeypatch.setenv("SUPABASE_HABILITADO", "true")
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    verif = VerificadorJWTSupabase(
        jwks_url=sb_jwks,
        supabase_url=sb_url,
        jwks_fetcher=lambda *_: jwks,
    )
    monkeypatch.setattr(ConfiguracionSeguridad, "verificador_jwt", lambda self: verif)

    fake_sb = FakeSupabaseMultiUsuario(verif)
    monkeypatch.setattr(
        servidor,
        "crear_cliente_supabase",
        lambda env_path=None, config_json_path=None, transport=None: ClienteSupabase(
            config=ConfiguracionSupabase.desde_entorno(env_path=env_path, config_json_path=config_json_path),
            transport=fake_sb.transport,
        ),
    )

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "factura", "confianza": 0.97, "razon": "Factura fiscal"}
            if ("Clasifica" in prompt and "factura_" in prompt)
            else {"categoria": "documento", "confianza": 0.96, "razon": "Apuntes"}
            if ("Clasifica" in prompt and "apuntes_" in prompt)
            else {"categoria": "revisar", "confianza": 0.25, "razon": "Archivo dudoso"}
            if "Clasifica" in prompt
            else {
                "fecha": "2026-12-12",
                "proveedor": "Papelería Usuario A",
                "subtotal": 100.0,
                "impuestos": 16.0,
                "total": 116.0,
            }
            if "Extrae los datos contables" in prompt
            else {
                "titulo": "Resumen Multi",
                "resumen": [f"Línea {i}." for i in range(1, 11)],
                "preguntas": [{"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)],
            }
        )
    )
    ia.config = servidor.crear_cliente_ia(env_path=tmp_path / ".env").config  # type: ignore[attr-defined]
    ia.llamadas_realizadas = 0
    ia.gasto_estimado_usd = 0.0
    monkeypatch.setattr(servidor, "_ia", lambda: ia)

    exp_futuro = int(time.time() + 3600)
    uid_a = "11111111-1111-4111-8111-111111111111"
    uid_b = "22222222-2222-4222-8222-222222222222"

    tok_a = _firmar_jwt_es256(
        ec_priv,
        {
            "sub": uid_a,
            "email": "usuario_a@gmail.com",
            "role": "authenticated",
            "iss": f"{sb_url}/auth/v1",
            "exp": exp_futuro,
            "app_metadata": {"provider": "google"},
            "user_metadata": {"full_name": "Usuario A"},
        },
    )
    tok_b = _firmar_jwt_es256(
        ec_priv,
        {
            "sub": uid_b,
            "email": "usuario_b@example.com",
            "role": "authenticated",
            "iss": f"{sb_url}/auth/v1",
            "exp": exp_futuro,
            "app_metadata": {"provider": "email"},
            "user_metadata": {"full_name": "Usuario B"},
        },
    )

    with TestClient(servidor.app) as client:
        # 1. Sin sesión -> bloqueado con 401; /api/auth/sesion expone config pública de Supabase Auth
        assert client.get("/api/gastos").status_code == 401
        ses_pub = client.get("/api/auth/sesion").json()
        assert ses_pub["auth_requerida"] is True
        assert ses_pub["autenticado"] is False
        assert ses_pub["modo"] == "supabase"
        assert ses_pub["supabase_auth"]["habilitado"] is True
        assert ses_pub["supabase_auth"]["publishable_key"] == sb_pub
        assert ses_pub["supabase_auth"]["google_habilitado"] is True

        # 2. Usuario A inicia sesión (cookie o Bearer) y procesa factura + documento + dudoso
        login_a = client.post("/api/auth/login", json={"access_token": tok_a})
        assert login_a.status_code == 200
        assert login_a.json()["usuario"]["email"] == "usuario_a@gmail.com"
        assert login_a.json()["usuario"]["proveedor"] == "google"

        h_a = {"Authorization": f"Bearer {tok_a}"}
        muestra_pdf = DIR_MUESTRAS / "factura_texto_real.pdf"
        muestra_txt = DIR_MUESTRAS / "apuntes_arquitectura_largo.txt"
        muestra_dat = DIR_MUESTRAS / "archivo_dudoso.dat"

        r_up_a = client.post(
            "/api/entrada/subir",
            files=[
                ("archivos", (muestra_pdf.name, muestra_pdf.read_bytes(), "application/pdf")),
                ("archivos", (muestra_txt.name, muestra_txt.read_bytes(), "text/plain")),
                ("archivos", (muestra_dat.name, muestra_dat.read_bytes(), "application/octet-stream")),
            ],
            headers=h_a,
        )
        assert r_up_a.status_code == 200
        assert client.post("/api/procesar", headers=h_a).status_code == 200

        # Verificar que las 5 tablas tienen user_id = uid_a
        for tabla in ("gastos", "resumenes", "pendientes_revision", "trazas", "acciones"):
            assert len(fake_sb.tablas[tabla]) >= 1, f"Falta fila en {tabla}"
            assert all(r["user_id"] == uid_a for r in fake_sb.tablas[tabla])

        # Verificar carpetas por usuario en Storage
        obj_keys = set(fake_sb.objetos["oficina-automatica"].keys())
        assert f"{uid_a}/procesados/facturas/{muestra_pdf.name}" in obj_keys
        assert f"{uid_a}/procesados/revisar/{muestra_dat.name}" in obj_keys
        assert any(k.startswith(f"{uid_a}/salida/resumenes/") for k in obj_keys)

        # Verificar que se envió Bearer del usuario y apikey publishable
        assert any(
            h.get("apikey") == sb_pub and h.get("Authorization") == f"Bearer {tok_a}"
            for h in fake_sb.headers_vistos
        )

        # 3. Usuario B está completamente aislado y no ve nada de Usuario A
        h_b = {"Authorization": f"Bearer {tok_b}"}
        assert client.get("/api/gastos", headers=h_b).json() == []
        assert client.get("/api/resumenes", headers=h_b).json() == []
        assert client.get("/api/revisar", headers=h_b).json() == []
        assert client.get("/api/entrada", headers=h_b).json() == []
        assert client.get("/api/trazabilidad", headers=h_b).json()["trazas"] == []
        assert client.get("/api/acciones", headers=h_b).json()["acciones"] == []

        # Usuario B no puede deshacer acción de Usuario A
        acc_a_id = fake_sb.tablas["acciones"][0]["id"]
        assert client.post(f"/api/acciones/{acc_a_id}/deshacer", headers=h_b).status_code == 404

        # Usuario B sube el MISMO nombre de archivo (apuntes_arquitectura_largo.txt) sin colisión
        r_up_b = client.post(
            "/api/entrada/subir",
            files=[("archivos", (muestra_txt.name, muestra_txt.read_bytes(), "text/plain"))],
            headers=h_b,
        )
        assert r_up_b.status_code == 200
        assert client.post("/api/procesar", headers=h_b).status_code == 200

        res_a = client.get("/api/resumenes", headers=h_a).json()
        res_b = client.get("/api/resumenes", headers=h_b).json()
        assert len(res_a) == 1
        assert len(res_b) == 1
        assert len(fake_sb.tablas["resumenes"]) == 2
        assert any(k.startswith(f"{uid_b}/salida/resumenes/") for k in fake_sb.objetos["oficina-automatica"])


def test_login_correo_registro_refresh_y_logout_supabase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ec_priv, ec_jwk = _generar_ec_keypair()
    sb_url = "https://bxlddfejxzkhcsbuyxrh.supabase.co"
    sb_pub = "sb_publishable_demo_key_123"
    sb_jwks = f"{sb_url}/auth/v1/.well-known/jwks.json"

    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)
    monkeypatch.setenv("SUPABASE_URL", sb_url)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", sb_pub)
    monkeypatch.setenv("SUPABASE_JWKS_URL", sb_jwks)

    verif = VerificadorJWTSupabase(
        jwks_url=sb_jwks,
        supabase_url=sb_url,
        jwks_fetcher=lambda *_: {"keys": [ec_jwk]},
    )
    monkeypatch.setattr(ConfiguracionSeguridad, "verificador_jwt", lambda self: verif)

    uid = "33333333-3333-4333-8333-333333333333"
    tok_1 = _firmar_jwt_es256(
        ec_priv,
        {
            "sub": uid,
            "email": "respaldo@correo.com",
            "role": "authenticated",
            "iss": f"{sb_url}/auth/v1",
            "exp": int(time.time() + 3600),
            "app_metadata": {"provider": "email"},
        },
    )
    tok_2 = _firmar_jwt_es256(
        ec_priv,
        {
            "sub": uid,
            "email": "respaldo@correo.com",
            "role": "authenticated",
            "iss": f"{sb_url}/auth/v1",
            "exp": int(time.time() + 7200),
            "app_metadata": {"provider": "email"},
        },
    )

    def fake_auth_http(seg, ruta, payload=None, bearer_token=""):
        if "grant_type=password" in ruta:
            if payload and payload.get("password") == "secreto123":
                return 200, {"access_token": tok_1, "refresh_token": "ref-tok-1"}
            return 400, {"error_description": "Invalid login credentials"}
        if "/auth/v1/signup" in ruta:
            return 200, {"user": {"id": uid, "email": payload.get("email")}}
        if "grant_type=refresh_token" in ruta:
            return 200, {"access_token": tok_2, "refresh_token": "ref-tok-2"}
        return 404, {}

    monkeypatch.setattr(servidor, "_supabase_auth_http", fake_auth_http)

    with TestClient(servidor.app) as client:
        # Registro con confirmación por correo
        r_reg = client.post("/api/auth/registro", json={"email": "respaldo@correo.com", "password": "secreto123"})
        assert r_reg.status_code == 200
        assert r_reg.json()["confirmacion_requerida"] is True

        # Login fallido
        r_bad = client.post("/api/auth/login", json={"email": "respaldo@correo.com", "password": "mal"})
        assert r_bad.status_code == 401

        # Login exitoso con correo y contraseña + cookies HttpOnly
        r_ok = client.post("/api/auth/login", json={"email": "respaldo@correo.com", "password": "secreto123"})
        assert r_ok.status_code == 200
        assert r_ok.json()["autenticado"] is True
        assert r_ok.json()["usuario"]["email"] == "respaldo@correo.com"
        assert client.get("/api/auth/sesion").json()["autenticado"] is True

        # Refresh
        r_ref = client.post("/api/auth/refresh", json={})
        assert r_ref.status_code == 200
        assert r_ref.json()["autenticado"] is True

        # Logout limpia cookies
        client.post("/api/auth/logout")
        assert client.get("/api/auth/sesion").json()["autenticado"] is False


def test_respaldo_local_funciona_sin_credenciales_supabase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    monkeypatch.setattr(servidor, "CONFIG", config)
    monkeypatch.setattr(servidor, "RAIZ", tmp_path)
    monkeypatch.delenv("OFICINA_AUTH_REQUERIDA", raising=False)
    for var in ("OFICINA_API_TOKEN", "OFICINA_OPERADOR_TOKEN", "OFICINA_LECTOR_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    with TestClient(servidor.app) as client:
        ses = client.get("/api/auth/sesion").json()
        assert ses["auth_requerida"] is False
        assert ses["autenticado"] is True
        assert ses["modo"] == "local"
        est = client.get("/api/estado").json()
        assert est["persistencia_nube"]["modo"] == "local"
        assert est["seguridad"]["supabase_auth_activa"] is False


def test_sql_esquema_y_ui_multiusuario_google_auth() -> None:
    schema_file = Path(__file__).resolve().parent.parent / "supabase_schema.sql"
    sql = schema_file.read_text(encoding="utf-8")
    assert sql == SQL_ESQUEMA_SUPABASE

    for tabla in ("public.trazas", "public.gastos", "public.resumenes", "public.pendientes_revision", "public.acciones"):
        assert f"ENABLE ROW LEVEL SECURITY" in sql
        assert f"ON {tabla}" in sql
    assert "user_id UUID REFERENCES auth.users(id)" in sql
    assert "auth.uid() = user_id" in sql
    assert "storage.objects" in sql
    assert "(storage.foldername(name))[1] = auth.uid()::text" in sql
    assert "uq_resumenes_user_nombre" in sql
    assert "uq_pendientes_user_nombre" in sql

    html = (DIR_UI / "index.html").read_text(encoding="utf-8")
    js = (DIR_UI / "app.js").read_text(encoding="utf-8")
    assert 'id="userPill"' in html
    assert 'id="logoutTopBtn"' in html
    assert "provider: \"google\"" in js
    assert "grant_type=pkce" in js
    assert "/api/auth/registro" in js
    assert "/api/auth/refresh" in js
    assert "Continuar con Google" in js
