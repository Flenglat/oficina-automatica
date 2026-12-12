# Guía de Despliegue en la Nube, IA Gratis y Webhooks

Esta guía explica paso a paso cómo ejecutar **Oficina Automática** en la nube sin costo usando **Gemini (Google AI Studio)** u **OpenRouter**, cómo conectar **webhooks** hacia Make, n8n o Pipedream, y cómo desplegar el contenedor Docker en **Hugging Face Spaces** o **Render**.

---

## 1. Configurar la IA gratuita

Con `IA_PROVEEDOR=auto` la app elige sola: si existe `GEMINI_API_KEY` usa Gemini; si no, OpenRouter; y si no hay claves, Ollama local.

### Opción recomendada: Gemini (Google AI Studio)
1. Entra a [aistudio.google.com/apikey](https://aistudio.google.com/apikey) con tu cuenta de Google.
2. Crea una **API key** gratuita y cópiala.
3. Configura:

```dotenv
IA_PROVEEDOR=auto
GEMINI_API_KEY=tu-clave-de-google-ai-studio
GEMINI_MODELO=gemini-3.5-flash-lite
GEMINI_MODELO_VISION=gemini-3.5-flash-lite
```

El nivel gratuito de Gemini incluye visión (para tickets en foto o PDF escaneado) y cuotas diarias mucho mayores que OpenRouter; los límites exactos aparecen en tu consola de Google AI Studio.

### Alternativa: OpenRouter gratis

OpenRouter ofrece acceso a modelos con el sufijo `:free` sin necesidad de ejecutar Ollama en tu computadora ni montar GPU propia.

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
OPENROUTER_MODELO=openrouter/free
OPENROUTER_MODELO_VISION=openrouter/free
```

- `openrouter/free`: enrutador gratuito que se usa para clasificación por texto, extracción de facturas con PDF legible, visión cuando el comprobante es imagen/PDF escaneado y generación de resúmenes. La app desactiva el razonamiento interno de estos modelos para que no agoten `max_tokens` y trunquen el JSON.
- El plan gratuito de OpenRouter permite ~50 solicitudes diarias por cuenta; si se agota responde HTTP 429. Agregar USD 10 de crédito sube el límite a 1000 solicitudes gratuitas diarias.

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
     - `OPENROUTER_MODELO` = `openrouter/free`
     - `OPENROUTER_MODELO_VISION` = `openrouter/free`
     - `WEBHOOK_INCLUIR_ARCHIVO` = `true`
     - `WEBHOOK_MAX_MB` = `5`
   - En **Secrets** agrega tus credenciales:
     - `OPENROUTER_API_KEY` = tu clave de OpenRouter
     - `WEBHOOK_FACTURAS_URL`, `WEBHOOK_TICKETS_URL`, `WEBHOOK_REVISAR_URL` (las que uses)
     - `WEBHOOK_TOKEN` (opcional, recomendado)
5. El Space compilará la imagen con `Dockerfile` y arrancará FastAPI en el puerto `7860`. Cuando aparezca **Running**, abre la pestaña **App**.

> **Importante sobre persistencia en Spaces gratuitos:** El sistema de archivos del contenedor es efímero si el Space se reinicia o reconstruye. Configura **Supabase** (sección 2b abajo) para guardar gastos, resúmenes, pendientes y trazas en PostgreSQL y tus archivos en Supabase Storage, o conecta webhooks para respaldar automáticamente en Google Drive / Sheets / Notion.

---

## 2b. Persistencia y Multiusuario con Supabase (Auth + PostgreSQL + Storage)

Para habilitar cuentas multiusuario (Google + correo/contraseña), aislamiento por `user_id` (RLS) y persistencia fuera del disco efímero:

1. Crea un proyecto gratuito en [supabase.com](https://supabase.com/).
2. Abre **SQL Editor** en Supabase y ejecuta una sola vez [`supabase_schema.sql`](./supabase_schema.sql) (crea o migra las 5 tablas con `user_id`, habilita RLS, crea el bucket `oficina-automatica` y protege las carpetas `{user_id}/...` en Storage).
3. En **Project Settings → API** copia:
   - `SUPABASE_URL`
   - `SUPABASE_PUBLISHABLE_KEY` (`sb_publishable_...`)
   - `SUPABASE_JWKS_URL` (`https://<tu-proyecto>.supabase.co/auth/v1/.well-known/jwks.json`)
   - `SUPABASE_SECRET_KEY` (opcional en backend, nunca se expone al navegador)
4. Activar **Google** en **Supabase Auth**:
   - Ve a **Google Cloud Console → APIs y servicios → Credenciales → Crear ID de cliente OAuth** (tipo *Aplicación web*).
   - En **URI de redireccionamiento autorizados**, agrega: `https://<tu-proyecto>.supabase.co/auth/v1/callback`.
   - En **Supabase → Authentication → Sign In / Providers → Google**, pega tu **Client ID** y **Client Secret** y guarda.
   - En **Supabase → Authentication → URL Configuration**, configura **Site URL** (ej. `http://127.0.0.1:8765` en local o `https://tu-app.onrender.com` en producción) y añade las URLs permitidas en **Redirect URLs** (`http://127.0.0.1:8765/**`, `http://localhost:8765/**`, `https://tu-app.onrender.com/**`).
5. Variables de entorno:
   ```dotenv
   SUPABASE_URL=https://tu-proyecto.supabase.co
   SUPABASE_PUBLISHABLE_KEY=sb_publishable_...
   SUPABASE_JWKS_URL=https://tu-proyecto.supabase.co/auth/v1/.well-known/jwks.json
   SUPABASE_BUCKET=oficina-automatica
   SUPABASE_HABILITADO=true
   ```

> **Respaldo local automático:** Si faltan credenciales de Supabase o se desactiva (`SUPABASE_HABILITADO=false`), la aplicación funciona sin errores en modo local (`entrada/`, `procesados/`, `salida/`).

---

## 3b. Despliegue propio con Docker Compose y volumen persistente

El archivo `docker-compose.yml` monta el volumen `oficina_datos` en `/data` con `OFICINA_DATA_DIR=/data` y habilita `host.docker.internal` para conectar con Ollama local desde Windows, macOS o Linux:

```bash
cp .env.example .env
docker compose up -d --build
```

La instancia expone el health check `/api/salud`, el diagnóstico `/api/despliegue` y conserva `gastos.xlsx`, `webhooks_config.json`, `estado_sistema.json` y `resumenes/` entre reinicios del contenedor.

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

---

## 5. Seguridad, privacidad, observabilidad y control de costos

Cuando despliegues en la nube (Render / Hugging Face Spaces), configura además estas protecciones:

- **Autenticación y roles RBAC (`src/servicios/seguridad.py`):**
  - Activa `OFICINA_AUTH_REQUERIDA=true` y define `OFICINA_API_TOKEN` (rol `admin`). Opcionalmente define `OFICINA_OPERADOR_TOKEN` (`operador`) y `OFICINA_LECTOR_TOKEN` (`lector`).
  - Restringe `CORS_ORIGINS` a los dominios reales de tu frontend.
- **Privacidad (`src/servicios/privacidad.py`):**
  - `PRIVACIDAD_REDACTAR_PII_NUBE=true`: enmascara tarjetas (Luhn), CLABE/IBAN, CURP, correos, teléfonos y credenciales antes de enviar prompts a la nube.
  - `PRIVACIDAD_ZERO_RETENTION=true`: envía `provider.data_collection = "deny"` a OpenRouter.
  - `PRIVACIDAD_SOLO_LOCAL=true`: bloquea cualquier proveedor externo y permite únicamente `ollama`.
  - Protección SSRF en webhooks (`WEBHOOK_PERMITIR_REDES_PRIVADAS=false` por defecto).
- **Límites y costos de proveedores (`src/servicios/ia.py`):**
  - Uso y costo acumulados en `salida/uso_ia.json` con cálculo por proveedor/modelo, tope de llamadas (`IA_MAX_LLAMADAS`), presupuesto (`IA_LIMITE_GASTO_USD`), tasa por minuto (`IA_RPM_MAX`), tamaño de prompt (`IA_MAX_CHARS_PROMPT`), reintentos y respaldo (`IA_PROVEEDOR_RESPALDO`).
- **Observabilidad (`src/servicios/observabilidad.py`):**
  - Logs JSON estructurados con `trace_id` (`X-Request-ID`) y enmascaramiento automático de secretos.
  - Endpoints `GET /api/metricas`, `GET /api/metricas/prometheus`, `GET /api/auditoria` y `GET /api/salud/detalle`.
