FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core fonts-liberation fonts-noto-core fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY web ./web
COPY kindle-client ./kindle-client

# Settings, photos and cache live in the volume.
RUN useradd --uid 1000 --create-home app && mkdir /data && chown app /data
USER app
ENV KD_CONFIG_PATH=/data/config.json KD_PHOTOS_DIR=/data/photos KD_CACHE_DIR=/data/cache PORT=8080 PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health', timeout=4)"
CMD ["python", "server.py"]
