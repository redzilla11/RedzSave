FROM node:24-bookworm-slim AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build
FROM python:3.14-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 redz
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend backend
COPY --from=web /web/dist frontend/dist
RUN mkdir /data && chown redz:redz /data
USER redz
ENV DATA_DIR=/data PORT=8000
CMD ["sh","-c","exec uvicorn backend.main:app --host 0.0.0.0 --port \"$PORT\" --no-access-log --limit-concurrency 64"]
