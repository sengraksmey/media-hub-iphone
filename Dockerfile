FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -U yt-dlp

WORKDIR /app
COPY server.py /app/server.py

ENV PORT=8085
EXPOSE 8085

CMD ["python3", "/app/server.py"]
