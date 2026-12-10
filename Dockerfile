# KNIT Universal demo web app (server + single-page interface)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KNIT_API_URL=http://ontovector:8000 \
    KNIT_CACHE_DIR=/cache \
    DEMO_RUNS_DIR=/runs \
    DEMO_WEB_DIR=/app/web

WORKDIR /app
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt
COPY server/ server/
COPY web/ web/

WORKDIR /app/server
VOLUME ["/cache", "/runs"]
EXPOSE 8505
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8505/backend/health')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8505"]
