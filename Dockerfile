FROM python:3.12-slim

WORKDIR /app

COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt

RUN useradd -m -u 1000 user

COPY --chown=user:user . /app

RUN mkdir -p \
    /app/entrada \
    /app/procesados/facturas \
    /app/procesados/tickets \
    /app/procesados/documentos \
    /app/procesados/revisar \
    /app/salida/resumenes \
    /data/entrada \
    /data/procesados/facturas \
    /data/procesados/tickets \
    /data/procesados/documentos \
    /data/procesados/revisar \
    /data/salida/resumenes \
    && chown -R user:user /app /data

USER user

ENV PORT=7860 \
    PYTHONUNBUFFERED=1 \
    IA_PROVEEDOR=openrouter \
    SUPABASE_BUCKET=oficina-automatica \
    SUPABASE_HABILITADO=true

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"7860\")}/api/salud', timeout=3)" || exit 1

CMD ["sh", "-c", "uvicorn escritorio.servidor:app --host 0.0.0.0 --port ${PORT:-7860} --proxy-headers --forwarded-allow-ips='*'"]
