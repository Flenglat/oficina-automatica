/* Oficina Automática — aplicación integral accesible, multiplataforma y trazable.
 * Integra: Asistente IA trazable y editable, Orquestación multiagente, Progreso en tiempo real (SSE)
 * y destinos externos, Accesibilidad WCAG 2.2 AA + Temas, Persistencia multiplataforma y Calidad/Seguridad.
 */
(() => {
  "use strict";

  const API = "";
  const THEME_KEY = "oa-theme";
  const ADV_KEY = "oa-advanced-mode";
  const VISTAS_AVANZADAS = new Set(["procesar", "acciones", "orquestacion", "operacion"]);
  const TEMAS = [
    { id: "system", nombre: "Sistema", desc: "Sigue la preferencia del sistema operativo" },
    { id: "light", nombre: "Claro", desc: "Papel cálido con alto contraste AA" },
    { id: "dark", nombre: "Oscuro", desc: "Pizarra oscura de baja fatiga visual" },
    { id: "high-contrast", nombre: "Alto contraste", desc: "Contraste máximo AAA y foco reforzado" },
  ];

  const pasosVacios = () => ({
    organizador: { estado: "pendiente", mensaje: "" },
    procesamiento: { estado: "pendiente", mensaje: "" },
    integraciones: { estado: "pendiente", mensaje: "" },
  });

  const S = {
    ia: {
      proveedor: "?",
      modelo_texto: "?",
      modelo_vision: "?",
      limite_gasto_usd: 1,
      max_llamadas: 100,
      llamadas_realizadas: 0,
      gasto_estimado_usd: 0,
      tokens_entrada: 0,
      tokens_salida: 0,
      rpm_max: 0,
      uso_por_proveedor: {},
      modo_demo: { habilitado: true, activo: false, motivo: "" },
    },
    webhooks: {
      token_configurado: false,
      hmac_configurado: false,
      activo: false,
      webhook_facturas_url: "",
      webhook_tickets_url: "",
      webhook_documentos_url: "",
      webhook_revisar_url: "",
      webhook_incluir_archivo: true,
      webhook_max_mb: 5,
      webhook_timeout_segundos: 20,
      webhook_reintentos: 2,
      webhook_reconfirmar_ia: false,
      webhook_permitir_redes_privadas: false,
      webhook_redactar_pii: false,
      destinos: [],
      total_destinos: 0,
    },
    webhooksHistorial: { historial: [], cola_pendientes: [], total_pendientes: 0, circuitos: [] },
    destinoEditando: null,
    privacidad: {
      solo_local: false,
      redactar_pii_nube: true,
      redactar_pii_local: false,
      openrouter_zero_retention: true,
      incluir_texto_crudo_en_logs: false,
      permitir_redes_privadas_webhooks: false,
    },
    sesion: {
      auth_requerida: false,
      autenticado: true,
      rol: "local-admin",
      modo: "local",
      tokens_fallback: false,
      usuario: null,
      supabase_auth: { habilitado: false },
    },
    authModoForm: "login",
    authEmailDraft: "",
    authError: "",
    authInfo: "",
    authCargando: false,
    metricas: null,
    auditoria: [],
    despliegue: null,
    supabase: {
      activo: false,
      habilitado: true,
      configurado: false,
      url: "",
      bucket: "oficina-automatica",
      key_configurada: false,
      key_preview: "",
      origen: "no_configurado",
      modo: "local",
    },
    supabaseDiag: null,
    modoAvanzado: false,
    cola: [],
    gastos: [],
    resumenes: [],
    revisar: [],
    actividad: [],
    trazas: [],
    acciones: [],
    agentes: [],
    ejecuciones: [],
    ejecucionSel: null,
    eventosSel: [],
    agenteEditId: null,
    gastoSel: null,
    resumenSel: null,
    filtroGastos: { q: "", tipo: "todos" },
    vigilancia: false,
    procesando: false,
    sseConectado: false,
    lote: {
      ejecutando: false,
      total: 0,
      procesados: 0,
      porcentaje: 0,
      ok: 0,
      revisar: 0,
      error: 0,
      archivo_actual: "",
      paso_actual: "",
    },
    correcciones: {},
    edicionGasto: {},
    edicionResumen: {},
    edicionAccion: {},
    previewsArchivos: {},
    editandoResumen: false,
    modoMarkdownResumen: false,
    modoSeguro: true,
    contextoChat: { tipo: "ninguno", indice: null, nombre: "" },
    chatAbierto: !window.matchMedia("(max-width: 1180px)").matches,
    chatBorrador: "",
    enviandoChat: false,
    chatMensajes: [
      {
        rol: "asistente",
        texto:
          "Hola. Puedo analizar archivos en entrada/, explicar por qué algo quedó en revisión, y proponer cambios editables con previsualización y opción de Deshacer.",
        entradas_usadas: [],
        traza: null,
        acciones_propuestas: [],
      },
    ],
    temaPref: "system",
  };
  let vistaActual = "panel";
  let sseFuente = null;
  let recargarTimer = null;

  // ── utilidades ────────────────────────────────────────────────────────────
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const mxn = new Intl.NumberFormat("es-MX", { style: "currency", currency: "MXN" });
  const num = new Intl.NumberFormat("es-MX", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dinero = (n) => mxn.format(n || 0);
  const r2 = (n) => Math.round(n * 100) / 100;
  const espera = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const tamano = (b) => (b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : b > 1e3 ? Math.round(b / 1e3) + " KB" : (b || 0) + " B");
  const ext = (n) => (String(n || "").includes(".") ? String(n).split(".").pop().toLowerCase() : "");
  const cuadra = (f) => Math.abs(r2(+f.subtotal + +f.impuestos) - r2(+f.total)) <= 0.01 + 1e-9;
  const tipoIcono = (n) => {
    const e = ext(n);
    if (e === "pdf") return ["pdf", "PDF"];
    if (["png", "jpg", "jpeg", "webp", "bmp", "tiff"].includes(e)) return ["img", e.toUpperCase().slice(0, 4)];
    if (["txt", "md", "csv"].includes(e)) return ["txt", e.toUpperCase()];
    return ["otro", (e || "?").toUpperCase().slice(0, 4)];
  };
  function hoyISO() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }
  const formatearCuando = (iso) => {
    if (!iso || iso === "ahora") return "ahora";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const diff = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
    if (diff < 60) return "ahora";
    if (diff < 3600) return `hace ${Math.floor(diff / 60)}m`;
    return d.toLocaleTimeString("es-MX", { hour: "2-digit", minute: "2-digit" });
  };

  function anunciar(texto) {
    const el = $("#viewAnnouncer");
    if (!el) return;
    el.textContent = "";
    requestAnimationFrame(() => { el.textContent = texto; });
  }

  // ── temas y preferencias (WCAG 2.2 AA) ────────────────────────────────────
  const mqDark = window.matchMedia("(prefers-color-scheme: dark)");
  const mqContrast = window.matchMedia("(prefers-contrast: more)");
  const mqMobile = window.matchMedia("(max-width: 760px)");

  function resolverTema(pref) {
    if (pref !== "system") return pref;
    if (mqContrast.matches) return "high-contrast";
    return mqDark.matches ? "dark" : "light";
  }

  function cargarModoAvanzado() {
    try {
      return localStorage.getItem(ADV_KEY) === "true";
    } catch {
      return false;
    }
  }

  function aplicarModoAvanzado(activo, { guardar = true, anunciarCambio = false } = {}) {
    S.modoAvanzado = Boolean(activo);
    document.body.dataset.advanced = S.modoAvanzado ? "true" : "false";
    if (guardar) {
      try { localStorage.setItem(ADV_KEY, S.modoAvanzado ? "true" : "false"); } catch {}
    }
    const btn = $("#advModeBtn");
    const txt = $("#advModeText");
    if (btn) btn.setAttribute("aria-pressed", String(S.modoAvanzado));
    if (txt) txt.textContent = S.modoAvanzado ? "Modo avanzado ✓" : "Modo avanzado";
    if (!S.modoAvanzado && VISTAS_AVANZADAS.has(vistaActual)) {
      vistaActual = "panel";
      if (location.hash.replace("#", "") !== "panel") history.replaceState(null, "", "#panel");
    }
    if (anunciarCambio) {
      anunciar(S.modoAvanzado ? "Modo avanzado activado" : "Modo simple activado");
    }
  }

  function cargarPreferenciaTema() {
    try {
      const saved = localStorage.getItem(THEME_KEY);
      if (TEMAS.some((t) => t.id === saved)) return saved;
    } catch {}
    return "system";
  }

  function aplicarTema(pref, { guardar = true, anunciarCambio = false } = {}) {
    const validPref = TEMAS.some((t) => t.id === pref) ? pref : "system";
    S.temaPref = validPref;
    const efectivo = resolverTema(validPref);
    document.documentElement.dataset.theme = efectivo;
    document.documentElement.dataset.themePref = validPref;
    if (guardar) {
      try { localStorage.setItem(THEME_KEY, validPref); } catch {}
    }
    const sel = $("#themeSelect");
    if (sel && sel.value !== validPref) sel.value = validPref;
    $$("[data-theme-choice]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.themeChoice === validPref));
    });
    if (anunciarCambio) {
      const info = TEMAS.find((t) => t.id === validPref);
      anunciar(`Tema cambiado a ${info ? info.nombre : validPref}`);
    }
  }

  // ── API y Supabase Auth PKCE / OAuth ──────────────────────────────────────
  function _resetSesionNoAutenticada() {
    S.sesion = {
      ...S.sesion,
      auth_requerida: true,
      autenticado: false,
      rol: null,
      usuario: null,
    };
  }

  async function api(metodo, ruta, cuerpo = null, { _reintento = false } = {}) {
    const opts = { method: metodo, headers: {} };
    if (cuerpo && !(cuerpo instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(cuerpo);
    } else if (cuerpo instanceof FormData) {
      opts.body = cuerpo;
    }
    const r = await fetch(API + ruta, opts);
    if (!r.ok) {
      if (
        r.status === 401
        && !_reintento
        && !ruta.startsWith("/api/auth/")
        && S.sesion?.modo === "supabase"
      ) {
        try {
          const ref = await fetch(API + "/api/auth/refresh", { method: "POST" });
          if (ref.ok) {
            S.sesion = await ref.json();
            return api(metodo, ruta, cuerpo, { _reintento: true });
          }
        } catch {}
      }
      if (r.status === 401 && !ruta.startsWith("/api/auth/")) {
        _resetSesionNoAutenticada();
        pintar();
      }
      const err = await r.json().catch(() => ({ detail: r.statusText }));
      throw new Error(err.detail || r.statusText);
    }
    return r.json();
  }

  function _b64UrlBytes(bytes) {
    let bin = "";
    bytes.forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  async function _generarPKCE() {
    if (!window.crypto?.getRandomValues || !window.crypto?.subtle) return null;
    const raw = new Uint8Array(32);
    window.crypto.getRandomValues(raw);
    const verifier = _b64UrlBytes(raw);
    const digest = await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
    const challenge = _b64UrlBytes(new Uint8Array(digest));
    return { verifier, challenge };
  }

  async function iniciarGoogleSupabase() {
    const sb = S.sesion?.supabase_auth;
    if (!sb?.habilitado || !sb?.url) {
      toast("Supabase Auth no está configurado.", "error");
      return;
    }
    const redirectTo = window.location.origin + window.location.pathname;
    const params = new URLSearchParams({
      provider: "google",
      redirect_to: redirectTo,
    });
    try {
      const pkce = await _generarPKCE();
      if (pkce) {
        sessionStorage.setItem("oa-pkce-verifier", pkce.verifier);
        params.set("code_challenge", pkce.challenge);
        params.set("code_challenge_method", "s256");
      }
    } catch {}
    window.location.assign(`${sb.url}/auth/v1/authorize?${params.toString()}`);
  }

  async function procesarCallbackOAuthSupabase(sesionActual) {
    const qs = new URLSearchParams(window.location.search || "");
    const rawHash = (window.location.hash || "").replace(/^#/, "");
    const esHashOAuth = rawHash.includes("access_token=") || rawHash.includes("error=");
    const hs = esHashOAuth ? new URLSearchParams(rawHash) : new URLSearchParams();

    const oauthErr = qs.get("error_description") || qs.get("error") || hs.get("error_description") || hs.get("error");
    if (oauthErr) {
      S.authError = oauthErr;
      history.replaceState(null, "", window.location.pathname + "#panel");
      return;
    }

    const sb = sesionActual?.supabase_auth;
    if (hs.get("access_token")) {
      try {
        S.sesion = await api("POST", "/api/auth/login", {
          access_token: hs.get("access_token"),
          refresh_token: hs.get("refresh_token") || "",
        });
        S.authError = "";
      } catch (err) {
        S.authError = err.message || "No se pudo validar el acceso con Google.";
      } finally {
        history.replaceState(null, "", window.location.pathname + "#panel");
      }
      return;
    }

    const code = qs.get("code");
    if (code && sb?.habilitado && sb?.url && sb?.publishable_key) {
      const verifier = sessionStorage.getItem("oa-pkce-verifier") || "";
      sessionStorage.removeItem("oa-pkce-verifier");
      try {
        if (!verifier) {
          throw new Error("Faltó el verificador PKCE de la sesión. Intenta iniciar sesión de nuevo.");
        }
        const resp = await fetch(`${sb.url}/auth/v1/token?grant_type=pkce`, {
          method: "POST",
          headers: {
            "apikey": sb.publishable_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
          },
          body: JSON.stringify({ auth_code: code, code_verifier: verifier }),
        });
        const tokData = await resp.json().catch(() => ({}));
        if (!resp.ok || !tokData.access_token) {
          throw new Error(tokData.error_description || tokData.msg || "No se pudo completar el inicio con Google.");
        }
        S.sesion = await api("POST", "/api/auth/login", {
          access_token: tokData.access_token,
          refresh_token: tokData.refresh_token || "",
        });
        S.authError = "";
      } catch (err) {
        S.authError = err.message || "Error al iniciar sesión con Google.";
      } finally {
        const cleanHash = esHashOAuth ? "#panel" : (window.location.hash || "#panel");
        history.replaceState(null, "", window.location.pathname + cleanHash);
      }
    }
  }

  // ── iconos decorativos (aria-hidden) ──────────────────────────────────────
  const I = {
    ok: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m5 12 5 5L20 7"/></svg>',
    warn: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>',
    err: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="9"/><path d="m15 9-6 6M9 9l6 6"/></svg>',
    up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5M12 3v12"/></svg>',
    play: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false"><path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5z"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5M12 15V3"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>',
    arrow: '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
    chev: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="m6 9 6 6 6-6"/></svg>',
    inbox: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>',
    receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2z"/><path d="M9 8h6M9 12h6"/></svg>',
    book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M2 4h6a4 4 0 0 1 4 4v13a3 3 0 0 0-3-3H2z"/><path d="M22 4h-6a4 4 0 0 0-4 4v13a3 3 0 0 1 3-3h7z"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3M11 8v3M11 14h.01"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    undo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"/></svg>',
    doc: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>',
  };

  function toast(texto, tipo = "ok") {
    const t = document.createElement("div");
    t.className = "toast";
    t.setAttribute("role", tipo === "error" ? "alert" : "status");
    const cls = tipo === "revisar" ? "revisar" : tipo === "error" ? "error" : tipo === "info" ? "info" : "ok";
    const ico = tipo === "revisar" ? "warn" : tipo === "error" ? "err" : "ok";
    t.innerHTML = `<span class="toast-ico ${cls}">${I[ico]}</span><span class="toast-msg">${esc(texto)}</span><button type="button" class="toast-close" aria-label="Cerrar notificación">${I.close}</button>`;

    let timer = null;
    const programarCierre = () => {
      clearTimeout(timer);
      timer = setTimeout(() => t.remove(), 4500);
    };
    t.addEventListener("mouseenter", () => clearTimeout(timer));
    t.addEventListener("mouseleave", programarCierre);
    t.addEventListener("focusin", () => clearTimeout(timer));
    t.addEventListener("focusout", programarCierre);
    t.querySelector(".toast-close").addEventListener("click", () => {
      clearTimeout(timer);
      t.remove();
    });

    $("#toasts").appendChild(t);
    programarCierre();
  }

  function actividad(tipo, titulo, mensaje, cat, trazaId = null) {
    S.actividad.unshift({ tipo, titulo, mensaje, cat, trazaId, cuando: "ahora" });
    S.actividad = S.actividad.slice(0, 50);
  }

  const badgeEstado = (e) => `<span class="badge b-${esc(e)}">${esc(e)}</span>`;
  const badgeCat = (c) => (c ? `<span class="badge b-${c === "revisar" ? "revisar" : esc(c)}">${esc(c)}</span>` : "");

  // ── tiempo real (SSE) ─────────────────────────────────────────────────────
  function programarRecarga(delay = 250) {
    if (recargarTimer) clearTimeout(recargarTimer);
    recargarTimer = setTimeout(() => { recargar(); }, delay);
  }

  function asegurarItemCola(nombre) {
    let item = S.cola.find((f) => f.nombre === nombre);
    if (!item) {
      item = { nombre, tam: 0, estado: "procesando", pasos: pasosVacios(), mensaje: "" };
      S.cola.unshift(item);
    } else if (!item.pasos) {
      item.pasos = pasosVacios();
    }
    return item;
  }

  function aplicarSnapshot(snap) {
    if (!snap) return;
    if (typeof snap.vigilancia_activa === "boolean") S.vigilancia = snap.vigilancia_activa;
    const lote = snap.lote;
    if (!lote) return;
    S.procesando = Boolean(lote.ejecutando);
    S.lote = { ...S.lote, ...lote };
    const archivos = lote.archivos || {};
    Object.values(archivos).forEach((reg) => {
      const item = S.cola.find((f) => f.nombre === reg.archivo);
      if (item) {
        item.estado = reg.estado || item.estado;
        item.categoria = reg.categoria || item.categoria;
        item.mensaje = reg.mensaje || item.mensaje;
        if (reg.pasos) item.pasos = reg.pasos;
      }
    });
  }

  function manejarEventoSSE(ev) {
    if (!ev || !ev.tipo) return;
    const tipo = ev.tipo;

    if (tipo === "vigilancia_estado") {
      S.vigilancia = Boolean(ev.activo);
      pintarCabecera();
      if (vistaActual === "procesar") pintar();
      return;
    }

    if (tipo === "entrada_actualizada") {
      programarRecarga(100);
      return;
    }

    if (tipo === "webhooks_actualizados") {
      cargarWebhooksYHistorial().then(() => { if (vistaActual === "config" || vistaActual === "panel") pintar(); });
      return;
    }

    if (tipo === "supabase_actualizado") {
      cargarEstado().then(() => { if (vistaActual === "config" || vistaActual === "panel") pintar(); });
      return;
    }

    if (tipo === "lote_iniciado") {
      S.procesando = (ev.total || 0) > 0;
      S.lote = {
        ejecutando: S.procesando,
        total: ev.total || 0,
        procesados: 0,
        porcentaje: 0,
        ok: 0,
        revisar: 0,
        error: 0,
        archivo_actual: "",
        paso_actual: "organizador",
      };
      (ev.archivos || []).forEach((nombre) => {
        const it = asegurarItemCola(nombre);
        it.estado = "pendiente";
        it.pasos = pasosVacios();
        it.mensaje = "";
      });
      if (vistaActual === "procesar" || vistaActual === "panel") pintar();
      return;
    }

    if (tipo === "archivo_iniciado") {
      S.procesando = true;
      S.lote.archivo_actual = ev.archivo;
      S.lote.paso_actual = ev.paso || "organizador";
      const it = asegurarItemCola(ev.archivo);
      it.estado = "procesando";
      it.pasos = pasosVacios();
      it.pasos.organizador = { estado: "en_progreso", mensaje: ev.mensaje || "Clasificando..." };
      it.mensaje = ev.mensaje || "";
      if (vistaActual === "procesar" || vistaActual === "panel") pintar();
      return;
    }

    if (tipo === "paso_iniciado" || tipo === "paso_completado") {
      const it = asegurarItemCola(ev.archivo);
      const paso = ev.paso;
      S.lote.paso_actual = paso;
      if (paso && it.pasos[paso]) {
        it.pasos[paso] = {
          estado: ev.estado_paso || "en_progreso",
          mensaje: ev.mensaje || "",
          categoria: ev.categoria,
          webhook_enviado: ev.webhook_enviado,
          webhook_status: ev.webhook_status,
          webhook_error: ev.webhook_error,
        };
      }
      if (ev.categoria) it.categoria = ev.categoria;
      if (tipo === "paso_completado" && paso === "organizador" && (ev.estado_paso === "revisar" || ev.estado_paso === "error")) {
        it.pasos.procesamiento = { estado: "omitido", mensaje: "Omitido" };
        if (it.pasos.integraciones.estado === "pendiente") {
          it.pasos.integraciones = { estado: "omitido", mensaje: "Sin despacho" };
        }
      }
      if (tipo === "paso_completado" && paso === "integraciones") {
        it.enrutamiento = {
          tipo: ev.categoria === "facturas" ? "factura" : ev.categoria === "tickets" ? "ticket" : ev.categoria,
          webhook_enviado: Boolean(ev.webhook_enviado || ev.webhook?.webhook_enviado),
          webhook_status: ev.webhook_status || ev.webhook?.webhook_status,
          webhook_error: ev.webhook_error || ev.webhook?.webhook_error,
        };
      }
      if (vistaActual === "procesar" || vistaActual === "panel") pintar();
      return;
    }

    if (tipo === "archivo_completado") {
      const it = asegurarItemCola(ev.archivo);
      it.estado = ev.estado || "ok";
      it.categoria = ev.categoria || it.categoria;
      it.mensaje = ev.mensaje || "";
      if (ev.webhook) {
        it.enrutamiento = it.enrutamiento || {};
        it.enrutamiento.webhook_enviado = Boolean(ev.webhook.webhook_enviado);
        it.enrutamiento.webhook_status = ev.webhook.webhook_status;
        it.enrutamiento.webhook_error = ev.webhook.webhook_error;
      }
      actividad(ev.estado === "ok" ? "ok" : ev.estado === "error" ? "error" : "revisar", ev.archivo, ev.mensaje || "", ev.categoria);
      if (vistaActual === "procesar" || vistaActual === "panel") pintar();
      return;
    }

    if (tipo === "lote_progreso") {
      S.lote.procesados = ev.procesados ?? S.lote.procesados;
      S.lote.total = ev.total ?? S.lote.total;
      S.lote.porcentaje = ev.porcentaje ?? S.lote.porcentaje;
      if (ev.estado === "ok") S.lote.ok = (S.lote.ok || 0) + 1;
      if (ev.estado === "revisar") S.lote.revisar = (S.lote.revisar || 0) + 1;
      if (ev.estado === "error") S.lote.error = (S.lote.error || 0) + 1;
      if (vistaActual === "procesar" || vistaActual === "panel") pintar();
      return;
    }

    if (tipo === "lote_completado") {
      S.procesando = false;
      S.lote.ejecutando = false;
      S.lote.porcentaje = 100;
      S.lote.paso_actual = "";
      S.lote.archivo_actual = "";
      S.lote.ok = ev.ok ?? S.lote.ok;
      S.lote.revisar = ev.revisar ?? S.lote.revisar;
      S.lote.error = ev.error ?? S.lote.error;
      if (typeof ev.llamadas_realizadas === "number") S.ia.llamadas_realizadas = ev.llamadas_realizadas;
      if (typeof ev.gasto_estimado_usd === "number") S.ia.gasto_estimado_usd = ev.gasto_estimado_usd;
      if ((ev.total || 0) > 0) {
        const hayAlertas = (ev.revisar || 0) > 0 || (ev.error || 0) > 0;
        toast(`Lote completado: ${ev.ok || 0} ok · ${ev.revisar || 0} revisar · ${ev.error || 0} error.`, hayAlertas ? "revisar" : "ok");
      }
      programarRecarga(120);
    }
  }

  function conectarSSE() {
    if (typeof EventSource === "undefined") return;
    if (S.sesion?.auth_requerida && !S.sesion?.autenticado) return;
    if (sseFuente) {
      try { sseFuente.close(); } catch {}
    }
    sseFuente = new EventSource(API + "/api/eventos");
    sseFuente.onopen = () => {
      S.sseConectado = true;
      pintarCabecera();
    };
    sseFuente.onerror = () => {
      S.sseConectado = false;
      pintarCabecera();
    };
    sseFuente.addEventListener("snapshot", (e) => {
      S.sseConectado = true;
      try {
        aplicarSnapshot(JSON.parse(e.data));
        pintar();
      } catch {}
    });
    const tipos = [
      "lote_iniciado",
      "archivo_iniciado",
      "paso_iniciado",
      "paso_completado",
      "archivo_completado",
      "lote_progreso",
      "lote_completado",
      "vigilancia_estado",
      "entrada_actualizada",
      "webhooks_actualizados",
    ];
    tipos.forEach((t) => {
      sseFuente.addEventListener(t, (e) => {
        try {
          manejarEventoSSE(JSON.parse(e.data));
        } catch {}
      });
    });
  }

  // ── carga de datos desde API ──────────────────────────────────────────────
  async function cargarSesion() {
    try {
      S.sesion = await api("GET", "/api/auth/sesion");
      await procesarCallbackOAuthSupabase(S.sesion);
      if (!S.sesion.autenticado && S.sesion.refresh_disponible) {
        try {
          S.sesion = await api("POST", "/api/auth/refresh", {});
        } catch {}
      }
    } catch {}
  }

  async function cargarEstado() {
    try {
      const d = await api("GET", "/api/estado");
      Object.assign(S.ia, d);
      if (typeof d.vigilancia_activa === "boolean") S.vigilancia = d.vigilancia_activa;
      if (typeof d.procesando === "boolean") S.procesando = d.procesando;
      if (d.webhooks) S.webhooks = d.webhooks;
      if (d.privacidad) S.privacidad = d.privacidad;
      if (d.persistencia_nube) S.supabase = { ...S.supabase, ...d.persistencia_nube };
      if (d.usuario) S.sesion.usuario = d.usuario;
    } catch {}
    if (!S.sesion?.auth_requerida || S.sesion?.rol === "admin") {
      try {
        const sb = await api("GET", "/api/supabase");
        if (sb) S.supabase = { ...S.supabase, ...sb };
      } catch {}
    }
  }

  async function cargarWebhooksYHistorial() {
    if (S.sesion?.auth_requerida && S.sesion?.rol !== "admin") return;
    try { S.webhooks = await api("GET", "/api/webhooks"); } catch {}
    try { S.webhooksHistorial = await api("GET", "/api/webhooks/historial?limite=30"); } catch {}
  }

  async function cargarOperacion() {
    try { S.metricas = await api("GET", "/api/metricas"); } catch {}
    if (!S.sesion?.auth_requerida || S.sesion?.rol === "admin") {
      try {
        const res = await api("GET", "/api/auditoria?limite=25");
        S.auditoria = res.eventos || [];
      } catch {}
      try { S.privacidad = await api("GET", "/api/privacidad"); } catch {}
    }
  }

  async function seleccionarEjecucion(id) {
    S.ejecucionSel = id;
    if (!id) { S.eventosSel = []; return; }
    try {
      const det = await api("GET", `/api/orquestacion/ejecuciones/${encodeURIComponent(id)}`);
      const idx = S.ejecuciones.findIndex((e) => e.id === id);
      if (idx >= 0) S.ejecuciones[idx] = det.ejecucion;
      else S.ejecuciones.unshift(det.ejecucion);
      S.eventosSel = det.eventos || [];
    } catch { S.eventosSel = []; }
  }

  function sincronizarBorradoresEdicion() {
    S.edicionGasto = {};
    S.edicionResumen = {};
    S.edicionAccion = {};
    S.correcciones = {};
  }

  async function cargarTodo() {
    await cargarSesion();
    if (S.sesion.auth_requerida && !S.sesion.autenticado) return;
    await cargarEstado();
    try { S.cola = (await api("GET", "/api/entrada")).map((f) => ({ ...f, estado: "pendiente", pasos: pasosVacios() })); } catch {}
    try { S.gastos = await api("GET", "/api/gastos"); } catch {}
    try { S.resumenes = await api("GET", "/api/resumenes"); } catch {}
    try { S.revisar = await api("GET", "/api/revisar"); } catch {}
    try { S.actividad = await api("GET", "/api/actividad"); } catch {}
    try { S.despliegue = await api("GET", "/api/despliegue"); } catch {}
    try { S.trazas = (await api("GET", "/api/trazabilidad?limite=50")).trazas || []; } catch {}
    try { S.acciones = (await api("GET", "/api/acciones?limite=60")).acciones || []; } catch {}
    try { S.agentes = await api("GET", "/api/agentes"); } catch {}
    try { S.ejecuciones = await api("GET", "/api/orquestacion/ejecuciones"); } catch {}
    if (S.ejecuciones.length && !S.ejecucionSel) await seleccionarEjecucion(S.ejecuciones[0].id);
    await cargarWebhooksYHistorial();
    await cargarOperacion();
    try { aplicarSnapshot(await api("GET", "/api/progreso")); } catch {}
    if (S.gastos.length && S.gastoSel === null) S.gastoSel = 0;
    if (S.resumenes.length && S.resumenSel === null) S.resumenSel = 0;
  }

  async function recargar() {
    try { S.gastos = await api("GET", "/api/gastos"); } catch {}
    try { S.resumenes = await api("GET", "/api/resumenes"); } catch {}
    try { S.revisar = await api("GET", "/api/revisar"); } catch {}
    try { S.actividad = await api("GET", "/api/actividad"); } catch {}
    try { S.despliegue = await api("GET", "/api/despliegue"); } catch {}
    try { S.trazas = (await api("GET", "/api/trazabilidad?limite=50")).trazas || []; } catch {}
    try { S.acciones = (await api("GET", "/api/acciones?limite=60")).acciones || []; } catch {}
    try { S.agentes = await api("GET", "/api/agentes"); } catch {}
    try { S.ejecuciones = await api("GET", "/api/orquestacion/ejecuciones"); } catch {}
    if (S.ejecucionSel) await seleccionarEjecucion(S.ejecucionSel);
    try {
      const anteriores = new Map(S.cola.map((f) => [f.nombre, f]));
      const entrada = (await api("GET", "/api/entrada")).map((f) => {
        const anterior = anteriores.get(f.nombre);
        return anterior?.enrutamiento || anterior?.traza || anterior?.estado === "procesando"
          ? { ...f, ...anterior }
          : { ...f, estado: "pendiente", pasos: pasosVacios() };
      });
      const pendientes = new Set(entrada.map((f) => f.nombre));
      const procesados = S.cola.filter((f) => f.estado !== "pendiente" && !pendientes.has(f.nombre));
      S.cola = [...entrada, ...procesados];
    } catch {}
    await cargarEstado();
    await cargarWebhooksYHistorial();
    await cargarOperacion();
    sincronizarBorradoresEdicion();
    pintar();
  }

  // ── cabecera y contadores ────────────────────────────────────────────────
  function pintarCabecera() {
    const ia = S.ia;
    const prov = ia.proveedor || "?";
    const modelo = ia.modelo_texto || "?";
    $("#iaChipText").textContent = `${prov} · ${modelo}`;
    const demo = ia.modo_demo || {};
    const demoChip = $("#demoChip");
    if (demoChip) {
      demoChip.classList.toggle("hidden", !demo.activo);
      demoChip.title = demo.activo
        ? `Modo demo activo: ${demo.motivo || "el proveedor no está disponible"}. Valida los resultados antes de aprobarlos.`
        : "La IA está usando el proveedor configurado";
    }
    const llamadas = ia.llamadas_realizadas || 0;
    const maxLlamadas = ia.max_llamadas || 100;
    const pct = Math.min(100, (llamadas / (maxLlamadas || 1)) * 100);
    const fill = $("#meterFill");
    if (fill) {
      fill.style.width = pct + "%";
      fill.style.background = pct > 85 ? "var(--status-err-solid)" : pct > 60 ? "var(--status-warn-solid)" : "var(--accent-primary)";
    }
    const meterBar = $("#meterBar");
    if (meterBar) {
      meterBar.setAttribute("aria-valuemax", String(maxLlamadas));
      meterBar.setAttribute("aria-valuenow", String(llamadas));
      meterBar.setAttribute("aria-valuetext", `${llamadas} de ${maxLlamadas} llamadas`);
    }
    $("#meterText").textContent = `${llamadas}/${maxLlamadas}`;

    const ses = S.sesion || {};
    const authChip = $("#authChip");
    if (authChip) {
      const dot = authChip.querySelector(".dot");
      if (dot) dot.className = "dot" + (ses.auth_requerida && !ses.autenticado ? " err" : "");
      $("#authChipText").textContent = ses.auth_requerida
        ? (ses.autenticado ? (ses.usuario?.email || `Rol: ${ses.rol}`) : "Inicia sesión")
        : "Acceso local";
    }
    const userPill = $("#userPill");
    if (userPill) {
      const mostrarUser = Boolean(ses.auth_requerida && ses.autenticado);
      userPill.classList.toggle("hidden", !mostrarUser);
      if (mostrarUser) {
        const u = ses.usuario || {};
        const etiqueta = u.nombre || u.email || `Rol: ${ses.rol}`;
        const inicial = (etiqueta || "U").trim().charAt(0).toUpperCase();
        const av = $("#userAvatar");
        const nm = $("#userName");
        if (nm) {
          nm.textContent = etiqueta;
          nm.title = u.email ? `${etiqueta} (${u.email})` : etiqueta;
        }
        if (av) {
          if (u.avatar_url) {
            av.innerHTML = `<img src="${esc(u.avatar_url)}" alt="">`;
          } else {
            av.textContent = inicial;
          }
        }
      }
    }

    const sseDot = $("#sseDot");
    const sseText = $("#sseText");
    if (sseDot && sseText) {
      sseDot.className = "dot" + (S.sseConectado ? "" : " warn");
      sseText.textContent = S.sseConectado ? (S.procesando ? "Procesando en vivo" : "En vivo") : "Reconectando…";
    }

    $("#watchDot").className = "dot" + (S.vigilancia ? "" : " warn");
    $("#watchText").textContent = S.vigilancia ? "Vigilando entrada/" : "Vigilancia apagada";
    const watchChip = $("#watchChip");
    if (watchChip) {
      watchChip.setAttribute("aria-pressed", String(S.vigilancia));
      watchChip.setAttribute(
        "aria-label",
        S.vigilancia ? "Vigilancia activa en entrada/. Pulsa para desactivar" : "Vigilancia apagada. Pulsa para activar"
      );
    }

    const sbDot = $("#storageDot");
    const sbText = $("#storageText");
    if (sbDot && sbText) {
      const sbOn = Boolean(S.supabase?.activo || (ses.auth_requerida && !ses.autenticado && ses.supabase_auth?.habilitado));
      sbDot.className = "dot" + (sbOn ? "" : " warn");
      sbText.textContent = S.supabase?.activo ? "Supabase nube" : (sbOn ? "Supabase Auth" : "Local (respaldo)");
    }

    const advBtn = $("#advModeBtn");
    const advTxt = $("#advModeText");
    if (advBtn) advBtn.setAttribute("aria-pressed", String(Boolean(S.modoAvanzado)));
    if (advTxt) advTxt.textContent = S.modoAvanzado ? "Modo avanzado ✓" : "Modo avanzado";

    const pendAcc = S.acciones.filter((a) => a.estado === "pendiente").length;
    const revAcc = S.acciones.filter((a) => a.estado === "aprobada" && a.reversible).length;
    const pendBtn = $("#pendingTopBtn");
    const undoBtn = $("#undoTopBtn");
    if (pendBtn) {
      pendBtn.classList.toggle("hidden", pendAcc === 0);
      $("#pendingTopText").textContent = `${pendAcc} por aprobar`;
    }
    if (undoBtn) undoBtn.classList.toggle("hidden", revAcc === 0);
    const chatToggle = $("#chatToggleBtn");
    const chatBadge = $("#chatPendingBadge");
    if (chatToggle) {
      const bloqueado = Boolean(ses.auth_requerida && !ses.autenticado);
      chatToggle.classList.toggle("hidden", bloqueado);
      chatToggle.setAttribute("aria-expanded", String(Boolean(S.chatAbierto && !bloqueado)));
    }
    if (chatBadge) {
      chatBadge.textContent = pendAcc;
      chatBadge.classList.toggle("hidden", pendAcc === 0);
    }
  }

  function pintarContadores() {
    const ses = S.sesion || {};
    const sbDot = $("#storageDot");
    const sbText = $("#storageText");
    if (sbDot && sbText) {
      const sbOn = Boolean(S.supabase?.activo || (ses.auth_requerida && !ses.autenticado && ses.supabase_auth?.habilitado));
      sbDot.className = "dot" + (sbOn ? "" : " warn");
      sbText.textContent = S.supabase?.activo ? "Supabase nube" : (sbOn ? "Supabase Auth" : "Local (respaldo)");
    }

    const advBtn = $("#advModeBtn");
    const advTxt = $("#advModeText");
    if (advBtn) advBtn.setAttribute("aria-pressed", String(Boolean(S.modoAvanzado)));
    if (advTxt) advTxt.textContent = S.modoAvanzado ? "Modo avanzado ✓" : "Modo avanzado";

    const pendAcc = S.acciones.filter((a) => a.estado === "pendiente").length;
    const c = {
      entrada: S.cola.filter((f) => f.estado === "pendiente" || f.estado === "procesando").length,
      gastos: S.gastos.length,
      resumenes: S.resumenes.length,
      revisar: S.revisar.length,
      trazas: S.trazas.length,
      accionesPend: pendAcc,
      orquestacion: S.ejecuciones.length,
      webhooksPend: S.webhooksHistorial?.total_pendientes || 0,
    };
    $$("[data-count]").forEach((el) => {
      const k = el.dataset.count;
      const v = c[k] ?? 0;
      el.textContent = v;
      el.classList.toggle("hidden", (k === "revisar" || k === "accionesPend" || k === "webhooksPend") && v === 0);
    });
  }

  // ── KPI y barra ───────────────────────────────────────────────────────────
  const kpi = (lbl, val, foot, ico, icoCls, vistaDestino = null) =>
    vistaDestino
      ? `<button type="button" class="card kpi kpi-btn" data-act="ir-vista" data-target="${esc(vistaDestino)}"><span class="ico ${icoCls}" aria-hidden="true">${ico}</span><div class="lbl">${lbl}</div><div class="val">${val}</div><div class="foot">${foot}</div></button>`
      : `<div class="card kpi"><span class="ico ${icoCls}" aria-hidden="true">${ico}</span><div class="lbl">${lbl}</div><div class="val">${val}</div><div class="foot">${foot}</div></div>`;

  const barra = (lbl, v, max, txt) => {
    const maxVal = max || 1;
    const pct = Math.min(100, (v / maxVal) * 100);
    const fillColor = pct > 85 ? "var(--status-err-solid)" : pct > 60 ? "var(--status-warn-solid)" : "var(--accent-primary)";
    return `<div>
      <div class="row small"><span class="muted">${esc(lbl)}</span><span class="right mono">${esc(txt)}</span></div>
      <div class="meter-bar" role="progressbar" aria-label="${esc(lbl)}" aria-valuemin="0" aria-valuemax="${esc(maxVal)}" aria-valuenow="${esc(v)}" aria-valuetext="${esc(txt)}" style="width:100%;height:8px;margin-top:6px">
        <span style="width:${pct}%;background:${fillColor}"></span>
      </div>
    </div>`;
  };

  function renderBarraLote() {
    const l = S.lote || {};
    if (!S.procesando && !(l.total > 0 && l.procesados > 0)) return "";
    const txt = S.procesando
      ? `${l.procesados || 0} / ${l.total || 0} (${l.porcentaje || 0}%)${l.archivo_actual ? ` · ${l.archivo_actual}` : ""}`
      : `Último lote: ${l.ok || 0} ok · ${l.revisar || 0} revisar · ${l.error || 0} error`;
    return `<div class="batch-progress">${barra(S.procesando ? "Progreso en tiempo real" : "Resumen del lote", l.procesados || 0, l.total || 1, txt)}</div>`;
  }

  function renderPasoPill(titulo, pasoObj) {
    const st = pasoObj?.estado || "pendiente";
    const cls = st === "ok" ? "done" : st === "en_progreso" ? "active" : st === "revisar" ? "warn" : st === "error" ? "err" : st === "omitido" ? "skip" : "";
    const spin = st === "en_progreso" ? '<span class="spinner" aria-hidden="true"></span>' : "";
    return `<div class="step ${cls}" title="${esc(pasoObj?.mensaje || "")}">${spin}<span>${esc(titulo)}</span></div>`;
  }

  // ── Bloques compartidos de Trazabilidad, Entradas y Acciones ──────────────
  function renderEntradasPills(entradas) {
    if (!entradas || !entradas.length) return "";
    return `<div class="inputs-bar">${entradas
      .map((e) => {
        const ruta = String(e.ruta || "");
        const ubic = ruta.includes("entrada/")
          ? "entrada"
          : ruta.includes("procesados/revisar/")
          ? "revisar"
          : ruta.includes("procesados/facturas/")
          ? "facturas"
          : ruta.includes("procesados/tickets/")
          ? "tickets"
          : ruta.includes("procesados/documentos/")
          ? "documentos"
          : ruta.includes("salida/resumenes/")
          ? "resumenes"
          : "";
        return `<button type="button" class="input-pill" data-act="ver-entrada" data-ubic="${esc(ubic)}" data-nombre="${esc(e.nombre)}" data-extracto="${esc(e.extracto || "")}">
          ${I.doc.replace("<svg", '<svg width="12" height="12"')} <span>${esc(e.nombre)}</span>${e.metodo_lectura ? `<span class="muted">(${esc(e.metodo_lectura)})</span>` : ""}
        </button>`;
      })
      .join("")}</div>`;
  }

  function renderTrazaBox(traza, abierta = false) {
    if (!traza || !traza.pasos || !traza.pasos.length) return "";
    return `<details class="trace-details" ${abierta ? "open" : ""}>
      <summary>Trazabilidad del agente · ${traza.pasos.length} paso(s)${traza.proveedor_ia ? ` · ${esc(traza.proveedor_ia)}` : ""}${traza.duracion_ms ? ` · ${traza.duracion_ms} ms` : ""}</summary>
      <div class="trace-list">
        ${traza.pasos
          .map(
            (p) => `<div class="trace-step">
              ${badgeEstado(p.estado || "ok")}
              <div>
                <div class="tname">${esc(p.titulo || p.agente)}${p.modelo ? ` <span class="mono muted">(${esc(p.modelo)})</span>` : ""}</div>
                <div class="tdesc">${esc(p.razon || p.detalle || "")}</div>
                ${p.senales && p.senales.length ? `<div class="small muted">Señales: ${p.senales.map((s) => `<code>${esc(s)}</code>`).join(" ")}</div>` : ""}
              </div>
              ${p.confianza != null ? `<span class="mono small">${Math.round(p.confianza * 100)}%</span>` : `<span></span>`}
            </div>`
          )
          .join("")}
      </div>
    </details>`;
  }

  function renderAccionCard(accion) {
    const est = accion.estado || "pendiente";
    const prev = accion.previsualizacion || {};
    const cambios = prev.cambios || [];
    const val = prev.validacion || {};
    const esProc = accion.tipo === "procesar_archivo" && est === "pendiente";
    const edit = S.edicionAccion[accion.id] || (accion.payload && accion.payload.datos) || accion.payload || {};
    if (esProc && !S.edicionAccion[accion.id]) {
      S.edicionAccion[accion.id] = { ...edit };
    }

    return `<div class="action-card ${esc(est)}">
      <div class="row wrap">
        <strong>${esc(accion.titulo)}</strong>
        ${badgeEstado(est)}
        ${val.mensaje ? `<span class="badge ${val.valida ? "b-ok" : "b-revisar"}">${esc(val.valida ? "válido" : "revisar")}</span>` : ""}
        <span class="right small muted mono">${esc((accion.creada_en || "").replace("T", " "))}</span>
      </div>
      ${accion.descripcion ? `<div class="small muted">${esc(accion.descripcion)}</div>` : ""}
      ${prev.resumen_cambio ? `<div class="small"><b>Cambio:</b> <span class="mono">${esc(prev.resumen_cambio)}</span></div>` : ""}
      ${
        cambios.length
          ? `<div class="diff-list">${cambios
              .map(
                (c) => `<div class="diff-row">
                  <span class="diff-k">${esc(c.campo)}</span>
                  ${c.antes && c.antes !== "-" ? `<span class="diff-old">${esc(c.antes)}</span><span>→</span>` : ""}
                  <span class="diff-new">${esc(c.despues)}</span>
                </div>`
              )
              .join("")}</div>`
          : ""
      }
      ${
        esProc && (edit.categoria === "facturas" || edit.categoria === "tickets")
          ? `<div class="editor-grid" data-act-edit="${esc(accion.id)}">
              <label>Categoría<select class="input" data-k="categoria"><option ${edit.categoria === "facturas" ? "selected" : ""}>facturas</option><option ${edit.categoria === "tickets" ? "selected" : ""}>tickets</option><option ${edit.categoria === "revisar" ? "selected" : ""}>revisar</option></select></label>
              <label>Fecha<input type="date" class="input mono" data-k="fecha" value="${esc(edit.fecha || hoyISO())}"></label>
              <label>Proveedor<input class="input" data-k="proveedor" value="${esc(edit.proveedor || "")}"></label>
              <label>Subtotal<input class="input mono" data-k="subtotal" inputmode="decimal" value="${edit.subtotal ?? 0}"></label>
              <label>Impuestos<input class="input mono" data-k="impuestos" inputmode="decimal" value="${edit.impuestos ?? 0}"></label>
              <label>Total<input class="input mono" data-k="total" inputmode="decimal" value="${edit.total ?? 0}"></label>
            </div>`
          : ""
      }
      ${renderEntradasPills(accion.entradas_usadas)}
      <div class="row wrap">
        ${
          est === "pendiente"
            ? `<button type="button" class="btn ok sm" data-act="aprobar-accion" data-id="${esc(accion.id)}">${I.ok} Aprobar y aplicar</button>
               <button type="button" class="btn ghost sm" data-act="rechazar-accion" data-id="${esc(accion.id)}">Descartar</button>`
            : ""
        }
        ${
          est === "aprobada" && accion.reversible
            ? `<button type="button" class="btn sm" data-act="deshacer-accion" data-id="${esc(accion.id)}">${I.undo} Deshacer</button>`
            : ""
        }
        ${accion.resumen_deshacer ? `<span class="small muted">${esc(accion.resumen_deshacer)}</span>` : ""}
      </div>
    </div>`;
  }

  function renderDocPreviewBox(prev) {
    if (!prev) return "";
    return `<div class="doc-preview-real">
      <div class="row" style="margin-bottom:8px">
        <strong class="small">${esc(prev.nombre)}</strong>
        <span class="badge b-neutral">${esc(prev.metodo_lectura || "")}</span>
        <span class="right small muted">${tamano(prev.tamano)}</span>
      </div>
      ${prev.imagen_data_url ? `<img src="${prev.imagen_data_url}" alt="Vista previa de ${esc(prev.nombre)}">` : ""}
      ${prev.extracto ? `<pre>${esc(prev.extracto)}</pre>` : !prev.imagen_data_url ? `<div class="small muted">(Sin vista previa textual disponible)</div>` : ""}
    </div>`;
  }

  // ── VISTAS ────────────────────────────────────────────────────────────────

  // ── CHAT IA PERSISTENTE (FUERA DE LAS PESTAÑAS) ───────────────────────────
  function renderChatPanel() {
    return `
    <section aria-labelledby="h-chat-ia" class="card chat-card">
      <div class="card-h" style="padding-bottom:10px">
        <h2 id="h-chat-ia">Asistente IA</h2>
        <span class="sub">Siempre disponible</span>
        <div class="right row">
          <button type="button" class="btn sm ghost" data-act="subir-desde-chat">${I.up} Adjuntar</button>
          <button type="button" class="btn sm ghost" data-act="cerrar-chat" aria-label="Ocultar chat con IA">Ocultar</button>
        </div>
      </div>
      <div class="context-bar">
        <label class="small muted" for="chatContextSel">Contexto:</label>
        <select class="input small" id="chatContextSel" style="flex:1;padding:5px 9px">
          <option value="ninguno:" ${S.contextoChat.tipo === "ninguno" ? "selected" : ""}>Workspace completo (automático)</option>
          ${S.gastos.map((g, i) => `<option value="gasto:${i}" ${S.contextoChat.tipo === "gasto" && S.contextoChat.indice === i ? "selected" : ""}>Gasto #${i + 1}: ${esc(g.proveedor)} ($${g.total})</option>`).join("")}
          ${S.resumenes.map((r) => `<option value="resumen:${esc(r.nombre)}" ${S.contextoChat.tipo === "resumen" && S.contextoChat.nombre === r.nombre ? "selected" : ""}>Resumen: ${esc(r.nombre)}</option>`).join("")}
          ${S.revisar.map((r) => `<option value="revisar:${esc(r.nombre)}" ${S.contextoChat.tipo === "revisar" && S.contextoChat.nombre === r.nombre ? "selected" : ""}>Revisar: ${esc(r.nombre)}</option>`).join("")}
          ${S.cola.filter((f) => f.estado === "pendiente").map((f) => `<option value="entrada:${esc(f.nombre)}" ${S.contextoChat.tipo === "entrada" && S.contextoChat.nombre === f.nombre ? "selected" : ""}>Entrada: ${esc(f.nombre)}</option>`).join("")}
        </select>
      </div>
      <div class="prompt-chips">
        <button type="button" class="prompt-chip" data-act="prompt-rapido" data-prompt="Analiza los archivos que subí y previsualiza qué harías con cada uno.">Analizar archivos</button>
        <button type="button" class="prompt-chip" data-act="prompt-rapido" data-prompt="Explica qué archivos están en revisión humana y sugiere cómo corregirlos.">¿Qué falta por revisar?</button>
        <button type="button" class="prompt-chip" data-act="prompt-rapido" data-prompt="Resume mis gastos registrados y verifica si todos cuadran.">Resumir gastos</button>
      </div>
      <div class="chat-messages" id="chatMessages">
        ${S.chatMensajes
          .map((m) => {
            if (m.rol === "usuario") {
              return `<div class="msg msg-user"><div class="bubble">${esc(m.texto)}</div></div>`;
            }
            return `<div class="msg msg-ai">
              <div class="bubble">${esc(m.texto)}</div>
              ${renderEntradasPills(m.entradas_usadas)}
              ${S.modoAvanzado ? renderTrazaBox(m.traza, false) : ""}
              ${
                m.acciones_propuestas && m.acciones_propuestas.length
                  ? m.acciones_propuestas
                      .map((a) => {
                        const live = S.acciones.find((x) => x.id === a.id) || a;
                        return renderAccionCard(live);
                      })
                      .join("")
                  : ""
              }
            </div>`;
          })
          .join("")}
        ${S.enviandoChat ? `<div class="msg msg-ai"><div class="bubble"><span class="spinner" aria-hidden="true" style="display:inline-block;vertical-align:middle;margin-right:8px"></span>Analizando entradas y generando propuesta…</div></div>` : ""}
      </div>
      <div class="chat-composer">
        <label class="sr-only" for="chatInput">Mensaje para el asistente IA</label>
        <textarea id="chatInput" placeholder="Pregunta sobre tus archivos o pide editar un gasto/resumen (Enter para enviar)…" ${S.enviandoChat ? "disabled" : ""}>${esc(S.chatBorrador)}</textarea>
        <button type="button" class="btn primary" data-act="enviar-chat" ${S.enviandoChat ? "disabled" : ""}>Enviar</button>
      </div>
    </section>`;
  }

  function renderEditorGasto(idx, g, ed, valido) {
    const ubic = (g.categoria || "facturas") === "tickets" ? "tickets" : "facturas";
    const previewKey = `${ubic}:${g.archivo_origen}`;
    const prev = S.previewsArchivos[previewKey];
    const traza = S.trazas.find((t) => t.archivo === g.archivo_origen);
    return `<div class="stack">
      <div class="editor-grid" data-edit-gasto="${idx}">
        <label>Fecha<input type="date" class="input mono" data-k="fecha" aria-invalid="${!ed.fecha ? "true" : "false"}" value="${esc(ed.fecha)}"></label>
        <label>Categoría<select class="input" data-k="categoria"><option ${ed.categoria === "facturas" ? "selected" : ""}>facturas</option><option ${ed.categoria === "tickets" ? "selected" : ""}>tickets</option></select></label>
        <label style="grid-column:1 / -1">Proveedor<input class="input" data-k="proveedor" aria-invalid="${!ed.proveedor ? "true" : "false"}" value="${esc(ed.proveedor)}"></label>
        <label>Subtotal<input class="input mono" data-k="subtotal" inputmode="decimal" aria-invalid="${!cuadra(ed) ? "true" : "false"}" value="${ed.subtotal}"></label>
        <label>Impuestos<input class="input mono" data-k="impuestos" inputmode="decimal" aria-invalid="${!cuadra(ed) ? "true" : "false"}" value="${ed.impuestos}"></label>
        <label>Total<input class="input mono" data-k="total" inputmode="decimal" aria-invalid="${!cuadra(ed) ? "true" : "false"}" value="${ed.total}"></label>
        <div class="stack-field"><span>Validación contable</span><div id="cuadreGastoBadge" role="status" aria-live="polite">${valido ? '<span class="badge b-ok">✓ Cuadra (±$0.01)</span>' : '<span class="badge b-error">✗ No cuadra o falta campo</span>'}</div></div>
      </div>
      <div class="row wrap">
        <button type="button" class="btn sm" data-act="previsualizar-gasto" data-idx="${idx}" ${valido ? "" : "disabled"}>${I.eye} Previsualizar cambio</button>
        <button type="button" class="btn primary sm" data-act="guardar-gasto" data-idx="${idx}" ${valido ? "" : "disabled"}>${I.ok} Guardar cambios</button>
        <button type="button" class="btn ghost sm" data-act="preguntar-ia-gasto" data-idx="${idx}">${I.chat} Consultar a IA</button>
        ${g.archivo_origen ? `<a class="btn ghost sm" href="/api/archivos/descargar?ubicacion=${encodeURIComponent(ubic)}&nombre=${encodeURIComponent(g.archivo_origen)}" download="${esc(g.archivo_origen)}">${I.down} Comprobante</a>` : ""}
      </div>
      ${S.modoAvanzado ? `<div class="small muted mono">Archivo origen: ${esc(g.archivo_origen || "-")} · Hash: ${esc(String(g.hash || "").slice(0, 12))}</div>` : `<div class="small muted">Archivo: ${esc(g.archivo_origen || "-")}</div>`}
      ${prev ? renderDocPreviewBox(prev) : ""}
      ${S.modoAvanzado && traza ? renderTrazaBox(traza, false) : ""}
    </div>`;
  }

  function renderEditorResumen(r) {
    const ed = S.edicionResumen[r.nombre] || {
      titulo: (r.estructurado && r.estructurado.titulo) || "",
      lineasText: ((r.estructurado && r.estructurado.lineas) || []).join("\n"),
      preguntas: (r.estructurado && r.estructurado.preguntas) || [],
      contenido: r.contenido || "",
    };
    S.edicionResumen[r.nombre] = ed;
    return `<div class="stack" data-edit-res="${esc(r.nombre)}">
      <div class="row wrap">
        <label class="check-label"><input type="checkbox" id="chkRawMd" ${S.modoMarkdownResumen ? "checked" : ""}> Editar Markdown directo</label>
        <div class="right row wrap">
          <button type="button" class="btn sm" data-act="copiar-md">${I.copy} Copiar</button>
          <a class="btn sm" href="/api/resumenes/${encodeURIComponent(r.nombre)}/descargar" download="${esc(r.nombre)}">${I.down} .md</a>
        </div>
      </div>
      ${
        S.modoMarkdownResumen
          ? `<label class="stack-field">Contenido Markdown<textarea class="input mono" data-rk="contenido" rows="14">${esc(ed.contenido)}</textarea></label>`
          : `<label class="stack-field">Título<input class="input" data-rk="titulo" value="${esc(ed.titulo)}"></label>
             <label class="stack-field">Líneas del resumen (una por línea)<textarea class="input" data-rk="lineasText" rows="7">${esc(ed.lineasText)}</textarea></label>
             <div class="stack" style="gap:8px">
               <div class="small muted">Preguntas de estudio y respuestas (${ed.preguntas.length})</div>
               ${ed.preguntas
                 .map(
                   (p, qi) => `<div class="qa-editor">
                     <input class="input" data-qi="${qi}" data-qk="pregunta" placeholder="Pregunta ${qi + 1}" value="${esc(p.pregunta)}">
                     <textarea class="input" data-qi="${qi}" data-qk="respuesta" rows="2" placeholder="Respuesta">${esc(p.respuesta)}</textarea>
                   </div>`
                 )
                 .join("")}
             </div>`
      }
      <div class="row wrap">
        <button type="button" class="btn sm" data-act="previsualizar-resumen" data-nombre="${esc(r.nombre)}">${I.eye} Previsualizar diff</button>
        <button type="button" class="btn primary sm" data-act="guardar-resumen" data-nombre="${esc(r.nombre)}">${I.ok} Guardar resumen</button>
      </div>
    </div>`;
  }

  // 2. PANEL (Inicio intuitivo para usuario final + flujo avanzado opcional)
  function vPanel() {
    const totalGasto = S.gastos.reduce((a, g) => a + (+g.total || 0), 0);
    const pendItems = S.cola.filter((f) => f.estado === "pendiente" || f.estado === "procesando");
    const pend = S.cola.filter((f) => f.estado === "pendiente").length;
    const pendAcc = S.acciones.filter((a) => a.estado === "pendiente").length;
    const ia = S.ia;
    const wh = S.webhooks;
    const sb = S.supabase || {};
    const decisionReciente = [...S.cola].reverse().find((f) => f.enrutamiento)?.enrutamiento;
    const paso = S.procesando ? S.lote.paso_actual : "";
    const totalDest = (wh.destinos || []).filter((d) => d.activo).length;
    const pendWh = S.webhooksHistorial?.total_pendientes || 0;
    const previewsPendientes = S.acciones.filter((a) => a.tipo === "procesar_archivo" && a.estado === "pendiente");

    return `
    ${
      pendAcc
        ? `<div class="banner-warn" style="margin-bottom:16px">
            ${I.warn}
            <div><b>${pendAcc} cambio(s) propuesto(s)</b> esperando tu confirmación.</div>
            <button type="button" class="btn warn sm right" data-act="${S.modoAvanzado ? "ir-acciones" : "ir-asistente"}">${S.modoAvanzado ? "Revisar y aprobar" : "Ver en Asistente IA"}</button>
          </div>`
        : ""
    }
    <section aria-labelledby="h-inicio-carga" class="card" style="margin-bottom:16px">
      <div class="card-b expo-hero">
        <div class="expo-hero-head">
          <div>
            <h2 id="h-inicio-carga">Sube tus comprobantes o documentos</h2>
            <p>La IA los clasifica, extrae los montos o resume el texto y los guarda en ${sb.activo ? "Supabase (PostgreSQL + Storage)" : "tu respaldo local"}.</p>
          </div>
          <div class="row wrap">
            <button type="button" class="btn sm" data-act="ir-asistente">${I.chat} Consultar IA</button>
          </div>
        </div>

        <button type="button" class="drop" id="drop" aria-describedby="dropHintHome">
          ${I.up}
          <span class="big" style="display:block">Arrastra aquí facturas, tickets o documentos</span>
          <span class="muted small" id="dropHintHome" style="display:block">o haz clic para elegir archivos desde tu dispositivo</span>
          <span class="types" aria-label="Formatos compatibles"><span class="badge b-neutral">PDF</span><span class="badge b-neutral">PNG / JPG</span><span class="badge b-neutral">TXT / MD</span></span>
        </button>

        ${renderBarraLote()}

        ${
          pendItems.length
            ? `<div class="queue-ready">
                <div class="row wrap">
                  <strong>${pendItems.length} archivo(s) listos para procesar</strong>
                  <div class="right row wrap">
                    <button type="button" class="btn sm" data-act="previsualizar-entrada" ${S.procesando || !pend ? "disabled" : ""}>${I.eye} Previsualizar</button>
                    <button type="button" class="btn primary sm" data-act="ejecutar" ${S.procesando || !pend ? "disabled" : ""}>${S.procesando ? '<span class="spinner" aria-hidden="true"></span> Procesando…' : `${I.play} Procesar con IA (${pend})`}</button>
                  </div>
                </div>
                <div class="queue-chips">
                  ${pendItems.map((it) => `<span class="queue-chip">${esc(it.nombre)} <span class="small muted">${tamano(it.tam)}</span></span>`).join("")}
                </div>
              </div>`
            : `<div class="expo-steps">
                <div class="expo-step"><span class="expo-step-num" aria-hidden="true">1</span><div><strong>Sube tus archivos</strong><span>Facturas PDF, tickets en foto o documentos largos.</span></div></div>
                <div class="expo-step"><span class="expo-step-num" aria-hidden="true">2</span><div><strong>Procesamiento IA</strong><span>Extrae proveedor, IVA, total o genera resumen y preguntas.</span></div></div>
                <div class="expo-step"><span class="expo-step-num" aria-hidden="true">3</span><div><strong>Revisa y edita</strong><span>Corrige montos, pregunta al asistente y guarda en la nube.</span></div></div>
              </div>`
        }

        ${
          previewsPendientes.length && !S.modoAvanzado
            ? `<div class="stack">${previewsPendientes.map(renderAccionCard).join("")}</div>`
            : ""
        }
      </div>
    </section>

    <section aria-label="Resumen de tu oficina" class="grid g-4">
      ${kpi("Gastos registrados", dinero(totalGasto), `${S.gastos.length} comprobante(s) · Ver y editar →`, I.receipt, "ico-ok", "gastos")}
      ${kpi("Resúmenes listos", S.resumenes.length, "Puntos clave y preguntas · Ver →", I.book, "ico-doc", "resumenes")}
      ${kpi("Por revisar", S.revisar.length, S.revisar.length ? "Requieren confirmación →" : "Todo en orden", I.eye, "ico-warn", "revisar")}
      ${kpi("Persistencia", sb.activo ? "Supabase" : "Local", sb.activo ? "PostgreSQL + Storage · Ajustes →" : "Respaldo local · Conectar nube →", I.shield, sb.activo ? "ico-ok" : "ico-accent", "config")}
    </section>

    ${
      S.modoAvanzado
        ? `<section aria-labelledby="h-flujo" class="card" style="margin-top:16px">
            <div class="card-h"><h2 id="h-flujo">Flujo del pipeline en tiempo real</h2><span class="sub">${S.procesando ? `En vivo: ${esc(S.lote.archivo_actual || "procesando...")}` : "src/pipeline.py"}</span>
              <div class="right row wrap">
                ${pend ? `<button type="button" class="btn sm" data-act="ir-previsualizar-entrada">${I.eye} Previsualizar ${pend}</button><button type="button" class="btn primary sm" data-act="ir-procesar">${I.play} Procesar ${pend}</button>` : `<button type="button" class="btn sm" data-act="ir-subir">${I.inbox} Ver cola técnica</button>`}
              </div>
            </div>
            <div class="card-b">
              <div class="flow">
                <div class="flow-node"><div class="t">${I.inbox.replace("<svg", '<svg width="16" height="16"')} entrada/</div><div class="d">Archivos crudos</div><div class="n">${pend} pendiente(s)</div></div>
                <div class="flow-arrow" aria-hidden="true">${I.arrow}</div>
                <div class="flow-node ${paso === "organizador" ? "pulse" : ""}"><div class="t">1 · Organizador</div><div class="d">Clasifica con IA y registra traza</div><div class="n">organizar_archivo()</div></div>
                <div class="flow-arrow" aria-hidden="true">${I.arrow}</div>
                <div class="flow-split">
                  <div class="flow-node ${paso === "procesamiento" ? "pulse" : ""}"><div class="t">2 · Lector de facturas</div><div class="d">Valida subtotal + impuestos = total (±$0.01)</div><div class="n">procesar_factura()</div></div>
                  <div class="flow-node ${paso === "procesamiento" ? "pulse" : ""}"><div class="t">3 · Resúmenes</div><div class="d">Divide, resume y genera 5 preguntas</div><div class="n">generar_resumen()</div></div>
                </div>
                <div class="flow-arrow" aria-hidden="true">${I.arrow}</div>
                <div class="flow-node ${paso === "integraciones" ? "pulse" : ""}"><div class="t">4 · Enrutador y destinos</div><div class="d">${decisionReciente ? `Última decisión: ${esc(decisionReciente.tipo || "revisar")}` : "Make, n8n, Slack, Discord, Sheets"}</div><div class="n">${wh.activo ? `${totalDest ? totalDest + " destino(s)" : "Webhooks activos"}${pendWh ? ` · ${pendWh} en cola` : ""}` : "Sin configurar"}</div></div>
                <div class="flow-arrow" aria-hidden="true">${I.arrow}</div>
                <div class="flow-split">
                  <div class="flow-node"><div class="t ok">salida/ (editable)</div><div class="n">gastos.xlsx · resumenes/*.md</div></div>
                  <div class="flow-node"><div class="t warn">procesados/revisar/</div><div class="n">${S.revisar.length} pendiente(s)</div></div>
                </div>
              </div>
            </div>
          </section>`
        : ""
    }

    <div class="grid ${S.modoAvanzado ? "g-main" : ""}" style="margin-top:16px">
      <section aria-labelledby="h-actividad" class="card">
        <div class="card-h"><h2 id="h-actividad">Actividad reciente</h2>${S.modoAvanzado ? `<button type="button" class="btn ghost sm right" data-act="ir-acciones">Ver trazas</button>` : ""}</div>
        <div class="card-b"><ul class="feed">
          ${S.actividad.length ? S.actividad.slice(0, 8).map((a) => {
            const cls = a.tipo === "ok" ? "ico-ok" : a.tipo === "revisar" ? "ico-warn" : "ico-err";
            const ico = a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err";
            return `<li>
              <span class="fi ${cls}" aria-hidden="true">${I[ico]}</span>
              <div><div class="row wrap"><span class="ft">${esc(a.titulo)}</span>${badgeCat(a.cat)}</div><div class="fm">${esc(a.mensaje)}</div></div>
              <span class="fw">${esc(formatearCuando(a.cuando))}</span></li>`;
          }).join("") : `<li><span class="fi ico-neutral" aria-hidden="true">${I.ok}</span><div class="fm">Sube un archivo arriba para ver cómo se organiza en segundos.</div></li>`}
        </ul></div>
      </section>
      ${
        S.modoAvanzado
          ? `<div class="stack">
              <section aria-labelledby="h-gasto-ia" class="card">
                <div class="card-h"><h2 id="h-gasto-ia">Control de gasto IA</h2><span class="sub right">${esc(ia.proveedor || "?")}</span></div>
                <div class="card-b stack" style="gap:12px">
                  ${barra("Llamadas", ia.llamadas_realizadas || 0, ia.max_llamadas || 100, `${ia.llamadas_realizadas || 0} / ${ia.max_llamadas || 100}`)}
                  ${barra("Gasto", ia.gasto_estimado_usd || 0, ia.limite_gasto_usd || 1, `$${(ia.gasto_estimado_usd || 0).toFixed(3)} / $${Number(ia.limite_gasto_usd ?? 1).toFixed(2)} USD`)}
                  <div class="small muted">Toda llamada pasa por <code>src/servicios/ia.py</code>.</div>
                </div>
              </section>
            </div>`
          : ""
      }
    </div>`;
  }

  // 3. ENTRADA Y PROCESO
  function vProcesar() {
    const pend = S.cola.filter((f) => f.estado === "pendiente").length;
    const previewsPendientes = S.acciones.filter((a) => a.tipo === "procesar_archivo" && a.estado === "pendiente");
    return `
    <div class="grid g-main">
      <div class="stack">
        <button type="button" class="drop" id="drop" aria-describedby="dropHint">
          ${I.up}
          <span class="big" style="display:block">Arrastra aquí facturas, tickets o documentos</span>
          <span class="muted small" id="dropHint" style="display:block">o haz clic para elegirlos · se guardan en <code>entrada/</code></span>
          <span class="types" aria-label="Formatos compatibles"><span class="badge b-neutral">.pdf</span><span class="badge b-neutral">.png .jpg</span><span class="badge b-neutral">.txt .md</span></span>
        </button>
        <section aria-labelledby="h-cola" class="card">
          <div class="card-h"><h2 id="h-cola">Cola de entrada/</h2><span class="sub">${S.cola.length} archivo(s) · ${pend} pendiente(s)</span>
            <div class="right row wrap">
              <button type="button" class="btn sm ghost" data-act="refrescar">↻ Refrescar</button>
              <button type="button" class="btn sm" data-act="previsualizar-entrada" ${S.procesando || !pend ? "disabled" : ""}>${I.eye} Previsualizar con IA</button>
              <button type="button" class="btn primary sm" data-act="ejecutar" ${S.procesando || !pend ? "disabled" : ""}>${S.procesando ? '<span class="spinner" aria-hidden="true"></span> Procesando…' : `${I.play} Ejecutar`}</button>
            </div>
          </div>
          <div class="card-b">
            ${renderBarraLote()}
            <div class="queue" id="queue" aria-live="polite">${renderCola()}</div>
          </div>
        </section>
        ${
          previewsPendientes.length
            ? `<section aria-labelledby="h-prev-pend" class="card">
                <div class="card-h"><h2 id="h-prev-pend">Previsualizaciones listas para aprobar</h2><span class="sub">Edita antes de confirmar</span></div>
                <div class="card-b stack">${previewsPendientes.map(renderAccionCard).join("")}</div>
              </section>`
            : ""
        }
      </div>
      <div class="stack">
        <section aria-labelledby="h-vigilancia" class="card">
          <div class="card-h"><h2 id="h-vigilancia">Modo vigilancia</h2>
            <label class="switch right">
              <input type="checkbox" role="switch" id="switchVigilancia" data-act="vigilancia" aria-label="Activar modo vigilancia en entrada/" aria-describedby="descVigilancia" ${S.vigilancia ? "checked" : ""}>
              <span aria-hidden="true"></span>
            </label>
          </div>
          <div class="card-b small muted" id="descVigilancia">Equivale a <code>python main.py --watch</code>: detecta archivos nuevos en <code>entrada/</code> y los procesa en tiempo real.</div>
        </section>
        <section aria-labelledby="h-reglas-pipe" class="card">
          <div class="card-h"><h2 id="h-reglas-pipe">Reglas del pipeline</h2></div>
          <div class="card-b"><ol class="rules">
            <li><span>Organizador clasifica con IA. Confianza &lt; 0.60 → <span class="badge b-revisar">revisar</span></span></li>
            <li><span>Facturas y tickets: texto (pdfplumber) o imagen (visión IA) y valida montos.</span></li>
            <li><span>Documentos: divide en bloques, resume en 10 líneas + 5 preguntas.</span></li>
            <li><span>Toda acción aplicada genera snapshot reversible para <b>Deshacer</b>.</span></li>
            <li><span>Nunca se borra nada: lo dudoso va a <code>procesados/revisar/</code>.</span></li>
          </ol></div>
        </section>
      </div>
    </div>`;
  }

  function renderCola() {
    if (!S.cola.length) return `<div class="empty">${I.ok}<div style="margin-top:8px">entrada/ está vacía. Arrastra o selecciona archivos arriba.</div></div>`;
    return S.cola
      .map((it) => {
        const [cls, lbl] = tipoIcono(it.nombre);
        const est =
          it.estado === "pendiente"
            ? '<span class="badge b-neutral">pendiente</span>'
            : it.estado === "procesando"
            ? '<span class="badge b-facturas"><span class="spinner" aria-hidden="true"></span> procesando</span>'
            : badgeEstado(it.estado);
        const pasosRT = it.pasos;
        const pasosTraza = it.traza && it.traza.pasos ? it.traza.pasos : [];
        const mostrarPasosRT = pasosRT && (it.estado === "procesando" || pasosRT.organizador?.estado !== "pendiente");
        return `<div class="qitem ${it.estado === "procesando" ? "running" : ""}">
          <div class="qhead">
            <span class="ficon ${cls}" aria-hidden="true">${lbl}</span>
            <div style="min-width:0;flex:1"><div class="qname">${esc(it.nombre)}</div><div class="qmeta">${tamano(it.tam)}</div></div>
            ${it.estado === "pendiente" ? `<button type="button" class="btn ghost sm" data-act="ver-entrada" data-ubic="entrada" data-nombre="${esc(it.nombre)}">${I.eye} Ver</button>` : ""}
            ${it.accion_id ? `<button type="button" class="btn ghost sm" data-act="deshacer-accion" data-id="${esc(it.accion_id)}">${I.undo} Deshacer</button>` : ""}
            ${est}
          </div>
          ${
            mostrarPasosRT
              ? `<div class="steps">${renderPasoPill("1 · Organizador", pasosRT.organizador)}${renderPasoPill("2 · Procesamiento", pasosRT.procesamiento)}${renderPasoPill("3 · Integraciones", pasosRT.integraciones)}</div>`
              : pasosTraza.length
              ? `<div class="steps">${pasosTraza.slice(0, 3).map((p) => {
                  const stCls = p.estado === "ok" ? "done" : p.estado === "revisar" ? "warn" : p.estado === "error" ? "err" : "skip";
                  return `<div class="step ${stCls}" title="${esc(p.razon || "")}"><span>${esc(p.titulo || p.agente)}</span></div>`;
                }).join("")}</div>`
              : ""
          }
          ${it.enrutamiento ? `<div class="row wrap" style="margin-top:7px"><span class="badge b-neutral">${esc(it.enrutamiento.tipo || "sin decisión")}</span>${it.enrutamiento.webhook_enviado ? '<span class="badge b-facturas">webhook ✓</span>' : it.enrutamiento.webhook_error ? '<span class="badge b-revisar">webhook error</span>' : ""}</div>` : ""}
          ${it.mensaje ? `<div class="qmsg">${esc(it.mensaje)}</div>` : ""}
        </div>`;
      })
      .join("");
  }

  // 4. GASTOS
  function gastosFiltrados() {
    const q = S.filtroGastos.q.trim().toLowerCase();
    return S.gastos
      .map((g, i) => ({ ...g, _i: g.indice != null ? g.indice : i }))
      .filter((g) => S.filtroGastos.tipo === "todos" || S.filtroGastos.tipo === g.categoria)
      .filter((g) => !q || String(g.proveedor || "").toLowerCase().includes(q) || String(g.archivo_origen || "").toLowerCase().includes(q));
  }

  function renderGastosContenido() {
    const filas = gastosFiltrados();
    const tot = (k) => filas.reduce((a, g) => a + (+g[k] || 0), 0);
    const selIdx = S.gastoSel !== null && S.gastos[S.gastoSel] ? S.gastoSel : null;
    const sel = selIdx !== null ? S.gastos[selIdx] : null;
    return {
      kpis: `
        ${kpi("Total acumulado", dinero(tot("total")), `${S.gastos.length} comprobantes`, I.receipt, "ico-ok")}
        ${kpi("Impuestos", dinero(tot("impuestos")), "acreditable estimado", I.receipt, "ico-accent")}
        ${kpi("Facturas", S.gastos.filter((g) => g.categoria !== "tickets").length, "en procesados/facturas/", I.receipt, "ico-accent")}
        ${kpi("Tickets", S.gastos.filter((g) => g.categoria === "tickets").length, "en procesados/tickets/", I.receipt, "ico-ticket")}`,
      tbody: filas.length
        ? filas
            .map(
              (g) => `<tr class="click ${g._i === selIdx ? "sel" : ""}" data-gasto="${g._i}" aria-selected="${g._i === selIdx ? "true" : "false"}">
        <td class="mono" data-label="Fecha">${esc(g.fecha)}</td>
        <td data-label="Proveedor">
          <button type="button" class="cell-btn" data-gasto="${g._i}" aria-pressed="${g._i === selIdx ? "true" : "false"}">${esc(g.proveedor)}</button>
          <div class="small muted">${esc(g.archivo_origen)}</div>
        </td>
        <td class="num" data-label="Subtotal">${num.format(+g.subtotal || 0)}</td>
        <td class="num" data-label="Impuestos">${num.format(+g.impuestos || 0)}</td>
        <td class="num" data-label="Total"><strong>${num.format(+g.total || 0)}</strong></td>
        <td data-label="Cuadra">${cuadra(g) ? '<span class="badge b-ok">✓ ±$0.01</span>' : '<span class="badge b-error">descuadre</span>'}</td>
      </tr>`
            )
            .join("")
        : `<tr class="empty-row"><td colspan="6" class="empty-cell"><div class="empty">Sin resultados para el filtro actual.</div></td></tr>`,
      tfoot: `<tr><td colspan="2">${filas.length} registro(s)</td><td class="num">${num.format(tot("subtotal"))}</td><td class="num">${num.format(tot("impuestos"))}</td><td class="num">${num.format(tot("total"))}</td><td></td></tr>`,
      detail: sel ? detalleGasto(sel, selIdx) : `<div class="card"><div class="empty">Selecciona un registro de la tabla para ver o editar su desglose.</div></div>`,
    };
  }

  function actualizarTablaGastos() {
    const parts = renderGastosContenido();
    if ($("#gastosKpis")) $("#gastosKpis").innerHTML = parts.kpis;
    if ($("#gastosBody")) $("#gastosBody").innerHTML = parts.tbody;
    if ($("#gastosFoot")) $("#gastosFoot").innerHTML = parts.tfoot;
    if ($("#gastosDetail")) $("#gastosDetail").innerHTML = parts.detail;
  }

  function vGastos() {
    const parts = renderGastosContenido();
    return `
    <section aria-label="Totales de gastos" class="grid g-4" id="gastosKpis">
      ${parts.kpis}
    </section>
    <div class="grid g-main" style="margin-top:16px">
      <section aria-label="Listado de comprobantes" class="card" style="overflow:hidden">
        <div class="toolbar">
          <div class="search">
            <label class="sr-only" for="qGastos">Buscar por proveedor o archivo</label>
            ${I.search}
            <input class="input" id="qGastos" type="search" placeholder="Buscar proveedor o archivo" value="${esc(S.filtroGastos.q)}">
          </div>
          <div class="seg" role="group" aria-label="Filtrar por tipo de comprobante">
            ${["todos", "facturas", "tickets"].map((t) => `<button type="button" data-tipo="${t}" aria-pressed="${S.filtroGastos.tipo === t ? "true" : "false"}" class="${S.filtroGastos.tipo === t ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}
          </div>
          <a class="btn sm" href="/api/gastos/descargar" download="gastos.xlsx">${I.down} Excel</a>
        </div>
        <div class="table-wrap" role="region" aria-label="Tabla de comprobantes" tabindex="0">
          <table class="responsive-table">
            <caption class="sr-only">Registro de facturas y tickets en salida/gastos.xlsx</caption>
            <thead>
              <tr>
                <th scope="col">Fecha</th>
                <th scope="col">Proveedor</th>
                <th scope="col" class="num">Subtotal</th>
                <th scope="col" class="num">Impuestos</th>
                <th scope="col" class="num">Total</th>
                <th scope="col">Cuadra</th>
              </tr>
            </thead>
            <tbody id="gastosBody">${parts.tbody}</tbody>
            <tfoot id="gastosFoot">${parts.tfoot}</tfoot>
          </table>
        </div>
      </section>
      <aside class="detail" id="gastosDetail" aria-label="Detalle del comprobante seleccionado">${parts.detail}</aside>
    </div>`;
  }

  function detalleGasto(g, idx) {
    const ed = S.edicionGasto[idx] || {
      fecha: g.fecha || "",
      proveedor: g.proveedor || "",
      subtotal: +g.subtotal || 0,
      impuestos: +g.impuestos || 0,
      total: +g.total || 0,
      categoria: g.categoria || "facturas",
    };
    S.edicionGasto[idx] = ed;
    const valido = cuadra(ed) && ed.proveedor && ed.fecha;
    return `<div class="card">
      <div class="card-h"><h2>${esc(g.proveedor)}</h2>
        <button type="button" class="btn sm right" data-act="ver-doc-gasto" data-idx="${idx}">${I.eye} Documento</button>
      </div>
      <div class="card-b stack">
        <div class="math">
          <div class="ln"><span>Subtotal</span><span>${num.format(+ed.subtotal || 0)}</span></div>
          <div class="ln"><span>+ Impuestos</span><span>${num.format(+ed.impuestos || 0)}</span></div>
          <div class="ln eq"><span>= Calculado</span><span>${num.format(r2((+ed.subtotal || 0) + (+ed.impuestos || 0)))}</span></div>
          <div class="ln"><span>Total leído</span><span>${num.format(+ed.total || 0)}</span></div>
          <div class="ln ${cuadra(ed) ? "status-ok" : "status-err"}"><span>${cuadra(ed) ? "✓ Cuadra" : "✗ No cuadra"}</span></div>
        </div>
        ${renderEditorGasto(idx, g, ed, valido)}
      </div>
    </div>`;
  }

  // 5. RESÚMENES
  function vResumenes() {
    if (!S.resumenes.length) return `<div class="card"><div class="empty">Aún no hay resúmenes en salida/resumenes/.</div></div>`;
    if (S.resumenSel === null || S.resumenSel >= S.resumenes.length) S.resumenSel = 0;
    const r = S.resumenes[S.resumenSel];
    const est = r.estructurado || { titulo: r.nombre, archivo_origen: r.nombre, lineas: [], preguntas: [] };
    const traza = S.trazas.find((t) => t.archivo === est.archivo_origen || t.archivo === r.nombre);
    return `
    <div class="grid g-split">
      <section aria-labelledby="h-res-lista" class="card" style="align-self:start;overflow:hidden">
        <div class="card-h" style="padding-bottom:12px"><h2 id="h-res-lista">Resúmenes</h2><span class="sub right">${S.resumenes.length}</span></div>
        <ul class="doclist" aria-label="Documentos resumidos">${S.resumenes.map((x, i) => {
          const [cls, lbl] = tipoIcono(x.nombre);
          const sel = i === S.resumenSel;
          return `<li><button type="button" class="docitem ${sel ? "on" : ""}" data-res="${i}" aria-current="${sel ? "true" : "false"}">
            <span class="ficon ${cls}" aria-hidden="true">${lbl}</span>
            <span style="min-width:0;flex:1"><span class="qname" style="display:block">${esc(x.nombre)}</span><span class="qmeta" style="display:block">${tamano(x.tam)}</span></span>
          </button></li>`;
        }).join("")}</ul>
      </section>
      <section aria-labelledby="h-res-actual" class="card">
        <div class="card-h" style="padding-bottom:12px;border-bottom:1px solid var(--border-subtle)">
          <h2 id="h-res-actual">${esc(est.titulo || r.nombre)}</h2>
          <div class="right row wrap">
            <button type="button" class="btn sm" data-act="toggle-editar-resumen">${S.editandoResumen ? "Ver lectura" : "Editar resumen"}</button>
            <button type="button" class="btn sm" data-act="preguntar-ia-resumen" data-nombre="${esc(r.nombre)}">${I.chat} Preguntar a IA</button>
            <button type="button" class="btn sm" data-act="copiar-md">${I.copy} Copiar</button>
            <a class="btn sm" href="/api/resumenes/${encodeURIComponent(r.nombre)}/descargar" download="${esc(r.nombre)}">${I.down} .md</a>
          </div>
        </div>
        <div class="card-b stack">
          ${
            S.editandoResumen
              ? renderEditorResumen(r)
              : `<div class="reader">
                  <div class="small muted">Archivo origen: <code>${esc(est.archivo_origen || r.nombre)}</code></div>
                  ${
                    est.lineas && est.lineas.length
                      ? `<ol class="lines">${est.lineas.map((ln) => `<li><span>${esc(ln)}</span></li>`).join("")}</ol>`
                      : `<pre class="res-content">${esc(r.contenido)}</pre>`
                  }
                  ${
                    est.preguntas && est.preguntas.length
                      ? `<div style="margin-top:18px"><h3>Preguntas de estudio</h3>${est.preguntas
                          .map(
                            (p, qi) => `<details class="qa" ${qi === 0 ? "open" : ""}>
                              <summary><span class="qn">${qi + 1}</span><span>${esc(p.pregunta)}</span><span class="chev">${I.chev}</span></summary>
                              <div class="ans">${esc(p.respuesta)}</div>
                            </details>`
                          )
                          .join("")}</div>`
                      : ""
                  }
                </div>`
          }
          ${S.modoAvanzado && traza ? renderTrazaBox(traza, false) : ""}
        </div>
      </section>
    </div>`;
  }

  // 6. REVISIÓN HUMANA
  function estadoCorreccion(c) {
    const diff = r2(Math.abs((+c.subtotal || 0) + (+c.impuestos || 0) - (+c.total || 0)));
    const faltaProv = !String(c.proveedor || "").trim();
    const faltaFecha = !String(c.fecha || "").trim();
    const cuadraOk = cuadra(c);
    if (cuadraOk && !faltaProv && !faltaFecha) {
      return { ok: true, texto: "✓ Cuadre válido: listo para registrar en gastos.xlsx.", faltaProv, faltaFecha, cuadraOk };
    }
    const motivos = [];
    if (faltaFecha) motivos.push("falta la fecha");
    if (faltaProv) motivos.push("falta el proveedor");
    if (!cuadraOk) motivos.push(`descuadre de ${dinero(diff)} entre subtotal + impuestos y total`);
    return { ok: false, texto: `Pendiente: ${motivos.join("; ")}.`, faltaProv, faltaFecha, cuadraOk };
  }

  function vRevisar() {
    return `
    <div class="grid g-main">
      <section aria-labelledby="h-rev-lista" class="card" style="align-self:start">
        <div class="card-h">
          <h2 id="h-rev-lista">Pendientes de revisión</h2>
          <span class="sub">${S.revisar.length} en procesados/revisar/</span>
          <div class="right row wrap">
            <button type="button" class="btn sm ghost" data-act="refrescar-revisar">↻ Refrescar</button>
            ${S.revisar.length ? `<button type="button" class="btn primary sm" data-act="reprocesar-todos">${S.procesando ? '<span class="spinner" aria-hidden="true"></span> Procesando…' : `${I.play} Reprocesar todos`}</button>` : ""}
          </div>
        </div>
        <div>${S.revisar.length ? S.revisar.map((r, i) => tarjetaRevision(r, i)).join("") :
          `<div class="empty">${I.ok}<div style="margin-top:8px;font-weight:600">Nada pendiente</div><div class="small">Todo lo procesado cuadró correctamente.</div></div>`}</div>
      </section>
      <div class="stack">
        <section aria-labelledby="h-rev-motivos" class="card">
          <div class="card-h"><h2 id="h-rev-motivos">¿Por qué llega algo aquí?</h2></div>
          <div class="card-b small stack" style="gap:8px">
            <div class="row wrap"><span class="badge b-revisar">confianza</span><span class="muted">El organizador dudó (&lt; 0.60).</span></div>
            <div class="row wrap"><span class="badge b-revisar">descuadre</span><span class="muted">Subtotal + impuestos ≠ total.</span></div>
            <div class="row wrap"><span class="badge b-revisar">formato</span><span class="muted">Extensión no soportada o archivo vacío.</span></div>
          </div>
        </section>
      </div>
    </div>`;
  }

  function tarjetaRevision(r, idx) {
    const [cls, lbl] = tipoIcono(r.nombre);
    const extArchivo = ext(r.nombre);
    const esDocumento = ["txt", "md", "csv"].includes(extArchivo);
    const prevKey = `revisar:${r.nombre}`;
    const prev = S.previewsArchivos[prevKey];
    const corr = S.correcciones[r.nombre] || {
      subtotal: +(r.datos_sugeridos && r.datos_sugeridos.subtotal) || 0,
      impuestos: +(r.datos_sugeridos && r.datos_sugeridos.impuestos) || 0,
      total: +(r.datos_sugeridos && r.datos_sugeridos.total) || 0,
      proveedor: (r.datos_sugeridos && r.datos_sugeridos.proveedor) || "",
      fecha: (r.datos_sugeridos && r.datos_sugeridos.fecha) || hoyISO(),
      categoria: (r.datos_sugeridos && r.datos_sugeridos.categoria) || "facturas",
    };
    if (!corr.fecha) corr.fecha = hoyISO();
    S.correcciones[r.nombre] = corr;
    const est = estadoCorreccion(corr);
    const motivo = r.motivo || (esDocumento ? "Documento pendiente de síntesis." : "Montos descuadrados o confianza baja.");
    const pfx = `fix-${idx}`;

    return `<article class="rcard">
      <div class="qhead">
        <span class="ficon ${cls}" aria-hidden="true">${lbl}</span>
        <div style="min-width:0;flex:1">
          <h3 class="qname" style="margin:0;font-size:var(--text-base)">${esc(r.nombre)}</h3>
          <div class="qmeta">${tamano(r.tam)}</div>
        </div>
        <button type="button" class="btn ghost sm" data-act="ver-entrada" data-ubic="revisar" data-nombre="${esc(r.nombre)}">${I.eye} Vista previa</button>
        <span class="badge b-revisar">revisar</span>
      </div>
      <div class="reason">${I.warn}<span>${esc(motivo)}</span></div>
      ${prev ? `<div style="margin-top:10px">${renderDocPreviewBox(prev)}</div>` : ""}
      ${S.modoAvanzado && r.traza ? `<div style="margin-top:8px">${renderTrazaBox(r.traza, false)}</div>` : ""}
      <div class="row wrap" style="margin-top:10px">
        <button type="button" class="btn primary sm" data-act="reintentar-rev" data-nombre="${esc(r.nombre)}">${I.play} ${esDocumento ? "Generar resumen ahora" : "Reprocesar con IA"}</button>
        <button type="button" class="btn sm" data-act="preguntar-ia-revisar" data-nombre="${esc(r.nombre)}">${I.chat} Analizar con IA</button>
        <button type="button" class="btn ghost sm" data-act="mover-a-doc" data-nombre="${esc(r.nombre)}">Mover a documentos/</button>
      </div>
      ${
        !esDocumento
          ? `<div class="fix-divider">
              <div class="small muted" id="${pfx}-heading">O corrige manualmente los datos contables:</div>
              <div class="fixform" data-fix="${esc(r.nombre)}" role="group" aria-labelledby="${pfx}-heading">
                <div class="fix-field"><label for="${pfx}-fecha">Fecha</label><input id="${pfx}-fecha" type="date" class="input mono" data-k="fecha" aria-invalid="${est.faltaFecha ? "true" : "false"}" value="${esc(corr.fecha)}"></div>
                <div class="fix-field"><label for="${pfx}-prov">Proveedor</label><input id="${pfx}-prov" class="input mono" data-k="proveedor" aria-invalid="${est.faltaProv ? "true" : "false"}" value="${esc(corr.proveedor)}" placeholder="Nombre del proveedor"></div>
                <div class="fix-field"><label for="${pfx}-cat">Categoría</label><select id="${pfx}-cat" class="input" data-k="categoria"><option value="facturas" ${corr.categoria === "facturas" ? "selected" : ""}>facturas</option><option value="tickets" ${corr.categoria === "tickets" ? "selected" : ""}>tickets</option></select></div>
                <div class="fix-field"><label for="${pfx}-sub">Subtotal</label><input id="${pfx}-sub" class="input mono" data-k="subtotal" inputmode="decimal" aria-invalid="${!est.cuadraOk ? "true" : "false"}" value="${corr.subtotal}"></div>
                <div class="fix-field"><label for="${pfx}-imp">Impuestos</label><input id="${pfx}-imp" class="input mono" data-k="impuestos" inputmode="decimal" aria-invalid="${!est.cuadraOk ? "true" : "false"}" value="${corr.impuestos}"></div>
                <div class="fix-field"><label for="${pfx}-tot">Total</label><input id="${pfx}-tot" class="input mono" data-k="total" inputmode="decimal" aria-invalid="${!est.cuadraOk ? "true" : "false"}" value="${corr.total}"></div>
              </div>
              <div class="fix-status ${est.ok ? "ok" : "warn"}" role="status" aria-live="polite" data-fix-status="${esc(r.nombre)}">${esc(est.texto)}</div>
              <div class="row wrap" style="margin-top:10px">
                <button type="button" class="btn sm" data-act="previsualizar-rev" data-nombre="${esc(r.nombre)}" ${est.ok ? "" : "disabled"}>${I.eye} Previsualizar aprobación</button>
                <button type="button" class="btn sm ok" data-act="registrar-rev" data-nombre="${esc(r.nombre)}" ${est.ok ? "" : "disabled"}>${I.ok} Registrar corregida en gastos.xlsx</button>
              </div>
            </div>`
          : ""
      }
    </article>`;
  }

  // 7. ACCIONES Y TRAZAS
  function vAcciones() {
    const pendientes = S.acciones.filter((a) => a.estado === "pendiente");
    const historial = S.acciones.filter((a) => a.estado !== "pendiente");
    return `
    <div class="stack">
      <section aria-labelledby="h-acc-pend" class="card">
        <div class="card-h">
          <h2 id="h-acc-pend">Propuestas previsualizadas (${pendientes.length})</h2>
          <span class="sub">Requieren tu aprobación antes de cambiar archivos o Excel</span>
        </div>
        <div class="card-b stack">
          ${pendientes.length ? pendientes.map(renderAccionCard).join("") : `<div class="empty">No hay acciones pendientes de aprobar.</div>`}
        </div>
      </section>

      <div class="grid g-main">
        <section aria-labelledby="h-acc-hist" class="card">
          <div class="card-h">
            <h2 id="h-acc-hist">Historial de acciones y Deshacer (${historial.length})</h2>
            <button type="button" class="btn sm right" data-act="deshacer-ultima" ${historial.some((a) => a.estado === "aprobada" && a.reversible) ? "" : "disabled"}>${I.undo} Deshacer última</button>
          </div>
          <div class="card-b stack">
            ${historial.length ? historial.slice(0, 20).map(renderAccionCard).join("") : `<div class="empty">Aún no se han ejecutado acciones.</div>`}
          </div>
        </section>

        <section aria-labelledby="h-trazas-log" class="card">
          <div class="card-h">
            <h2 id="h-trazas-log">Trazabilidad del agente y entradas (${S.trazas.length})</h2>
          </div>
          <div class="card-b stack">
            ${
              S.trazas.length
                ? S.trazas
                    .slice(0, 20)
                    .map(
                      (t) => `<div class="qitem">
                        <div class="row wrap">
                          <strong>${esc(t.archivo)}</strong>
                          ${badgeEstado(t.estado || "ok")}
                          <span class="badge b-neutral">${esc(t.origen || "")}</span>
                          <span class="right small muted mono">${esc((t.timestamp || "").replace("T", " "))}</span>
                        </div>
                        <div class="small muted" style="margin:6px 0">${esc(t.mensaje)}</div>
                        ${renderEntradasPills(t.entradas_usadas)}
                        <div style="margin-top:6px">${renderTrazaBox(t, false)}</div>
                      </div>`
                    )
                    .join("")
                : `<div class="empty">Sin trazas todavía.</div>`
            }
          </div>
        </section>
      </div>
    </div>`;
  }

  // 8. ORQUESTACIÓN MULTIAGENTE
  function vOrquestacion() {
    const activos = S.agentes.filter((a) => a.habilitado).length;
    const completadas = S.ejecuciones.filter((e) => e.estado === "completada").length;
    const conFallo = S.ejecuciones.filter((e) => ["fallida", "completada_parcial", "revisar"].includes(e.estado)).length;
    const sel = S.ejecuciones.find((e) => e.id === S.ejecucionSel) || S.ejecuciones[0] || null;
    const agEdit = S.agenteEditId ? S.agentes.find((a) => a.id === S.agenteEditId) : null;

    return `
    <section aria-label="KPIs de orquestación" class="grid g-4">
      ${kpi("Agentes activos", activos, `${S.agentes.length} en catálogo`, I.shield, "ico-accent")}
      ${kpi("Ejecuciones", S.ejecuciones.length, "persistidas en SQLite", I.play, "ico-doc")}
      ${kpi("Completadas", completadas, "flujos exitosos", I.ok, "ico-ok")}
      ${kpi("Con fallo / revisión", conFallo, conFallo ? "disponibles para reintento" : "sin incidentes", I.warn, "ico-warn")}
    </section>

    <div class="grid g-main" style="margin-top:16px">
      <div class="stack">
        <section aria-labelledby="h-orq-coord" class="card">
          <div class="card-h">
            <h2 id="h-orq-coord">Coordinación de tareas y ejecuciones</h2>
            <div class="right row wrap">
              <button type="button" class="btn sm ghost" data-act="orq-refrescar">↻ Refrescar</button>
              <button type="button" class="btn primary sm" data-act="orq-entrada">${I.play} Orquestar entrada/</button>
            </div>
          </div>
          <div class="card-b stack">
            <div class="grid g-2">
              <label class="field"><span>Título del flujo</span><input class="input" id="orqTitulo" placeholder="Ej. Análisis y auditoría mensual"></label>
              <label class="field"><span>Objetivo</span><input class="input" id="orqObjetivo" placeholder="Descripción del resultado esperado"></label>
            </div>
            <label class="field"><span>Instrucción inicial (para Analista IA)</span><input class="input" id="orqInstruccion" placeholder="Ej. Resume y detecta anomalías en los gastos recientes"></label>
            <div class="row wrap">
              <button type="button" class="btn sm" data-act="orq-crear-plan">Lanzar flujo multiagente (Análisis → Auditoría)</button>
            </div>
          </div>
        </section>

        <section aria-labelledby="h-orq-hist" class="card" style="overflow:hidden">
          <div class="card-h"><h2 id="h-orq-hist">Historial de ejecuciones</h2><span class="sub right">${S.ejecuciones.length}</span></div>
          <div class="table-wrap" role="region" aria-label="Tabla de ejecuciones" tabindex="0">
            <table class="responsive-table">
              <caption class="sr-only">Ejecuciones multiagente persistidas</caption>
              <thead><tr><th scope="col">Flujo</th><th scope="col">Tipo</th><th scope="col">Progreso</th><th scope="col">Estado</th></tr></thead>
              <tbody>${S.ejecuciones.length ? S.ejecuciones.map((ej) => {
                const st = ej.estadisticas || { terminadas: 0, total_tareas: ej.tareas?.length || 0, progreso_pct: 0 };
                return `<tr class="click ${sel && sel.id === ej.id ? "sel" : ""}" data-ejec="${esc(ej.id)}">
                  <td data-label="Flujo"><button type="button" class="cell-btn" data-ejec="${esc(ej.id)}">${esc(ej.titulo)}</button><div class="small muted mono">${esc(ej.id)}</div></td>
                  <td data-label="Tipo"><span class="badge b-neutral">${esc(ej.tipo)}</span></td>
                  <td class="mono" data-label="Progreso">${st.terminadas}/${st.total_tareas} (${st.progreso_pct}%)</td>
                  <td data-label="Estado">${badgeEstado(ej.estado)}</td>
                </tr>`;
              }).join("") : `<tr class="empty-row"><td colspan="4" class="empty-cell"><div class="empty">Aún no hay ejecuciones registradas.</div></td></tr>`}</tbody>
            </table>
          </div>
        </section>
      </div>

      <aside class="detail stack" aria-label="Detalle de ejecución seleccionada">
        ${sel ? renderDetalleEjecucion(sel) : `<div class="card"><div class="empty">Selecciona una ejecución para inspeccionar sus tareas y eventos.</div></div>`}
      </aside>
    </div>

    <section aria-labelledby="h-orq-cat" class="card" style="margin-top:16px">
      <div class="card-h">
        <h2 id="h-orq-cat">Catálogo y configuración de agentes</h2>
        <span class="sub">SQLite · salida/orquestacion.db</span>
        <div class="right row wrap">
          <button type="button" class="btn sm ghost" data-act="ag-restablecer">Restablecer sistema</button>
        </div>
      </div>
      <div class="card-b stack">
        <div class="grid g-2">
          ${S.agentes.map((a) => `
            <div class="qitem">
              <div class="qhead">
                <div style="min-width:0;flex:1">
                  <div class="qname">${esc(a.nombre)} <span class="small muted mono">(${esc(a.id)})</span></div>
                  <div class="qmeta">${esc(a.rol)} · prioridad ${a.prioridad} · reintentos ${a.max_reintentos} · fallo: <b>${esc(a.politica_fallo)}</b></div>
                </div>
                <label class="switch" title="Habilitar/Deshabilitar">
                  <input type="checkbox" role="switch" data-act="ag-toggle" data-id="${esc(a.id)}" aria-label="Habilitar agente ${esc(a.nombre)}" ${a.habilitado ? "checked" : ""}><span aria-hidden="true"></span>
                </label>
              </div>
              <div class="small muted" style="margin-top:6px">${esc(a.descripcion || "")}</div>
              <div class="row wrap" style="margin-top:8px;gap:6px">
                ${(a.capacidades || []).map((c) => `<span class="badge b-neutral">${esc(c)}</span>`).join("")}
                <div class="right row" style="gap:6px">
                  <button type="button" class="btn sm ghost" data-act="ag-editar" data-id="${esc(a.id)}">Editar</button>
                  ${a.es_sistema ? "" : `<button type="button" class="btn sm ghost" data-act="ag-eliminar" data-id="${esc(a.id)}">Eliminar</button>`}
                </div>
              </div>
            </div>
          `).join("")}
        </div>

        <div class="fix-divider">
          <h3 style="margin:0 0 10px">${agEdit ? `Editar agente: ${esc(agEdit.id)}` : "Registrar agente personalizado"}</h3>
          <div class="grid g-3">
            <label class="field"><span>ID (slug)</span><input class="input mono" id="agId" value="${esc(agEdit?.id || "")}" ${agEdit ? "disabled" : ""} placeholder="ej. auditor_fiscal"></label>
            <label class="field"><span>Nombre</span><input class="input" id="agNombre" value="${esc(agEdit?.nombre || "")}" placeholder="Auditor Fiscal"></label>
            <label class="field"><span>Rol</span><input class="input" id="agRol" value="${esc(agEdit?.rol || "personalizado")}" placeholder="auditor"></label>
            <label class="field"><span>Capacidades (coma)</span><input class="input mono" id="agCaps" value="${esc((agEdit?.capacidades || ["auditoria", "analisis"]).join(", "))}"></label>
            <label class="field"><span>Prioridad</span><input class="input mono" id="agPrio" type="number" value="${agEdit?.prioridad ?? 20}"></label>
            <label class="field"><span>Máx. reintentos</span><input class="input mono" id="agReint" type="number" min="0" value="${agEdit?.max_reintentos ?? 2}"></label>
            <label class="field"><span>Timeout (seg)</span><input class="input mono" id="agTimeout" type="number" min="1" value="${agEdit?.timeout_segundos ?? 60}"></label>
            <label class="field"><span>Política de fallo</span><select class="input" id="agPolitica">
              ${["delegar", "revisar", "fallar", "reintentar", "continuar"].map((p) => `<option value="${p}" ${(agEdit?.politica_fallo || "delegar") === p ? "selected" : ""}>${p}</option>`).join("")}
            </select></label>
            <label class="field"><span>Descripción</span><input class="input" id="agDesc" value="${esc(agEdit?.descripcion || "")}" placeholder="Qué hace este agente"></label>
          </div>
          <label class="field" style="margin-top:10px"><span>Prompt de sistema</span><textarea class="input" id="agPrompt" rows="2">${esc(agEdit?.prompt_sistema || "")}</textarea></label>
          <div class="row wrap" style="margin-top:10px">
            <button type="button" class="btn primary sm" data-act="ag-guardar">${agEdit ? "Guardar cambios" : "Crear agente"}</button>
            ${agEdit ? `<button type="button" class="btn sm ghost" data-act="ag-cancelar-edit">Cancelar edición</button>` : ""}
          </div>
        </div>
      </div>
    </section>`;
  }

  function renderDetalleEjecucion(ej) {
    const puedeReintentar = ["fallida", "completada_parcial", "revisar"].includes(ej.estado);
    const puedeEjecutar = ej.estado === "pendiente";
    const puedeCancelar = ["pendiente", "en_progreso"].includes(ej.estado);
    return `
    <div class="card">
      <div class="card-h">
        <div style="min-width:0;flex:1">
          <h3>${esc(ej.titulo)}</h3>
          <div class="small muted mono">${esc(ej.id)}</div>
        </div>
        ${badgeEstado(ej.estado)}
      </div>
      <div class="card-b stack">
        ${ej.objetivo ? `<div class="small muted">${esc(ej.objetivo)}</div>` : ""}
        ${ej.error ? `<div class="reason err">${I.err}<span>${esc(ej.error)}</span></div>` : ""}
        <div class="row wrap">
          ${puedeEjecutar ? `<button type="button" class="btn primary sm" data-act="orq-ejecutar" data-id="${esc(ej.id)}">${I.play} Ejecutar</button>` : ""}
          ${puedeReintentar ? `<button type="button" class="btn primary sm" data-act="orq-reintentar" data-id="${esc(ej.id)}">↻ Reintentar fallidas</button>` : ""}
          ${puedeCancelar ? `<button type="button" class="btn sm" data-act="orq-cancelar" data-id="${esc(ej.id)}">Cancelar</button>` : ""}
        </div>
        <div>
          <div class="small" style="font-weight:700;margin-bottom:8px">Tareas (${(ej.tareas || []).length})</div>
          <div class="queue">
            ${(ej.tareas || []).map((t) => `
              <div class="qitem">
                <div class="qhead">
                  <div style="min-width:0;flex:1">
                    <div class="qname">${esc(t.titulo)}</div>
                    <div class="qmeta mono">id=${esc(t.id)} · cap=${esc(t.capacidad_requerida)} · agente=${esc(t.agente_id || "auto")} · intentos=${t.intentos}</div>
                  </div>
                  ${badgeEstado(t.estado)}
                </div>
                ${t.depende_de && t.depende_de.length ? `<div class="small muted" style="margin-top:4px">Depende de: <span class="mono">${esc(t.depende_de.join(", "))}</span></div>` : ""}
                ${t.error ? `<div class="qmsg" style="color:var(--status-err-fg)">${esc(t.error)}</div>` : ""}
                ${t.resultado ? `<pre class="math" style="margin-top:8px;font-size:11.5px;white-space:pre-wrap;overflow-x:auto">${esc(JSON.stringify(t.resultado, null, 2))}</pre>` : ""}
              </div>
            `).join("")}
          </div>
        </div>
        <div>
          <div class="small" style="font-weight:700;margin-bottom:6px">Bitácora de eventos (${S.eventosSel.length})</div>
          <ul class="feed">
            ${S.eventosSel.length ? S.eventosSel.slice(-12).reverse().map((ev) => `
              <li>
                <span class="fi ${ev.nivel === "error" ? "ico-err" : ev.nivel === "warning" ? "ico-warn" : "ico-ok"}" aria-hidden="true">${I[ev.nivel === "error" ? "err" : ev.nivel === "warning" ? "warn" : "ok"]}</span>
                <div><div class="ft mono">${esc(ev.tipo_evento)}${ev.tarea_id ? ` · ${esc(ev.tarea_id)}` : ""}</div><div class="fm">${esc(ev.mensaje)}</div></div>
                <span class="fw mono">${esc(String(ev.timestamp || "").slice(11, 19))}</span>
              </li>
            `).join("") : `<li class="small muted">Sin eventos registrados.</li>`}
          </ul>
        </div>
      </div>
    </div>`;
  }

  // 9. CONFIGURACIÓN (IA, Despliegue, Tema y Destinos Externos)
  function renderEditorDestino() {
    const d = S.destinoEditando;
    if (!d) return "";
    const tipos = S.webhooks.tipos_destino_disponibles || ["webhook", "make", "n8n", "pipedream", "slack", "discord", "google_sheets", "notion"];
    const eventos = S.webhooks.eventos_disponibles || ["factura", "ticket", "documento", "revisar", "error"];
    const incVal = d.incluir_archivo === true ? "si" : d.incluir_archivo === false ? "no" : "heredar";
    return `<div class="dest-form">
      <div class="row wrap" style="margin-bottom:10px">
        <b>${d._nuevo ? "Nuevo destino externo" : `Editar: ${esc(d.nombre)}`}</b>
        <button type="button" class="btn ghost sm right" data-act="cancelar-destino">Cancelar</button>
      </div>
      <div class="grid g-2">
        <div class="field"><label for="destNombre">Nombre</label><input class="input" id="destNombre" placeholder="Ej. Slack Contabilidad" value="${esc(d.nombre || "")}"></div>
        <div class="field"><label for="destTipo">Plataforma / Formato</label>
          <select class="input" id="destTipo">${tipos.map((t) => `<option value="${esc(t)}" ${d.tipo === t ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>
        </div>
        <div class="field" style="grid-column:1 / -1"><label for="destUrl">URL del webhook</label><input class="input mono" id="destUrl" type="url" placeholder="https://..." value="${esc(d.url || "")}"></div>
        <div class="field"><label for="destToken">Token / API Key (opcional)</label><input class="input" id="destToken" type="password" autocomplete="new-password" placeholder="${d.token_configurado ? "Token guardado (vacío = conservar)" : "Heredar global o vacío"}"></div>
        <div class="field"><label for="destAuthHeader">Cabecera auth personalizada (opcional)</label><input class="input mono" id="destAuthHeader" placeholder="Por defecto Authorization Bearer" value="${esc(d.auth_header || "")}"></div>
        <div class="field"><label for="destHmac">Secreto firma HMAC-SHA256 (opcional)</label><input class="input" id="destHmac" type="password" autocomplete="new-password" placeholder="${d.hmac_configurado ? "Secreto guardado (vacío = conservar)" : "Opcional"}"></div>
        <div class="field"><label for="destIncluir">Incluir archivo base64</label>
          <select class="input" id="destIncluir">
            <option value="heredar" ${incVal === "heredar" ? "selected" : ""}>Heredar ajuste global</option>
            <option value="si" ${incVal === "si" ? "selected" : ""}>Sí, incluir</option>
            <option value="no" ${incVal === "no" ? "selected" : ""}>No incluir</option>
          </select>
        </div>
      </div>
      <div style="margin-top:12px">
        <div class="small muted" style="margin-bottom:6px">Eventos suscritos:</div>
        <div class="row wrap" style="gap:8px">
          ${eventos.map((ev) => `<label class="pill-ev"><input type="checkbox" class="dest-ev" value="${esc(ev)}" ${(d.eventos || []).includes(ev) ? "checked" : ""}> ${esc(ev)}</label>`).join("")}
        </div>
      </div>
      <div class="row wrap" style="margin-top:14px">
        <label class="check-label"><input id="destActivo" type="checkbox" ${d.activo !== false ? "checked" : ""}> Destino activo</label>
        <div class="right row wrap">
          <button type="button" class="btn sm" data-act="probar-destino-form">Probar conexión</button>
          <button type="button" class="btn primary sm" data-act="guardar-destino">Guardar destino</button>
        </div>
      </div>
    </div>`;
  }

  function vConfig() {
    const ia = S.ia;
    const wh = S.webhooks;
    const d = S.despliegue;
    const p = d?.persistencia || {};
    const destinos = wh.destinos || [];
    const hist = S.webhooksHistorial || { historial: [], cola_pendientes: [], total_pendientes: 0, circuitos: [] };
    const sb = S.supabase || {};
    const diag = S.supabaseDiag;
    const esAdmin = !S.sesion?.auth_requerida || S.sesion?.rol === "admin";
    const usuario = S.sesion?.usuario || null;

    return `
    <div class="stack">
    <section aria-labelledby="h-cfg-supabase" class="card">
      <div class="card-h">
        <h2 id="h-cfg-supabase">Persistencia en la nube (Supabase)</h2>
        <span class="badge ${sb.activo ? "b-ok" : "b-revisar"} right">${sb.activo ? "Supabase activo" : "Modo local (respaldo)"}</span>
      </div>
      <div class="card-b stack">
        <div class="sb-status-banner ${sb.activo ? "ok" : "local"}">
          ${sb.activo ? I.ok : I.warn}
          <div style="flex:1;min-width:200px">
            <strong>${sb.activo ? "Conectado a PostgreSQL + Supabase Storage" : "Usando almacenamiento local como respaldo"}</strong>
            <div class="small">${sb.activo
              ? `Gastos, resúmenes, revisión, trazas y acciones aislados por usuario${sb.carpeta_usuario ? ` (carpeta <code>${esc(sb.carpeta_usuario)}</code> en bucket "${esc(sb.bucket || "oficina-automatica")}")` : ` en bucket "${esc(sb.bucket || "oficina-automatica")}"`}.`
              : "Completa tu URL y clave de Supabase aquí abajo (o define SUPABASE_URL y SUPABASE_PUBLISHABLE_KEY en .env / Render / HF Spaces)."}</div>
          </div>
          ${sb.origen === "entorno" ? '<span class="badge b-neutral">Desde variables de entorno</span>' : sb.origen === "ui" ? '<span class="badge b-facturas">Guardado desde interfaz</span>' : ""}
          ${usuario ? `<span class="badge b-ok">${esc(usuario.email || usuario.nombre)}</span>` : ""}
        </div>

        ${esAdmin ? `
        <div class="grid g-2">
          <div class="field">
            <label for="sbUrl">Project URL (Supabase)</label>
            <input class="input mono" id="sbUrl" type="url" placeholder="https://tu-proyecto.supabase.co" value="${esc(sb.url || "")}">
          </div>
          <div class="field">
            <label for="sbKey">Secret Key / Service Role Key (o Publishable)</label>
            <input class="input mono" id="sbKey" type="password" autocomplete="new-password" placeholder="${sb.key_configurada ? `Clave guardada (${esc(sb.key_preview || "***")}) · vacío = conservar` : "sb_secret_..."}">
          </div>
          <div class="field">
            <label for="sbBucket">Bucket de Storage</label>
            <input class="input mono" id="sbBucket" placeholder="oficina-automatica" value="${esc(sb.bucket || "oficina-automatica")}">
          </div>
          <div class="field" style="justify-content:flex-end">
            <label class="check-label" for="sbHabilitado" style="min-height:38px">
              <input id="sbHabilitado" type="checkbox" ${sb.habilitado !== false ? "checked" : ""}> Activar persistencia en Supabase
            </label>
          </div>
        </div>

        <div class="row wrap">
          <button type="button" class="btn primary sm" data-act="guardar-supabase">${I.ok} Guardar y probar conexión</button>
          <button type="button" class="btn sm" data-act="probar-supabase">Probar sin guardar</button>
          <button type="button" class="btn sm" data-act="sincronizar-supabase" ${sb.activo ? "" : "disabled"}>Subir datos locales a Supabase</button>
          <button type="button" class="btn ghost sm" data-act="ver-sql-supabase">Ver SQL de tablas y RLS</button>
        </div>` : `
        <div class="row wrap">
          <span class="small muted">La configuración global de Supabase la administra el servidor. Tus datos y archivos están aislados con tu cuenta (${esc(usuario?.email || S.sesion?.rol || "")}).</span>
          <button type="button" class="btn ghost sm" data-act="ver-sql-supabase">Ver SQL de tablas y RLS</button>
        </div>`}

        ${
          diag
            ? `<div class="stack" style="gap:8px;margin-top:4px">
                <div class="small" role="status" aria-live="polite"><strong>${diag.ok ? "✓" : "⚠"}</strong> ${esc(diag.mensaje || "")}</div>
                <div class="sb-diag-grid">
                  <div class="sb-diag-item"><span>Storage (${esc(diag.bucket || sb.bucket)})</span><span class="badge ${diag.bucket_ok ? "b-ok" : "b-error"}">${diag.bucket_ok ? "OK" : "Error"}</span></div>
                  ${Object.entries(diag.tablas || {}).map(([tbl, st]) => `<div class="sb-diag-item"><span class="mono">${esc(tbl)}</span><span class="badge ${st.ok ? "b-ok" : "b-revisar"}">${st.ok ? "OK" : "Falta"}</span></div>`).join("")}
                </div>
              </div>`
            : ""
        }
      </div>
    </section>

    <section aria-labelledby="h-cfg-tema" class="card">
      <div class="card-h"><h2 id="h-cfg-tema">Apariencia y respaldo rápido</h2><span class="sub">Tema visual · Exportación Excel</span></div>
      <div class="card-b stack">
        <div class="theme-grid" role="group" aria-label="Seleccionar tema visual">
          ${TEMAS.map((t) => `<button type="button" class="theme-opt" data-theme-choice="${t.id}" aria-pressed="${S.temaPref === t.id ? "true" : "false"}">
            <strong>${esc(t.nombre)}</strong>
            <span>${esc(t.desc)}</span>
          </button>`).join("")}
        </div>
        <div class="row wrap">
          <a class="btn sm" href="/api/gastos/descargar" download="gastos.xlsx">${I.down} Descargar respaldo gastos.xlsx</a>
          <span class="small muted">Variables listas para Render / HF Spaces: <code>SUPABASE_URL</code>, <code>SUPABASE_SERVICE_ROLE_KEY</code>, <code>SUPABASE_BUCKET</code>.</span>
        </div>
      </div>
    </section>

    ${
      S.modoAvanzado
        ? `<div class="grid g-main">
      <section aria-labelledby="h-cfg-ia" class="card">
        <div class="card-h"><h2 id="h-cfg-ia">Estado del proveedor de IA</h2><span class="sub">.env · src/servicios/ia.py</span></div>
        <div class="card-b">
          <dl class="kv">
            <dt>Proveedor</dt><dd class="mono">${esc(ia.proveedor)}</dd>
            <dt>Modelo texto</dt><dd class="mono">${esc(ia.modelo_texto)}</dd>
            <dt>Modelo visión</dt><dd class="mono">${esc(ia.modelo_vision)}</dd>
            <dt>Uso actual</dt><dd class="mono">${ia.llamadas_realizadas || 0} / ${ia.max_llamadas || 100} llamadas · $${(ia.gasto_estimado_usd || 0).toFixed(3)} / $${Number(ia.limite_gasto_usd ?? 1).toFixed(2)} USD</dd>
          </dl>
          <div class="row wrap" style="margin-top:12px">
            <button type="button" class="btn sm" data-act="reiniciar-ia">Reiniciar contador IA</button>
          </div>
          <div class="math" style="margin-top:14px;font-size:12px;line-height:1.9">
            <div>$ python main.py</div>
            <div>$ python main.py --orquestar</div>
            <div>$ python main.py --watch</div>
          </div>
        </div>
      </section>
      <section aria-labelledby="h-cfg-despliegue" class="card">
        <div class="card-h"><h2 id="h-cfg-despliegue">Compatibilidad y despliegue</h2><span class="badge b-facturas right">${esc(d?.modo_despliegue || "local")}</span></div>
        <div class="card-b stack" style="gap:12px">
          <dl class="kv">
            <dt>Plataforma</dt><dd class="mono">${esc(d?.sistema_operativo || "?")} · ${esc(d?.arquitectura || "?")}</dd>
            <dt>Python</dt><dd class="mono">${esc(d?.python_version || "?")}</dd>
            <dt>Datos</dt><dd class="mono">${esc(d?.directorio_datos || ia.directorio_datos || "?")}</dd>
            <dt>Permisos</dt><dd>${d?.directorios_escribibles ? '<span class="badge b-ok">Escritura OK</span>' : '<span class="badge b-revisar">Revisar permisos</span>'}</dd>
          </dl>
          <div class="status-pills">
            <span class="badge ${p.supabase_activo ? "b-ok" : "b-neutral"}">Supabase</span>
            <span class="badge ${p.gastos_excel ? "b-ok" : "b-neutral"}">gastos.xlsx</span>
            <span class="badge ${p.webhooks_json ? "b-ok" : "b-neutral"}">webhooks_config.json</span>
            <span class="badge ${p.estado_sistema_json ? "b-ok" : "b-neutral"}">estado_sistema.json</span>
            <span class="badge ${p.archivo_env ? "b-ok" : "b-neutral"}">.env</span>
          </div>
        </div>
      </section>
    </div>

    <section aria-labelledby="h-cfg-dest" class="card">
      <div class="card-h">
        <h2 id="h-cfg-dest">Destinos externos configurados</h2>
        <span class="sub">${destinos.length} personalizado(s) · ${wh.activo ? "Integraciones activas" : "Sin destinos"}</span>
        <div class="right row">
          <button type="button" class="btn primary sm" data-act="nuevo-destino">+ Agregar destino</button>
        </div>
      </div>
      <div class="card-b">
        ${destinos.length ? `<div class="dest-list">${destinos.map((dest) => `
          <div class="dest-card ${dest.activo ? "" : "off"}">
            <div class="row wrap">
              <b>${esc(dest.nombre)}</b>
              <span class="badge b-facturas">${esc(dest.tipo)}</span>
              ${dest.activo ? '<span class="badge b-ok">activo</span>' : '<span class="badge b-neutral">pausado</span>'}
              ${dest.token_configurado ? '<span class="badge b-neutral">token ✓</span>' : ""}
              ${dest.hmac_configurado ? '<span class="badge b-neutral">HMAC ✓</span>' : ""}
              <div class="right row wrap">
                <button type="button" class="btn sm" data-act="probar-destino" data-id="${esc(dest.id)}">Probar</button>
                <button type="button" class="btn sm" data-act="editar-destino" data-id="${esc(dest.id)}">Editar</button>
                <button type="button" class="btn sm danger" data-act="eliminar-destino" data-id="${esc(dest.id)}">Eliminar</button>
              </div>
            </div>
            <div class="mono small muted" style="overflow-wrap:anywhere">${esc(dest.url)}</div>
            <div class="row wrap">${(dest.eventos || []).map((ev) => `<span class="badge b-neutral">${esc(ev)}</span>`).join("")}</div>
          </div>`).join("")}</div>`
        : `<div class="small muted">Aún no agregas destinos personalizados (Slack, Discord, Make, n8n, Google Sheets, Pipedream, Notion). Usa <b>+ Agregar destino</b> o configura las URLs rápidas abajo.</div>`}
        ${renderEditorDestino()}
      </div>
    </section>

    <section aria-labelledby="h-cfg-wh" class="card">
      <div class="card-h"><h2 id="h-cfg-wh">Webhooks rápidos, robustez y privacidad</h2><span class="sub">${wh.activo ? "Activos" : "Sin configurar"}</span></div>
      <div class="card-b">
        <div class="grid g-2">
          <div class="field"><label for="whFacturas">Facturas</label><input class="input" id="whFacturas" type="url" placeholder="https://..." value="${esc(wh.webhook_facturas_url || "")}"></div>
          <div class="field"><label for="whTickets">Tickets</label><input class="input" id="whTickets" type="url" placeholder="https://..." value="${esc(wh.webhook_tickets_url || "")}"></div>
          <div class="field"><label for="whDocumentos">Documentos (resúmenes)</label><input class="input" id="whDocumentos" type="url" placeholder="https://..." value="${esc(wh.webhook_documentos_url || "")}"></div>
          <div class="field"><label for="whRevisar">Revisión</label><input class="input" id="whRevisar" type="url" placeholder="https://..." value="${esc(wh.webhook_revisar_url || "")}"></div>
          <div class="field"><label for="whToken">Token Bearer / X-Webhook-Token</label><input class="input" id="whToken" type="password" autocomplete="new-password" placeholder="${wh.token_configurado ? "Token guardado (déjalo vacío para conservarlo)" : "Opcional"}"></div>
          <div class="field"><label for="whHmac">Secreto HMAC-SHA256 global</label><input class="input" id="whHmac" type="password" autocomplete="new-password" placeholder="${wh.hmac_configurado ? "Secreto guardado (vacío = conservar)" : "Opcional (firma X-Webhook-Signature-256)"}"></div>
        </div>
        <div class="grid g-3" style="margin-top:12px">
          <div class="field"><label for="whMaxMb">Tamaño máximo (MB)</label><input class="input" id="whMaxMb" type="number" min="0" step="0.5" value="${Number(wh.webhook_max_mb ?? 5)}"></div>
          <div class="field"><label for="whTimeout">Timeout (segundos)</label><input class="input" id="whTimeout" type="number" min="1" max="120" value="${Number(wh.webhook_timeout_segundos ?? 20)}"></div>
          <div class="field"><label for="whReintentos">Reintentos automáticos</label><input class="input" id="whReintentos" type="number" min="0" max="10" value="${Number(wh.webhook_reintentos ?? 2)}"></div>
        </div>
        <div class="row wrap" style="margin:14px 0;gap:18px">
          <label class="check-label" for="whIncluir"><input id="whIncluir" type="checkbox" ${wh.webhook_incluir_archivo ? "checked" : ""}> Incluir archivo en base64</label>
          <label class="check-label" for="whReconfirmar"><input id="whReconfirmar" type="checkbox" ${wh.webhook_reconfirmar_ia ? "checked" : ""}> Reconfirmar ticket vs factura con IA</label>
          <label class="check-label" for="whRedactarPii"><input id="whRedactarPii" type="checkbox" ${wh.webhook_redactar_pii ? "checked" : ""}> Redactar PII en payload</label>
          <label class="check-label" for="whRedesPriv"><input id="whRedesPriv" type="checkbox" ${wh.webhook_permitir_redes_privadas ? "checked" : ""}> Permitir redes privadas (localhost/LAN)</label>
        </div>
        <div class="row wrap">
          <button type="button" class="btn primary" data-act="guardar-webhooks">Guardar webhooks</button>
          <button type="button" class="btn" data-act="probar-facturas">Probar Facturas</button>
          <button type="button" class="btn" data-act="probar-tickets">Probar Tickets</button>
          <button type="button" class="btn" data-act="probar-documentos">Probar Documentos</button>
        </div>
      </div>
    </section>

    <section aria-labelledby="h-cfg-wh-hist" class="card">
      <div class="card-h">
        <h2 id="h-cfg-wh-hist">Cola de reintentos e historial de entregas</h2>
        <span class="sub">${hist.total_pendientes || 0} pendiente(s)</span>
        <div class="right row wrap">
          <button type="button" class="btn sm ghost" data-act="refrescar-historial">↻ Refrescar</button>
          ${hist.total_pendientes ? `<button type="button" class="btn primary sm" data-act="reintentar-todos-wh">Reintentar pendientes (${hist.total_pendientes})</button>` : ""}
        </div>
      </div>
      <div class="card-b stack">
        ${(hist.circuitos || []).length ? `<div class="reason err">${I.warn}<span>Circuitos con fallos recientes: ${hist.circuitos.map((c) => `${esc(c.destino_nombre)} (${c.abierto ? `abierto ${c.segundos_restantes}s` : `${c.fallos_consecutivos} fallos`})`).join(" · ")}</span></div>` : ""}
        ${(hist.cola_pendientes || []).length ? `
          <div>
            <div class="small" style="font-weight:600;margin-bottom:8px">Entregas fallidas en cola de reintento:</div>
            <div class="dest-list">${hist.cola_pendientes.map((c) => `
              <div class="dest-card">
                <div class="row wrap">
                  <b>${esc(c.destino_nombre)}</b>
                  <span class="badge b-revisar">${esc(c.tipo)}</span>
                  <span class="small muted">${esc(c.archivo || c.evento)}</span>
                  <span class="small muted">Intentos: ${c.intentos_acumulados}</span>
                  <div class="right row">
                    <button type="button" class="btn sm" data-act="reintentar-uno-wh" data-id="${esc(c.id_entrega)}">Reintentar</button>
                    <button type="button" class="btn sm danger" data-act="descartar-wh" data-id="${esc(c.id_entrega)}">Descartar</button>
                  </div>
                </div>
                <div class="small muted mono">${esc(c.ultimo_error)}</div>
              </div>`).join("")}</div>
          </div>` : ""}
        ${(hist.historial || []).length ? `
          <div class="table-wrap" role="region" aria-label="Historial de entregas webhook" tabindex="0"><table>
            <caption class="sr-only">Entregas recientes a webhooks y destinos externos</caption>
            <thead><tr><th scope="col">Hora UTC</th><th scope="col">Destino</th><th scope="col">Evento</th><th scope="col">Archivo</th><th scope="col">Estado</th><th scope="col">Intentos</th><th scope="col">Latencia</th></tr></thead>
            <tbody>${hist.historial.slice(0, 15).map((h) => `<tr>
              <td class="mono small">${esc(String(h.timestamp_utc || "").slice(11, 19))}</td>
              <td><b>${esc(h.destino_nombre)}</b> <span class="badge b-neutral">${esc(h.destino_tipo)}</span></td>
              <td class="mono small">${esc(h.tipo)}</td>
              <td class="small">${esc(h.archivo || "prueba")}</td>
              <td>${h.exito ? `<span class="badge b-ok">HTTP ${h.status}</span>` : `<span class="badge b-error" title="${esc(h.error)}">error</span>`}</td>
              <td class="mono small">${h.intentos || 1}</td>
              <td class="mono small">${h.duracion_ms ?? 0} ms</td>
            </tr>`).join("")}</tbody>
          </table></div>` : `<div class="small muted">Sin entregas registradas aún.</div>`}
      </div>
    </section>`
        : ""
    }
    </div>`;
  }

  // 10. LOGIN Y OPERACIÓN / SEGURIDAD
  function vLogin() {
    const sb = S.sesion?.supabase_auth || {};
    const modoSb = Boolean(sb.habilitado || S.sesion?.modo === "supabase");
    const esRegistro = S.authModoForm === "signup";
    const googleSvg = '<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.5c-.3 1.5-1.1 2.7-2.4 3.6v3h3.9c2.3-2.1 3.5-5.2 3.5-8.8z"/><path fill="#34A853" d="M12 24c3.2 0 6-1.1 8-2.9l-3.9-3c-1.1.7-2.5 1.2-4.1 1.2-3.1 0-5.8-2.1-6.8-5H1.2v3.1C3.2 21.4 7.3 24 12 24z"/><path fill="#FBBC05" d="M5.2 14.3c-.2-.7-.4-1.5-.4-2.3s.1-1.6.4-2.3V6.6H1.2C.4 8.2 0 10.1 0 12s.4 3.8 1.2 5.4l4-3.1z"/><path fill="#EA4335" d="M12 4.7c1.8 0 3.3.6 4.6 1.8l3.4-3.4C17.9 1.2 15.2 0 12 0 7.3 0 3.2 2.6 1.2 6.6l4 3.1c1-2.9 3.7-5 6.8-5z"/></svg>';

    if (!modoSb) {
      return `
      <section aria-labelledby="h-login" class="card login-card">
        <div class="card-h"><h2 id="h-login">Acceso protegido</h2><span class="sub">Autenticación por token</span></div>
        <div class="card-b stack">
          ${S.authError ? `<div class="auth-alert err" role="alert">${esc(S.authError)}</div>` : ""}
          <p class="small muted">Esta instancia de Oficina Automática requiere un token de acceso (<code>OFICINA_API_TOKEN</code>, operador o lector).</p>
          <div class="field"><label for="loginToken">Token de acceso</label><input class="input" id="loginToken" type="password" autocomplete="current-password" placeholder="Pega tu token aquí"></div>
          <div class="row">
            <button type="button" class="btn primary" data-act="iniciar-sesion">Entrar</button>
          </div>
        </div>
      </section>`;
    }

    return `
    <section aria-labelledby="h-login" class="card login-card">
      <div class="card-h">
        <h2 id="h-login">Inicia sesión en tu oficina</h2>
        <span class="sub">Espacio personal multiusuario</span>
      </div>
      <div class="card-b stack">
        <p class="small muted">Cada cuenta tiene sus propios comprobantes, gastos, resúmenes, trazas y carpetas privadas.</p>

        ${S.authError ? `<div class="auth-alert err" role="alert">${esc(S.authError)}</div>` : ""}
        ${S.authInfo ? `<div class="auth-alert ok" role="status">${esc(S.authInfo)}</div>` : ""}

        <button type="button" class="btn btn-google" data-act="login-google" ${S.authCargando ? "disabled" : ""}>
          ${googleSvg}
          <span>Continuar con Google</span>
        </button>

        <div class="auth-divider">o con tu correo electrónico</div>

        <div class="auth-tabs" role="tablist" aria-label="Modo de acceso por correo">
          <button type="button" class="auth-tab" role="tab" aria-selected="${!esRegistro}" data-act="auth-tab-login">Iniciar sesión</button>
          <button type="button" class="auth-tab" role="tab" aria-selected="${esRegistro}" data-act="auth-tab-signup">Crear cuenta</button>
        </div>

        <form id="loginEmailForm" class="stack" style="gap:12px">
          ${esRegistro ? `<div class="field"><label for="loginNombre">Nombre (opcional)</label><input class="input" id="loginNombre" type="text" autocomplete="name" placeholder="Tu nombre"></div>` : ""}
          <div class="field"><label for="loginEmail">Correo electrónico</label><input class="input" id="loginEmail" type="email" autocomplete="email" required placeholder="tu@correo.com" value="${esc(S.authEmailDraft || "")}"></div>
          <div class="field"><label for="loginPassword">Contraseña</label><input class="input" id="loginPassword" type="password" autocomplete="${esRegistro ? "new-password" : "current-password"}" required minlength="6" placeholder="Mínimo 6 caracteres"></div>
          <button type="submit" class="btn primary" style="width:100%" ${S.authCargando ? "disabled" : ""}>
            ${S.authCargando ? "Conectando…" : (esRegistro ? "Crear cuenta y entrar" : "Entrar con correo")}
          </button>
        </form>

        ${S.sesion?.tokens_fallback ? `
        <details class="small">
          <summary class="muted" style="cursor:pointer">Acceso administrativo con token de API</summary>
          <div class="stack" style="gap:8px;margin-top:10px">
            <div class="field"><label for="loginToken">Token de acceso</label><input class="input" id="loginToken" type="password" autocomplete="current-password" placeholder="Pega tu token aquí"></div>
            <button type="button" class="btn sm" data-act="iniciar-sesion">Entrar con token</button>
          </div>
        </details>` : ""}
      </div>
    </section>`;
  }

  function vOperacion() {
    const ia = S.ia;
    const priv = S.privacidad || {};
    const op = S.metricas?.operacion || {};
    const ap = op.archivos_procesados || { ok: 0, revisar: 0, error: 0 };
    const http = op.http || { peticiones_total: 0, errores_auth: 0, errores_autorizacion: 0 };
    const whStats = op.webhooks || { enviados_ok: 0, errores: 0 };
    const lats = op.latencias_ms || {};
    const provs = Object.values(ia.uso_por_proveedor || {});
    const eventos = S.auditoria || [];
    const esAdmin = !S.sesion?.auth_requerida || S.sesion?.rol === "admin";
    return `
    <div class="stack">
      <section aria-label="KPIs operacionales" class="grid g-4">
        ${kpi("Llamadas IA", `${ia.llamadas_realizadas || 0}/${ia.max_llamadas || 100}`, `${ia.rpm_max ? ia.rpm_max + " RPM máx." : "sin tope RPM"}`, I.play, "ico-accent")}
        ${kpi("Tokens acumulados", `${(ia.tokens_entrada || 0) + (ia.tokens_salida || 0)}`, `${ia.tokens_entrada || 0} ent · ${ia.tokens_salida || 0} sal`, I.book, "ico-doc")}
        ${kpi("Costo IA estimado", `$${(ia.gasto_estimado_usd || 0).toFixed(4)}`, `Límite: $${Number(ia.limite_gasto_usd ?? 1).toFixed(2)} USD`, I.receipt, "ico-ok")}
        ${kpi("HTTP / Auth", `${http.peticiones_total || 0}`, `${http.errores_auth || 0} 401 · ${http.errores_autorizacion || 0} 403`, I.shield, "ico-warn")}
      </section>
      <div class="grid g-main">
        <section aria-labelledby="h-op-priv" class="card">
          <div class="card-h"><h2 id="h-op-priv">Privacidad y protección de datos</h2><span class="sub">src/servicios/privacidad.py</span></div>
          <div class="card-b stack">
            <label class="check-label" for="privSoloLocal"><input id="privSoloLocal" type="checkbox" ${priv.solo_local ? "checked" : ""}> Modo solo-local (bloquea OpenRouter y DashScope)</label>
            <label class="check-label" for="privPiiNube"><input id="privPiiNube" type="checkbox" ${priv.redactar_pii_nube ? "checked" : ""}> Redactar PII (tarjetas, CLABE, CURP, emails, teléfonos) antes de nube</label>
            <label class="check-label" for="privZeroRet"><input id="privZeroRet" type="checkbox" ${priv.openrouter_zero_retention ? "checked" : ""}> Solicitar no-retención de datos en OpenRouter (<code>data_collection: deny</code>)</label>
            <label class="check-label" for="privPiiLocal"><input id="privPiiLocal" type="checkbox" ${priv.redactar_pii_local ? "checked" : ""}> Redactar PII también en Ollama local</label>
            <div class="row wrap">
              <button type="button" class="btn primary sm" data-act="guardar-privacidad" ${esAdmin ? "" : "disabled"}>Guardar política de privacidad</button>
              <button type="button" class="btn sm ghost" data-act="refrescar-operacion">↻ Refrescar métricas</button>
              ${S.sesion?.auth_requerida ? `<button type="button" class="btn sm" data-act="cerrar-sesion">Cerrar sesión (${esc(S.sesion.rol)})</button>` : ""}
            </div>
          </div>
        </section>
        <section aria-labelledby="h-op-lat" class="card">
          <div class="card-h"><h2 id="h-op-lat">Latencias y métricas operacionales</h2><span class="sub">promedio / máx</span></div>
          <div class="card-b">
            <dl class="kv">
              <dt>Archivos (ok/rev/err)</dt><dd class="mono">${ap.ok || 0} / ${ap.revisar || 0} / ${ap.error || 0}</dd>
              <dt>Webhooks (ok/err)</dt><dd class="mono">${whStats.enviados_ok || 0} / ${whStats.errores || 0}</dd>
              <dt>Pipeline ms</dt><dd class="mono">${(lats.pipeline?.avg_ms || 0).toFixed(1)} / ${(lats.pipeline?.max_ms || 0).toFixed(1)}</dd>
              <dt>IA ms</dt><dd class="mono">${(lats.ia?.avg_ms || 0).toFixed(1)} / ${(lats.ia?.max_ms || 0).toFixed(1)}</dd>
              <dt>HTTP ms</dt><dd class="mono">${(lats.http?.avg_ms || 0).toFixed(1)} / ${(lats.http?.max_ms || 0).toFixed(1)}</dd>
            </dl>
            <div class="row" style="margin-top:12px">
              <button type="button" class="btn sm" data-act="reiniciar-uso-ia" ${esAdmin ? "" : "disabled"}>Reiniciar contadores de uso IA</button>
            </div>
          </div>
        </section>
      </div>
      <section aria-labelledby="h-op-prov" class="card">
        <div class="card-h"><h2 id="h-op-prov">Desglose por proveedor y modelo</h2><span class="sub">costos y tokens</span></div>
        <div class="card-b">
          ${provs.length ? `<div class="table-wrap" role="region" aria-label="Uso por proveedor" tabindex="0"><table>
            <caption class="sr-only">Desglose de llamadas, tokens y costo por proveedor IA</caption>
            <thead><tr><th scope="col">Proveedor</th><th scope="col">Modelo</th><th scope="col" class="num">Llamadas</th><th scope="col" class="num">Tokens ent.</th><th scope="col" class="num">Tokens sal.</th><th scope="col" class="num">Costo USD</th></tr></thead>
            <tbody>${provs.map((p) => `<tr><td>${esc(p.proveedor)}</td><td class="mono">${esc(p.modelo)}</td><td class="num mono">${p.llamadas}</td><td class="num mono">${p.tokens_entrada}</td><td class="num mono">${p.tokens_salida}</td><td class="num mono">$${Number(p.costo_usd || 0).toFixed(6)}</td></tr>`).join("")}</tbody>
          </table></div>` : `<div class="small muted">Aún no se registran llamadas a proveedores de IA.</div>`}
        </div>
      </section>
      <section aria-labelledby="h-op-aud" class="card">
        <div class="card-h"><h2 id="h-op-aud">Auditoría de seguridad y operación</h2><span class="sub">salida/auditoria.jsonl</span></div>
        <div class="card-b">
          ${eventos.length ? `<ul class="feed">${eventos.slice(0, 12).map((ev) => `<li><span class="fi ico-accent" aria-hidden="true">${I.shield}</span><div><div class="row wrap"><span class="ft">${esc(ev.evento)}</span><span class="badge b-neutral">${esc(ev.actor || "sistema")}</span><span class="mono small muted">${esc(ev.trace_id || "-")}</span></div><div class="fm mono small">${esc(JSON.stringify(ev.detalle || {}))}</div></div><span class="fw small">${esc((ev.timestamp_utc || "").slice(11, 19))}</span></li>`).join("")}</ul>` : `<div class="small muted">Sin eventos de auditoría registrados o acceso restringido a rol admin.</div>`}
        </div>
      </section>
    </div>`;
  }

  // ── Modal de vista previa y trazabilidad ──────────────────────────────────
  function abrirModal(titulo, htmlCuerpo) {
    const bd = $("#modalBackdrop");
    if (!bd) return;
    bd.innerHTML = `<div class="modal-card" role="dialog" aria-modal="true" aria-label="${esc(titulo)}">
      <div class="modal-h"><strong>${esc(titulo)}</strong><button type="button" class="btn ghost sm right" data-act="cerrar-modal">✕ Cerrar</button></div>
      <div class="modal-b">${htmlCuerpo}</div>
    </div>`;
    bd.classList.remove("hidden");
  }
  function cerrarModal() {
    const bd = $("#modalBackdrop");
    if (!bd) return;
    bd.classList.add("hidden");
    bd.innerHTML = "";
  }

  async function mostrarVistaPreviaArchivo(ubicacion, nombre, extractoFallback = "") {
    if (!ubicacion) {
      abrirModal(nombre, `<div class="doc-preview-real"><pre>${esc(extractoFallback || "Entrada de contexto")}</pre></div>`);
      return;
    }
    try {
      const prev = await api("GET", `/api/archivos/vista-previa?ubicacion=${encodeURIComponent(ubicacion)}&nombre=${encodeURIComponent(nombre)}`);
      S.previewsArchivos[`${ubicacion}:${nombre}`] = prev;
      abrirModal(
        `Vista previa · ${prev.nombre}`,
        `${renderDocPreviewBox(prev)}
         <div class="small muted mono">Ruta: ${esc(prev.ruta)} · Hash: ${esc(String(prev.hash || "").slice(0, 16))}</div>
         ${prev.traza ? renderTrazaBox(prev.traza, true) : ""}`
      );
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ── render principal ──────────────────────────────────────────────────────
  const VISTAS = {
    panel:        { titulo: "Inicio",                   crumb: "Sube, revisa y edita",                fn: vPanel },
    procesar:     { titulo: "Cola técnica y vigilancia", crumb: "entrada/ → pipeline",                 fn: vProcesar },
    gastos:       { titulo: "Gastos",                   crumb: "Facturas y tickets editables",        fn: vGastos },
    resumenes:    { titulo: "Resúmenes",                crumb: "Documentos sintetizados editables",   fn: vResumenes },
    revisar:      { titulo: "Por revisar",              crumb: "Confirmación y corrección manual",    fn: vRevisar },
    acciones:     { titulo: "Acciones y trazas",        crumb: "Previsualizar · aprobar · deshacer",  fn: vAcciones },
    orquestacion: { titulo: "Orquestación multiagente", crumb: "agentes · DAG · persistencia",        fn: vOrquestacion },
    config:       { titulo: "Nube y ajustes",           crumb: "Supabase · tema · respaldos",         fn: vConfig },
    operacion:    { titulo: "Operación y seguridad",    crumb: "observabilidad · privacidad · costos",fn: vOperacion },
  };

  function pintarChat() {
    const shell = $("#workspaceShell");
    const dock = $("#aiDock");
    if (!shell || !dock) return;
    const bloqueado = Boolean(S.sesion?.auth_requerida && !S.sesion?.autenticado);
    const visible = Boolean(S.chatAbierto && !bloqueado);
    shell.classList.toggle("chat-closed", !visible);
    dock.inert = !visible;
    if (!visible) {
      dock.innerHTML = "";
      return;
    }
    const activo = document.activeElement;
    const teniaFocoInput = Boolean(activo && activo.id === "chatInput");
    const selStart = teniaFocoInput ? activo.selectionStart : null;
    const selEnd = teniaFocoInput ? activo.selectionEnd : null;
    dock.innerHTML = renderChatPanel();
    const msgs = $("#chatMessages");
    if (msgs) msgs.scrollTop = msgs.scrollHeight;
    if (teniaFocoInput) {
      const inp = $("#chatInput");
      if (inp && !inp.disabled) {
        inp.focus({ preventScroll: true });
        if (selStart != null && selEnd != null) {
          try { inp.setSelectionRange(selStart, selEnd); } catch {}
        }
      }
    }
  }

  function abrirChatDock({ enfocar = true } = {}) {
    S.chatAbierto = true;
    pintarChat();
    pintarCabecera();
    if (enfocar) {
      requestAnimationFrame(() => $("#chatInput")?.focus());
    }
  }

  function pintar() {
    const bloqueadoAuth = Boolean(S.sesion?.auth_requerida && !S.sesion?.autenticado);
    document.body.dataset.authLocked = bloqueadoAuth ? "true" : "false";
    if (bloqueadoAuth) {
      document.title = "Acceso protegido — Oficina Automática";
      $("#title").textContent = "Acceso protegido";
      $("#crumb").textContent = "Autenticación";
      $("#view").innerHTML = vLogin();
      pintarChat();
      pintarCabecera();
      sincronizarSidebar(false);
      return;
    }
    const v = VISTAS[vistaActual] || VISTAS.panel;
    document.title = `${v.titulo} — Oficina Automática`;
    $("#title").textContent = v.titulo;
    $("#crumb").textContent = v.crumb;
    $$("#nav a").forEach((a) => {
      const activo = a.dataset.view === vistaActual;
      a.classList.toggle("active", activo);
      if (activo) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    $("#view").innerHTML = v.fn();
    pintarChat();
    pintarCabecera();
    pintarContadores();
    sincronizarSidebar(false);
    aplicarTema(S.temaPref, { guardar: false, anunciarCambio: false });
  }

  // ── asistente conversacional ──────────────────────────────────────────────
  async function enviarMensajeChat(textoOpcional = null) {
    if (S.enviandoChat) return;
    const inp = $("#chatInput");
    const texto = (textoOpcional != null ? textoOpcional : (inp ? inp.value : S.chatBorrador)).trim();
    if (!texto) return;

    S.chatBorrador = "";
    if (inp) inp.value = "";
    S.chatMensajes.push({ rol: "usuario", texto });
    S.enviandoChat = true;
    pintar();

    const historial = S.chatMensajes.slice(-8).map((m) => ({ rol: m.rol, texto: m.texto }));
    const ctx = S.contextoChat.tipo !== "ninguno" ? S.contextoChat : null;

    try {
      const res = await api("POST", "/api/asistente/mensaje", {
        mensaje: texto,
        historial,
        contexto_seleccionado: ctx,
      });
      S.chatMensajes.push({
        rol: "asistente",
        texto: res.respuesta || "",
        razonamiento: res.razonamiento || "",
        entradas_usadas: res.entradas_usadas || [],
        traza: res.traza || null,
        acciones_propuestas: res.acciones_propuestas || [],
      });
      if (res.resultado_enfocado && res.resultado_enfocado.vista) {
        const rf = res.resultado_enfocado;
        const mapaVista = { entrada: "procesar", gastos: "gastos", resumenes: "resumenes", revisar: "revisar", acciones: "acciones" };
        if (rf.vista === "gastos" && rf.indice != null && S.gastos[rf.indice]) S.gastoSel = +rf.indice;
        if (rf.vista === "resumenes" && rf.nombre) {
          const ri = S.resumenes.findIndex((r) => r.nombre === rf.nombre);
          if (ri >= 0) S.resumenSel = ri;
        }
        if (mapaVista[rf.vista]) {
          vistaActual = mapaVista[rf.vista];
          if (location.hash.replace("#", "") !== vistaActual) history.replaceState(null, "", `#${vistaActual}`);
        }
      }
      await recargar();
    } catch (err) {
      S.chatMensajes.push({
        rol: "asistente",
        texto: `Error al consultar asistente: ${err.message}`,
        entradas_usadas: [],
        traza: null,
        acciones_propuestas: [],
      });
      toast(err.message, "error");
    } finally {
      S.enviandoChat = false;
      pintar();
    }
  }

  function leerDestinoFormulario() {
    const base = S.destinoEditando || {};
    const incluirSel = $("#destIncluir")?.value || "heredar";
    const eventos = $$(".dest-ev:checked").map((c) => c.value);
    return {
      id: base.id || undefined,
      nombre: ($("#destNombre")?.value || "").trim() || "Destino externo",
      tipo: $("#destTipo")?.value || "webhook",
      url: ($("#destUrl")?.value || "").trim(),
      activo: Boolean($("#destActivo")?.checked),
      eventos: eventos.length ? eventos : ["factura", "ticket", "revisar"],
      token: ($("#destToken")?.value || "").trim(),
      auth_header: ($("#destAuthHeader")?.value || "").trim(),
      secreto_hmac: ($("#destHmac")?.value || "").trim(),
      incluir_archivo: incluirSel === "si" ? true : incluirSel === "no" ? false : null,
    };
  }

  async function alternarVigilancia(nuevoEstado) {
    try {
      const r = await api("POST", "/api/vigilancia", { activo: nuevoEstado, activa: nuevoEstado });
      S.vigilancia = Boolean(r.activo ?? r.activa);
      pintarCabecera();
      const sw = $("#switchVigilancia");
      if (sw) sw.checked = S.vigilancia;
      toast(S.vigilancia ? "Vigilancia en vivo activada." : "Vigilancia desactivada.", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ── eventos click ─────────────────────────────────────────────────────────
  document.addEventListener("click", async (e) => {
    if (e.target.id === "modalBackdrop") { cerrarModal(); return; }

    const themeBtn = e.target.closest("[data-theme-choice]");
    if (themeBtn) {
      aplicarTema(themeBtn.dataset.themeChoice, { guardar: true, anunciarCambio: true });
      return;
    }

    const t = e.target.closest("[data-act],[data-gasto],[data-res],[data-tipo],[data-tab],[data-ejec]");
    if (!t) return;

    if (t.dataset.gasto != null) {
      const idx = t.dataset.gasto;
      const veniaDeTabla = Boolean(document.activeElement?.closest("#gastosBody"));
      S.gastoSel = +idx;
      actualizarTablaGastos();
      if (veniaDeTabla) {
        $(`#gastosBody .cell-btn[data-gasto="${idx}"]`)?.focus();
      }
      return;
    }
    if (t.dataset.res != null) {
      const idx = t.dataset.res;
      S.resumenSel = +idx;
      S.editandoResumen = false;
      sincronizarBorradoresEdicion();
      pintar();
      $(`.docitem[data-res="${idx}"]`)?.focus();
      return;
    }
    if (t.dataset.tipo != null) {
      const tipo = t.dataset.tipo;
      S.filtroGastos.tipo = tipo;
      S.gastoSel = null;
      pintar();
      $(`.seg button[data-tipo="${tipo}"]`)?.focus();
      return;
    }
    if (t.dataset.ejec != null) {
      await seleccionarEjecucion(t.dataset.ejec);
      pintar();
      return;
    }

    const act = t.dataset.act;
    if (act === "cerrar-modal") { cerrarModal(); return; }
    if (act === "ir-acciones") {
      if (!S.modoAvanzado) aplicarModoAvanzado(true, { guardar: false });
      location.hash = "acciones";
      return;
    }
    if (act === "ir-config") { location.hash = "config"; return; }
    if (act === "ir-vista" && t.dataset.target) { location.hash = t.dataset.target; return; }
    if (act === "ir-asistente") { abrirChatDock({ enfocar: true }); return; }
    if (act === "cerrar-chat") {
      S.chatAbierto = false;
      pintarChat();
      pintarCabecera();
      return;
    }
    if (act === "ir-procesar") { location.hash = "procesar"; await espera(80); await ejecutarPipeline(); return; }
    if (act === "ir-previsualizar-entrada") { location.hash = "procesar"; await espera(80); await previsualizarEntrada(); return; }
    if (act === "ir-subir") { location.hash = "procesar"; return; }

    // Supabase (PostgreSQL + Storage)
    if (act === "guardar-supabase" || act === "probar-supabase") {
      try {
        const payload = {
          url: ($("#sbUrl")?.value || "").trim(),
          key: ($("#sbKey")?.value || "").trim(),
          bucket: ($("#sbBucket")?.value || "oficina-automatica").trim() || "oficina-automatica",
          habilitado: Boolean($("#sbHabilitado")?.checked ?? true),
        };
        if (act === "guardar-supabase") {
          const res = await api("POST", "/api/supabase", payload);
          S.supabase = res;
          S.supabaseDiag = res.diagnostico || null;
          toast(res.diagnostico?.ok ? "Supabase conectado y guardado." : (res.diagnostico?.mensaje || "Configuración de Supabase guardada."), res.diagnostico?.ok === false ? "revisar" : "ok");
          await recargar();
        } else {
          const diag = await api("POST", "/api/supabase/probar", payload);
          S.supabaseDiag = diag;
          toast(diag.mensaje || (diag.ok ? "Conexión verificada." : "Revisa los detalles."), diag.ok ? "ok" : "revisar");
          pintar();
        }
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "sincronizar-supabase") {
      try {
        const res = await api("POST", "/api/supabase/sincronizar", {});
        const s = res.sincronizado || {};
        toast(`Sincronizado: ${s.gastos || 0} gastos, ${s.resumenes || 0} resúmenes, ${s.archivos_storage || 0} archivos.`);
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "ver-sql-supabase") {
      try {
        const res = await api("GET", "/api/supabase/schema");
        S.supabaseSql = res.sql || "";
        abrirModal(
          "SQL para crear tablas en Supabase",
          `<div class="small muted">Copia este script y ejecútalo una vez en <b>Supabase → SQL Editor</b>. El bucket de Storage se crea automáticamente al probar la conexión.</div>
           <pre class="sb-sql-pre">${esc(S.supabaseSql)}</pre>
           <div class="row wrap"><button type="button" class="btn primary sm" data-act="copiar-sql-supabase">${I.copy} Copiar SQL</button></div>`
        );
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "copiar-sql-supabase") {
      try { await navigator.clipboard.writeText(S.supabaseSql || ""); toast("SQL copiado al portapapeles."); }
      catch { toast("No se pudo copiar automáticamente.", "revisar"); }
      return;
    }

    // Auth / Operación
    if (act === "login-google") {
      await iniciarGoogleSupabase();
      return;
    }
    if (act === "auth-tab-login") {
      S.authModoForm = "login";
      S.authError = "";
      S.authInfo = "";
      pintar();
      return;
    }
    if (act === "auth-tab-signup") {
      S.authModoForm = "signup";
      S.authError = "";
      S.authInfo = "";
      pintar();
      return;
    }
    if (act === "iniciar-sesion") {
      try {
        const token = $("#loginToken")?.value || "";
        S.sesion = await api("POST", "/api/auth/login", { token });
        S.authError = "";
        S.authInfo = "";
        toast(`Sesión iniciada (${S.sesion.rol}).`);
        await cargarTodo();
        conectarSSE();
        pintar();
      } catch (err) {
        S.authError = err.message;
        toast(err.message, "error");
        pintar();
      }
      return;
    }
    if (act === "cerrar-sesion") {
      try {
        await api("POST", "/api/auth/logout");
        if (sseFuente) {
          try { sseFuente.close(); } catch {}
          sseFuente = null;
        }
        S.sseConectado = false;
        _resetSesionNoAutenticada();
        S.cola = [];
        S.gastos = [];
        S.resumenes = [];
        S.revisar = [];
        S.trazas = [];
        S.acciones = [];
        S.actividad = [];
        S.gastoSel = null;
        S.resumenSel = null;
        S.authError = "";
        S.authInfo = "";
        toast("Sesión cerrada.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "guardar-privacidad") {
      try {
        S.privacidad = await api("POST", "/api/privacidad", {
          solo_local: $("#privSoloLocal").checked,
          redactar_pii_nube: $("#privPiiNube").checked,
          openrouter_zero_retention: $("#privZeroRet").checked,
          redactar_pii_local: $("#privPiiLocal").checked,
        });
        toast("Política de privacidad actualizada.");
        await cargarOperacion();
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "reiniciar-uso-ia") {
      try {
        await api("POST", "/api/ia/reiniciar-uso");
        toast("Contadores de uso de IA reiniciados.");
        await cargarEstado();
        await cargarOperacion();
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "reiniciar-ia") {
      try {
        await api("POST", "/api/estado/reiniciar-ia");
        await recargar();
        toast("Contador de llamadas IA reiniciado.");
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "refrescar-operacion") {
      await cargarEstado();
      await cargarOperacion();
      pintar();
      return;
    }

    // Asistente y vistas previas
    if (act === "subir-desde-chat") { picker.click(); return; }
    if (act === "enviar-chat") { await enviarMensajeChat(); return; }
    if (act === "prompt-rapido") { await enviarMensajeChat(t.dataset.prompt || ""); return; }
    if (act === "ver-entrada") {
      await mostrarVistaPreviaArchivo(t.dataset.ubic || "", t.dataset.nombre || "", t.dataset.extracto || "");
      return;
    }
    if (act === "ver-doc-gasto") {
      const idx = +t.dataset.idx;
      const g = S.gastos[idx];
      if (!g || !g.archivo_origen) { toast("Sin archivo origen asociado.", "revisar"); return; }
      const ubic = (g.categoria || "facturas") === "tickets" ? "tickets" : "facturas";
      await mostrarVistaPreviaArchivo(ubic, g.archivo_origen);
      return;
    }
    if (act === "ver-traza-modal") {
      const traza = S.trazas.find((x) => x.id === t.dataset.tid);
      if (traza) {
        abrirModal(`Trazabilidad · ${traza.archivo}`, `${renderEntradasPills(traza.entradas_usadas)}${renderTrazaBox(traza, true)}`);
      }
      return;
    }
    if (act === "previsualizar-entrada") { await previsualizarEntrada(); return; }
    if (act === "ejecutar") { await ejecutarPipeline(); return; }

    // Acciones / Deshacer
    if (act === "aprobar-accion") {
      const id = t.dataset.id;
      const overrides = S.edicionAccion[id] || null;
      try {
        const res = await api("POST", `/api/acciones/${encodeURIComponent(id)}/aprobar`, overrides ? { datos: overrides } : {});
        toast((res.resultado && res.resultado.mensaje) || "Acción aprobada y aplicada.");
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "rechazar-accion") {
      const id = t.dataset.id;
      try {
        await api("POST", `/api/acciones/${encodeURIComponent(id)}/rechazar`, {});
        toast("Acción descartada.", "revisar");
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "deshacer-accion") {
      const id = t.dataset.id;
      try {
        const res = await api("POST", `/api/acciones/${encodeURIComponent(id)}/deshacer`);
        toast(res.accion.resumen_deshacer || "Acción deshecha.");
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "deshacer-ultima") {
      try {
        const res = await api("POST", "/api/acciones/deshacer-ultima");
        toast(res.accion.resumen_deshacer || "Última acción deshecha.");
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    // Edición de gastos y resúmenes
    if (act === "guardar-gasto" || act === "previsualizar-gasto") {
      const idx = +t.dataset.idx;
      const ed = S.edicionGasto[idx];
      if (!ed) return;
      try {
        const res = await api("PUT", `/api/gastos/${idx}`, {
          ...ed,
          previsualizar: act === "previsualizar-gasto",
        });
        if (res.previsualizado) {
          toast("Previsualización creada en Acciones. Revísala y apruébala.", "revisar");
        } else {
          toast("Gasto actualizado en gastos.xlsx (puedes deshacerlo).");
        }
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "preguntar-ia-gasto") {
      const idx = +t.dataset.idx;
      const g = S.gastos[idx];
      if (g) {
        S.contextoChat = { tipo: "gasto", indice: idx, nombre: g.archivo_origen || g.proveedor };
        S.chatBorrador = `Revisa el gasto #${idx + 1} (${g.proveedor}) y dime si los montos y categoría son correctos.`;
        abrirChatDock({ enfocar: true });
      }
      return;
    }
    if (act === "toggle-editar-resumen") {
      S.editandoResumen = !S.editandoResumen;
      sincronizarBorradoresEdicion();
      pintar();
      return;
    }
    if (act === "guardar-resumen" || act === "previsualizar-resumen") {
      const nombre = t.dataset.nombre;
      const ed = S.edicionResumen[nombre];
      if (!ed) return;
      const body = S.modoMarkdownResumen
        ? { contenido: ed.contenido, previsualizar: act === "previsualizar-resumen" }
        : {
            titulo: ed.titulo,
            lineas: String(ed.lineasText || "").split("\n").map((s) => s.trim()).filter(Boolean),
            preguntas: ed.preguntas,
            previsualizar: act === "previsualizar-resumen",
          };
      try {
        const res = await api("PUT", `/api/resumenes/${encodeURIComponent(nombre)}`, body);
        if (res.previsualizado) {
          toast("Diff previsualizado creado en Acciones.", "revisar");
        } else {
          toast("Resumen guardado (puedes deshacerlo).");
          S.editandoResumen = false;
        }
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "preguntar-ia-resumen") {
      const nombre = t.dataset.nombre;
      S.contextoChat = { tipo: "resumen", nombre, indice: null };
      S.chatBorrador = `Revisa el resumen ${nombre} y propón mejoras claras en las 10 líneas o preguntas.`;
      abrirChatDock({ enfocar: true });
      return;
    }
    if (act === "preguntar-ia-revisar") {
      const nombre = t.dataset.nombre;
      S.contextoChat = { tipo: "revisar", nombre, indice: null };
      S.chatBorrador = `Analiza ${nombre} en revisar/ y propón cómo corregirlo o reclasificarlo.`;
      abrirChatDock({ enfocar: true });
      return;
    }
    if (act === "mover-a-doc") {
      const nombre = t.dataset.nombre;
      try {
        await api("POST", "/api/archivos/reclasificar", {
          nombre,
          ubicacion_actual: "revisar",
          categoria_destino: "documentos",
        });
        toast(`${nombre} movido a procesados/documentos/.`);
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    // Orquestación multiagente
    if (act === "orq-refrescar") {
      try {
        S.agentes = await api("GET", "/api/agentes");
        S.ejecuciones = await api("GET", "/api/orquestacion/ejecuciones");
        if (S.ejecucionSel) await seleccionarEjecucion(S.ejecucionSel);
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "orq-entrada") {
      try {
        const res = await api("POST", "/api/orquestacion/archivos");
        toast(`Orquestados ${res.ejecuciones.length} archivo(s) de entrada/.`);
        await recargar();
        if (res.ejecuciones.length) await seleccionarEjecucion(res.ejecuciones[0].id);
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "orq-crear-plan") {
      const titulo = ($("#orqTitulo")?.value || "").trim() || "Flujo multiagente";
      const objetivo = ($("#orqObjetivo")?.value || "").trim();
      const instruccion = ($("#orqInstruccion")?.value || "").trim() || "Analiza los datos disponibles y resume hallazgos.";
      try {
        const res = await api("POST", "/api/orquestacion/ejecuciones", {
          titulo,
          objetivo,
          tipo: "plan",
          tareas: [
            { id: "analisis", titulo: "Análisis inicial", capacidad_requerida: "analisis", entrada: { instruccion } },
            { id: "auditoria", titulo: "Auditoría y síntesis", capacidad_requerida: "auditoria", depende_de: ["analisis"], entrada: { instruccion: "Audita y sintetiza los resultados previos." } },
          ],
        });
        toast(`Flujo ${res.ejecucion.estado}: ${res.ejecucion.titulo}`, res.ejecucion.estado === "completada" ? "ok" : "revisar");
        await recargar();
        await seleccionarEjecucion(res.ejecucion.id);
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "orq-ejecutar" || act === "orq-reintentar" || act === "orq-cancelar") {
      const id = t.dataset.id;
      const op = act === "orq-ejecutar" ? "ejecutar" : act === "orq-reintentar" ? "reintentar" : "cancelar";
      try {
        const res = await api("POST", `/api/orquestacion/ejecuciones/${encodeURIComponent(id)}/${op}`, {});
        toast(`Ejecución ${res.ejecucion.estado}.`, res.ejecucion.estado === "completada" ? "ok" : "revisar");
        await recargar();
        await seleccionarEjecucion(id);
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "ag-editar") { S.agenteEditId = t.dataset.id; pintar(); return; }
    if (act === "ag-cancelar-edit") { S.agenteEditId = null; pintar(); return; }
    if (act === "ag-restablecer") {
      try {
        S.agentes = await api("POST", "/api/agentes/restablecer");
        S.agenteEditId = null;
        toast("Catálogo de sistema restablecido.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "ag-eliminar") {
      try {
        await api("DELETE", `/api/agentes/${encodeURIComponent(t.dataset.id)}`);
        S.agentes = await api("GET", "/api/agentes");
        if (S.agenteEditId === t.dataset.id) S.agenteEditId = null;
        toast("Agente eliminado.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "ag-guardar") {
      const id = ($("#agId")?.value || "").trim();
      const caps = ($("#agCaps")?.value || "").split(",").map((x) => x.trim()).filter(Boolean);
      const payload = {
        id,
        nombre: ($("#agNombre")?.value || "").trim(),
        rol: ($("#agRol")?.value || "").trim(),
        descripcion: ($("#agDesc")?.value || "").trim(),
        capacidades: caps,
        prioridad: parseInt($("#agPrio")?.value || "20", 10),
        max_reintentos: parseInt($("#agReint")?.value || "2", 10),
        timeout_segundos: parseFloat($("#agTimeout")?.value || "60"),
        politica_fallo: $("#agPolitica")?.value || "delegar",
        prompt_sistema: $("#agPrompt")?.value || "",
      };
      try {
        if (S.agenteEditId) {
          await api("PUT", `/api/agentes/${encodeURIComponent(S.agenteEditId)}`, payload);
          toast("Agente actualizado.");
          S.agenteEditId = null;
        } else {
          await api("POST", "/api/agentes", payload);
          toast("Agente registrado en catálogo.");
        }
        S.agentes = await api("GET", "/api/agentes");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    // Webhooks y destinos externos
    if (act === "guardar-webhooks") {
      try {
        S.webhooks = await api("POST", "/api/webhooks", {
          webhook_facturas_url: $("#whFacturas").value,
          webhook_tickets_url: $("#whTickets").value,
          webhook_documentos_url: $("#whDocumentos").value,
          webhook_revisar_url: $("#whRevisar").value,
          webhook_token: $("#whToken").value,
          webhook_hmac_secreto: $("#whHmac").value,
          webhook_incluir_archivo: $("#whIncluir").checked,
          webhook_reconfirmar_ia: $("#whReconfirmar").checked,
          webhook_redactar_pii: $("#whRedactarPii")?.checked ?? false,
          webhook_permitir_redes_privadas: $("#whRedesPriv")?.checked ?? false,
          webhook_max_mb: Number($("#whMaxMb").value || 0),
          webhook_timeout_segundos: Number($("#whTimeout").value || 20),
          webhook_reintentos: Number($("#whReintentos").value || 0),
        });
        S.despliegue = await api("GET", "/api/despliegue").catch(() => S.despliegue);
        toast("Configuración de webhooks guardada.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "nuevo-destino") {
      S.destinoEditando = {
        _nuevo: true,
        nombre: "",
        tipo: "webhook",
        url: "",
        activo: true,
        eventos: ["factura", "ticket", "revisar"],
        auth_header: "",
        incluir_archivo: null,
      };
      pintar();
      return;
    }
    if (act === "editar-destino") {
      const orig = (S.webhooks.destinos || []).find((d) => d.id === t.dataset.id);
      if (orig) {
        S.destinoEditando = { ...orig, _nuevo: false };
        pintar();
      }
      return;
    }
    if (act === "cancelar-destino") { S.destinoEditando = null; pintar(); return; }
    if (act === "guardar-destino") {
      try {
        const nuevo = leerDestinoFormulario();
        const actuales = [...(S.webhooks.destinos || [])];
        const idx = actuales.findIndex((d) => d.id === nuevo.id);
        if (idx >= 0) actuales[idx] = nuevo;
        else actuales.push(nuevo);
        S.webhooks = await api("POST", "/api/webhooks", { destinos: actuales });
        S.destinoEditando = null;
        toast("Destino externo guardado.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "eliminar-destino") {
      try {
        const restantes = (S.webhooks.destinos || []).filter((d) => d.id !== t.dataset.id);
        S.webhooks = await api("POST", "/api/webhooks", { destinos: restantes });
        if (S.destinoEditando?.id === t.dataset.id) S.destinoEditando = null;
        toast("Destino externo eliminado.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "probar-destino") {
      try {
        const d = (S.webhooks.destinos || []).find((x) => x.id === t.dataset.id);
        const tipo = d?.eventos?.[0] || "factura";
        const r = await api("POST", "/api/webhooks/probar", { tipo, destino_id: t.dataset.id });
        toast(`Prueba '${r.destino_nombre || tipo}' correcta (HTTP ${r.status} · ${r.duracion_ms || 0} ms).`);
        await cargarWebhooksYHistorial();
        pintar();
      } catch (err) { toast(err.message, "error"); await cargarWebhooksYHistorial(); pintar(); }
      return;
    }
    if (act === "probar-destino-form") {
      try {
        const dest = leerDestinoFormulario();
        const tipo = dest.eventos?.[0] || "factura";
        const r = await api("POST", "/api/webhooks/probar", { tipo, destino: dest });
        toast(`Prueba '${dest.nombre}' correcta (HTTP ${r.status}).`);
        await cargarWebhooksYHistorial();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "probar-facturas" || act === "probar-tickets" || act === "probar-documentos") {
      const tipo = act === "probar-facturas" ? "factura" : act === "probar-tickets" ? "ticket" : "documento";
      try {
        const r = await api("POST", "/api/webhooks/probar", { tipo });
        toast(`Prueba ${tipo} correcta (HTTP ${r.status}).`);
        await cargarWebhooksYHistorial();
        if (vistaActual === "config") pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "refrescar-historial") {
      await cargarWebhooksYHistorial();
      pintar();
      return;
    }
    if (act === "reintentar-todos-wh" || act === "reintentar-uno-wh") {
      try {
        const body = act === "reintentar-uno-wh" ? { id_entrega: t.dataset.id } : {};
        const r = await api("POST", "/api/webhooks/reintentar", body);
        toast(`Reintento: ${r.exitosos} enviado(s), ${r.fallidos} fallido(s).`, r.fallidos ? "revisar" : "ok");
        await cargarWebhooksYHistorial();
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "descartar-wh") {
      try {
        await api("DELETE", `/api/webhooks/cola/${encodeURIComponent(t.dataset.id)}`);
        toast("Entrega pendiente descartada.");
        await cargarWebhooksYHistorial();
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    // Cola, Revisar y Resúmenes
    if (act === "refrescar") {
      S.cola = (await api("GET", "/api/entrada").catch(() => [])).map((f) => ({ ...f, estado: "pendiente", pasos: pasosVacios() }));
      pintar();
      return;
    }
    if (act === "refrescar-revisar") {
      S.revisar = await api("GET", "/api/revisar").catch(() => []);
      sincronizarBorradoresEdicion();
      pintar();
      return;
    }
    if (act === "reprocesar-todos") {
      if (S.procesando) return;
      S.procesando = true;
      pintar();
      try {
        const res = await api("POST", "/api/revisar/reprocesar-todos");
        res.resultados.forEach((r) => {
          actividad(r.estado === "ok" ? "ok" : "revisar", r.archivo, r.mensaje, r.categoria, r.traza_id);
          if (r.estado === "ok" && r.factura) {
            const f = r.factura;
            toast(`✓ ${r.archivo} → ${f.proveedor} · ${f.fecha} · $${f.total}`, "ok");
          } else if (r.estado === "ok") {
            toast(`✓ ${r.archivo} → ${r.mensaje}`, "ok");
          } else {
            toast(`${r.archivo} → ${r.estado}: ${r.mensaje}`, "revisar");
          }
        });
        await recargar();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        S.procesando = false;
        pintar();
      }
      return;
    }
    if (act === "copiar-md") {
      const r = S.resumenes[S.resumenSel];
      try { await navigator.clipboard.writeText(r?.contenido || ""); toast("Copiado al portapapeles."); }
      catch { toast("No se pudo copiar.", "revisar"); }
      return;
    }
    if (act === "registrar-rev" || act === "previsualizar-rev") {
      const nombre = t.dataset.nombre;
      const corr = S.correcciones[nombre];
      try {
        const res = await api("POST", `/api/revisar/${encodeURIComponent(nombre)}/registrar`, {
          ...corr,
          previsualizar: act === "previsualizar-rev",
        });
        if (res.previsualizado) {
          toast("Aprobación previsualizada en Acciones.", "revisar");
        } else {
          toast(res.mensaje || "Registrada.");
        }
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "reintentar-rev") {
      const nombre = t.dataset.nombre;
      try {
        const res = await api("POST", `/api/revisar/${encodeURIComponent(nombre)}/reenviar`);
        const tipo = res.estado === "ok" ? "ok" : "revisar";
        actividad(tipo, res.archivo, res.mensaje, res.categoria, res.traza_id);
        if (res.estado === "ok" && res.factura) {
          const f = res.factura;
          toast(`✓ ${res.archivo} → ${f.proveedor} · ${f.fecha} · $${f.total}`, "ok");
        } else if (res.estado === "ok" && res.ruta_salida) {
          toast(`✓ ${res.archivo} → Resumen generado`, "ok");
        } else {
          toast(`${res.archivo} → ${res.estado}: ${res.mensaje}`, tipo);
        }
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
  });

  // ── eventos change e input ────────────────────────────────────────────────
  document.addEventListener("change", async (e) => {
    const t = e.target;
    if (t.dataset && t.dataset.act === "vigilancia") {
      await alternarVigilancia(t.checked);
      return;
    }
    if (t.dataset && t.dataset.act === "ag-toggle") {
      try {
        await api("PUT", `/api/agentes/${encodeURIComponent(t.dataset.id)}`, { habilitado: t.checked });
        S.agentes = await api("GET", "/api/agentes");
        toast(`Agente ${t.dataset.id} ${t.checked ? "habilitado" : "deshabilitado"}.`);
        pintar();
      } catch (err) {
        toast(err.message, "error");
        t.checked = !t.checked;
      }
      return;
    }
    if (t.id === "chatContextSel") {
      const [tipo, rest] = t.value.split(":");
      S.contextoChat = {
        tipo,
        indice: tipo === "gasto" ? +rest : null,
        nombre: tipo === "gasto" ? "" : rest || "",
      };
      if (["gasto", "resumen", "revisar", "entrada"].includes(tipo)) {
        const mapa = { gasto: "gastos", resumen: "resumenes", revisar: "revisar", entrada: "procesar" };
        if (tipo === "gasto") S.gastoSel = +rest;
        if (tipo === "resumen") S.resumenSel = Math.max(0, S.resumenes.findIndex((r) => r.nombre === rest));
        sincronizarBorradoresEdicion();
        vistaActual = mapa[tipo];
        if (location.hash.replace("#", "") !== vistaActual) history.replaceState(null, "", `#${vistaActual}`);
        pintar();
      }
      return;
    }
    if (t.id === "selGastoEditable") { S.gastoSel = +t.value; sincronizarBorradoresEdicion(); pintar(); return; }
    if (t.id === "selResumenEditable") { S.resumenSel = +t.value; sincronizarBorradoresEdicion(); pintar(); return; }
    if (t.id === "chkRawMd") { S.modoMarkdownResumen = t.checked; pintar(); return; }
  });

  document.addEventListener("input", (e) => {
    const t = e.target;
    if (t.id === "chatInput") { S.chatBorrador = t.value; return; }
    if (t.id === "qGastos") {
      S.filtroGastos.q = t.value;
      S.gastoSel = null;
      actualizarTablaGastos();
      return;
    }

    const fix = t.closest("[data-fix]");
    if (fix) {
      const nombre = fix.dataset.fix;
      const c = S.correcciones[nombre] || {};
      const k = t.dataset.k;
      c[k] = ["subtotal", "impuestos", "total"].includes(k) ? (parseFloat(t.value) || 0) : t.value;
      S.correcciones[nombre] = c;

      const est = estadoCorreccion(c);
      $$(`[data-act="registrar-rev"][data-nombre="${nombre}"],[data-act="previsualizar-rev"][data-nombre="${nombre}"]`).forEach((b) => { b.disabled = !est.ok; });

      const statusEl = $$('[data-fix-status]').find((el) => el.dataset.fixStatus === nombre);
      if (statusEl) {
        statusEl.textContent = est.texto;
        statusEl.className = `fix-status ${est.ok ? "ok" : "warn"}`;
      }

      const fFecha = fix.querySelector('[data-k="fecha"]');
      const fProv = fix.querySelector('[data-k="proveedor"]');
      const fSub = fix.querySelector('[data-k="subtotal"]');
      const fImp = fix.querySelector('[data-k="impuestos"]');
      const fTot = fix.querySelector('[data-k="total"]');
      if (fFecha) fFecha.setAttribute("aria-invalid", String(est.faltaFecha));
      if (fProv) fProv.setAttribute("aria-invalid", String(est.faltaProv));
      [fSub, fImp, fTot].forEach((el) => el && el.setAttribute("aria-invalid", String(!est.cuadraOk)));
      return;
    }

    const eg = t.closest("[data-edit-gasto]");
    if (eg) {
      const idx = +eg.dataset.editGasto;
      const ed = S.edicionGasto[idx] || {};
      const k = t.dataset.k;
      ed[k] = ["subtotal", "impuestos", "total"].includes(k) ? (parseFloat(t.value) || 0) : t.value;
      S.edicionGasto[idx] = ed;
      const ok = cuadra(ed) && ed.proveedor && ed.fecha;
      const badge = $("#cuadreGastoBadge");
      if (badge) badge.innerHTML = ok ? '<span class="badge b-ok">✓ Cuadra (±$0.01)</span>' : '<span class="badge b-error">✗ No cuadra o falta campo</span>';
      $$(`[data-act="guardar-gasto"][data-idx="${idx}"],[data-act="previsualizar-gasto"][data-idx="${idx}"]`).forEach((b) => { b.disabled = !ok; });
      return;
    }

    const er = t.closest("[data-edit-res]");
    if (er) {
      const nombre = er.dataset.editRes;
      const ed = S.edicionResumen[nombre] || {};
      if (t.dataset.rk) {
        ed[t.dataset.rk] = t.value;
      } else if (t.dataset.qi != null && t.dataset.qk) {
        const qi = +t.dataset.qi;
        if (ed.preguntas && ed.preguntas[qi]) ed.preguntas[qi][t.dataset.qk] = t.value;
      }
      S.edicionResumen[nombre] = ed;
      return;
    }

    const ea = t.closest("[data-act-edit]");
    if (ea) {
      const id = ea.dataset.actEdit;
      const ed = S.edicionAccion[id] || {};
      const k = t.dataset.k;
      ed[k] = ["subtotal", "impuestos", "total"].includes(k) ? (parseFloat(t.value) || 0) : t.value;
      S.edicionAccion[id] = ed;
    }
  });

  // ── subida de archivos ────────────────────────────────────────────────────
  const picker = $("#filePicker");
  document.addEventListener("click", (e) => { if (e.target.closest("#drop")) picker.click(); });
  picker.addEventListener("change", () => { if (picker.files.length) subirArchivos(Array.from(picker.files)); picker.value = ""; });
  document.addEventListener("dragover", (e) => { const d = e.target.closest("#drop"); if (d) { e.preventDefault(); d.classList.add("over"); } });
  document.addEventListener("dragleave", (e) => { const d = e.target.closest("#drop"); if (d) d.classList.remove("over"); });
  document.addEventListener("drop", (e) => {
    const d = e.target.closest("#drop");
    if (!d) return;
    e.preventDefault(); d.classList.remove("over");
    const fs = Array.from(e.dataTransfer.files || []);
    if (fs.length) subirArchivos(fs);
  });

  async function subirArchivos(archivos) {
    const fd = new FormData();
    archivos.forEach((f) => fd.append("archivos", f));
    try {
      const res = await api("POST", "/api/entrada/subir", fd);
      toast(`${res.guardados.length} archivo(s) guardados en entrada/.`);
      if (res.errores.length) res.errores.forEach((e) => toast(e, "error"));
      await recargar();
    } catch (err) { toast(err.message, "error"); }
  }

  // ── pipeline y previsualización ───────────────────────────────────────────
  async function previsualizarEntrada() {
    if (S.procesando) return;
    S.procesando = true;
    pintar();
    try {
      const res = await api("POST", "/api/entrada/previsualizar", {});
      toast(`${res.propuestas.length} archivo(s) previsualizados. Revisa y aprueba.`, "revisar");
      await recargar();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      S.procesando = false;
      pintar();
    }
  }

  async function ejecutarPipeline() {
    if (S.procesando) return;
    S.procesando = true;
    S.cola.forEach((f) => {
      if (f.estado === "pendiente") {
        f.estado = "procesando";
        f.pasos = pasosVacios();
      }
    });
    pintar();

    if (S.sseConectado) {
      try {
        const res = await api("POST", "/api/procesar/iniciar");
        if (!res.iniciado && !res.ya_en_progreso) {
          S.procesando = false;
          toast(res.mensaje || "No hay archivos pendientes.", "revisar");
          pintar();
        }
        return;
      } catch {}
    }

    try {
      const res = await api("POST", "/api/procesar");
      res.resultados.forEach((r) => {
        const item = S.cola.find((f) => f.nombre === r.archivo);
        if (item) {
          item.estado = r.estado;
          item.mensaje = r.mensaje;
          item.enrutamiento = r.enrutamiento;
          item.traza = r.traza;
          item.accion_id = r.accion_id;
        }
        actividad(r.estado === "ok" ? "ok" : "revisar", r.archivo, r.mensaje, r.categoria, r.traza_id);
      });
      toast(`${res.resultados.length} archivo(s) procesados.`, res.resultados.some((r) => r.estado !== "ok") ? "revisar" : "ok");
      await recargar();
    } catch (err) {
      toast(err.message, "error");
      S.cola.forEach((f) => { if (f.estado === "procesando") f.estado = "error"; });
    } finally {
      S.procesando = false;
      pintar();
    }
  }

  // ── sidebar móvil accesible ───────────────────────────────────────────────
  const sidebar = $("#sidebar");
  const menuBtn = $("#menuBtn");
  const closeMenuBtn = $("#closeMenuBtn");
  const backdrop = $("#sidebarBackdrop");

  function sincronizarSidebar(abierto, { restaurarFoco = false } = {}) {
    if (!sidebar || !menuBtn) return;
    if (document.body.dataset.authLocked === "true") {
      sidebar.classList.remove("open");
      sidebar.inert = true;
      sidebar.setAttribute("aria-hidden", "true");
      if (backdrop) {
        backdrop.hidden = true;
        backdrop.classList.remove("open");
      }
      document.body.classList.remove("menu-open");
      menuBtn.hidden = true;
      menuBtn.setAttribute("aria-expanded", "false");
      return;
    }
    menuBtn.hidden = false;
    if (!mqMobile.matches) {
      sidebar.classList.remove("open");
      sidebar.inert = false;
      sidebar.removeAttribute("aria-hidden");
      if (backdrop) {
        backdrop.hidden = true;
        backdrop.classList.remove("open");
      }
      document.body.classList.remove("menu-open");
      menuBtn.setAttribute("aria-expanded", "false");
      return;
    }
    sidebar.classList.toggle("open", abierto);
    sidebar.inert = !abierto;
    sidebar.setAttribute("aria-hidden", String(!abierto));
    if (backdrop) {
      backdrop.hidden = !abierto;
      backdrop.classList.toggle("open", abierto);
    }
    document.body.classList.toggle("menu-open", abierto);
    menuBtn.setAttribute("aria-expanded", String(abierto));
    if (abierto) {
      requestAnimationFrame(() => (closeMenuBtn || $("#nav a"))?.focus());
    } else if (restaurarFoco) {
      menuBtn.focus();
    }
  }

  menuBtn?.addEventListener("click", () => {
    const abierto = !sidebar.classList.contains("open");
    sincronizarSidebar(abierto, { restaurarFoco: !abierto });
  });
  closeMenuBtn?.addEventListener("click", () => sincronizarSidebar(false, { restaurarFoco: true }));
  backdrop?.addEventListener("click", () => sincronizarSidebar(false, { restaurarFoco: true }));
  $("#nav")?.addEventListener("click", () => {
    if (mqMobile.matches) sincronizarSidebar(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.id === "chatInput" && e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      enviarMensajeChat();
      return;
    }
    if (e.key === "Escape") {
      const bd = $("#modalBackdrop");
      if (bd && !bd.classList.contains("hidden")) {
        e.preventDefault();
        cerrarModal();
        return;
      }
      if (mqMobile.matches && sidebar?.classList.contains("open")) {
        e.preventDefault();
        sincronizarSidebar(false, { restaurarFoco: true });
        return;
      }
      if (window.matchMedia("(max-width: 1180px)").matches && S.chatAbierto) {
        e.preventDefault();
        S.chatAbierto = false;
        pintarChat();
        pintarCabecera();
        $("#chatToggleBtn")?.focus();
      }
    }
  });
  mqMobile.addEventListener("change", () => sincronizarSidebar(false));
  sincronizarSidebar(false);

  // ── controles de barra superior ───────────────────────────────────────────
  $("#chatToggleBtn")?.addEventListener("click", () => {
    S.chatAbierto = !S.chatAbierto;
    pintarChat();
    pintarCabecera();
    if (S.chatAbierto) requestAnimationFrame(() => $("#chatInput")?.focus());
  });
  $("#advModeBtn")?.addEventListener("click", () => {
    aplicarModoAvanzado(!S.modoAvanzado, { guardar: true, anunciarCambio: true });
    pintar();
  });
  $("#watchChip")?.addEventListener("click", () => alternarVigilancia(!S.vigilancia));
  $("#themeSelect")?.addEventListener("change", (e) => {
    aplicarTema(e.target.value, { guardar: true, anunciarCambio: true });
  });
  [mqDark, mqContrast].forEach((mq) => {
    mq.addEventListener("change", () => {
      if (S.temaPref === "system") aplicarTema("system", { guardar: false, anunciarCambio: false });
    });
  });

  document.addEventListener("submit", async (e) => {
    if (e.target?.id !== "loginEmailForm") return;
    e.preventDefault();
    if (S.authCargando) return;
    const email = ($("#loginEmail")?.value || "").trim();
    const password = $("#loginPassword")?.value || "";
    const nombre = ($("#loginNombre")?.value || "").trim();
    const esRegistro = S.authModoForm === "signup";
    S.authEmailDraft = email;
    S.authCargando = true;
    S.authError = "";
    S.authInfo = "";
    pintar();
    try {
      if (esRegistro) {
        const res = await api("POST", "/api/auth/registro", { email, password, nombre });
        if (res.confirmacion_requerida) {
          S.authInfo = res.mensaje || "Cuenta creada. Revisa tu correo para confirmarla.";
          S.authModoForm = "login";
        } else {
          S.sesion = res;
          toast("Cuenta creada y sesión iniciada.");
          await cargarTodo();
          conectarSSE();
        }
      } else {
        S.sesion = await api("POST", "/api/auth/login", { email, password });
        toast(`Sesión iniciada (${S.sesion.usuario?.email || S.sesion.rol}).`);
        await cargarTodo();
        conectarSSE();
      }
    } catch (err) {
      S.authError = err.message || "No se pudo autenticar.";
      toast(S.authError, "error");
    } finally {
      S.authCargando = false;
      pintar();
    }
  });

  // ── skip link ─────────────────────────────────────────────────────────────
  $(".skip-link")?.addEventListener("click", (e) => {
    e.preventDefault();
    const main = $("#view");
    if (main) {
      main.focus();
      main.scrollIntoView({ block: "start" });
    }
  });

  // ── routing ───────────────────────────────────────────────────────────────
  function ruta(desdeCambio = false) {
    const v = location.hash.replace("#", "");
    if (v === "view") return;
    const estabaEnContenido = Boolean(document.activeElement?.closest("#view"));
    if (v === "asistente") {
      vistaActual = "panel";
      S.chatAbierto = true;
    } else {
      if (VISTAS_AVANZADAS.has(v) && !S.modoAvanzado) {
        aplicarModoAvanzado(true, { guardar: false });
      }
      vistaActual = VISTAS[v] ? v : "panel";
    }
    pintar();
    window.scrollTo(0, 0);
    if (desdeCambio) {
      anunciar(`Vista actual: ${VISTAS[vistaActual].titulo}`);
      if (estabaEnContenido || document.activeElement === document.body) {
        $("#view")?.focus({ preventScroll: true });
      }
    }
  }
  window.addEventListener("hashchange", () => ruta(true));

  // ── arranque ──────────────────────────────────────────────────────────────
  aplicarTema(cargarPreferenciaTema(), { guardar: false, anunciarCambio: false });
  aplicarModoAvanzado(cargarModoAvanzado(), { guardar: false, anunciarCambio: false });
  cargarTodo().then(() => {
    ruta(false);
    conectarSSE();
  });
})();
