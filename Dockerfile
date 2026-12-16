FROM python:3.12-slim

# ffmpeg es necesario para MP3 y para unir video y audio
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

# Usuario sin privilegios (UID 1000) con directorio home
RUN useradd --create-home --uid 1000 app

# Carpeta de descargas: monta aquí un volumen persistente en Coolify (sin VOLUME en el Dockerfile)
RUN mkdir -p /downloads && chown app:app /downloads
ENV SILENT_DOWNLOAD_DIR=/downloads

USER app

# La CLI termina tras cada descarga: el contenedor queda activo para usar la terminal de Coolify.
# Sin EXPOSE: la herramienta no ofrece interfaz de red.
CMD ["sleep", "infinity"]
