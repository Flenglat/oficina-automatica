/* Oficina Automática — app de escritorio.
 * Conecta el diseño del prototipo con el backend Python (FastAPI en /api/).
 */
(() => {
  "use strict";

  const API = "";           // mismo origen, servidor FastAPI
  const S = {
    ia: { proveedor: "?", modelo_texto: "?", modelo_vision: "?", limite_gasto_usd: 1, max_llamadas: 100, llamadas_realizadas: 0, gasto_estimado_usd: 0 },
    webhooks: { token_configurado: false, activo: false, webhook_facturas_url: "", webhook_tickets_url: "", webhook_revisar_url: "", webhook_incluir_archivo: true, webhook_max_mb: 5, webhook_reconfirmar_ia: false },
    cola: [],               // archivos en entrada/ (nombre, tam, estado local)
    gastos: [],
    resumenes: [],
    revisar: [],
    actividad: [],
    gastoSel: null,
    resumenSel: null,
    filtroGastos: { q: "", tipo: "todos" },
    vigilancia: false,
    procesando: false,
    correcciones: {},
    vistas: {},
  };
  let vistaActual = "panel";

  // ── utilidades ────────────────────────────────────────────────────────────
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const mxn = new Intl.NumberFormat("es-MX", { style: "currency", currency: "MXN" });
  const num = new Intl.NumberFormat("es-MX", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dinero = (n) => mxn.format(n || 0);
  const r2 = (n) => Math.round(n * 100) / 100;
  const espera = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const tamano = (b) => (b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : b > 1e3 ? Math.round(b / 1e3) + " KB" : b + " B");
  const ext = (n) => (n.includes(".") ? n.split(".").pop().toLowerCase() : "");
  const cuadra = (f) => Math.abs(r2(+f.subtotal + +f.impuestos) - r2(+f.total)) <= 0.01 + 1e-9;
  const tipoIcono = (n) => {
    const e = ext(n);
    if (e === "pdf") return ["pdf", "PDF"];
    if (["png", "jpg", "jpeg", "webp", "bmp", "tiff"].includes(e)) return ["img", e.toUpperCase().slice(0, 4)];
    if (["txt", "md", "csv"].includes(e)) return ["txt", e.toUpperCase()];
    return ["otro", (e || "?").toUpperCase().slice(0, 4)];
  };

  // ── API ───────────────────────────────────────────────────────────────────
  async function api(metodo, ruta, cuerpo = null) {
    const opts = { method: metodo, headers: {} };
    if (cuerpo && !(cuerpo instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(cuerpo);
    } else if (cuerpo instanceof FormData) {
      opts.body = cuerpo;
    }
    const r = await fetch(API + ruta, opts);
    if (!r.ok) {
      const err = await r.json().catch(() => ({ detail: r.statusText }));
      throw new Error(err.detail || r.statusText);
    }
    return r.json();
  }

  // ── toast ─────────────────────────────────────────────────────────────────
  const I = {
    ok: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 5 5L20 7"/></svg>',
    warn: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>',
    err: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="m15 9-6 6M9 9l6 6"/></svg>',
    up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5M12 3v12"/></svg>',
    play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5z"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5M12 15V3"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>',
    arrow: '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
    chev: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="m6 9 6 6 6-6"/></svg>',
    inbox: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>',
    receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2z"/><path d="M9 8h6M9 12h6"/></svg>',
    book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 4h6a4 4 0 0 1 4 4v13a3 3 0 0 0-3-3H2z"/><path d="M22 4h-6a4 4 0 0 0-4 4v13a3 3 0 0 1 3-3h7z"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3M11 8v3M11 14h.01"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>',
  };

  function toast(texto, tipo = "ok") {
    const t = document.createElement("div");
    t.className = "toast";
    const color = tipo === "ok" ? "#7ee2b0" : tipo === "revisar" ? "#f6c766" : tipo === "error" ? "#ff9b9b" : "#a9bcff";
    t.innerHTML = `<span style="color:${color}">${I[tipo === "revisar" ? "warn" : tipo === "error" ? "err" : "ok"]}</span><span>${texto}</span>`;
    $("#toasts").appendChild(t);
    setTimeout(() => t.remove(), 3800);
  }

  function actividad(tipo, titulo, mensaje, cat) {
    S.actividad.unshift({ tipo, titulo, mensaje, cat, cuando: "ahora" });
    S.actividad = S.actividad.slice(0, 12);
  }

  const badgeEstado = (e) => `<span class="badge b-${e}">${esc(e)}</span>`;
  const badgeCat = (c) => (c ? `<span class="badge b-${c === "revisar" ? "revisar" : c}">${esc(c)}</span>` : "");

  // ── carga de datos desde API ───────────────────────────────────────────────
  async function cargarEstado() {
    try {
      const d = await api("GET", "/api/estado");
      Object.assign(S.ia, d);
    } catch { /* sin conexión aún */ }
  }

  async function cargarTodo() {
    await cargarEstado();
    try { S.cola = (await api("GET", "/api/entrada")).map((f) => ({ ...f, estado: "pendiente" })); } catch {}
    try { S.gastos = await api("GET", "/api/gastos"); } catch {}
    try { S.resumenes = await api("GET", "/api/resumenes"); } catch {}
    try { S.revisar = await api("GET", "/api/revisar"); } catch {}
    try { S.webhooks = await api("GET", "/api/webhooks"); } catch {}
    if (S.gastos.length && S.gastoSel === null) S.gastoSel = 0;
    if (S.resumenes.length && S.resumenSel === null) S.resumenSel = 0;
  }

  // ── cabecera y contadores ────────────────────────────────────────────────
  function pintarCabecera() {
    const ia = S.ia;
    const prov = ia.proveedor || "?";
    const modelo = ia.modelo_texto || "?";
    $("#iaChipText").textContent = `${prov} · ${modelo}`;
    const pct = Math.min(100, ((ia.llamadas_realizadas || 0) / (ia.max_llamadas || 1)) * 100);
    $("#meterFill").style.width = pct + "%";
    $("#meterFill").style.background = pct > 85 ? "var(--err)" : pct > 60 ? "var(--warn)" : "var(--accent)";
    $("#meterText").textContent = `${ia.llamadas_realizadas || 0}/${ia.max_llamadas || 100}`;
    $("#watchDot").className = "dot" + (S.vigilancia ? "" : " warn");
    $("#watchText").textContent = S.vigilancia ? "Vigilando entrada/" : "Vigilancia apagada";
  }

  function pintarContadores() {
    const c = {
      entrada: S.cola.filter((f) => f.estado === "pendiente").length,
      gastos: S.gastos.length,
      resumenes: S.resumenes.length,
      revisar: S.revisar.length,
    };
    $$("[data-count]").forEach((el) => {
      const v = c[el.dataset.count] ?? 0;
      el.textContent = v;
      el.classList.toggle("hidden", el.dataset.count === "revisar" && v === 0);
    });
  }

  // ── KPI y barra ───────────────────────────────────────────────────────────
  const kpi = (lbl, val, foot, ico, bg, fg) =>
    `<div class="card kpi"><span class="ico" style="background:${bg};color:${fg}">${ico}</span><div class="lbl">${lbl}</div><div class="val">${val}</div><div class="foot">${foot}</div></div>`;
  const barra = (lbl, v, max, txt) => {
    const pct = Math.min(100, (v / (max || 1)) * 100);
    return `<div><div class="row small"><span class="muted">${lbl}</span><span class="right mono">${txt}</span></div><div class="meter-bar" style="width:100%;height:8px;margin-top:6px"><span style="width:${pct}%;background:${pct > 85 ? "var(--err)" : pct > 60 ? "var(--warn)" : "var(--accent)"}"></span></div></div>`;
  };

  // ── VISTAS ────────────────────────────────────────────────────────────────

  // Panel
  function vPanel() {
    const totalGasto = S.gastos.reduce((a, g) => a + (+g.total || 0), 0);
    const pend = S.cola.filter((f) => f.estado === "pendiente").length;
    const ia = S.ia;
    const wh = S.webhooks;
    const decisionReciente = [...S.cola].reverse().find((f) => f.enrutamiento)?.enrutamiento;
    return `
    <div class="grid g-4">
      ${kpi("En entrada/", pend, pend ? "listos para procesar" : "bandeja vacía", I.inbox, "var(--accent-soft)", "var(--accent)")}
      ${kpi("Gasto registrado", dinero(totalGasto), `${S.gastos.length} comprobantes`, I.receipt, "var(--ok-soft)", "var(--ok)")}
      ${kpi("Resúmenes", S.resumenes.length, "10 líneas + 5 preguntas", I.book, "var(--doc-soft)", "var(--doc)")}
      ${kpi("Por revisar", S.revisar.length, S.revisar.length ? "requieren una persona" : "todo en orden", I.eye, "var(--warn-soft)", "var(--warn)")}
    </div>
    <div class="card" style="margin-top:16px">
      <div class="card-h"><h2>Flujo del pipeline</h2><span class="sub">src/pipeline.py</span>
        <div class="right row">${pend ? `<button class="btn primary sm" data-act="ir-procesar">${I.play} Procesar ${pend} archivo(s)</button>` : `<button class="btn sm" data-act="ir-subir">${I.up} Cargar archivos</button>`}</div>
      </div>
      <div class="card-b">
        <div class="flow">
          <div class="flow-node"><div class="t">${I.inbox.replace("<svg", '<svg width="16" height="16"')} entrada/</div><div class="d">Archivos crudos</div><div class="n">${pend} pendiente(s)</div></div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-node"><div class="t">4 · Enrutador nube</div><div class="d">${decisionReciente ? `Última decisión: ${esc(decisionReciente.tipo || "revisar")}` : "Decide factura vs ticket"}</div><div class="n">Webhooks: ${wh.activo ? "configurados" : "sin configurar"}</div></div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-node"><div class="t">1 · Organizador</div><div class="d">Clasifica con IA y mueve a procesados/</div><div class="n">organizar_archivo()</div></div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-split">
            <div class="flow-node"><div class="t">2 · Lector de facturas</div><div class="d">Valida subtotal + impuestos = total (±$0.01)</div><div class="n">procesar_factura()</div></div>
            <div class="flow-node"><div class="t">3 · Resúmenes</div><div class="d">Divide, resume y genera 5 preguntas</div><div class="n">generar_resumen()</div></div>
          </div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-split">
            <div class="flow-node"><div class="t" style="color:var(--ok)">salida/</div><div class="n">gastos.xlsx · resumenes/*.md</div></div>
            <div class="flow-node"><div class="t" style="color:var(--warn)">procesados/revisar/</div><div class="n">${S.revisar.length} pendiente(s)</div></div>
          </div>
        </div>
      </div>
    </div>
    <div class="grid g-main" style="margin-top:16px">
      <div class="card">
        <div class="card-h"><h2>Actividad reciente</h2></div>
        <div class="card-b"><ul class="feed">
          ${S.actividad.length ? S.actividad.map((a) => `<li>
            <span class="fi" style="background:var(--${a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err"}-soft);color:var(--${a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err"})">${I[a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err"]}</span>
            <div><div class="row wrap"><span class="ft">${esc(a.titulo)}</span>${badgeCat(a.cat)}</div><div class="fm">${esc(a.mensaje)}</div></div>
            <span class="fw">${esc(a.cuando)}</span></li>`).join("") : `<li><span class="fi" style="background:var(--line-2);color:var(--muted)">${I.ok}</span><div class="fm">Procesa archivos para ver actividad aquí.</div></li>`}
        </ul></div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-h"><h3>Control de gasto IA</h3><span class="sub right">${ia.proveedor || "?"}</span></div>
          <div class="card-b stack" style="gap:12px">
            ${barra("Llamadas", ia.llamadas_realizadas || 0, ia.max_llamadas || 100, `${ia.llamadas_realizadas || 0} / ${ia.max_llamadas || 100}`)}
            ${barra("Gasto", ia.gasto_estimado_usd || 0, ia.limite_gasto_usd || 1, `$${(ia.gasto_estimado_usd || 0).toFixed(3)} / $${(ia.limite_gasto_usd || 1).toFixed(2)} USD`)}
            <div class="small muted">Toda llamada pasa por <code>src/servicios/ia.py</code>.</div>
          </div>
        </div>
      </div>
    </div>`;
  }

  // Entrada y proceso
  function vProcesar() {
    const pend = S.cola.filter((f) => f.estado === "pendiente").length;
    return `
    <div class="grid g-main">
      <div class="stack">
        <div class="drop" id="drop" tabindex="0" role="button">
          ${I.up}
          <div class="big">Arrastra aquí facturas, tickets o documentos</div>
          <div class="muted small">o haz clic para elegirlos · se guardan en <code>entrada/</code></div>
          <div class="types"><span class="badge b-neutral">.pdf</span><span class="badge b-neutral">.png .jpg</span><span class="badge b-neutral">.txt .md</span></div>
        </div>
        <div class="card">
          <div class="card-h"><h2>Cola de entrada/</h2><span class="sub">${S.cola.length} archivo(s) · ${pend} pendiente(s)</span>
            <div class="right row">
              <button class="btn sm ghost" data-act="refrescar">↻ Refrescar</button>
              <button class="btn primary sm" data-act="ejecutar" ${S.procesando || !pend ? "disabled" : ""}>${S.procesando ? '<span class="spinner"></span> Procesando…' : `${I.play} Ejecutar`}</button>
            </div>
          </div>
          <div class="card-b"><div class="queue" id="queue">${renderCola()}</div></div>
        </div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-h"><h3>Modo vigilancia</h3>
            <label class="switch right"><input type="checkbox" data-act="vigilancia" ${S.vigilancia ? "checked" : ""}><span></span></label>
          </div>
          <div class="card-b small muted">Equivale a <code>python main.py --watch</code>: detecta archivos nuevos en <code>entrada/</code> y los procesa al momento.</div>
        </div>
        <div class="card">
          <div class="card-h"><h3>Reglas del pipeline</h3></div>
          <div class="card-b"><ol class="rules">
            <li><span>Organizador clasifica con IA. Confianza &lt; 0.60 → <span class="badge b-revisar">revisar</span></span></li>
            <li><span>Facturas y tickets: texto (pdfplumber) o imagen (visión IA) y valida montos.</span></li>
            <li><span>Documentos: divide en bloques, resume en 10 líneas + 5 preguntas.</span></li>
            <li><span>Duplicados (mismo hash) no se vuelven a registrar.</span></li>
            <li><span>Nunca se borra nada: lo dudoso va a <code>procesados/revisar/</code>.</span></li>
          </ol></div>
        </div>
      </div>
    </div>`;
  }

  function renderCola() {
    if (!S.cola.length) return `<div class="empty">${I.ok}<div style="margin-top:8px">entrada/ está vacía. Arrastra archivos arriba.</div></div>`;
    return S.cola.map((it) => {
      const [cls, lbl] = tipoIcono(it.nombre);
      const est = it.estado === "pendiente" ? '<span class="badge b-neutral">pendiente</span>'
        : it.estado === "procesando" ? '<span class="badge b-facturas"><span class="spinner"></span> procesando</span>'
        : badgeEstado(it.estado);
      return `<div class="qitem ${it.estado === "procesando" ? "running" : ""}">
        <div class="qhead">
          <span class="ficon ${cls}">${lbl}</span>
          <div style="min-width:0;flex:1"><div class="qname">${esc(it.nombre)}</div><div class="qmeta">${tamano(it.tam)}</div></div>
          ${est}
        </div>
        ${it.enrutamiento ? `<div class="row wrap" style="margin-top:7px"><span class="badge b-neutral">${esc(it.enrutamiento.tipo || "sin decisión")}</span>${it.enrutamiento.webhook_enviado ? '<span class="badge b-facturas">webhook ✓</span>' : it.enrutamiento.webhook_error ? '<span class="badge b-revisar">webhook error</span>' : ""}</div>` : ""}
        ${it.mensaje ? `<div class="qmsg">${esc(it.mensaje)}</div>` : ""}
      </div>`;
    }).join("");
  }

  // Gastos
  function gastosFiltrados() {
    const q = S.filtroGastos.q.trim().toLowerCase();
    return S.gastos
      .map((g, i) => ({ ...g, _i: i }))
      .filter((g) => S.filtroGastos.tipo === "todos" || S.filtroGastos.tipo === g.categoria)
      .filter((g) => !q || String(g.proveedor || "").toLowerCase().includes(q) || String(g.archivo_origen || "").toLowerCase().includes(q));
  }

  function vGastos() {
    const filas = gastosFiltrados();
    const tot = (k) => filas.reduce((a, g) => a + (+g[k] || 0), 0);
    const sel = S.gastos[S.gastoSel];
    return `
    <div class="grid g-4">
      ${kpi("Total acumulado", dinero(tot("total")), `${S.gastos.length} comprobantes`, I.receipt, "var(--ok-soft)", "var(--ok)")}
      ${kpi("Impuestos", dinero(tot("impuestos")), "acreditable estimado", I.receipt, "var(--accent-soft)", "var(--accent)")}
      ${kpi("Facturas", S.gastos.filter((g) => g.categoria !== "tickets").length, "en procesados/facturas/", I.receipt, "var(--accent-soft)", "var(--accent)")}
      ${kpi("Tickets", S.gastos.filter((g) => g.categoria === "tickets").length, "en procesados/tickets/", I.receipt, "#e2f4f6", "#0f7f8c")}
    </div>
    <div class="grid g-main" style="margin-top:16px">
      <div class="card" style="overflow:hidden">
        <div class="toolbar">
          <div class="search">${I.search}<input class="input" id="qGastos" placeholder="Buscar proveedor o archivo" value="${esc(S.filtroGastos.q)}"></div>
          <div class="seg">${["todos", "facturas", "tickets"].map((t) => `<button data-tipo="${t}" class="${S.filtroGastos.tipo === t ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div>
        </div>
        <div class="table-wrap"><table>
          <thead><tr><th>Fecha</th><th>Proveedor</th><th class="num">Subtotal</th><th class="num">Impuestos</th><th class="num">Total</th><th>Cuadra</th></tr></thead>
          <tbody>${filas.length ? filas.map((g) => `<tr class="click ${g._i === S.gastoSel ? "sel" : ""}" data-gasto="${g._i}">
            <td class="mono">${esc(g.fecha)}</td>
            <td><div style="font-weight:600">${esc(g.proveedor)}</div><div class="small muted">${esc(g.archivo_origen)}</div></td>
            <td class="num">${num.format(+g.subtotal || 0)}</td>
            <td class="num">${num.format(+g.impuestos || 0)}</td>
            <td class="num"><b>${num.format(+g.total || 0)}</b></td>
            <td>${cuadra(g) ? '<span class="badge b-ok">✓ ±$0.01</span>' : '<span class="badge b-error">descuadre</span>'}</td>
          </tr>`).join("") : `<tr><td colspan="6"><div class="empty">Sin resultados.</div></td></tr>`}</tbody>
          <tfoot><tr><td colspan="2">${filas.length} registro(s)</td><td class="num">${num.format(tot("subtotal"))}</td><td class="num">${num.format(tot("impuestos"))}</td><td class="num">${num.format(tot("total"))}</td><td></td></tr></tfoot>
        </table></div>
      </div>
      <div class="detail">${sel ? detalleGasto(sel) : `<div class="card"><div class="empty">Selecciona un registro.</div></div>`}</div>
    </div>`;
  }

  function detalleGasto(g) {
    return `<div class="card">
      <div class="card-h"><h3>${esc(g.proveedor)}</h3></div>
      <div class="card-b stack">
        <div class="math">
          <div class="ln"><span>Subtotal</span><span>${num.format(+g.subtotal || 0)}</span></div>
          <div class="ln"><span>+ Impuestos</span><span>${num.format(+g.impuestos || 0)}</span></div>
          <div class="ln eq"><span>= Calculado</span><span>${num.format(r2((+g.subtotal || 0) + (+g.impuestos || 0)))}</span></div>
          <div class="ln"><span>Total leído</span><span>${num.format(+g.total || 0)}</span></div>
          <div class="ln" style="color:var(--${cuadra(g) ? "ok" : "err"})"><span>${cuadra(g) ? "✓ Cuadra" : "✗ No cuadra"}</span></div>
        </div>
        <dl class="kv">
          <dt>Fecha</dt><dd class="mono">${esc(g.fecha)}</dd>
          <dt>Archivo</dt><dd class="mono">${esc(g.archivo_origen)}</dd>
          <dt>Hash</dt><dd class="mono">${esc(String(g.hash || "").slice(0, 12))}…</dd>
          <dt>Registrado</dt><dd class="mono">${esc(g.registrado_en)}</dd>
        </dl>
      </div>
    </div>`;
  }

  // Resúmenes
  function vResumenes() {
    if (!S.resumenes.length) return `<div class="card"><div class="empty">Aún no hay resúmenes en salida/resumenes/.</div></div>`;
    if (S.resumenSel === null || S.resumenSel >= S.resumenes.length) S.resumenSel = 0;
    const r = S.resumenes[S.resumenSel];
    return `
    <div class="grid" style="grid-template-columns:minmax(0,280px) minmax(0,1fr)">
      <div class="card" style="align-self:start;overflow:hidden">
        <div class="card-h" style="padding-bottom:12px"><h3>Resúmenes</h3><span class="sub right">${S.resumenes.length}</span></div>
        <div class="doclist">${S.resumenes.map((x, i) => {
          const [cls, lbl] = tipoIcono(x.nombre);
          return `<div class="docitem ${i === S.resumenSel ? "on" : ""}" data-res="${i}">
            <span class="ficon ${cls}">${lbl}</span>
            <div style="min-width:0"><div class="qname">${esc(x.nombre)}</div><div class="qmeta">${tamano(x.tam)}</div></div>
          </div>`;
        }).join("")}</div>
      </div>
      <div class="card">
        <div class="card-b">
          <div class="right row" style="margin-bottom:12px">
            <button class="btn sm" data-act="copiar-md">${I.copy} Copiar</button>
            <button class="btn sm" data-act="bajar-md">${I.down} .md</button>
          </div>
          <div style="font-family:var(--mono);font-size:13px;white-space:pre-wrap;line-height:1.7;overflow-x:auto">${esc(r.contenido)}</div>
        </div>
      </div>
    </div>`;
  }

  // Revisión humana
  function vRevisar() {
    return `
    <div class="grid g-main">
      <div class="card" style="align-self:start">
        <div class="card-h">
          <h2>Pendientes de revisión</h2>
          <span class="sub">${S.revisar.length} en procesados/revisar/</span>
          <div class="right row">
            <button class="btn sm ghost" data-act="refrescar-revisar">↻ Refrescar</button>
            ${S.revisar.length ? `<button class="btn primary sm" data-act="reprocesar-todos">${S.procesando ? '<span class="spinner"></span> Procesando…' : `${I.play} Reprocesar todos`}</button>` : ""}
          </div>
        </div>
        <div>${S.revisar.length ? S.revisar.map((r, i) => tarjetaRevision(r, i)).join("") :
          `<div class="empty">${I.ok}<div style="margin-top:8px;font-weight:600">Nada pendiente</div><div class="small">Todo lo procesado cuadró correctamente.</div></div>`}</div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-h"><h3>¿Por qué llega algo aquí?</h3></div>
          <div class="card-b small">
            <div class="row" style="margin-bottom:8px"><span class="badge b-revisar">confianza</span><span class="muted">El organizador dudó (&lt; 0.60).</span></div>
            <div class="row" style="margin-bottom:8px"><span class="badge b-revisar">descuadre</span><span class="muted">Subtotal + impuestos ≠ total.</span></div>
            <div class="row"><span class="badge b-revisar">formato</span><span class="muted">Extensión no soportada o archivo vacío.</span></div>
          </div>
        </div>
      </div>
    </div>`;
  }

  function hoyISO() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function tarjetaRevision(r, idx) {
    const [cls, lbl] = tipoIcono(r.nombre);
    const extArchivo = r.nombre.includes(".") ? r.nombre.split(".").pop().toLowerCase() : "";
    const esDocumento = ["txt", "md", "csv"].includes(extArchivo);

    // Documentos: solo botón de generar resumen
    if (esDocumento) {
      return `<div class="rcard">
        <div class="qhead">
          <span class="ficon ${cls}">${lbl}</span>
          <div style="min-width:0;flex:1">
            <div class="qname">${esc(r.nombre)}</div>
            <div class="qmeta">${tamano(r.tam)} · documento de texto</div>
          </div>
          <span class="badge b-documentos">documento</span>
        </div>
        <div class="reason">${I.warn}<span>Este archivo es un documento. Al reprocesarlo se generará un resumen de 10 líneas + 5 preguntas en la sección <b>Resúmenes</b>.</span></div>
        <div class="row wrap" style="margin-top:12px">
          <button class="btn primary sm" data-act="reintentar-rev" data-nombre="${esc(r.nombre)}">${I.play} Generar resumen ahora</button>
        </div>
      </div>`;
    }

    // Facturas y tickets: formulario de corrección + botón reprocesar con IA
    const corr = S.correcciones[r.nombre] || { subtotal: 0, impuestos: 0, total: 0, proveedor: "", fecha: hoyISO(), categoria: "facturas" };
    if (!corr.fecha) corr.fecha = hoyISO();
    S.correcciones[r.nombre] = corr;
    const ok = cuadra(corr) && corr.proveedor && corr.fecha;
    return `<div class="rcard">
      <div class="qhead">
        <span class="ficon ${cls}">${lbl}</span>
        <div style="min-width:0;flex:1"><div class="qname">${esc(r.nombre)}</div><div class="qmeta">${tamano(r.tam)}</div></div>
        <span class="badge b-revisar">revisar</span>
      </div>
      <div class="reason">${I.warn}<span>Montos descuadrados o confianza baja.</span></div>
      <div class="row wrap" style="margin-top:10px">
        <button class="btn primary sm" data-act="reintentar-rev" data-nombre="${esc(r.nombre)}">${I.play} Reprocesar con IA</button>
      </div>
      <div style="margin-top:14px;padding-top:14px;border-top:1px solid var(--line-2)">
        <div class="small muted" style="margin-bottom:8px">O corrige manualmente:</div>
        <div class="fixform" data-fix="${esc(r.nombre)}">
          <label>Fecha<input type="date" class="input mono" data-k="fecha" value="${esc(corr.fecha)}"></label>
          <label>Proveedor<input class="input mono" data-k="proveedor" value="${esc(corr.proveedor)}"></label>
          <label>Subtotal<input class="input mono" data-k="subtotal" inputmode="decimal" value="${corr.subtotal}"></label>
          <label>Impuestos<input class="input mono" data-k="impuestos" inputmode="decimal" value="${corr.impuestos}"></label>
          <label>Total<input class="input mono" data-k="total" inputmode="decimal" value="${corr.total}"></label>
          <label>Categoría<select class="input" data-k="categoria"><option ${corr.categoria === "facturas" ? "selected" : ""}>facturas</option><option ${corr.categoria === "tickets" ? "selected" : ""}>tickets</option></select></label>
        </div>
        <div class="row wrap" style="margin-top:10px">
          <button class="btn sm" data-act="registrar-rev" data-nombre="${esc(r.nombre)}" ${ok ? "" : "disabled"}>${I.ok} Registrar corregida en gastos.xlsx</button>
        </div>
      </div>
    </div>`;
  }

  // Configuración
  function vConfig() {
    const ia = S.ia;
    const wh = S.webhooks;
    return `
    <div class="stack">
    <div class="grid g-main">
      <div class="card">
        <div class="card-h"><h2>Estado del proveedor de IA</h2><span class="sub">.env · src/servicios/ia.py</span></div>
        <div class="card-b">
          <dl class="kv">
            <dt>Proveedor</dt><dd class="mono">${esc(ia.proveedor)}</dd>
            <dt>Modelo texto</dt><dd class="mono">${esc(ia.modelo_texto)}</dd>
            <dt>Modelo visión</dt><dd class="mono">${esc(ia.modelo_vision)}</dd>
            <dt>Límite gasto</dt><dd class="mono">$${(ia.limite_gasto_usd || 1).toFixed(2)} USD</dd>
            <dt>Máx. llamadas</dt><dd class="mono">${ia.max_llamadas || 100}</dd>
          </dl>
          <div class="math" style="margin-top:14px;font-size:12px;line-height:1.9">
            <div>$ python main.py</div>
            <div>$ python main.py --watch</div>
            <div>$ pytest -v</div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-h"><h3>Reglas de oro</h3>${I.shield.replace("<svg", '<svg width="18" height="18" style="color:var(--ok)"')}</div>
        <div class="card-b"><ol class="rules">
          <li><span><code>src/core/</code> no importa servicios ni módulos.</span></li>
          <li><span>Los módulos no se importan entre sí; solo <code>pipeline.py</code> los conecta.</span></li>
          <li><span>Toda llamada a IA pasa por <code>servicios/ia.py</code>.</span></li>
          <li><span>Cada módulo devuelve <code>Resultado(estado, datos, mensaje)</code>.</span></li>
          <li><span>Nunca se borran archivos; lo dudoso va a <code>revisar/</code>.</span></li>
        </ol></div>
      </div>
    </div>
    <div class="card">
      <div class="card-h"><h2>Webhooks en la nube (Make / n8n / Pipedream)</h2><span class="sub">${wh.activo ? "Activos" : "Sin configurar"}</span></div>
      <div class="card-b">
        <div class="grid g-main">
          <label class="stack small">Facturas<input class="input" id="whFacturas" type="url" placeholder="https://..." value="${esc(wh.webhook_facturas_url || "")}"></label>
          <label class="stack small">Tickets<input class="input" id="whTickets" type="url" placeholder="https://..." value="${esc(wh.webhook_tickets_url || "")}"></label>
          <label class="stack small">Revisión<input class="input" id="whRevisar" type="url" placeholder="https://..." value="${esc(wh.webhook_revisar_url || "")}"></label>
          <label class="stack small">Token Bearer / X-Webhook-Token<input class="input" id="whToken" type="password" autocomplete="new-password" placeholder="${wh.token_configurado ? "Token guardado (déjalo vacío para conservarlo)" : "Opcional"}"></label>
          <label class="stack small">Tamaño máximo (MB)<input class="input" id="whMaxMb" type="number" min="0" step="0.5" value="${Number(wh.webhook_max_mb ?? 5)}"></label>
        </div>
        <div class="row wrap" style="margin:14px 0;gap:18px">
          <label class="row small"><input id="whIncluir" type="checkbox" ${wh.webhook_incluir_archivo ? "checked" : ""}> Incluir archivo en base64</label>
          <label class="row small"><input id="whReconfirmar" type="checkbox" ${wh.webhook_reconfirmar_ia ? "checked" : ""}> Reconfirmar ticket vs factura con IA</label>
        </div>
        <div class="row wrap">
          <button class="btn primary" data-act="guardar-webhooks">Guardar webhooks</button>
          <button class="btn" data-act="probar-facturas">Probar Facturas</button>
          <button class="btn" data-act="probar-tickets">Probar Tickets</button>
        </div>
      </div>
    </div>
    </div>`;
  }

  // ── render principal ──────────────────────────────────────────────────────
  const VISTAS = {
    panel:    { titulo: "Panel",             crumb: "Resumen",                fn: vPanel },
    procesar: { titulo: "Entrada y proceso", crumb: "entrada/ → pipeline",    fn: vProcesar },
    gastos:   { titulo: "Gastos",            crumb: "salida/gastos.xlsx",      fn: vGastos },
    resumenes:{ titulo: "Resúmenes",         crumb: "salida/resumenes/",       fn: vResumenes },
    revisar:  { titulo: "Revisión humana",   crumb: "procesados/revisar/",     fn: vRevisar },
    config:   { titulo: "IA y Webhooks",  crumb: ".env · webhooks",  fn: vConfig },
  };

  function pintar() {
    const v = VISTAS[vistaActual];
    $("#title").textContent = v.titulo;
    $("#crumb").textContent = v.crumb;
    $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === vistaActual));
    $("#view").innerHTML = v.fn();
    pintarCabecera();
    pintarContadores();
  }

  // ── eventos ───────────────────────────────────────────────────────────────
  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-act],[data-gasto],[data-res],[data-tipo]");
    if (!t) return;

    if (t.dataset.gasto != null) { S.gastoSel = +t.dataset.gasto; pintar(); return; }
    if (t.dataset.res != null)   { S.resumenSel = +t.dataset.res; pintar(); return; }
    if (t.dataset.tipo != null)  { S.filtroGastos.tipo = t.dataset.tipo; S.gastoSel = null; pintar(); return; }

    const act = t.dataset.act;

    if (act === "guardar-webhooks") {
      try {
        S.webhooks = await api("POST", "/api/webhooks", {
          webhook_facturas_url: $("#whFacturas").value,
          webhook_tickets_url: $("#whTickets").value,
          webhook_revisar_url: $("#whRevisar").value,
          webhook_token: $("#whToken").value,
          webhook_incluir_archivo: $("#whIncluir").checked,
          webhook_reconfirmar_ia: $("#whReconfirmar").checked,
          webhook_max_mb: Number($("#whMaxMb").value || 0),
        });
        toast("Configuración de webhooks guardada.");
        pintar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (act === "probar-facturas" || act === "probar-tickets") {
      const tipo = act === "probar-facturas" ? "factura" : "ticket";
      try {
        const r = await api("POST", "/api/webhooks/probar", { tipo });
        toast(`Prueba ${tipo} correcta (HTTP ${r.status}).`);
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    if (act === "ir-procesar") { location.hash = "procesar"; await espera(80); await ejecutarPipeline(); return; }
    if (act === "ir-subir")    { location.hash = "procesar"; return; }

    if (act === "ejecutar")    { await ejecutarPipeline(); return; }

    if (act === "refrescar") {
      S.cola = (await api("GET", "/api/entrada").catch(() => [])).map((f) => ({ ...f, estado: "pendiente" }));
      pintar();
      return;
    }

    if (act === "refrescar-revisar") {
      S.revisar = await api("GET", "/api/revisar").catch(() => []);
      pintar();
      return;
    }

    if (act === "reprocesar-todos") {
      if (S.procesando) return;
      S.procesando = true;
      pintar();
      try {
        const res = await api("POST", "/api/revisar/reprocesar-todos");
        const ok = res.resultados.filter((r) => r.estado === "ok").length;
        const rev = res.resultados.filter((r) => r.estado === "revisar").length;
        const err = res.resultados.filter((r) => r.estado === "error").length;

        res.resultados.forEach((r) => {
          actividad(r.estado === "ok" ? "ok" : "revisar", r.archivo, r.mensaje, r.categoria);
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

        // Si procesó facturas, ir a gastos automáticamente
        const hayFacturas = res.resultados.some((r) => r.estado === "ok" && r.factura);
        if (hayFacturas) {
          setTimeout(() => { location.hash = "gastos"; }, 500);
        }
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

    if (act === "bajar-md") {
      const r = S.resumenes[S.resumenSel];
      if (!r) return;
      const url = URL.createObjectURL(new Blob([r.contenido], { type: "text/markdown" }));
      const a = Object.assign(document.createElement("a"), { href: url, download: r.nombre });
      document.body.appendChild(a); a.click(); a.remove();
      return;
    }

    if (act === "registrar-rev") {
      const nombre = t.dataset.nombre;
      const corr = S.correcciones[nombre];
      try {
        const res = await api("POST", `/api/revisar/${encodeURIComponent(nombre)}/registrar`, corr);
        toast(res.mensaje || "Registrada.");
        await recargar();
      } catch (err) { toast(err.message, "error"); }
      return;
    }

    if (act === "reintentar-rev") {
      const nombre = t.dataset.nombre;
      try {
        const res = await api("POST", `/api/revisar/${encodeURIComponent(nombre)}/reenviar`);
        const tipo = res.estado === "ok" ? "ok" : "revisar";
        actividad(tipo, res.archivo, res.mensaje, res.categoria);

        // Mostrar resultado con datos extraídos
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

    if (act === "vigilancia") {
      S.vigilancia = !S.vigilancia;
      pintarCabecera();
      toast(S.vigilancia ? "Vigilancia activada." : "Vigilancia desactivada.", "ok");
      return;
    }
  });

  document.addEventListener("input", (e) => {
    const t = e.target;
    if (t.id === "qGastos") { S.filtroGastos.q = t.value; S.gastoSel = null; pintar(); return; }
    const fix = t.closest("[data-fix]");
    if (fix) {
      const nombre = fix.dataset.fix;
      const c = S.correcciones[nombre] || {};
      const k = t.dataset.k;
      c[k] = ["subtotal", "impuestos", "total"].includes(k) ? (parseFloat(t.value) || 0) : t.value;
      S.correcciones[nombre] = c;
      const btn = document.querySelector(`[data-act="registrar-rev"][data-nombre="${nombre}"]`);
      if (btn) btn.disabled = !(cuadra(c) && c.proveedor && c.fecha);
    }
  });

  // ── subida de archivos ────────────────────────────────────────────────────
  const picker = $("#filePicker");
  document.addEventListener("click", (e) => { if (e.target.closest("#drop")) picker.click(); });
  document.addEventListener("keydown", (e) => { if (e.target.id === "drop" && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); picker.click(); } });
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
      S.cola = (await api("GET", "/api/entrada")).map((f) => ({ ...f, estado: "pendiente" }));
      pintar();
    } catch (err) { toast(err.message, "error"); }
  }

  // ── pipeline ──────────────────────────────────────────────────────────────
  async function ejecutarPipeline() {
    if (S.procesando) return;
    S.procesando = true;
    S.cola.forEach((f) => { if (f.estado === "pendiente") f.estado = "procesando"; });
    pintar();
    try {
      const res = await api("POST", "/api/procesar");
      res.resultados.forEach((r) => {
        const item = S.cola.find((f) => f.nombre === r.archivo);
        if (item) { item.estado = r.estado; item.mensaje = r.mensaje; item.enrutamiento = r.enrutamiento; }
        actividad(r.estado === "ok" ? "ok" : "revisar", r.archivo, r.mensaje, r.categoria);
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

  async function recargar() {
    try { S.gastos = await api("GET", "/api/gastos"); } catch {}
    try { S.resumenes = await api("GET", "/api/resumenes"); } catch {}
    try { S.revisar = await api("GET", "/api/revisar"); } catch {}
    try {
      const anteriores = new Map(S.cola.map((f) => [f.nombre, f]));
      const entrada = (await api("GET", "/api/entrada")).map((f) => {
        const anterior = anteriores.get(f.nombre);
        return anterior?.enrutamiento ? { ...f, ...anterior } : { ...f, estado: "pendiente" };
      });
      const pendientes = new Set(entrada.map((f) => f.nombre));
      const procesados = S.cola.filter((f) => f.estado !== "pendiente" && !pendientes.has(f.nombre));
      S.cola = [...entrada, ...procesados];
    } catch {}
    await cargarEstado();
    try { S.webhooks = await api("GET", "/api/webhooks"); } catch {}
    pintar();
  }

  // ── sidebar móvil ─────────────────────────────────────────────────────────
  $("#menuBtn").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  $("#nav").addEventListener("click", () => $("#sidebar").classList.remove("open"));
  $("#watchChip").style.cursor = "pointer";
  $("#watchChip").addEventListener("click", () => {
    S.vigilancia = !S.vigilancia;
    pintarCabecera();
    toast(S.vigilancia ? "Vigilando entrada/." : "Vigilancia desactivada.", "ok");
  });

  // ── routing ───────────────────────────────────────────────────────────────
  function ruta() {
    const v = location.hash.replace("#", "");
    vistaActual = VISTAS[v] ? v : "panel";
    pintar();
    window.scrollTo(0, 0);
  }
  window.addEventListener("hashchange", ruta);

  // ── arranque ──────────────────────────────────────────────────────────────
  cargarTodo().then(() => ruta());
})();
