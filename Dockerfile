# job-radar en Docker: la misma imagen sirve para el bot (+ API para n8n) y para las tareas programadas (cron).
# Los datos (data/), tu configuración (config/) y .env se montan desde fuera: actualizar = reconstruir la imagen.
FROM python:3.12-slim

ARG TZ=Europe/Madrid
ENV TZ=${TZ} PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends cron tzdata libatomic1 \
    && ln -sf /usr/share/zoneinfo/${TZ} /etc/localtime && echo ${TZ} > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir -e . \
    && playwright install --with-deps chromium     # /formulario abre la web de la empresa en un Chromium sin ventana
COPY config ./config
COPY deploy/docker/crontab /etc/cron.d/job-radar
RUN chmod 0644 /etc/cron.d/job-radar

CMD ["python", "-m", "job_radar", "bot"]
