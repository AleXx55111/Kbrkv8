# Grafana release for the Metrics page. Keep it on a current, patched release (build arg to change it).
ARG GRAFANA_VERSION=12.0.0

# Stage 1: build the React UI
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: Grafana for the Metrics page (only used when LOGFIX_GRAFANA_MODE=bundled).
# The -ubuntu image carries the same glibc build as Grafana's Linux download, so it runs on the Debian base below.
FROM grafana/grafana:${GRAFANA_VERSION}-ubuntu AS grafana

# Stage 3: API + prebuilt UI
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 LOGFIX_DATA_DIR=/data HOST=0.0.0.0 PORT=8000
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
RUN useradd -m -u 10001 logfix && mkdir /data && chown logfix /data
WORKDIR /srv
COPY backend/requirements.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/app backend/app
COPY sample_repo sample_repo
COPY --from=ui /ui/dist frontend/dist
COPY --from=grafana /usr/share/grafana /opt/grafana
COPY deploy/start.sh /srv/start.sh
RUN sed -i 's/\r$//' /srv/start.sh   # in case it was saved with Windows line endings
USER logfix
WORKDIR /srv/backend
EXPOSE 8000
VOLUME /data
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')" || exit 1
CMD ["sh", "/srv/start.sh"]
