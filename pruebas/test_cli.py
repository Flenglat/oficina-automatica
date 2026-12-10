"""Pruebas de arranque de CLI (`src/main.py`) y verificación de importación de `app.py`."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from pruebas.conftest import FakeClienteIA
from src.main import _ManejadorEntrada, main
from src.pipeline import ConfiguracionOficina


def test_cli_entrada_vacia_retorna_cero(tmp_path: Path, capsys) -> None:
    codigo = main(["--raiz", str(tmp_path)])
    salida = capsys.readouterr().out
    assert codigo == 0
    assert "No se encontraron archivos nuevos en entrada/" in salida
    assert (tmp_path / "entrada").is_dir()
    assert (tmp_path / "procesados" / "revisar").is_dir()
    assert (tmp_path / "salida" / "resumenes").is_dir()


def test_app_streamlit_se_importa_limpiamente() -> None:
    ruta_app = Path(__file__).resolve().parent.parent / "app.py"
    spec = importlib.util.spec_from_file_location("app", ruta_app)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    assert hasattr(modulo, "main")


def test_manejador_watchdog_procesa_archivo_nuevo(tmp_path: Path) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    archivo = config.dir_entrada / "nota_watch.txt"
    archivo.write_text("Apuntes breves de física cuántica y mecánica clásica.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "documento", "confianza": 0.95, "razon": "Apuntes"}
            if "Clasifica" in prompt
            else {
                "titulo": "Física",
                "resumen": "\n".join(f"Línea {i}" for i in range(1, 11)),
                "preguntas": [
                    {"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)
                ],
            }
        )
    )

    manejador = _ManejadorEntrada(config=config, ia=ia)
    evento = SimpleNamespace(is_directory=False, src_path=str(archivo))
    manejador.on_created(evento)

    assert not archivo.exists()
    assert (config.dir_procesados / "documentos" / "nota_watch.txt").exists()
    assert (config.dir_resumenes / "nota_watch_resumen.md").exists()
