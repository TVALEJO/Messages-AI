# Versión web de Messages AI (x86 y ARM). Se usa con docker-compose.yml.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY static static
COPY run.py launcher.py .env.example ./
RUN useradd --create-home --uid 10001 messages && mkdir /data && chown messages /data
USER messages
ENV HOST=0.0.0.0 PORT=8421 DATA_DIR=/data HF_HOME=/data/modelos MESSAGESAI_NO_BROWSER=1 PYTHONUNBUFFERED=1
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/healthz', timeout=4)"
CMD ["python", "run.py"]
