# Guía del Lanzador (Usuario Final) y Corrección de Fechas

## 1. Experiencia para usuario final (sin abrir consola)

Ahora cada sistema operativo tiene su propio lanzador de **doble clic** que, la primera vez que se abre, crea automáticamente `.venv`, copia `.env.example` → `.env`, instala las dependencias de `requirements.txt` y abre la ventana nativa de **Oficina Automática**:

| Sistema Operativo | Instalador limpio | Archivo para doble clic | Notas |
| :--- | :--- | :--- | :--- |
| **Windows** | `instalar.bat` | `Oficina Automatica.bat` | Verifica Python >= 3.10 (evita el stub de Microsoft Store), instala `.venv` y lanza con `pythonw.exe`. |
| **macOS** | `./instalar.sh` | `Oficina Automatica.command` | Doble clic desde Finder (mantiene consola abierta si ocurre un error). En paquetes `.app` usa `~/Oficina Automatica`. |
| **Linux (Ubuntu/GNOME)** | `./instalar.sh --acceso-directo` | `Oficina Automatica.desktop` | Si falta `pywebview` o cabeceras GTK, instala el modo navegador (`--web`) automáticamente. |

> **Nota para Linux (menú de aplicaciones):** Si quieres que aparezca también en el menú de inicio de Ubuntu, copia `Oficina Automatica.desktop` a `~/.local/share/applications/` o mantén el icono en la carpeta/escritorio.

---

## 2. Empaquetado profesional (si el usuario ni siquiera tiene Python)

Los lanzadores anteriores eliminan la consola, pero aún requieren que el equipo tenga **Python 3** instalado.
Si vas a distribuir **Oficina Automática** a clientes o usuarios finales sin Python, `lanzar.py` y `escritorio/servidor.py` ya quedaron preparados para empaquetarse como **ejecutable independiente** con **PyInstaller** (`.exe` en Windows, `.app` en macOS, binario en Linux):

```bash
# Instalar PyInstaller en el entorno de desarrollo
.venv/bin/pip install pyinstaller

# Linux / macOS
.venv/bin/pyinstaller --noconfirm --windowed --name "Oficina Automatica" \
  --add-data "escritorio/ui:escritorio/ui" \
  --add-data ".env.example:." \
  lanzar.py

# Windows (PowerShell)
.venv\Scripts\pyinstaller --noconfirm --windowed --name "Oficina Automatica" ^
  --add-data "escritorio/ui;escritorio/ui" ^
  --add-data ".env.example;." ^
  lanzar.py
```

El resultado se genera en `dist/Oficina Automatica/` y el usuario final solo hace doble clic en el ejecutable (sin Python, sin `pip` y sin terminal).

---

## 3. ¿Por qué el agente de IA no estaba leyendo bien las fechas?

Se detectaron y corrigieron 4 causas:

1. **Prompt sin reglas de conversión** (`src/modulos/facturas/lector_facturas.py`): solo pedía `"fecha": "YYYY-MM-DD"` sin instruir cómo normalizar formatos reales (`10/12/2026`, `10-dic-2026`, `10 de diciembre de 2026`, `2026-12-10T14:30:00`).
2. **Sin normalización de fechas**: ahora `_normalizar_fecha()` convierte formatos ISO con/sin hora, `DD/MM/YYYY`, `DD-MM-YY`, `MM/DD/YYYY` (cuando el día > 12) y meses en español o inglés a `YYYY-MM-DD`, y acepta claves alternativas (`fecha_emision`, `fecha_timbrado`, `date`, etc.).
3. **Sin respaldo por texto**: si la IA devuelve vacío o el placeholder literal `"YYYY-MM-DD"` en un PDF con texto legible, `_extraer_fecha_desde_texto()` recupera la fecha directamente del texto del documento.
4. **Validación laxa** (`src/core/validaciones.py`): `validar_factura()` ahora valida que la fecha sea una fecha real de calendario en formato `YYYY-MM-DD`, evitando guardar texto inválido en `gastos.xlsx`.

---

## 4. Resumen de archivos modificados / creados

- `src/modulos/facturas/lector_facturas.py` — Prompt mejorado, `_normalizar_fecha()` y respaldo por texto.
- `src/core/validaciones.py` — Validación estricta de fecha real `YYYY-MM-DD`.
- `pruebas/test_facturas.py` y `pruebas/test_validaciones.py` — Pruebas unitarias de fechas.
- `requirements.txt` — Agregados `fastapi`, `uvicorn`, `python-multipart` y `pywebview`.
- `lanzar.py` y `escritorio/servidor.py` — Servidor en hilo interno y soporte para PyInstaller (`sys.frozen` / `sys._MEIPASS`).
- `Oficina Automatica.bat` (Windows), `Oficina Automatica.command` (macOS), `Oficina Automatica.desktop` y `lanzar.sh` (Linux) — Lanzadores de doble clic con auto-instalación en el primer arranque.
