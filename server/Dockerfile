# Tagwise Servidor: o painel web, para NAS ou qualquer máquina com Docker
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libchromaprint-tools \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY mlo /app/mlo
ENV TAGWISE_SERVER=1 TAGWISE_DATA=/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir -p /data && chown 3000:3000 /data
USER 3000:3000
EXPOSE 8767
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8767/health',timeout=4).status==200 else 1)"
CMD ["python", "-m", "uvicorn", "mlo.web:app", "--host", "0.0.0.0", "--port", "8767"]
