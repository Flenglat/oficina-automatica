/* Datos ficticios del prototipo. Reflejan los contratos reales del proyecto:
 * - Resultado(estado ∈ {ok, revisar, error}, datos, mensaje)
 * - Organizador: {categoria, confianza, razon, ruta_destino}; umbral de confianza 0.60
 * - gastos.xlsx: Fecha, Proveedor, Subtotal, Impuestos, Total, Archivo Origen, Hash, Registrado En
 * - Resumen: título + 10 líneas + 5 preguntas con respuesta (salida/resumenes/*.md)
 */
window.DATOS = {
  ia: {
    proveedor: "ollama",
    ollama: { url: "Ollama local (puerto 11434)", texto: "qwen2.5:7b", vision: "qwen2.5vl:7b" },
    dashscope: { texto: "qwen-plus", vision: "qwen-vl-plus" },
    limiteGastoUsd: 1.0,
    maxLlamadas: 100,
    llamadas: 23,
    gastoUsd: 0.0,
    umbralConfianza: 0.6,
    tolerancia: 0.01,
  },

  entrada: [
    { nombre: "factura_texto_real.pdf", tam: 48213 },
    { nombre: "factura_escaneada_real.pdf", tam: 812345 },
    { nombre: "ticket_cafe_real.png", tam: 233190 },
    { nombre: "apuntes_arquitectura_largo.txt", tam: 61877 },
    { nombre: "archivo_dudoso.dat", tam: 1024 },
  ],

  /* Lo que "responde" el pipeline para cada archivo de muestra (pruebas/archivos_prueba/). */
  escenarios: {
    "factura_texto_real.pdf": {
      categoria: "facturas", confianza: 0.94, razon: "Contiene RFC, folio fiscal y desglose de IVA.",
      lectura: "Texto directo (pdfplumber)", estado: "ok",
      factura: { fecha: "2026-12-02", proveedor: "Papelería Lumen S.A. de C.V.", subtotal: 1250.0, impuestos: 200.0, total: 1450.0 },
      mensaje: "Factura registrada en gastos.xlsx.",
    },
    "factura_escaneada_real.pdf": {
      categoria: "facturas", confianza: 0.88, razon: "PDF escaneado con encabezado de factura y totales.",
      lectura: "Imagen → visión Qwen-VL", estado: "ok",
      factura: { fecha: "2026-12-05", proveedor: "Telecomunicaciones del Bajío", subtotal: 689.66, impuestos: 110.34, total: 800.0 },
      mensaje: "Factura registrada en gastos.xlsx.",
    },
    "ticket_cafe_real.png": {
      categoria: "tickets", confianza: 0.91, razon: "Ticket de punto de venta con total y propina.",
      lectura: "Imagen → visión Qwen-VL", estado: "ok",
      factura: { fecha: "2026-12-09", proveedor: "Café La Molienda", subtotal: 146.55, impuestos: 23.45, total: 170.0 },
      mensaje: "Factura registrada en gastos.xlsx.",
    },
    "apuntes_arquitectura_largo.txt": {
      categoria: "documentos", confianza: 0.97, razon: "Texto largo de apuntes académicos.",
      lectura: "Dividido en 4 bloques → síntesis", estado: "ok",
      resumenId: "arq",
      mensaje: "Resumen guardado en apuntes_arquitectura_largo_resumen.md.",
    },
    "archivo_dudoso.dat": {
      categoria: "revisar", confianza: null, razon: "",
      estado: "revisar", etapaFalla: "organizador",
      motivo: "Extensión .dat no soportada; enviado a revisar/.",
    },
  },

  gastos: [
    { fecha: "2026-11-18", proveedor: "Oficinas y Muebles del Centro", subtotal: 4310.34, impuestos: 689.66, total: 5000.0, archivo: "factura_escritorio_nov.pdf", hash: "9f2c1a7e44b0", registrado: "2026-11-18 10:42", lectura: "Texto directo (pdfplumber)" },
    { fecha: "2026-11-22", proveedor: "CFE Suministrador de Servicios Básicos", subtotal: 862.07, impuestos: 137.93, total: 1000.0, archivo: "recibo_luz_nov.pdf", hash: "1be803dd9a21", registrado: "2026-11-23 09:05", lectura: "Texto directo (pdfplumber)" },
    { fecha: "2026-11-29", proveedor: "Gasolinera Las Torres", subtotal: 603.45, impuestos: 96.55, total: 700.0, archivo: "ticket_gasolina.jpg", hash: "77acd02f5e19", registrado: "2026-11-29 18:31", lectura: "Imagen → visión Qwen-VL", categoria: "tickets" },
    { fecha: "2026-12-01", proveedor: "Amazon México Servicios", subtotal: 1723.28, impuestos: 275.72, total: 1999.0, archivo: "factura_toner.pdf", hash: "c04e9b1f8a6d", registrado: "2026-12-01 12:14", lectura: "Texto directo (pdfplumber)" },
  ],

  resumenes: {
    arq: {
      titulo: "Apuntes de Arquitectura de Software",
      archivo: "apuntes_arquitectura_largo.txt",
      salida: "apuntes_arquitectura_largo_resumen.md",
      bloques: 4,
      lineas: [
        "La arquitectura de software define la estructura de alto nivel de un sistema y las decisiones difíciles de cambiar.",
        "Separar responsabilidades en capas (núcleo, servicios, módulos) reduce el acoplamiento y facilita las pruebas.",
        "El núcleo del dominio no debe depender de detalles de infraestructura como bases de datos o APIs externas.",
        "Los contratos explícitos entre módulos permiten que equipos distintos trabajen en paralelo sin conflictos.",
        "Un único punto de acceso a servicios externos centraliza límites, costos y manejo de errores.",
        "Los patrones como pipeline encadenan pasos independientes y hacen visible el flujo de datos.",
        "Diseñar para el fallo implica aislar errores por elemento y nunca perder información del usuario.",
        "Las pruebas automatizadas con dobles (fakes) validan la lógica sin depender de servicios costosos.",
        "La documentación de decisiones (ADR) conserva el porqué detrás de cada elección arquitectónica.",
        "Una buena arquitectura evoluciona: se revisa con métricas, retroalimentación y refactorizaciones pequeñas.",
      ],
      preguntas: [
        ["¿Por qué el núcleo del dominio no debe importar servicios de infraestructura?", "Para que la lógica de negocio sea estable, fácil de probar y no cambie cuando se sustituye una base de datos, API o proveedor."],
        ["¿Qué ventaja ofrece centralizar las llamadas externas en un solo servicio?", "Permite controlar en un único lugar el gasto, el número máximo de llamadas, los reintentos y los errores."],
        ["¿Qué significa 'diseñar para el fallo'?", "Asumir que cualquier paso puede fallar, aislar el error del resto del proceso y resguardar los datos en lugar de perderlos."],
        ["¿Para qué sirven los dobles de prueba (fakes)?", "Simulan dependencias costosas o lentas, como un modelo de IA, para verificar la lógica de forma rápida y determinista."],
        ["¿Qué es un ADR y por qué es útil?", "Un Architecture Decision Record documenta el contexto, la decisión y sus consecuencias, preservando el razonamiento para el equipo futuro."],
      ],
      creado: null,
    },
    contrato: {
      titulo: "Contrato de arrendamiento — oficina 3B",
      archivo: "contrato_arrendamiento.pdf",
      salida: "contrato_arrendamiento_resumen.md",
      bloques: 2,
      lineas: [
        "El contrato arrienda la oficina 3B por un periodo de 12 meses a partir del 1 de enero de 2027.",
        "La renta mensual es de $12,500 MXN más IVA, pagadera los primeros cinco días de cada mes.",
        "Se entrega un depósito en garantía equivalente a un mes de renta, reembolsable al finalizar.",
        "El arrendatario cubre luz, internet y mantenimiento menor; el arrendador, el predial.",
        "Cualquier modificación física requiere autorización por escrito del arrendador.",
        "El retraso en el pago genera un interés moratorio del 2% mensual sobre el saldo vencido.",
        "Ambas partes pueden terminar el contrato con 60 días de aviso por escrito.",
        "El inmueble se entrega pintado y con instalaciones funcionando, según el inventario anexo.",
        "El subarrendamiento está prohibido sin consentimiento expreso.",
        "Las controversias se resolverán ante los tribunales de la ciudad de Querétaro.",
      ],
      preguntas: [
        ["¿Cuál es la duración del contrato?", "12 meses, del 1 de enero al 31 de diciembre de 2027."],
        ["¿Cuánto es la renta y cuándo se paga?", "$12,500 MXN más IVA, dentro de los primeros cinco días de cada mes."],
        ["¿Qué gastos corresponden al arrendatario?", "Luz, internet y mantenimiento menor."],
        ["¿Qué ocurre si se paga tarde?", "Se cobra un interés moratorio del 2% mensual sobre el saldo vencido."],
        ["¿Con cuánta anticipación se puede terminar el contrato?", "Con 60 días de aviso por escrito."],
      ],
      creado: "2026-12-03 16:20",
    },
    minuta: {
      titulo: "Minuta de reunión — reparto de módulos",
      archivo: "minuta_reunion_equipo.txt",
      salida: "minuta_reunion_equipo_resumen.md",
      bloques: 1,
      lineas: [
        "El equipo acordó dividir el proyecto en tres módulos: organizador, lector de facturas y resúmenes.",
        "Cada integrante trabajará solo en su carpeta dentro de src/modulos/ y en una rama propia.",
        "Los archivos compartidos (core, servicios, requirements) se modifican solo tras coordinarlo.",
        "Toda llamada a la IA pasará por src/servicios/ia.py para controlar gasto y límites.",
        "Se usará Qwen local con Ollama y DashScope como respaldo en la nube.",
        "Cada módulo devolverá un Resultado con estado ok, revisar o error.",
        "El programa nunca borrará archivos: lo dudoso se moverá a procesados/revisar/.",
        "Las pruebas usarán una IA falsa para no gastar llamadas reales.",
        "La integración a main será por Pull Request, verificando pytest antes del merge.",
        "La próxima reunión revisará la interfaz visual que integre los tres módulos.",
      ],
      preguntas: [
        ["¿Cuántos módulos tiene el proyecto y cuáles son?", "Tres: organizador, lector de facturas y generador de resúmenes."],
        ["¿Dónde deben pasar todas las llamadas a IA?", "Por src/servicios/ia.py."],
        ["¿Qué estados puede devolver un módulo?", "ok, revisar o error."],
        ["¿Qué pasa con un archivo dudoso?", "Se mueve a procesados/revisar/; nunca se borra."],
        ["¿Cómo se integra el trabajo a main?", "Mediante Pull Request, tras verificar que pytest pase."],
      ],
      creado: "2026-11-27 11:02",
    },
  },

  revisar: [
    {
      id: "r1", nombre: "factura_imprenta_dic.pdf", tipo: "descuadre", etapa: "lector de facturas",
      cuando: "2026-12-08 13:47", categoria: "facturas",
      motivo: "Validación fallida → revisar/: subtotal + impuestos (1,450.00) ≠ total (1,453.20); diferencia de $3.20 supera la tolerancia de ±$0.01.",
      factura: { fecha: "2026-12-07", proveedor: "Imprenta Rápida Arcoíris", subtotal: 1250.0, impuestos: 200.0, total: 1453.2 },
    },
    {
      id: "r2", nombre: "cotizacion_o_factura.jpg", tipo: "confianza", etapa: "organizador",
      cuando: "2026-12-09 09:12", categoria: "revisar", confianza: 0.42,
      motivo: "Baja confianza o categoría dudosa (parece una cotización, no una factura); enviado a revisar/.",
    },
  ],

  actividad: [
    { tipo: "revisar", titulo: "cotizacion_o_factura.jpg", mensaje: "Confianza 0.42 < 0.60 → revisar/", cuando: "ayer", cat: "revisar" },
    { tipo: "revisar", titulo: "factura_imprenta_dic.pdf", mensaje: "Descuadre de $3.20 → revisar/", cuando: "hace 2 días", cat: "facturas" },
    { tipo: "ok", titulo: "contrato_arrendamiento.pdf", mensaje: "Resumen guardado en contrato_arrendamiento_resumen.md.", cuando: "hace 7 días", cat: "documentos" },
    { tipo: "ok", titulo: "factura_toner.pdf", mensaje: "Factura registrada en gastos.xlsx ($1,999.00).", cuando: "hace 9 días", cat: "facturas" },
  ],
};
