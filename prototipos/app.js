/* Oficina Automática — prototipo navegable.
 * Todo es simulado en el navegador: ningún archivo sale de tu equipo y no se llama a ninguna IA.
 * El flujo imita src/pipeline.py: organizar_archivo → procesar_factura | generar_resumen → Resultado.
 */
(() => {
  "use strict";

  const S = JSON.parse(JSON.stringify(window.DATOS));
  S.cola = S.entrada.map((f) => nuevoItem(f.nombre, f.tam));
  S.ordenResumenes = ["contrato", "minuta"];
  S.resumenSel = "contrato";
  S.gastoSel = null;
  S.filtroGastos = { q: "", tipo: "todos" };
  S.revisados = [];
  S.vigilancia = false;
  S.procesando = false;
  S.correcciones = {};
  S.vistas = {};
  let vistaActual = "panel";

  // ---------- utilidades ----------
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const mxn = new Intl.NumberFormat("es-MX", { style: "currency", currency: "MXN" });
  const num = new Intl.NumberFormat("es-MX", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dinero = (n) => mxn.format(n || 0);
  const r2 = (n) => Math.round(n * 100) / 100;
  const espera = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const ahora = () => {
    const d = new Date(2026, 11, 10, 17, 40 + Math.floor(performance.now() / 60000));
    const p = (x) => String(x).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const hoy = () => ahora().slice(0, 10);
  const tamano = (b) => (b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : b > 1e3 ? Math.round(b / 1e3) + " KB" : b + " B");
  const ext = (n) => (n.includes(".") ? n.split(".").pop().toLowerCase() : "");
  const hashCorto = (s) => { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return (h >>> 0).toString(16).padStart(8, "0") + "a1f0"; };
  const tipoIcono = (n) => {
    const e = ext(n);
    if (e === "pdf") return ["pdf", "PDF"];
    if (["png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"].includes(e)) return ["img", e.toUpperCase().slice(0, 4)];
    if (["txt", "md", "docx", "rtf"].includes(e)) return ["txt", e.toUpperCase().slice(0, 4)];
    return ["otro", (e || "?").toUpperCase().slice(0, 4)];
  };
  const cuadra = (f) => Math.abs(r2(f.subtotal + f.impuestos) - r2(f.total)) <= S.ia.tolerancia + 1e-9;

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
    chip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="5" y="5" width="14" height="14" rx="2"/><path d="M9 1v4M15 1v4M9 19v4M15 19v4M1 9h4M1 15h4M19 9h4M19 15h4"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>',
  };

  function nuevoItem(nombre, tam) {
    return { id: Math.random().toString(36).slice(2), nombre, tam, estado: "pendiente", pasos: [{}, {}, {}], mensaje: "", categoria: null, confianza: null };
  }

  function toast(texto, tipo = "ok") {
    const t = document.createElement("div");
    t.className = "toast";
    const color = tipo === "ok" ? "#7ee2b0" : tipo === "revisar" ? "#f6c766" : tipo === "error" ? "#ff9b9b" : "#a9bcff";
    t.innerHTML = `<span style="color:${color}">${I[tipo === "revisar" ? "warn" : tipo === "error" ? "err" : "ok"]}</span><span>${texto}</span>`;
    $("#toasts").appendChild(t);
    setTimeout(() => t.remove(), 3800);
  }

  function actividad(tipo, titulo, mensaje, cat) {
    S.actividad.unshift({ tipo, titulo, mensaje, cuando: "justo ahora", cat });
    S.actividad = S.actividad.slice(0, 12);
  }

  const badgeEstado = (e) => `<span class="badge b-${e}">${e === "ok" ? "ok" : e === "revisar" ? "revisar" : e === "error" ? "error" : esc(e)}</span>`;
  const badgeCat = (c) => (c ? `<span class="badge b-${c === "revisar" ? "revisar" : c}">${esc(c)}</span>` : "");
  const pendientes = () => S.cola.filter((i) => i.estado === "pendiente").length;

  // ---------- IA: única puerta (imita src/servicios/ia.py) ----------
  function llamarIA(n = 1) {
    const ia = S.ia;
    const costo = ia.proveedor === "dashscope" ? 0.0021 : 0;
    if (ia.llamadas + n > ia.maxLlamadas) throw new Error(`Límite de ${ia.maxLlamadas} llamadas a IA alcanzado`);
    if (ia.gastoUsd + costo * n > ia.limiteGastoUsd + 1e-9) throw new Error(`Límite de gasto de $${ia.limiteGastoUsd.toFixed(2)} USD alcanzado`);
    ia.llamadas += n;
    ia.gastoUsd = Math.round((ia.gastoUsd + costo * n) * 10000) / 10000;
    pintarCabecera();
  }

  // ---------- escenarios para archivos que el usuario agrega ----------
  function escenarioPara(nombre) {
    if (S.escenarios[nombre]) return S.escenarios[nombre];
    const e = ext(nombre);
    const h = parseInt(hashCorto(nombre).slice(0, 6), 16);
    const base = r2(150 + (h % 450000) / 100);
    const imp = r2(base * 0.16);
    const proveedores = ["Ferretería El Tornillo", "Office Depot Querétaro", "Restaurante Los Arcos", "Uber México", "Librería Gandhi", "Total Play"];
    const prov = proveedores[h % proveedores.length];
    if (e === "pdf" || ["png", "jpg", "jpeg", "webp"].includes(e)) {
      const esImg = e !== "pdf";
      const descuadre = h % 4 === 0;
      return {
        categoria: esImg ? "tickets" : "facturas", confianza: 0.7 + (h % 28) / 100,
        razon: esImg ? "Imagen de comprobante con total." : "Documento con datos fiscales.",
        lectura: esImg ? "Imagen → visión Qwen-VL" : "Texto directo (pdfplumber)",
        estado: descuadre ? "revisar" : "ok",
        factura: { fecha: hoy(), proveedor: prov, subtotal: base, impuestos: imp, total: descuadre ? r2(base + imp + 12.5) : r2(base + imp) },
        mensaje: "Factura registrada en gastos.xlsx.",
      };
    }
    if (["txt", "md", "docx"].includes(e)) {
      return { categoria: "documentos", confianza: 0.9, razon: "Documento de texto.", lectura: "Dividido en 2 bloques → síntesis", estado: "ok", resumenId: "gen:" + nombre, mensaje: `Resumen guardado en ${nombre.replace(/\.[^.]+$/, "")}_resumen.md.` };
    }
    return { categoria: "revisar", confianza: null, estado: "revisar", etapaFalla: "organizador", motivo: `Extensión ${e ? "." + e : "(sin extensión)"} no soportada; enviado a revisar/.` };
  }

  function resumenGenerico(nombre) {
    const titulo = nombre.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
    return {
      titulo, archivo: nombre, salida: `${nombre.replace(/\.[^.]+$/, "")}_resumen.md`, bloques: 2, creado: ahora(),
      lineas: Array.from({ length: 10 }, (_, i) => `Línea ${i + 1} del resumen generado por Qwen para «${titulo}» (contenido simulado en el prototipo).`),
      preguntas: Array.from({ length: 5 }, (_, i) => [`Pregunta de estudio ${i + 1} sobre «${titulo}»`, "Respuesta generada a partir del documento (simulada en el prototipo)."]),
    };
  }

  // ---------- pipeline simulado ----------
  async function procesarCola() {
    if (S.procesando) return;
    const lote = S.cola.filter((i) => i.estado === "pendiente");
    if (!lote.length) { toast("No hay archivos pendientes en entrada/.", "info"); return; }
    S.procesando = true;
    pintar();
    let ok = 0, rev = 0, err = 0;
    for (const item of lote) {
      const r = await procesarItem(item);
      r === "ok" ? ok++ : r === "revisar" ? rev++ : err++;
    }
    S.procesando = false;
    pintar();
    toast(`Lote terminado: ${ok} ok · ${rev} a revisar · ${err} con error.`, rev || err ? "revisar" : "ok");
  }

  async function procesarItem(item) {
    const esc_ = escenarioPara(item.nombre);
    item.estado = "running";
    const P = item.pasos;
    const refrescar = () => (vistaActual === "procesar" ? pintarCola() : vistaActual === "panel" && pintar());

    // Paso 1 · Organizador
    P[0] = { st: "active", txt: "Organizador: clasificando…" };
    refrescar();
    await espera(650);
    try {
      if (esc_.etapaFalla !== "organizador") llamarIA(1);
    } catch (e) { return fallar(item, 0, e.message); }

    if (esc_.categoria === "revisar" || (esc_.confianza ?? 0) < S.ia.umbralConfianza) {
      const motivo = esc_.motivo || `Baja confianza (${(esc_.confianza ?? 0).toFixed(2)} < ${S.ia.umbralConfianza.toFixed(2)}); enviado a revisar/.`;
      P[0] = { st: "warn", txt: "Organizador → revisar/" };
      P[1] = { st: "skip", txt: "Lector / Resumen" };
      P[2] = { st: "skip", txt: "Guardar resultado" };
      Object.assign(item, { estado: "revisar", categoria: "revisar", confianza: esc_.confianza, mensaje: motivo });
      S.revisar.unshift({ id: item.id, nombre: item.nombre, tipo: esc_.confianza == null ? "formato" : "confianza", etapa: "organizador", cuando: ahora(), categoria: "revisar", confianza: esc_.confianza, motivo });
      actividad("revisar", item.nombre, motivo, "revisar");
      refrescar(); pintarContadores();
      return "revisar";
    }
    item.categoria = esc_.categoria;
    item.confianza = esc_.confianza;
    P[0] = { st: "done", txt: `Organizador: ${esc_.categoria}` };

    // Paso 2 · Lector de facturas o Resúmenes
    const esDoc = esc_.categoria === "documentos";
    P[1] = { st: "active", txt: esDoc ? `Resúmenes: ${esc_.lectura}` : `Lector: ${esc_.lectura}` };
    refrescar();
    await espera(esDoc ? 1200 : 850);
    try { llamarIA(esDoc ? 5 : 1); } catch (e) { return fallar(item, 1, e.message); }
    P[1] = { st: "done", txt: esDoc ? "Resumen: 10 líneas + 5 preguntas" : "Datos extraídos" };

    // Paso 3 · Validar y guardar
    P[2] = { st: "active", txt: esDoc ? "Validando resumen…" : "Validando montos…" };
    refrescar();
    await espera(500);

    if (esDoc) {
      const id = esc_.resumenId;
      if (id.startsWith("gen:")) S.resumenes[id] = resumenGenerico(item.nombre);
      S.resumenes[id].creado = ahora();
      S.ordenResumenes = [id, ...S.ordenResumenes.filter((x) => x !== id)];
      S.resumenSel = id;
      P[2] = { st: "done", txt: "Guardado en salida/resumenes/" };
      Object.assign(item, { estado: "ok", mensaje: esc_.mensaje });
      actividad("ok", item.nombre, esc_.mensaje, "documentos");
      refrescar(); pintarContadores();
      return "ok";
    }

    const f = { ...esc_.factura };
    if (!cuadra(f)) {
      const dif = r2(f.total - (f.subtotal + f.impuestos));
      const motivo = `Validación fallida → revisar/: subtotal + impuestos (${num.format(f.subtotal + f.impuestos)}) ≠ total (${num.format(f.total)}); diferencia de ${dinero(Math.abs(dif))}.`;
      P[2] = { st: "warn", txt: "Descuadre → revisar/" };
      Object.assign(item, { estado: "revisar", mensaje: motivo });
      S.revisar.unshift({ id: item.id, nombre: item.nombre, tipo: "descuadre", etapa: "lector de facturas", cuando: ahora(), categoria: esc_.categoria, motivo, factura: f });
      actividad("revisar", item.nombre, `Descuadre de ${dinero(Math.abs(dif))} → revisar/`, esc_.categoria);
      refrescar(); pintarContadores();
      return "revisar";
    }
    const hash = hashCorto(item.nombre);
    const dup = S.gastos.find((g) => g.hash === hash || (g.proveedor.toLowerCase() === f.proveedor.toLowerCase() && r2(g.total) === r2(f.total) && g.fecha === f.fecha));
    if (dup) {
      P[2] = { st: "done", txt: "Duplicado: no se repite" };
      Object.assign(item, { estado: "ok", mensaje: `Factura duplicada (${dup.archivo}); no se volvió a registrar en gastos.xlsx.` });
      actividad("ok", item.nombre, "Duplicado detectado; gastos.xlsx sin cambios.", esc_.categoria);
      refrescar();
      return "ok";
    }
    S.gastos.push({ ...f, archivo: item.nombre, hash, registrado: ahora(), lectura: esc_.lectura, categoria: esc_.categoria, nuevo: true });
    P[2] = { st: "done", txt: "Registrado en gastos.xlsx" };
    Object.assign(item, { estado: "ok", mensaje: `${esc_.mensaje} Total ${dinero(f.total)} (✓ cuadra).` });
    actividad("ok", item.nombre, `Registrada en gastos.xlsx (${dinero(f.total)}).`, esc_.categoria);
    refrescar(); pintarContadores();
    return "ok";
  }

  function fallar(item, paso, msg) {
    item.pasos[paso] = { st: "err", txt: "Error de IA" };
    for (let k = paso + 1; k < 3; k++) item.pasos[k] = { st: "skip", txt: "—" };
    const motivo = `${msg}; archivo resguardado en revisar/.`;
    Object.assign(item, { estado: "error", mensaje: motivo });
    S.revisar.unshift({ id: item.id, nombre: item.nombre, tipo: "error", etapa: paso === 0 ? "organizador" : "procesamiento", cuando: ahora(), categoria: item.categoria || "revisar", motivo });
    actividad("error", item.nombre, motivo, item.categoria || "revisar");
    pintarContadores();
    if (vistaActual === "procesar") pintarCola();
    return "error";
  }

  function agregarArchivos(lista) {
    const nuevos = lista.map((f) => nuevoItem(f.name || f.nombre, f.size ?? f.tam ?? 0));
    S.cola.push(...nuevos);
    toast(`${nuevos.length} archivo(s) guardados en entrada/ sin sobrescribir.`, "info");
    pintar();
    if (S.vigilancia) procesarCola();
  }

  // ---------- cabecera y contadores ----------
  function pintarCabecera() {
    const ia = S.ia;
    const modelo = ia.proveedor === "ollama" ? ia.ollama.texto : ia.dashscope.texto;
    $("#iaChipText").textContent = `${ia.proveedor === "ollama" ? "Ollama local" : "DashScope"} · ${modelo}`;
    const pct = Math.min(100, (ia.llamadas / ia.maxLlamadas) * 100);
    $("#meterFill").style.width = pct + "%";
    $("#meterFill").style.background = pct > 85 ? "var(--err)" : pct > 60 ? "var(--warn)" : "var(--accent)";
    $("#meterText").textContent = `${ia.llamadas}/${ia.maxLlamadas}`;
    $("#watchDot").className = "dot" + (S.vigilancia ? "" : " warn");
    $("#watchText").textContent = S.vigilancia ? "Vigilando entrada/" : "Vigilancia apagada";
  }
  function pintarContadores() {
    const c = { entrada: pendientes(), gastos: S.gastos.length, resumenes: S.ordenResumenes.length, revisar: S.revisar.length };
    $$("[data-count]").forEach((el) => {
      const v = c[el.dataset.count];
      el.textContent = v;
      el.classList.toggle("hidden", el.dataset.count === "revisar" && v === 0);
    });
  }

  // ---------- vistas ----------
  const VISTAS = {
    panel: { titulo: "Panel", crumb: "Resumen del día", fn: vPanel },
    procesar: { titulo: "Entrada y proceso", crumb: "entrada/ → pipeline", fn: vProcesar },
    gastos: { titulo: "Gastos", crumb: "salida/gastos.xlsx", fn: vGastos },
    resumenes: { titulo: "Resúmenes", crumb: "salida/resumenes/", fn: vResumenes },
    revisar: { titulo: "Revisión humana", crumb: "procesados/revisar/", fn: vRevisar },
    config: { titulo: "Configuración IA", crumb: ".env · src/servicios/ia.py", fn: vConfig },
  };

  function pintar() {
    const v = VISTAS[vistaActual];
    $("#title").textContent = v.titulo;
    $("#crumb").textContent = v.crumb;
    $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === vistaActual));
    $("#view").innerHTML = v.fn();
    pintarCabecera();
    pintarContadores();
    if (vistaActual === "procesar") pintarCola();
  }

  // ----- Panel -----
  function vPanel() {
    const total = S.gastos.reduce((a, g) => a + g.total, 0);
    const porCat = { facturas: 0, tickets: 0, documentos: S.ordenResumenes.length, revisar: S.revisar.length };
    S.gastos.forEach((g) => (porCat[g.categoria === "tickets" ? "tickets" : "facturas"] += 1));
    const totalCat = Object.values(porCat).reduce((a, b) => a + b, 0) || 1;
    const colores = { facturas: "var(--accent)", tickets: "#0f7f8c", documentos: "var(--doc)", revisar: "var(--warn)" };
    const p = pendientes();
    const ia = S.ia;
    return `
    <div class="grid g-4">
      ${kpi("En entrada/", p, p ? "listos para procesar" : "bandeja vacía", I.inbox, "var(--accent-soft)", "var(--accent)")}
      ${kpi("Gasto registrado", dinero(total), `${S.gastos.length} comprobantes en gastos.xlsx`, I.receipt, "var(--ok-soft)", "var(--ok)")}
      ${kpi("Resúmenes", S.ordenResumenes.length, "10 líneas + 5 preguntas c/u", I.book, "var(--doc-soft)", "var(--doc)")}
      ${kpi("Por revisar", S.revisar.length, S.revisar.length ? "requieren una persona" : "todo en orden", I.eye, "var(--warn-soft)", "var(--warn)")}
    </div>

    <div class="card" style="margin-top:16px">
      <div class="card-h"><h2>Cómo fluye cada archivo</h2><span class="sub">src/pipeline.py conecta los tres módulos</span>
        <div class="right row">${p ? `<button class="btn primary sm" data-act="ir-procesar">${I.play} Procesar ${p} archivo(s)</button>` : `<a class="btn sm" href="#procesar">${I.up} Cargar archivos</a>`}</div>
      </div>
      <div class="card-b">
        <div class="flow">
          <div class="flow-node ${S.procesando ? "pulse" : ""}"><div class="t">${I.inbox.replace("<svg", '<svg width="16" height="16"')} entrada/</div><div class="d">Archivos crudos</div><div class="n">${p} pendiente(s)</div></div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-node"><div class="t">1 · Organizador</div><div class="d">Clasifica con Qwen y mueve a procesados/. Umbral de confianza ${ia.umbralConfianza.toFixed(2)}.</div><div class="n">organizar_archivo()</div></div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-split">
            <div class="flow-node"><div class="t">2 · Lector de facturas</div><div class="d">Facturas y tickets · valida subtotal + impuestos = total (±$0.01)</div><div class="n">procesar_factura()</div></div>
            <div class="flow-node"><div class="t">3 · Generador de resúmenes</div><div class="d">Documentos · divide, resume y crea 5 preguntas</div><div class="n">generar_resumen()</div></div>
          </div>
          <div class="flow-arrow">${I.arrow}</div>
          <div class="flow-split">
            <div class="flow-node"><div class="t" style="color:var(--ok)">salida/</div><div class="n">gastos.xlsx · resumenes/*.md</div></div>
            <div class="flow-node"><div class="t" style="color:var(--warn)">procesados/revisar/</div><div class="n">${S.revisar.length} para una persona</div></div>
          </div>
        </div>
      </div>
    </div>

    <div class="grid g-main" style="margin-top:16px">
      <div class="card">
        <div class="card-h"><h2>Actividad reciente</h2><span class="sub">Resultado(estado, datos, mensaje)</span></div>
        <div class="card-b"><ul class="feed">
          ${S.actividad.map((a) => `<li>
            <span class="fi" style="background:var(--${a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err"}-soft);color:var(--${a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err"})">${I[a.tipo === "ok" ? "ok" : a.tipo === "revisar" ? "warn" : "err"]}</span>
            <div><div class="row wrap"><span class="ft">${esc(a.titulo)}</span>${badgeCat(a.cat)}</div><div class="fm">${esc(a.mensaje)}</div></div>
            <span class="fw">${esc(a.cuando)}</span></li>`).join("")}
        </ul></div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-h"><h3>Clasificación acumulada</h3></div>
          <div class="card-b">
            <div style="display:flex;height:10px;border-radius:6px;overflow:hidden;background:var(--line-2)">
              ${Object.entries(porCat).map(([k, v]) => `<span title="${k}: ${v}" style="width:${(v / totalCat) * 100}%;background:${colores[k]}"></span>`).join("")}
            </div>
            <div class="grid g-2" style="gap:8px;margin-top:12px">
              ${Object.entries(porCat).map(([k, v]) => `<div class="row small"><span style="width:10px;height:10px;border-radius:3px;background:${colores[k]}"></span>${k}<b class="right">${v}</b></div>`).join("")}
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-h"><h3>Control de gasto IA</h3><span class="sub right">${ia.proveedor === "ollama" ? "local · gratis" : "nube"}</span></div>
          <div class="card-b stack" style="gap:12px">
            ${barra("Llamadas", ia.llamadas, ia.maxLlamadas, `${ia.llamadas} / ${ia.maxLlamadas}`)}
            ${barra("Gasto", ia.gastoUsd, ia.limiteGastoUsd, `$${ia.gastoUsd.toFixed(3)} / $${ia.limiteGastoUsd.toFixed(2)} USD`)}
            <div class="small muted">Toda llamada pasa por <code>src/servicios/ia.py</code>; al llegar al límite el archivo se resguarda en revisar/.</div>
          </div>
        </div>
      </div>
    </div>`;
  }
  const kpi = (lbl, val, foot, ico, bg, fg) => `<div class="card kpi"><span class="ico" style="background:${bg};color:${fg}">${ico}</span><div class="lbl">${lbl}</div><div class="val">${val}</div><div class="foot">${foot}</div></div>`;
  const barra = (lbl, v, max, txt) => {
    const pct = Math.min(100, (v / (max || 1)) * 100);
    return `<div><div class="row small"><span class="muted">${lbl}</span><span class="right mono">${txt}</span></div><div class="meter-bar" style="width:100%;height:8px;margin-top:6px"><span style="width:${pct}%;background:${pct > 85 ? "var(--err)" : pct > 60 ? "var(--warn)" : "var(--accent)"}"></span></div></div>`;
  };

  // ----- Entrada y proceso -----
  function vProcesar() {
    const p = pendientes();
    return `
    <div class="grid g-main">
      <div class="stack">
        <div class="drop" id="drop" tabindex="0" role="button" aria-label="Agregar archivos a entrada">
          ${I.up}
          <div class="big">Arrastra aquí facturas, tickets o documentos</div>
          <div class="muted small">o haz clic para elegirlos · se guardan en <code>entrada/</code> sin sobrescribir</div>
          <div class="types"><span class="badge b-neutral">.pdf</span><span class="badge b-neutral">.png .jpg</span><span class="badge b-neutral">.txt .md</span></div>
        </div>
        <div class="card">
          <div class="card-h"><h2>Cola de entrada/</h2><span class="sub">${S.cola.length} archivo(s) · ${p} pendiente(s)</span>
            <div class="right row">
              <button class="btn sm ghost" data-act="muestras" title="Vuelve a cargar los 5 archivos de pruebas/archivos_prueba/">Cargar muestras</button>
              <button class="btn sm ghost" data-act="limpiar" ${S.procesando ? "disabled" : ""}>Ocultar terminados</button>
              <button class="btn primary sm" data-act="ejecutar" ${S.procesando || !p ? "disabled" : ""}>${S.procesando ? '<span class="spinner"></span> Procesando…' : `${I.play} Ejecutar Oficina Automática`}</button>
            </div>
          </div>
          <div class="card-b"><div class="queue" id="queue"></div></div>
        </div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-h"><h3>Modo vigilancia</h3>
            <label class="switch right"><input type="checkbox" data-act="vigilancia" ${S.vigilancia ? "checked" : ""}><span></span></label>
          </div>
          <div class="card-b small muted">Equivale a <code>python main.py --watch</code>: cada archivo que llegue a <code>entrada/</code> se procesa al momento con watchdog.</div>
        </div>
        <div class="card">
          <div class="card-h"><h3>Qué pasa con cada archivo</h3></div>
          <div class="card-b">
            <ol class="rules">
              <li><span><b>Organizador</b> pide a Qwen la categoría y su confianza. Si es menor a ${S.ia.umbralConfianza.toFixed(2)} o la extensión no es soportada → <span class="badge b-revisar">revisar</span></span></li>
              <li><span><b>Facturas y tickets</b> se leen como texto (pdfplumber) o imagen (Qwen-VL) y se valida que cuadren los montos.</span></li>
              <li><span><b>Documentos</b> largos se dividen en bloques y se sintetizan en 10 líneas + 5 preguntas.</span></li>
              <li><span>Los duplicados (mismo hash o proveedor + total + fecha) no se vuelven a registrar.</span></li>
              <li><span>Ningún archivo se borra: si algo falla, se resguarda en <code>procesados/revisar/</code>.</span></li>
            </ol>
          </div>
        </div>
      </div>
    </div>`;
  }

  function pintarCola() {
    const q = $("#queue");
    if (!q) return;
    if (!S.cola.length) {
      q.innerHTML = `<div class="empty">${I.ok}<div style="margin-top:8px">entrada/ está vacía. Arrastra archivos o usa «Cargar muestras».</div></div>`;
      return;
    }
    const nombresPaso = ["Organizador", "Lector / Resumen", "Guardar resultado"];
    q.innerHTML = S.cola.map((it) => {
      const [cls, lbl] = tipoIcono(it.nombre);
      const conf = it.confianza != null ? `<span class="conf">confianza <span class="conf-bar"><span class="${it.confianza < S.ia.umbralConfianza ? "low" : ""}" style="width:${it.confianza * 100}%"></span></span> ${it.confianza.toFixed(2)}</span>` : "";
      const est = it.estado === "pendiente" ? '<span class="badge b-neutral">pendiente</span>' : it.estado === "running" ? '<span class="badge b-facturas"><span class="spinner"></span> procesando</span>' : badgeEstado(it.estado);
      const pasos = it.estado === "pendiente" ? "" : `<div class="steps">${it.pasos.map((p, i) => {
        const st = p.st || "";
        const ic = st === "active" ? '<span class="spinner"></span>' : st === "done" ? I.ok.replace("<svg", '<svg width="13" height="13"') : st === "warn" ? I.warn.replace("<svg", '<svg width="13" height="13"') : st === "err" ? I.err.replace("<svg", '<svg width="13" height="13"') : "";
        return `<div class="step ${st}">${ic}<span>${esc(p.txt || nombresPaso[i])}</span></div>`;
      }).join("")}</div>`;
      return `<div class="qitem ${it.estado === "running" ? "running" : ""}">
        <div class="qhead"><span class="ficon ${cls}">${lbl}</span>
          <div style="min-width:0;flex:1"><div class="qname">${esc(it.nombre)}</div><div class="qmeta row wrap">${tamano(it.tam)} ${it.categoria ? badgeCat(it.categoria) : ""} ${conf}</div></div>
          ${est}
        </div>${pasos}
        ${it.mensaje ? `<div class="qmsg">${esc(it.mensaje)}</div>` : ""}
      </div>`;
    }).join("");
  }

  // ----- Gastos -----
  function gastosFiltrados() {
    const q = S.filtroGastos.q.trim().toLowerCase();
    return S.gastos
      .map((g, i) => ({ ...g, i }))
      .filter((g) => S.filtroGastos.tipo === "todos" || (S.filtroGastos.tipo === "tickets" ? g.categoria === "tickets" : g.categoria !== "tickets"))
      .filter((g) => !q || g.proveedor.toLowerCase().includes(q) || g.archivo.toLowerCase().includes(q))
      .sort((a, b) => b.fecha.localeCompare(a.fecha));
  }
  function vGastos() {
    const filas = gastosFiltrados();
    const tot = (k) => filas.reduce((a, g) => a + g[k], 0);
    if (S.gastoSel == null && S.gastos.length) S.gastoSel = filas[0]?.i ?? null;
    const sel = S.gastos[S.gastoSel];
    const html = `
    <div class="grid g-4">
      ${kpi("Total acumulado", dinero(S.gastos.reduce((a, g) => a + g.total, 0)), "suma de la columna Total", I.receipt, "var(--ok-soft)", "var(--ok)")}
      ${kpi("Impuestos (IVA)", dinero(S.gastos.reduce((a, g) => a + g.impuestos, 0)), "acreditable estimado", I.receipt, "var(--accent-soft)", "var(--accent)")}
      ${kpi("Facturas", S.gastos.filter((g) => g.categoria !== "tickets").length, "en procesados/facturas/", I.receipt, "var(--accent-soft)", "var(--accent)")}
      ${kpi("Tickets", S.gastos.filter((g) => g.categoria === "tickets").length, "en procesados/tickets/", I.receipt, "#e2f4f6", "#0f7f8c")}
    </div>
    <div class="grid g-main" style="margin-top:16px">
      <div class="card" style="overflow:hidden">
        <div class="toolbar">
          <div class="search">${I.search}<input class="input" id="qGastos" placeholder="Buscar proveedor o archivo" value="${esc(S.filtroGastos.q)}"></div>
          <div class="seg">${["todos", "facturas", "tickets"].map((t) => `<button data-tipo="${t}" class="${S.filtroGastos.tipo === t ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div>
          <button class="btn sm right" data-act="exportar">${I.down} Exportar CSV</button>
        </div>
        <div class="table-wrap"><table>
          <thead><tr><th>Fecha</th><th>Proveedor</th><th class="num">Subtotal</th><th class="num">Impuestos</th><th class="num">Total</th><th>Cuadra</th></tr></thead>
          <tbody>${filas.length ? filas.map((g) => `<tr class="click ${g.i === S.gastoSel ? "sel" : ""} ${g.nuevo ? "new" : ""}" data-gasto="${g.i}">
            <td class="mono">${g.fecha}</td>
            <td><div style="font-weight:600">${esc(g.proveedor)}</div><div class="small muted">${esc(g.archivo)}</div></td>
            <td class="num">${num.format(g.subtotal)}</td><td class="num">${num.format(g.impuestos)}</td><td class="num"><b>${num.format(g.total)}</b></td>
            <td>${cuadra(g) ? '<span class="badge b-ok">✓ ±$0.01</span>' : '<span class="badge b-error">descuadre</span>'}</td></tr>`).join("") : `<tr><td colspan="6"><div class="empty">Sin resultados para este filtro.</div></td></tr>`}</tbody>
          <tfoot><tr><td colspan="2">${filas.length} registro(s)</td><td class="num">${num.format(tot("subtotal"))}</td><td class="num">${num.format(tot("impuestos"))}</td><td class="num">${num.format(tot("total"))}</td><td></td></tr></tfoot>
        </table></div>
      </div>
      <div class="detail">${sel ? detalleGasto(sel) : `<div class="card"><div class="empty">Selecciona un registro.</div></div>`}</div>
    </div>`;
    S.gastos.forEach((g) => delete g.nuevo);
    return html;
  }
  function detalleGasto(g) {
    return `<div class="card">
      <div class="card-h"><h3>${esc(g.proveedor)}</h3>${badgeCat(g.categoria === "tickets" ? "tickets" : "facturas")}</div>
      <div class="card-b stack">
        <div class="doc-preview" aria-hidden="true">
          <div style="font-weight:700;font-size:11px;color:#333">${esc(g.proveedor)}</div>
          <div class="l" style="width:60%"></div><div class="l" style="width:40%"></div>
          <div style="height:10px"></div>
          <div class="l"></div><div class="l" style="width:85%"></div><div class="l" style="width:92%"></div><div class="l" style="width:70%"></div>
          <div style="margin-top:auto;display:flex;flex-direction:column;align-items:flex-end;gap:3px">
            <span>Subtotal ${num.format(g.subtotal)}</span><span>IVA ${num.format(g.impuestos)}</span><span class="hl">Total ${num.format(g.total)}</span>
          </div>
        </div>
        <div class="math">
          <div class="ln"><span>Subtotal</span><span>${num.format(g.subtotal)}</span></div>
          <div class="ln"><span>+ Impuestos</span><span>${num.format(g.impuestos)}</span></div>
          <div class="ln eq"><span>= Calculado</span><span>${num.format(r2(g.subtotal + g.impuestos))}</span></div>
          <div class="ln"><span>Total leído</span><span>${num.format(g.total)}</span></div>
          <div class="ln" style="color:var(--${cuadra(g) ? "ok" : "err"})"><span>${cuadra(g) ? "✓ Cuadra" : "✗ No cuadra"}</span><span>Δ ${num.format(Math.abs(r2(g.total - g.subtotal - g.impuestos)))}</span></div>
        </div>
        <dl class="kv">
          <dt>Fecha</dt><dd class="mono">${g.fecha}</dd>
          <dt>Archivo origen</dt><dd class="mono">${esc(g.archivo)}</dd>
          <dt>Lectura</dt><dd>${esc(g.lectura || "Texto directo (pdfplumber)")}</dd>
          <dt>Hash</dt><dd class="mono">${esc(g.hash)}…</dd>
          <dt>Registrado en</dt><dd class="mono">${esc(g.registrado)}</dd>
        </dl>
      </div>
    </div>`;
  }

  // ----- Resúmenes -----
  function vResumenes() {
    const ids = S.ordenResumenes;
    if (!ids.length) return `<div class="card"><div class="empty">Aún no hay resúmenes en salida/resumenes/.</div></div>`;
    if (!ids.includes(S.resumenSel)) S.resumenSel = ids[0];
    const r = S.resumenes[S.resumenSel];
    const vistas = S.vistas[S.resumenSel] || new Set();
    S.vistas[S.resumenSel] = vistas;
    return `
    <div class="grid" style="grid-template-columns:minmax(0,320px) minmax(0,1fr)" id="resGrid">
      <div class="card" style="align-self:start;overflow:hidden">
        <div class="card-h" style="padding-bottom:12px"><h3>Documentos resumidos</h3><span class="sub right">${ids.length}</span></div>
        <div class="doclist">${ids.map((id) => {
          const x = S.resumenes[id];
          const [cls, lbl] = tipoIcono(x.archivo);
          return `<div class="docitem ${id === S.resumenSel ? "on" : ""}" data-res="${esc(id)}"><span class="ficon ${cls}">${lbl}</span><div style="min-width:0"><div class="qname">${esc(x.titulo)}</div><div class="qmeta">${esc(x.salida)} · ${esc(x.creado || "")}</div></div></div>`;
        }).join("")}</div>
      </div>
      <div class="card reader">
        <div class="card-b">
          <div class="row wrap" style="margin-bottom:6px">${badgeCat("documentos")}<span class="small muted">Origen <code>${esc(r.archivo)}</code> · ${r.bloques} bloque(s) · ${r.lineas.length} líneas</span>
            <div class="right row"><button class="btn sm" data-act="copiar-md">${I.copy} Copiar Markdown</button><button class="btn sm" data-act="bajar-md">${I.down} .md</button></div>
          </div>
          <h2>${esc(r.titulo)}</h2>
          <div class="small muted">Resumen (10 líneas)</div>
          <ol class="lines">${r.lineas.map((l) => `<li><span>${esc(l)}</span></li>`).join("")}</ol>
          <div class="row" style="margin-top:22px"><h3 style="margin:0;font-size:15px">5 preguntas de estudio</h3><span class="progress-pill" id="qaProg">${vistas.size}/5 respondidas</span>
            <button class="btn sm ghost right" data-act="toggle-qa">Mostrar todas</button></div>
          ${r.preguntas.map(([q, a], i) => `<details class="qa" data-qa="${i}" ${vistas.has(i) ? "open" : ""}><summary><span class="qn">${i + 1}</span><span>${esc(q)}</span><span class="chev">${I.chev}</span></summary><div class="ans">${esc(a)}</div></details>`).join("")}
        </div>
      </div>
    </div>`;
  }
  function markdownDe(r) {
    return [`# ${r.titulo}`, "", `> Archivo origen: \`${r.archivo}\``, "", "## Resumen (10 líneas)", "", r.lineas.join("\n"), "", "## 5 Preguntas de estudio y respuestas", "",
      ...r.preguntas.flatMap(([q, a], i) => [`**${i + 1}. ${q}**`, `Respuesta: ${a}`, ""])].join("\n").trim() + "\n";
  }
  function descargar(nombre, contenido, tipo) {
    const url = URL.createObjectURL(new Blob([contenido], { type: tipo }));
    const a = Object.assign(document.createElement("a"), { href: url, download: nombre });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ----- Revisión humana -----
  function vRevisar() {
    const lista = S.revisar;
    return `
    <div class="grid g-main">
      <div class="card" style="align-self:start">
        <div class="card-h"><h2>Pendientes de revisión</h2><span class="sub">${lista.length} archivo(s) en procesados/revisar/</span></div>
        <div style="margin-top:12px">${lista.length ? lista.map(tarjetaRevision).join("") : `<div class="empty">${I.ok}<div style="margin-top:8px;font-weight:600;color:var(--ink)">Nada pendiente</div><div class="small">Todo lo procesado cuadró y se clasificó con confianza.</div></div>`}</div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-h"><h3>¿Por qué llega algo aquí?</h3></div>
          <div class="card-b small">
            <div class="row" style="margin-bottom:8px"><span class="badge b-revisar">confianza</span><span class="muted">El organizador dudó (&lt; ${S.ia.umbralConfianza.toFixed(2)}).</span></div>
            <div class="row" style="margin-bottom:8px"><span class="badge b-revisar">descuadre</span><span class="muted">Subtotal + impuestos ≠ total.</span></div>
            <div class="row" style="margin-bottom:8px"><span class="badge b-revisar">formato</span><span class="muted">Extensión no soportada o archivo vacío.</span></div>
            <div class="row"><span class="badge b-error">error</span><span class="muted">Falló la IA o se alcanzó el límite.</span></div>
          </div>
        </div>
        <div class="card">
          <div class="card-h"><h3>Revisados</h3><span class="sub right">${S.revisados.length}</span></div>
          <div class="card-b small">${S.revisados.length ? `<ul class="feed">${S.revisados.map((r) => `<li><span class="fi" style="background:var(--ok-soft);color:var(--ok)">${I.ok}</span><div><div class="ft">${esc(r.nombre)}</div><div class="fm">${esc(r.resolucion)}</div></div><span class="fw">${esc(r.cuando)}</span></li>`).join("")}</ul>` : '<span class="muted">Las decisiones que tomes aparecerán aquí. El archivo original nunca se borra.</span>'}</div>
        </div>
      </div>
    </div>`;
  }
  function tarjetaRevision(r) {
    const [cls, lbl] = tipoIcono(r.nombre);
    const tipoBadge = r.tipo === "error" ? '<span class="badge b-error">error</span>' : `<span class="badge b-revisar">${esc(r.tipo)}</span>`;
    let acciones = "";
    if (r.tipo === "descuadre") {
      const f = S.correcciones[r.id] || { ...r.factura };
      S.correcciones[r.id] = f;
      const ok = cuadra(f);
      acciones = `<div class="fixform" data-fix="${r.id}">
        <label>Subtotal<input class="input mono" data-k="subtotal" inputmode="decimal" value="${f.subtotal.toFixed(2)}"></label>
        <label>Impuestos<input class="input mono" data-k="impuestos" inputmode="decimal" value="${f.impuestos.toFixed(2)}"></label>
        <label>Total<input class="input mono" data-k="total" inputmode="decimal" value="${f.total.toFixed(2)}"></label>
        <div class="check-live" data-check="${r.id}" style="color:var(--${ok ? "ok" : "err"})">${ok ? "✓ Ahora cuadra" : `✗ Δ ${num.format(Math.abs(r2(f.total - f.subtotal - f.impuestos)))}`}</div>
      </div>
      <div class="row wrap" style="margin-top:12px">
        <button class="btn primary sm" data-act="registrar" data-id="${r.id}" ${ok ? "" : "disabled"}>${I.ok} Registrar corregida en gastos.xlsx</button>
        <button class="btn sm ghost" data-act="resolver" data-id="${r.id}">Marcar revisado sin registrar</button>
      </div>`;
    } else if (r.tipo === "confianza") {
      acciones = `<div class="row wrap" style="margin-top:12px"><span class="small muted">Reclasificar como:</span>
        <button class="btn sm" data-act="reclasificar" data-cat="facturas" data-id="${r.id}">Factura</button>
        <button class="btn sm" data-act="reclasificar" data-cat="tickets" data-id="${r.id}">Ticket</button>
        <button class="btn sm" data-act="reclasificar" data-cat="documentos" data-id="${r.id}">Documento</button>
        <button class="btn sm ghost" data-act="resolver" data-id="${r.id}">No es de oficina</button></div>`;
    } else {
      acciones = `<div class="row wrap" style="margin-top:12px">
        ${r.tipo === "error" ? `<button class="btn sm" data-act="reintentar" data-id="${r.id}">Reintentar procesamiento</button>` : ""}
        <button class="btn sm ghost" data-act="resolver" data-id="${r.id}">Marcar revisado (se queda en revisar/)</button></div>`;
    }
    return `<div class="rcard">
      <div class="qhead"><span class="ficon ${cls}">${lbl}</span>
        <div style="min-width:0;flex:1"><div class="qname">${esc(r.nombre)}</div><div class="qmeta">Detectado por ${esc(r.etapa)} · ${esc(r.cuando)}${r.confianza != null ? ` · confianza ${r.confianza.toFixed(2)}` : ""}</div></div>
        ${tipoBadge}
      </div>
      <div class="reason ${r.tipo === "error" ? "err" : ""}">${I.warn}<span>${esc(r.motivo)}</span></div>
      ${acciones}
    </div>`;
  }
  function resolver(id, resolucion) {
    const i = S.revisar.findIndex((r) => r.id === id);
    if (i < 0) return null;
    const [r] = S.revisar.splice(i, 1);
    S.revisados.unshift({ nombre: r.nombre, resolucion, cuando: ahora().slice(11) });
    return r;
  }

  // ----- Configuración -----
  function vConfig() {
    const ia = S.ia;
    const m = ia.proveedor === "ollama" ? ia.ollama : ia.dashscope;
    return `
    <div class="grid g-main">
      <div class="stack">
        <div class="card">
          <div class="card-h"><h2>Proveedor de IA</h2><span class="sub">IA_PROVEEDOR</span></div>
          <div class="card-b grid g-2">
            <label class="opt ${ia.proveedor === "ollama" ? "on" : ""}"><input type="radio" name="prov" value="ollama" ${ia.proveedor === "ollama" ? "checked" : ""}><div><div class="t">Ollama (local)</div><div class="small muted">Gratis y privado. Los archivos no salen del equipo.</div><div class="small mono" style="margin-top:6px">${esc(ia.ollama.url)}</div></div></label>
            <label class="opt ${ia.proveedor === "dashscope" ? "on" : ""}"><input type="radio" name="prov" value="dashscope" ${ia.proveedor === "dashscope" ? "checked" : ""}><div><div class="t">DashScope (nube)</div><div class="small muted">Respaldo cuando no hay GPU local. Tiene costo por llamada.</div><div class="small mono" style="margin-top:6px">DASHSCOPE_API_KEY ••••••</div></div></label>
          </div>
          <div class="card-b grid g-2" style="padding-top:0">
            <div class="field"><label>Modelo de texto</label><input class="input mono" value="${esc(m.texto)}" data-cfg="texto"><span class="hint">Clasificación, extracción y resúmenes</span></div>
            <div class="field"><label>Modelo de visión</label><input class="input mono" value="${esc(m.vision)}" data-cfg="vision"><span class="hint">PDF escaneados y fotos de tickets</span></div>
          </div>
        </div>
        <div class="card">
          <div class="card-h"><h2>Límites de seguridad</h2><span class="sub">src/servicios/ia.py</span></div>
          <div class="card-b grid g-2">
            <div class="field"><label>Límite de gasto (USD)</label><input class="input mono" type="number" step="0.10" min="0" value="${ia.limiteGastoUsd.toFixed(2)}" data-cfg="limite"><span class="hint">IA_LIMITE_GASTO_USD</span></div>
            <div class="field"><label>Máximo de llamadas</label><input class="input mono" type="number" min="1" value="${ia.maxLlamadas}" data-cfg="max"><span class="hint">IA_MAX_LLAMADAS · usadas: ${ia.llamadas}</span></div>
            <div class="field"><label>Umbral de confianza del organizador</label><div class="range"><input type="range" min="0.3" max="0.95" step="0.05" value="${ia.umbralConfianza}" data-cfg="umbral"><b class="mono" id="umbralVal">${ia.umbralConfianza.toFixed(2)}</b></div><span class="hint">Por debajo, el archivo va a revisar/ (actual en código: 0.60)</span></div>
            <div class="field"><label>Tolerancia de cuadre</label><input class="input mono" value="± $${ia.tolerancia.toFixed(2)}" disabled><span class="hint">subtotal + impuestos = total</span></div>
          </div>
          <div class="card-b row" style="padding-top:0"><button class="btn sm" data-act="reset-ia">Reiniciar contador de llamadas</button><span class="small muted">Útil para probar qué pasa al llegar al límite: baja «Máximo de llamadas» a 25.</span></div>
        </div>
      </div>
      <div class="stack">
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
        <div class="card">
          <div class="card-h"><h3>Equivalentes en terminal</h3></div>
          <div class="card-b"><div class="math" style="font-size:12px;line-height:1.8">
            <div>$ python main.py</div><div>$ python main.py --watch</div><div>$ streamlit run app.py</div><div>$ pytest -v <span class="muted"># 146 pruebas ✓</span></div>
          </div></div>
        </div>
      </div>
    </div>`;
  }

  // ---------- eventos ----------
  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-act], [data-gasto], [data-res], [data-tipo]");
    if (!t) return;
    if (t.dataset.gasto != null) { S.gastoSel = +t.dataset.gasto; pintar(); return; }
    if (t.dataset.res != null) { S.resumenSel = t.dataset.res; pintar(); return; }
    if (t.dataset.tipo != null) { S.filtroGastos.tipo = t.dataset.tipo; S.gastoSel = null; pintar(); return; }
    const act = t.dataset.act;
    const id = t.dataset.id;
    switch (act) {
      case "ir-procesar": location.hash = "procesar"; setTimeout(procesarCola, 150); break;
      case "ejecutar": procesarCola(); break;
      case "muestras": agregarArchivos(window.DATOS.entrada.map((f) => ({ name: f.nombre, size: f.tam }))); break;
      case "limpiar": S.cola = S.cola.filter((i) => i.estado === "pendiente" || i.estado === "running"); pintar(); break;
      case "exportar": {
        const cab = ["Fecha", "Proveedor", "Subtotal", "Impuestos", "Total", "Archivo Origen", "Hash", "Registrado En"];
        const filas = S.gastos.map((g) => [g.fecha, g.proveedor, g.subtotal, g.impuestos, g.total, g.archivo, g.hash, g.registrado].map((v) => `"${String(v).replace(/"/g, '""')}"`).join(","));
        descargar("gastos.csv", "\ufeff" + [cab.join(","), ...filas].join("\n"), "text/csv");
        toast("gastos.csv exportado (en la app real: descarga de gastos.xlsx).", "info");
        break;
      }
      case "copiar-md": {
        const md = markdownDe(S.resumenes[S.resumenSel]);
        try { await navigator.clipboard.writeText(md); toast("Markdown copiado al portapapeles."); } catch { toast("No se pudo copiar; usa «.md» para descargar.", "revisar"); }
        break;
      }
      case "bajar-md": { const r = S.resumenes[S.resumenSel]; descargar(r.salida, markdownDe(r), "text/markdown"); break; }
      case "toggle-qa": {
        const set = S.vistas[S.resumenSel];
        const abrir = set.size < 5;
        $$("details.qa").forEach((d, i) => { d.open = abrir; abrir ? set.add(i) : set.delete(i); });
        $("#qaProg").textContent = `${set.size}/5 respondidas`;
        break;
      }
      case "registrar": {
        const f = S.correcciones[id];
        const r = resolver(id, `Corregida y registrada (${dinero(f.total)}).`);
        if (!r) break;
        S.gastos.push({ ...f, archivo: r.nombre, hash: hashCorto(r.nombre), registrado: ahora(), lectura: "Corrección manual", categoria: r.categoria === "tickets" ? "tickets" : "facturas", nuevo: true });
        actividad("ok", r.nombre, `Corregida a mano y registrada en gastos.xlsx (${dinero(f.total)}).`, r.categoria);
        toast(`${esc(r.nombre)} registrada en gastos.xlsx.`);
        pintar();
        break;
      }
      case "reclasificar": {
        const cat = t.dataset.cat;
        const r = resolver(id, `Reclasificada como ${cat} y reprocesada.`);
        if (!r) break;
        if (cat === "documentos") {
          const rid = "gen:" + r.nombre;
          S.resumenes[rid] = resumenGenerico(r.nombre);
          S.ordenResumenes.unshift(rid);
          S.resumenSel = rid;
          actividad("ok", r.nombre, "Reclasificada como documento; resumen generado.", "documentos");
          toast(`Resumen generado para ${esc(r.nombre)}.`);
        } else {
          const base = 862.07;
          S.gastos.push({ fecha: hoy(), proveedor: "Proveedor por confirmar", subtotal: base, impuestos: 137.93, total: 1000, archivo: r.nombre, hash: hashCorto(r.nombre), registrado: ahora(), lectura: "Imagen → visión Qwen-VL", categoria: cat, nuevo: true });
          actividad("ok", r.nombre, `Reclasificada como ${cat} y registrada en gastos.xlsx.`, cat);
          toast(`${esc(r.nombre)} movida a procesados/${cat}/ y registrada.`);
        }
        try { llamarIA(1); } catch { /* el prototipo no bloquea aquí */ }
        pintar();
        break;
      }
      case "reintentar": {
        const r = resolver(id, "Reenviada a entrada/ para reintentar.");
        if (!r) break;
        S.cola.push(nuevoItem(r.nombre, 50000));
        toast(`${esc(r.nombre)} devuelta a entrada/.`, "info");
        location.hash = "procesar";
        pintar();
        break;
      }
      case "resolver": { const r = resolver(id, "Marcada como revisada; permanece en procesados/revisar/."); if (r) toast(`${esc(r.nombre)} marcada como revisada. No se borró nada.`, "info"); pintar(); break; }
      case "reset-ia": S.ia.llamadas = 0; S.ia.gastoUsd = 0; toast("Contador de llamadas reiniciado.", "info"); pintar(); break;
    }
  });

  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches('[data-act="vigilancia"]')) { S.vigilancia = t.checked; pintarCabecera(); toast(S.vigilancia ? "Vigilando entrada/ (watchdog)." : "Vigilancia detenida.", "info"); if (S.vigilancia && pendientes()) procesarCola(); }
    if (t.name === "prov") { S.ia.proveedor = t.value; toast(`Proveedor cambiado a ${t.value === "ollama" ? "Ollama local" : "DashScope"}.`, "info"); pintar(); }
    if (t.dataset.cfg) {
      const v = t.value;
      const m = S.ia.proveedor === "ollama" ? S.ia.ollama : S.ia.dashscope;
      if (t.dataset.cfg === "texto") m.texto = v;
      if (t.dataset.cfg === "vision") m.vision = v;
      if (t.dataset.cfg === "limite") S.ia.limiteGastoUsd = Math.max(0, parseFloat(v) || 0);
      if (t.dataset.cfg === "max") S.ia.maxLlamadas = Math.max(1, parseInt(v, 10) || 1);
      pintarCabecera();
    }
  });

  document.addEventListener("input", (e) => {
    const t = e.target;
    if (t.id === "qGastos") {
      S.filtroGastos.q = t.value;
      const pos = t.selectionStart;
      S.gastoSel = null;
      pintar();
      const n = $("#qGastos"); n.focus(); n.setSelectionRange(pos, pos);
    }
    if (t.dataset.cfg === "umbral") { S.ia.umbralConfianza = parseFloat(t.value); $("#umbralVal").textContent = S.ia.umbralConfianza.toFixed(2); }
    const fix = t.closest("[data-fix]");
    if (fix) {
      const id = fix.dataset.fix;
      const f = S.correcciones[id];
      const v = parseFloat(String(t.value).replace(/[$,\s]/g, ""));
      f[t.dataset.k] = Number.isFinite(v) ? v : 0;
      const ok = cuadra(f);
      const c = $(`[data-check="${id}"]`);
      c.style.color = `var(--${ok ? "ok" : "err"})`;
      c.textContent = ok ? "✓ Ahora cuadra" : `✗ Δ ${num.format(Math.abs(r2(f.total - f.subtotal - f.impuestos)))}`;
      $(`[data-act="registrar"][data-id="${id}"]`).disabled = !ok;
    }
  });

  document.addEventListener("toggle", (e) => {
    const d = e.target;
    if (!d.matches || !d.matches("details.qa")) return;
    const set = S.vistas[S.resumenSel];
    const i = +d.dataset.qa;
    d.open ? set.add(i) : set.delete(i);
    const p = $("#qaProg"); if (p) p.textContent = `${set.size}/5 respondidas`;
  }, true);

  // arrastrar y soltar / selector de archivos
  const picker = $("#filePicker");
  document.addEventListener("click", (e) => { if (e.target.closest("#drop")) picker.click(); });
  document.addEventListener("keydown", (e) => { if (e.target.id === "drop" && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); picker.click(); } });
  picker.addEventListener("change", () => { if (picker.files.length) agregarArchivos(Array.from(picker.files)); picker.value = ""; });
  document.addEventListener("dragover", (e) => { const d = e.target.closest && e.target.closest("#drop"); if (d) { e.preventDefault(); d.classList.add("over"); } });
  document.addEventListener("dragleave", (e) => { const d = e.target.closest && e.target.closest("#drop"); if (d) d.classList.remove("over"); });
  document.addEventListener("drop", (e) => {
    const d = e.target.closest && e.target.closest("#drop");
    if (!d) return;
    e.preventDefault();
    d.classList.remove("over");
    const fs = Array.from(e.dataTransfer.files || []);
    if (fs.length) agregarArchivos(fs);
  });

  $("#watchChip").style.cursor = "pointer";
  $("#watchChip").title = "Clic para activar/desactivar --watch";
  $("#watchChip").addEventListener("click", () => {
    S.vigilancia = !S.vigilancia;
    pintarCabecera();
    if (vistaActual === "procesar") pintar();
    toast(S.vigilancia ? "Vigilando entrada/ (watchdog)." : "Vigilancia detenida.", "info");
    if (S.vigilancia && pendientes()) procesarCola();
  });

  $("#menuBtn").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  $("#nav").addEventListener("click", () => $("#sidebar").classList.remove("open"));

  function ruta() {
    const v = location.hash.replace("#", "");
    vistaActual = VISTAS[v] ? v : "panel";
    pintar();
    window.scrollTo(0, 0);
  }
  window.addEventListener("hashchange", ruta);
  ruta();

  // Responsivo de la vista de resúmenes
  const mq = window.matchMedia("(max-width: 900px)");
  const ajustar = () => { const g = $("#resGrid"); if (g) g.style.gridTemplateColumns = mq.matches ? "1fr" : "minmax(0,320px) minmax(0,1fr)"; };
  new MutationObserver(ajustar).observe($("#view"), { childList: true });
  mq.addEventListener("change", ajustar);
})();
