# Oficina Automática

Programa en Python que automatiza tres tareas administrativas repetitivas sin borrar jamás los archivos del usuario:

1. **Organizador**: revisa `entrada/`, clasifica cada archivo (`facturas`, `tickets`, `documentos` o `revisar`) y lo mueve a `procesados/`.
2. **Lector de facturas**: lee PDFs (texto directo o imagen con visión Qwen-VL), valida que `subtotal + impuestos = total` (±$0.01) y guarda en `salida/gastos.xlsx` sin duplicados.
3. **Generador de resúmenes**: divide documentos largos, genera un resumen de 10 líneas + 5 preguntas con respuesta y los guarda en `salida/resumenes/`.

---

## Reglas de oro (contratos de arquitectura)

1. `src/core/` **no importa** nada de `src/servicios/` ni de `src/modulos/`.
2. Los módulos dentro de `src/modulos/` **no se importan entre sí**; solo `src/pipeline.py` los conecta.
3. Toda llamada a IA pasa por `src/servicios/ia.py` (donde vive el control de gasto y máximo de llamadas).
4. Cada módulo expone **una sola función de entrada** y devuelve `Resultado(estado, datos, mensaje)` con `estado` en `{"ok", "revisar", "error"}`.
5. **Regla de seguridad**: el programa nunca borra archivos; todo caso dudoso o descuadrado se mueve a `procesados/revisar/`.

---

## Contratos por módulo (reparto del equipo)

| Persona | Carpeta asignada | Función única de entrada | Firma y retorno |
| :--- | :--- | :--- | :--- |
| **Persona 1** | `src/modulos/organizador/` + `src/pipeline.py` + `src/main.py` | `organizar_archivo` | `organizar_archivo(ruta_archivo: Path, dir_procesados: Path, ia: ClienteIA) -> Resultado` |
| **Persona 2** | `src/modulos/facturas/` | `procesar_factura` | `procesar_factura(ruta_archivo: Path, ruta_excel: Path, ia: ClienteIA, dir_revisar: Path \| None = None) -> Resultado` |
| **Persona 3** | `src/modulos/resumenes/` + `app.py` | `generar_resumen` | `generar_resumen(ruta_archivo: Path, dir_salida: Path, ia: ClienteIA, dir_revisar: Path \| None = None) -> Resultado` |

---

## Estructura del proyecto

```text
oficina-automatica/
├── entrada/                    # Archivos crudos a procesar
├── procesados/
│   ├── facturas/
│   ├── tickets/
│   ├── documentos/
│   └── revisar/                # Revisión humana (casos dudosos o descuadrados)
├── salida/
│   ├── gastos.xlsx             # Registro de facturas sin duplicados
│   └── resumenes/              # Resúmenes + 5 preguntas en Markdown
├── src/
│   ├── core/
│   │   ├── modelos.py          # Resultado, Factura, Resumen
│   │   └── validaciones.py     # validar_factura, validar_resumen
│   ├── servicios/
│   │   ├── ia.py               # Única puerta a Qwen (Ollama / DashScope)
│   │   ├── lector_pdf.py       # Texto directo (pdfplumber) o imagen (PyMuPDF)
│   │   ├── almacen.py          # Persistencia en Excel (openpyxl)
│   │   └── archivos.py         # Movimiento seguro sin sobrescribir
│   ├── modulos/
│   │   ├── organizador/        # Persona 1
│   │   ├── facturas/           # Persona 2
│   │   └── resumenes/          # Persona 3
│   ├── pipeline.py             # Conecta los tres módulos
│   └── main.py                 # CLI (una pasada o --watch)
├── pruebas/
│   ├── test_*.py               # Pruebas unitarias y punta a punta con IA falsa
│   └── archivos_prueba/        # 5 archivos de muestra reales
├── app.py                      # Pantalla visual con Streamlit (opcional)
├── main.py                     # Lanzador desde raíz
├── .env.example
├── .gitignore
└── requirements.txt
```

---

## Configuración y ejecución

### 1. Instalación limpia (Windows / macOS / Linux)

- **Linux / macOS**:
  ```bash
  ./instalar.sh          # Crea .venv limpio, copia .env.example y prepara carpetas
  ./lanzar.sh            # Abre la app de escritorio (o navegador con --web)
  ```
- **Windows**:
  Ejecuta `instalar.bat` o haz doble clic en `Oficina Automatica.bat`.
- **Docker Compose** (persistencia en volumen `/data`):
  ```bash
  docker compose up -d
  ```

### 2. Activar entorno virtual manualmente (desarrollo)

- **Linux / macOS**:
  ```bash
  source .venv/bin/activate
  ```
- **Windows (PowerShell)**:
  ```powershell
  .venv\Scripts\Activate.ps1
  ```

### 3. Configurar variables de entorno (`.env`)

Copia `.env.example` a `.env` (nunca subas `.env` a Git):
```bash
cp .env.example .env
```
Para separar los datos persistentes (`entrada/`, `procesados/`, `salida/`) del código fuente o montarlos en un volumen en la nube, define `OFICINA_DATA_DIR=/ruta/persistente`.

### 4. Preparar Qwen con Ollama (local, gratis y privado)

```bash
ollama serve
ollama pull qwen2.5:7b
ollama pull qwen2.5vl:7b
```

Para usar el respaldo en la nube (**OpenRouter** o **DashScope**), cambia en `.env`:
```dotenv
IA_PROVEEDOR=openrouter

Si el proveedor devuelve cuota agotada, un `429` o queda temporalmente indisponible, la aplicación activa automáticamente un modo demo transparente con respuestas preparadas para conservar el flujo de organización, facturas, resúmenes y asistente. La interfaz muestra `Modo demo IA` y recomienda validar los datos antes de aprobar acciones. Se controla con `IA_MODO_DEMO=true` (en producción está activado en `render.yaml`); para fallar de forma estricta usa `IA_MODO_DEMO=false`.
OPENROUTER_API_KEY=tu_clave_aqui
```

### 5. Ejecutar el programa y pruebas

```bash
python lanzar.py                # Interfaz web adaptable (móvil/tablet/escritorio)
python lanzar.py --web          # Fuerza apertura en navegador predeterminado
python main.py                  # Procesa una vez entrada/
python main.py --watch          # Vigila entrada/ en vivo con watchdog
streamlit run app.py            # Interfaz visual opcional
pytest -v                       # Ejecuta todas las pruebas (sin gastar IA)
```

---

## Flujo de trabajo en GitHub

1. Crear ramas separadas por módulo: `organizador`, `lector-facturas`, `resumenes`.
2. Cada integrante edita únicamente su carpeta en `src/modulos/`.
3. Antes de modificar archivos compartidos (`src/core/`, `src/servicios/`, `requirements.txt`), coordinar en reunión breve.
4. Integrar a `main` mediante Pull Request y verificar `pytest` antes de hacer merge.
