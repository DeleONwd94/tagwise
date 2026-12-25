# Tagwise Server: the web interface, for a NAS or any machine with Docker
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libchromaprint-tools \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY mlo /app/mlo
COPY server/entrypoint.py /app/entrypoint.py
ENV TAGWISE_SERVER=1 TAGWISE_DATA=/data TAGWISE_ROOTS=/music PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir -p /data /music
EXPOSE 8767
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8767/health',timeout=4).status==200 else 1)"
# starts as root only to pick the right user (PUID/PGID or the owner of the music folder), then drops to it
ENTRYPOINT ["python", "/app/entrypoint.py"]
CMD ["python", "-m", "uvicorn", "mlo.web:app", "--host", "0.0.0.0", "--port", "8767"]
