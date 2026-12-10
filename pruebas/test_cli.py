"""Pruebas de arranque de CLI (`src/main.py`) y verificación de importación de `app.py`."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from pruebas.conftest import FakeClienteIA
from src.main import _ManejadorEntrada, _imprimir_resumen_lote, main
from src.pipeline import ConfiguracionOficina
from src.servicios.ia import ClienteQwen, ConfiguracionIA, ErrorServicioIA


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


def test_cli_imprime_resumen_lote_con_fake_ia_y_cliente_qwen(capsys) -> None:
    resultados = [
        {"archivo": "doc.txt", "estado": "ok", "categoria": "documentos", "mensaje": "Listo"},
        {"archivo": "raro.dat", "estado": "revisar", "categoria": "revisar", "mensaje": "Dudoso"},
    ]

    fake_ia = FakeClienteIA()
    fake_ia.generar_texto("hola")
    _imprimir_resumen_lote(resultados, ia=fake_ia)
    salida_fake = capsys.readouterr().out
    assert "[OK] doc.txt (documentos) -> Listo" in salida_fake
    assert "[REVISAR] raro.dat (revisar) -> Dudoso" in salida_fake
    assert "Resumen IA: 1 llamada(s) | Gasto estimado: $0.0000 USD" in salida_fake

    cliente_qwen = ClienteQwen(config=ConfiguracionIA(proveedor="ollama"))
    cliente_qwen.llamadas_realizadas = 3
    cliente_qwen.gasto_estimado_usd = 0.0125
    _imprimir_resumen_lote(resultados, ia=cliente_qwen)
    salida_qwen = capsys.readouterr().out
    assert "Resumen IA: 3 llamada(s) | Gasto estimado: $0.0125 USD" in salida_qwen


def test_cli_retorna_uno_si_hay_error_en_procesamiento(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()
    archivo = config.dir_entrada / "nota.txt"
    archivo.write_text("Texto para disparar error de IA.", encoding="utf-8")

    def fallar(*_: object) -> dict:
        raise ErrorServicioIA("Servicio no disponible")

    fake_ia = FakeClienteIA(manejador_json=fallar)
    fake_ia.config = ConfiguracionIA(proveedor="ollama")  # type: ignore[attr-defined]
    monkeypatch.setattr("src.main.crear_cliente_ia", lambda env_path=None: fake_ia)

    codigo = main(["--raiz", str(tmp_path)])
    salida = capsys.readouterr().out

    assert codigo == 1
    assert "[ERROR] nota.txt (revisar)" in salida
    assert (config.dir_revisar / "nota.txt").exists()


def test_cli_raiz_archivo_no_directorio_retorna_uno(tmp_path: Path, capsys) -> None:
    archivo_raiz = tmp_path / "no_es_carpeta.txt"
    archivo_raiz.write_text("contenido", encoding="utf-8")

    codigo = main(["--raiz", str(archivo_raiz)])
    err = capsys.readouterr().err

    assert codigo == 1
    assert "no es un directorio" in err


def test_manejador_watchdog_ignora_temporales_y_procesa_on_moved(tmp_path: Path) -> None:
    config = ConfiguracionOficina(raiz=tmp_path)
    config.asegurar_directorios()

    temp_file = config.dir_entrada / "descarga.tmp"
    temp_file.write_text("incompleto", encoding="utf-8")
    hidden_file = config.dir_entrada / ".oculto.txt"
    hidden_file.write_text("oculto", encoding="utf-8")
    movido = config.dir_entrada / "nota_movida.txt"
    movido.write_text("Apuntes de álgebra lineal y matrices.", encoding="utf-8")

    ia = FakeClienteIA(
        manejador_json=lambda prompt, *_: (
            {"categoria": "documento", "confianza": 0.95, "razon": "Apuntes"}
            if "Clasifica" in prompt
            else {
                "titulo": "Álgebra Lineal",
                "resumen": "\n".join(f"Línea {i}" for i in range(1, 11)),
                "preguntas": [
                    {"pregunta": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 6)
                ],
            }
        )
    )

    manejador = _ManejadorEntrada(config=config, ia=ia, espera_estabilizacion=0.0)
    manejador.on_created(SimpleNamespace(is_directory=True, src_path=str(config.dir_entrada)))
    manejador.on_created(SimpleNamespace(is_directory=False, src_path=str(temp_file)))
    manejador.on_created(SimpleNamespace(is_directory=False, src_path=str(hidden_file)))
    assert len(ia.llamadas) == 0
    assert temp_file.exists()
    assert hidden_file.exists()

    manejador.on_moved(
        SimpleNamespace(
            is_directory=False,
            src_path=str(temp_file),
            dest_path=str(movido).encode("utf-8"),
        )
    )
    assert not movido.exists()
    assert (config.dir_procesados / "documentos" / "nota_movida.txt").exists()
    assert (config.dir_resumenes / "nota_movida_resumen.md").exists()

    # Un segundo evento para la misma ruta ya movida no falla ni vuelve a llamar IA
    llamadas_previas = len(ia.llamadas)
    manejador.on_created(SimpleNamespace(is_directory=False, src_path=str(movido)))
    assert len(ia.llamadas) == llamadas_previas


def test_lanzador_raiz_main_py_ayuda() -> None:
    raiz_repo = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, str(raiz_repo / "main.py"), "--help"],
        cwd=str(raiz_repo),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--watch" in proc.stdout
    assert "--raiz" in proc.stdout
