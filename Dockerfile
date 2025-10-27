# Multi-arch friendly minimal image with Python 3.9
FROM python:3.9-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_HOME=/app \
    APP_DATA_DIR=/data \
    PORT=8000

WORKDIR ${APP_HOME}

# System deps: add curl/ca-certificates for imageio-ffmpeg download robustness
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl && \
    rm -rf /var/lib/apt/lists/*

# Copy app files
COPY web_convert.py ${APP_HOME}/

# Python deps
RUN pip install --no-cache-dir \
      flask \
      gunicorn \
      imageio-ffmpeg

# Prefetch imageio-ffmpeg binary into a stable path; avoids runtime download
RUN python -c "import os,shutil,imageio_ffmpeg; exe=imageio_ffmpeg.get_ffmpeg_exe(); os.makedirs('/opt/bin',exist_ok=True); shutil.copy2(exe,'/opt/bin/ffmpeg'); print('ffmpeg copied to /opt/bin/ffmpeg')"

# Ensure runtime uses the pre-fetched binary
ENV IMAGEIO_FFMPEG_EXE=/opt/bin/ffmpeg

# Create a non-root user and data dir
RUN useradd -m appuser && mkdir -p ${APP_DATA_DIR} && chown -R appuser:appuser ${APP_DATA_DIR}
VOLUME ["${APP_DATA_DIR}"]
USER appuser

EXPOSE 8000

# Use gunicorn in production
CMD ["gunicorn", "-w", "2", "-k", "gthread", "-b", "0.0.0.0:8000", "--timeout", "120", "web_convert:app"]
