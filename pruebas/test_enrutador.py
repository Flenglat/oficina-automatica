import shutil
from pathlib import Path

from pruebas.conftest import FakeClienteIA
from src.core.modelos import Factura
from src.modulos.enrutador import enrutar_comprobante
from src.servicios.webhooks import ConfiguracionWebhooks, DespachadorWebhooks


def test_reglas_clasifican_y_corrigen_carpeta(tmp_path: Path):
    root=tmp_path/"procesados"; (root/"tickets").mkdir(parents=True)
    p=root/"tickets"/"a.txt"; p.write_text("CFDI UUID 123e4567-e89b-12d3-a456-426614174000 RFC ABCD123456XYZ")
    f=Factura("", "", 0,0,0)
    r=enrutar_comprobante(p,FakeClienteIA(),categoria_sugerida="tickets",factura=f,dir_procesados=root)
    assert r.datos["categoria"] == "facturas"
    assert (root/"facturas"/"a.txt").exists()
    assert f.categoria == "facturas"


def test_ticket_y_webhook_fallido_resguarda(tmp_path: Path):
    revisar=tmp_path/"revisar"; t=tmp_path/"tickets"; t.mkdir()
    p=t/"ticket.txt"; p.write_text("No es comprobante fiscal. Caja propina")
    hooks=DespachadorWebhooks(ConfiguracionWebhooks(webhook_tickets_url="https://hook.test"),lambda *a:(400,"no"))
    r=enrutar_comprobante(p,FakeClienteIA(),hooks,"tickets",dir_revisar=revisar)
    assert r.estado=="revisar" and (revisar/"ticket.txt").exists()


def test_pdf_escaneado_mantiene_imagen_temporal_durante_llamada_ia(tmp_path: Path):
    muestra = Path(__file__).resolve().parent / "archivos_prueba" / "factura_escaneada_real.pdf"
    copia = tmp_path / "factura_escaneada_real.pdf"
    shutil.copy2(muestra, copia)

    vistas_existentes: list[bool] = []

    def manejar_json(_prompt: str, ruta_imagen: Path | None, _sistema: str):
        vistas_existentes.append(ruta_imagen is not None and ruta_imagen.exists())
        return {"tipo": "factura", "confianza": 0.91, "razon": "Escaneo de factura"}

    r = enrutar_comprobante(copia, FakeClienteIA(manejador_json=manejar_json))
    assert r.estado == "ok"
    assert r.datos["categoria"] == "facturas"
    assert vistas_existentes == [True]
