FROM python:3.12-slim

# ffmpeg es necesario para MP3 y para unir video y audio
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[web]"

# Usuario sin privilegios (UID 1000) con directorio home
RUN useradd --create-home --uid 1000 app

# Carpeta de descargas: monta aquí un volumen persistente en Coolify (sin VOLUME en el Dockerfile)
RUN mkdir -p /downloads && chown app:app /downloads
ENV SILENT_DOWNLOAD_DIR=/downloads

# Cuentas (usuarios, contraseñas y listas): monta aquí un volumen persistente en Coolify o se pierden al redesplegar
RUN mkdir -p /data && chown app:app /data
ENV SILENT_DOWNLOAD_DB=/data/silent-download.db
# Login obligatorio: define SILENT_DOWNLOAD_MASTER_EMAIL y SILENT_DOWNLOAD_MASTER_PASSWORD (el contenedor no arranca sin ellas)

ENV PORT=8000
# Coolify pone un proxy delante: los límites por IP usan la IP que añade ese proxy en X-Forwarded-For.
# Quita esta variable si publicas el contenedor sin proxy (el encabezado sería falsificable).
ENV TRUST_FORWARDED_FOR=1
EXPOSE 8000

USER app

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'), timeout=3)"

# La CLI sigue disponible desde la terminal del contenedor: silent-download <url>
CMD ["silent-download-web"]
