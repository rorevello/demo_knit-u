FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ONTOVECTOR_DATA_DIR=/data \
    ONTOVECTOR_CACHE_DIR=/cache \
    HF_HOME=/opt/hf

WORKDIR /app

# CPU-only PyTorch keeps the image small (~1 GB instead of ~5 GB with CUDA)
COPY requirements.txt .
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements.txt

# Bake the default embedding model into the image so the API works offline
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"

COPY search_main.py .

# The vector index is NOT copied into the image (it can be >10 GB):
# mount it at runtime, e.g.  -v $(pwd)/data:/data:ro
VOLUME ["/data", "/cache"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=600s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health').status==200 else 1)"

CMD ["uvicorn", "search_main:app", "--host", "0.0.0.0", "--port", "8000"]
