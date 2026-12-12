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
    && chown -R user:user /app

USER user

ENV PORT=7860 \
    PYTHONUNBUFFERED=1 \
    IA_PROVEEDOR=openrouter

EXPOSE 7860

CMD ["sh", "-c", "uvicorn escritorio.servidor:app --host 0.0.0.0 --port ${PORT:-7860}"]
