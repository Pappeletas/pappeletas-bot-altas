FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Madrid

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alta_colectivo ./alta_colectivo
COPY evento_prueba.json ejemplo_evento.json ./

RUN useradd --create-home --uid 10001 botuser \
    && mkdir -p /data \
    && chown -R botuser:botuser /app /data

USER botuser

VOLUME ["/data"]

# Cuando la WEB tenga la cola activa (WEB_QUEUE_URL), cambiar a:
# CMD ["python", "-m", "alta_colectivo", "worker", "--real", "--cada", "30"]
CMD ["sleep", "infinity"]
