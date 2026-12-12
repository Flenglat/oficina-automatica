# Guía de Despliegue en la Nube, OpenRouter Gratis y Webhooks

Esta guía explica paso a paso cómo ejecutar **Oficina Automática** en la nube sin costo usando **OpenRouter** (`:free`), cómo conectar **webhooks** hacia Make, n8n o Pipedream, y cómo desplegar el contenedor Docker en **Hugging Face Spaces** o **Render**.

---

## 1. Configurar OpenRouter gratis

OpenRouter ofrece acceso gratuito a modelos Qwen con el sufijo `:free` sin necesidad de ejecutar Ollama en tu computadora ni montar GPU propia.

### Paso 1: Obtener tu API key
1. Crea una cuenta o inicia sesión en [openrouter.ai](https://openrouter.ai/).
2. Ve a **Keys** (API Keys) y haz clic en **Create Key**.
3. Copia la clave generada (empieza por `sk-or-v1-...`).

> **Nota de privacidad en capa gratuita:** En OpenRouter, algunos proveedores `:free` pueden usar los prompts para mejorar sus modelos según tu configuración de privacidad en *Settings → Privacy*. Si procesas comprobantes sensibles en producción, revisa esas opciones o usa Ollama local.

### Paso 2: Variables de entorno requeridas
Configura estas variables en tu `.env` local o en los *Secrets / Environment Variables* de tu servicio en la nube:

```dotenv
IA_PROVEEDOR=openrouter
OPENROUTER_API_KEY=sk-or-v1-tu-clave-aqui
OPENROUTER_URL=https://openrouter.ai/api/v1/chat/completions
OPENROUTER_MODELO=qwen/qwen3-8b:free
OPENROUTER_MODELO_VISION=qwen/qwen2.5-vl-7b-instruct:free
```

- `qwen/qwen3-8b:free`: se utiliza para clasificación por texto, extracción de facturas con PDF legible y generación de resúmenes.
- `qwen/qwen2.5-vl-7b-instruct:free`: se utiliza automáticamente cuando el comprobante es una imagen o un PDF escaneado sin texto seleccionable.

---

## 2. Conectar Webhooks gratis (Make, n8n o Pipedream)

Cuando un comprobante termina de procesarse, `src/servicios/webhooks.py` puede enviar un `POST` JSON automático según el destino:

| Variable | Cuándo se dispara |
| :--- | :--- |
| `WEBHOOK_FACTURAS_URL` | Comprobantes clasificados y validados como `factura`. |
| `WEBHOOK_TICKETS_URL` | Comprobantes clasificados y validados como `ticket`. |
| `WEBHOOK_REVISAR_URL` | Archivos dudosos, descuadrados o enviados a `procesados/revisar/`. |

### Variables opcionales de seguridad y envío

```dotenv
WEBHOOK_TOKEN=mi-secreto-compartido
WEBHOOK_INCLUIR_ARCHIVO=true
WEBHOOK_MAX_MB=5
WEBHOOK_TIMEOUT_SEGUNDOS=20
WEBHOOK_REINTENTOS=2
WEBHOOK_RECONFIRMAR_IA=false
```

Si defines `WEBHOOK_TOKEN`, cada petición incluirá automáticamente las cabeceras HTTP:
- `Authorization: Bearer <WEBHOOK_TOKEN>`
- `X-Webhook-Token: <WEBHOOK_TOKEN>`

### Cómo crear la URL del webhook gratis

- **Make (Integromat):**
  1. Crea un nuevo escenario y agrega el módulo **Webhooks → Custom webhook**.
  2. Crea el webhook, copia la URL `https://hook.us1.make.com/...` y pégala en `WEBHOOK_FACTURAS_URL` (o la categoría deseada).
  3. Haz clic en **Redetermine data structure** en Make y lanza una prueba desde Oficina Automática (el sistema envía un evento `oficina.prueba`).
- **n8n (Cloud o autoalojado):**
  1. Añade un nodo **Webhook** con método `POST`.
  2. Usa la **Test URL** mientras configuras y cambia a la **Production URL** al activar el flujo.
  3. Opcionalmente valida la cabecera `X-Webhook-Token` con autenticación por Header Auth.
- **Pipedream:**
  1. Crea un workflow con trigger **HTTP / Webhook (New Requests)**.
  2. Copia la URL `https://eo...m.pipedream.net` en la variable `WEBHOOK_*_URL` que necesites.

### Estructura exacta del JSON enviado (`comprobante.clasificado`)

Este es el payload exacto que genera `construir_payload_comprobante()` en `src/servicios/webhooks.py`:

```json
{
  "evento": "comprobante.clasificado",
  "tipo": "factura",
  "timestamp_utc": "2026-12-11T18:00:00.000000+00:00",
  "decision": {
    "tipo": "factura",
    "confianza": 0.96,
    "razon": "Contiene RFC, desglose de IVA y total coincidente.",
    "senales": [
      "rfc_detectado",
      "iva_desglosado"
    ],
    "origen_decision": "reglas"
  },
  "comprobante": {
    "fecha": "2026-12-10",
    "proveedor": "Papelería Central S.A. de C.V.",
    "subtotal": 1000.0,
    "impuestos": 160.0,
    "total": 1160.0,
    "categoria": "facturas",
    "archivo_origen": "factura_diciembre.pdf"
  },
  "archivo": {
    "nombre": "factura_diciembre.pdf",
    "extension": ".pdf",
    "mime_type": "application/pdf",
    "tamano_bytes": 48210,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "incluido": true,
    "contenido_base64": "JVBERi0xLjQK..."
  }
}
```

> **Notas sobre campos nulos u omitidos:**
> - Cuando el comprobante se envía a revisión manual (`tipo: "revisar"`), `comprobante` puede llegar como `null` si no se pudieron validar sus montos.
> - Si `WEBHOOK_INCLUIR_ARCHIVO=false` o el archivo supera `WEBHOOK_MAX_MB`, `archivo.incluido` será `false`, no vendrá `contenido_base64` y aparecerá `archivo.motivo_omision`.

### Qué campos mapear en tu automatización

- **Para registrar en Google Sheets, Excel Online, Airtable o Notion:**
  - Fecha: `comprobante.fecha`
  - Proveedor: `comprobante.proveedor`
  - Subtotal: `comprobante.subtotal`
  - Impuestos: `comprobante.impuestos`
  - Total: `comprobante.total`
  - Categoría / Tipo: `tipo` o `comprobante.categoria`
  - Archivo original: `archivo.nombre`
  - Identificador único anti-duplicados: `archivo.sha256`
  - Motivo de clasificación / revisión: `decision.razon` y `decision.confianza`
- **Para guardar el PDF o imagen en Google Drive, Dropbox o enviarlo por correo:**
  - Verifica que `archivo.incluido` sea `true`.
  - Decodifica de Base64 a binario el campo `archivo.contenido_base64` (en Make usa `toBinary(archivo.contenido_base64; base64)`, en n8n usa el nodo *Convert to File → Move Base64 String to File*, en Pipedream usa `Buffer.from(steps.trigger.event.body.archivo.contenido_base64, "base64")`).
  - Asigna como nombre de archivo `archivo.nombre` y MIME type `archivo.mime_type`.

---

## 3. Desplegar gratis en Hugging Face Spaces (Docker)

El `Dockerfile` del repositorio está listo para Hugging Face Spaces (usuario no-root UID `1000`, puerto `7860` y dependencias mínimas `requirements-cloud.txt`).

1. Entra a [huggingface.co/spaces](https://huggingface.co/spaces) y haz clic en **Create new Space**.
2. Configura:
   - **Space name:** por ejemplo `oficina-automatica`.
   - **Select the Space SDK:** elige **Docker** (plantilla *Blank*).
   - **Space hardware:** **CPU basic · Free**.
   - **Visibility:** **Private** (recomendado si subirás facturas propias).
3. Sube los archivos del repositorio al Space (por Git o desde la pestaña *Files*), asegurándote de no subir `.env` ni archivos personales.
4. Ve a **Settings → Variables and secrets** en tu Space:
   - En **Variables** puedes confirmar o ajustar:
     - `IA_PROVEEDOR` = `openrouter`
     - `OPENROUTER_MODELO` = `qwen/qwen3-8b:free`
     - `OPENROUTER_MODELO_VISION` = `qwen/qwen2.5-vl-7b-instruct:free`
     - `WEBHOOK_INCLUIR_ARCHIVO` = `true`
     - `WEBHOOK_MAX_MB` = `5`
   - En **Secrets** agrega tus credenciales:
     - `OPENROUTER_API_KEY` = tu clave de OpenRouter
     - `WEBHOOK_FACTURAS_URL`, `WEBHOOK_TICKETS_URL`, `WEBHOOK_REVISAR_URL` (las que uses)
     - `WEBHOOK_TOKEN` (opcional, recomendado)
5. El Space compilará la imagen con `Dockerfile` y arrancará FastAPI en el puerto `7860`. Cuando aparezca **Running**, abre la pestaña **App**.

> **Importante sobre persistencia en Spaces gratuitos:** El sistema de archivos del contenedor es efímero si el Space se reinicia o reconstruye. Conecta los webhooks para respaldar automáticamente cada factura, ticket y archivo en Google Drive / Google Sheets / Notion.

---

## 4. Desplegar gratis en Render (`render.yaml` / Docker)

El archivo `render.yaml` define el servicio web Docker listo para desplegar como **Blueprint** en Render:

1. Sube este repositorio a tu cuenta de GitHub o GitLab (sin incluir `.env`).
2. Entra a [dashboard.render.com](https://dashboard.render.com/), haz clic en **New + → Blueprint** y selecciona tu repositorio.
3. Render detectará automáticamente `render.yaml` (`runtime: docker`, `plan: free`, `healthCheckPath: /api/salud`).
4. Durante la creación del Blueprint (o después en **Environment**), rellena las variables marcadas con `sync: false`:
   - `OPENROUTER_API_KEY`
   - `WEBHOOK_FACTURAS_URL` (opcional)
   - `WEBHOOK_TICKETS_URL` (opcional)
   - `WEBHOOK_REVISAR_URL` (opcional)
   - `WEBHOOK_TOKEN` (opcional)
5. Haz clic en **Apply** para iniciar el build Docker. Render inyectará la variable `PORT` automáticamente y el `CMD` del `Dockerfile` levantará `uvicorn escritorio.servidor:app` escuchando en `0.0.0.0:${PORT:-7860}`.
6. Cuando el health check `/api/salud` responda `200 OK`, tu instancia quedará disponible en `https://<tu-servicio>.onrender.com`.

> **Nota sobre el plan gratuito de Render:** Las instancias gratuitas entran en reposo tras unos minutos sin tráfico y su disco es efímero al reiniciar o redesplegar. Usa webhooks si necesitas conservar registros y archivos fuera del contenedor.
