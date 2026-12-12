"""Pruebas de accesibilidad WCAG 2.2 AA, tokens semánticos y temas coherentes."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

import escritorio.servidor as servidor

DIR_UI = Path(__file__).resolve().parent.parent / "escritorio" / "ui"


def _luminancia_relativa(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    assert len(h) == 6, f"Color hexadecimal inesperado: {hex_color}"
    rgb = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contraste(c1: str, c2: str) -> float:
    l1 = _luminancia_relativa(c1)
    l2 = _luminancia_relativa(c2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _extraer_bloque_tokens(css: str, selector: str) -> dict[str, str]:
    patron = re.escape(selector) + r"\s*\{(.*?)\n\}"
    match = re.search(patron, css, flags=re.DOTALL)
    assert match, f"No se encontró el bloque de tokens para {selector}"
    bloque = match.group(1)
    return dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", bloque))


def test_endpoints_estaticos_ui_responden_200() -> None:
    client = TestClient(servidor.app)
    for ruta, fragmento in (
        ("/", "Saltar al contenido principal"),
        ("/static/tokens.css", "--surface-canvas"),
        ("/static/estilos.css", ".skip-link"),
        ("/static/app.js", "oa-theme"),
    ):
        resp = client.get(ruta)
        assert resp.status_code == 200, f"Fallo al servir {ruta}"
        assert fragmento in resp.text


def test_contraste_wcag_en_todos_los_temas_desde_tokens() -> None:
    css = (DIR_UI / "tokens.css").read_text(encoding="utf-8")
    temas = {
        "light": (_extraer_bloque_tokens(css, ":root"), 4.5, 3.0, 3.0),
        "dark": (_extraer_bloque_tokens(css, ':root[data-theme="dark"]'), 4.5, 3.0, 3.0),
        "high-contrast": (_extraer_bloque_tokens(css, ':root[data-theme="high-contrast"]'), 7.0, 4.5, 7.0),
    }

    pares_texto = [
        ("text-primary", "surface-canvas"),
        ("text-primary", "surface-elevated"),
        ("text-secondary", "surface-elevated"),
        ("text-secondary", "surface-subtle"),
        ("text-muted", "surface-canvas"),
        ("text-muted", "surface-elevated"),
        ("text-muted", "surface-subtle"),
        ("text-muted-sunken", "surface-sunken"),
        ("text-sidebar", "surface-sidebar"),
        ("text-sidebar-strong", "surface-sidebar"),
        ("text-sidebar-muted", "surface-sidebar"),
        ("accent-primary-text", "accent-primary"),
        ("accent-text", "accent-subtle"),
        ("status-ok-fg", "status-ok-bg"),
        ("status-warn-fg", "status-warn-bg"),
        ("status-warn-solid-text", "status-warn-solid"),
        ("status-err-fg", "status-err-bg"),
        ("status-info-fg", "status-info-bg"),
        ("status-doc-fg", "status-doc-bg"),
        ("status-ticket-fg", "status-ticket-bg"),
        ("text-toast", "surface-toast"),
    ]
    pares_ui = [
        ("border-control", "surface-elevated"),
        ("border-control", "surface-subtle"),
        ("status-ok-solid", "surface-elevated"),
        ("status-warn-solid", "surface-elevated"),
        ("status-err-solid", "surface-elevated"),
    ]
    pares_foco = [
        ("border-focus", "surface-canvas"),
        ("border-focus", "surface-elevated"),
        ("border-focus-sidebar", "surface-sidebar"),
    ]

    for nombre_tema, (toks, min_texto, min_ui, min_foco) in temas.items():
        for fg, bg in pares_texto:
            ratio = _contraste(toks[f"--{fg}"], toks[f"--{bg}"])
            assert ratio >= min_texto, f"[{nombre_tema}] {fg} sobre {bg}: {ratio:.2f} < {min_texto}"
        for fg, bg in pares_ui:
            ratio = _contraste(toks[f"--{fg}"], toks[f"--{bg}"])
            assert ratio >= min_ui, f"[{nombre_tema}] {fg} sobre {bg}: {ratio:.2f} < {min_ui}"
        for fg, bg in pares_foco:
            ratio = _contraste(toks[f"--{fg}"], toks[f"--{bg}"])
            assert ratio >= min_foco, f"[{nombre_tema}] {fg} sobre {bg}: {ratio:.2f} < {min_foco}"


def test_html_estructura_semantica_landmarks_y_controles_nativos() -> None:
    html = (DIR_UI / "index.html").read_text(encoding="utf-8")

    assert '<html lang="es">' in html
    assert 'href="/static/tokens.css"' in html
    assert 'href="/static/estilos.css"' in html
    assert '<a class="skip-link" href="#view">' in html
    assert '<aside class="sidebar" id="sidebar"' in html
    assert '<nav class="nav" id="nav" aria-label=' in html
    assert '<main class="content" id="view" tabindex="-1">' in html
    assert 'id="viewAnnouncer" aria-live="polite"' in html
    assert 'id="toasts" role="region" aria-label="Notificaciones" aria-live="polite"' in html
    assert 'id="menuBtn" aria-label="Abrir menú de navegación" aria-expanded="false" aria-controls="sidebar"' in html
    assert '<button type="button" class="chip chip-btn" id="watchChip" aria-pressed="false">' in html
    assert 'id="meterBar" role="progressbar"' in html
    assert 'id="themeSelect"' in html
    for tema in ("system", "light", "dark", "high-contrast"):
        assert f'value="{tema}"' in html

    svgs = re.findall(r"<svg\b[^>]*>", html)
    assert svgs, "Se esperaban iconos SVG en index.html"
    for svg in svgs:
        assert 'aria-hidden="true"' in svg, f"SVG sin aria-hidden=true: {svg}"


def test_estilos_usa_tokens_semanticos_foco_reflow_y_preferencias() -> None:
    css = (DIR_UI / "estilos.css").read_text(encoding="utf-8")
    tokens_css = (DIR_UI / "tokens.css").read_text(encoding="utf-8")

    # Sin colores hex hardcodeados en estilos.css (todos viven en tokens.css)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "estilos.css no debe hardcodear colores hex"

    for regla in (
        "scroll-padding-top:",
        "scroll-margin-top:",
        ":focus-visible",
        ".skip-link",
        ".sr-only",
        ".g-split",
        "@media (max-width: 520px)",
        "@media (prefers-reduced-motion: reduce)",
        "@media (forced-colors: active)",
    ):
        assert regla in css, f"Falta regla de accesibilidad/reflow en estilos.css: {regla}"

    for media_auto in (
        "@media (prefers-color-scheme: dark)",
        "@media (prefers-contrast: more)",
        "@media (prefers-reduced-motion: reduce)",
    ):
        assert media_auto in tokens_css, f"Falta media query en tokens.css: {media_auto}"


def test_app_js_soporta_teclado_lector_pantalla_y_temas() -> None:
    js = (DIR_UI / "app.js").read_text(encoding="utf-8")

    for patron in (
        'setAttribute("aria-current", "page")',
        "sidebar.inert =",
        'e.key === "Escape"',
        'if (v === "view") return;',
        'role="progressbar"',
        '<caption class="sr-only">',
        '<th scope="col">',
        'class="cell-btn"',
        'role="switch"',
        'role="status" aria-live="polite"',
        "aria-invalid=",
        "esc(texto)",
        "aplicarTema(",
        "document.title =",
    ):
        assert patron in js, f"Falta soporte de accesibilidad/tema en app.js: {patron}"
