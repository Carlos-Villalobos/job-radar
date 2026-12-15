# job-radar in Docker: the same image runs the bot (+ API for n8n) and the scheduled tasks (cron).
# The data (data/), your settings (config/) and .env are mounted from outside: updating = rebuilding the image.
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
    && playwright install --with-deps chromium     # /form opens the company's website in a headless Chromium
COPY config ./config
COPY deploy/docker/crontab /etc/cron.d/job-radar
RUN chmod 0644 /etc/cron.d/job-radar

CMD ["python", "-m", "job_radar", "bot"]
