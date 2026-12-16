FROM python:3.12-slim

# ffmpeg es necesario para MP3 y para unir video y audio
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
