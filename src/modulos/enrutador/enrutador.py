"""Clasificación complementaria y despacho seguro de comprobantes."""
from __future__ import annotations

import math
import re
import unicodedata
from pathlib import Path

from src.core.modelos import DecisionComprobante, Factura, Resultado
from src.servicios.archivos import mover_sin_sobrescribir
from src.servicios.lector_pdf import leer_vista_previa
from src.servicios.webhooks import ClienteWebhooks, ErrorWebhook
from src.servicios.ia import ClienteIA

UMBRAL_CONFIANZA_ENRUTADOR = 0.65


def _normalizar(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")


def enrutar_comprobante(ruta_archivo: Path, ia: ClienteIA, webhooks: ClienteWebhooks | None = None, categoria_sugerida: str | None = None, factura: Factura | None = None, dir_procesados: Path | None = None, dir_revisar: Path | None = None, hash_archivo: str = "") -> Resultado:
    if not ruta_archivo.exists() or not ruta_archivo.is_file():
        return Resultado("error", {"categoria":"revisar","ruta_destino":str(ruta_archivo)}, "El archivo del comprobante no existe.")
    with leer_vista_previa(ruta_archivo) as vista:
        texto = vista.texto if vista.tipo == "texto" else ""
        normal = _normalizar(texto)
        factura_pats = [("uuid_fiscal",r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),("cfdi",r"\bcfdi\b"),("folio_fiscal",r"folio fiscal"),("timbre_fiscal",r"timbre fiscal"),("sello_digital",r"sello digital"),("regimen_fiscal",r"regimen fiscal"),("uso_cfdi",r"uso cfdi"),("comprobante_fiscal_digital",r"comprobante fiscal digital"),("rfc",r"\b[a-z&ñ]{3,4}\d{6}[a-z0-9]{3}\b")]
        ticket_pats = [(s,s.replace("_"," ")) for s in ("no_es_comprobante_fiscal","facture_en","portal_de_facturacion","ticket","nota_de_venta","punto_de_venta","caja","cajero","propina","cambio","gracias_por_su_compra","terminal")]
        sf = [n for n,p in factura_pats if re.search(p,normal)]
        if all(x in normal for x in ("subtotal","iva","factura")): sf.append("subtotal_iva_factura")
        st = [n for n,p in ticket_pats if p in normal]
        if ("no es comprobante fiscal" in normal or "facture en" in normal or "portal de facturacion" in normal) and not any(x in sf for x in ("uuid_fiscal","timbre_fiscal")):
            decision=DecisionComprobante("ticket",.92,"Aviso explícito de factura posterior.",sf+st)
        elif len(sf)>=2 and not st: decision=DecisionComprobante("factura",.93,"Señales fiscales concluyentes.",sf)
        elif len(st)>=2 and not sf: decision=DecisionComprobante("ticket",.90,"Señales de punto de venta concluyentes.",st)
        else:
            canon = {"facturas":"factura","tickets":"ticket"}.get(categoria_sugerida or "",categoria_sugerida)
            contradice = bool((sf and canon=="ticket") or (st and canon=="factura"))
            reconfirmar = bool(webhooks and webhooks.config.webhook_reconfirmar_ia)
            necesita = canon not in ("factura","ticket") or reconfirmar or contradice
            if necesita:
                prompt = f"Clasifica el comprobante exclusivamente como factura, ticket o revisar. Señales factura: {sf}; señales ticket: {st}. Devuelve JSON tipo, confianza, razon. Texto: {texto[:3000]}"
                try:
                    ruta_img = vista.rutas_imagenes[0] if vista.tipo == "imagen" and vista.rutas_imagenes else None
                    raw=ia.extraer_json(prompt, ruta_imagen=ruta_img)
                    tipo=raw.get("tipo"); conf=raw.get("confianza")
                    if tipo not in ("factura","ticket","revisar") or isinstance(conf,bool) or not isinstance(conf,(int,float)) or not math.isfinite(conf) or not 0<=conf<=1 or conf<UMBRAL_CONFIANZA_ENRUTADOR:
                        decision=DecisionComprobante("revisar",float(conf) if isinstance(conf,(int,float)) and math.isfinite(conf) else 0,"IA inválida o confianza insuficiente.",sf+st,"ia")
                    else: decision=DecisionComprobante(tipo,float(conf),str(raw.get("razon","")),sf+st,"ia")
                except Exception as exc: decision=DecisionComprobante("revisar",0,f"No se pudo clasificar con IA: {exc}",sf+st,"ia")
            else: decision=DecisionComprobante(canon,.82,"Se conserva la categoría del organizador.",sf+st,"organizador+reglas")
    tipo=decision.tipo
    actual=ruta_archivo
    categoria_final={"factura":"facturas","ticket":"tickets","revisar":"revisar"}[tipo]
    if dir_procesados is not None and tipo in ("factura","ticket"):
        dest=dir_procesados/categoria_final
        if actual.parent.resolve()!=dest.resolve(): actual=mover_sin_sobrescribir(actual,dest)
    if factura is not None and tipo in ("factura","ticket"): factura.categoria=categoria_final
    if tipo=="revisar" and dir_revisar is not None and actual.parent.resolve()!=dir_revisar.resolve(): actual=mover_sin_sobrescribir(actual,dir_revisar)
    base={"decision":decision,"categoria":categoria_final,"ruta_destino":str(actual),"webhook_enviado":False,"webhook_url":"","webhook_entregas":[]}
    if webhooks and webhooks.esta_configurado(tipo):
        try:
            enviado=webhooks.enviar_comprobante(tipo=tipo,ruta_archivo=actual,factura=factura,decision=decision,hash_archivo=hash_archivo)
        except ErrorWebhook as exc:
            if dir_revisar is not None and actual.exists() and actual.parent.resolve()!=dir_revisar.resolve(): actual=mover_sin_sobrescribir(actual,dir_revisar)
            base.update(categoria="revisar",ruta_destino=str(actual),webhook_error=str(exc))
            return Resultado("revisar",base,f"Falló el webhook; archivo resguardado en revisar/: {exc}")
        base.update(
            webhook_enviado=True,
            webhook_url=enviado.get("url",""),
            webhook_status=enviado.get("status",0),
            webhook_entregas=enviado.get("entregas",[]),
            webhook_exitosos=enviado.get("exitosos",1),
            webhook_fallidos=enviado.get("fallidos",0),
        )
        if enviado.get("webhook_error"):
            base["webhook_error"] = enviado["webhook_error"]
    return Resultado("ok" if tipo!="revisar" else "revisar",base,f"Comprobante clasificado como {categoria_final}.")
