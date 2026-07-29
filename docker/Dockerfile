FROM node:20-alpine AS frontend-builder
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
ARG VITE_API_BASE=/fit-dashboard/api
ENV VITE_API_BASE=${VITE_API_BASE}
RUN npm run build

FROM python:3.11-slim
RUN apt-get update \
		&& apt-get install -y --no-install-recommends ca-certificates nginx curl build-essential \
		&& rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install python dependencies
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY --from=frontend-builder /app/dist /usr/share/nginx/html
RUN ln -s . /usr/share/nginx/html/fit-dashboard
COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
RUN rm -f /etc/nginx/sites-enabled/default /etc/nginx/sites-available/default

RUN cat <<'EOF' >/usr/local/bin/start-fit-dashboard.sh
#!/usr/bin/env bash
set -euo pipefail

# Start python backend
python -m backend.main &
backend_pid=$!

cleanup() {
	kill "$backend_pid" 2>/dev/null || true
	nginx -s quit >/dev/null 2>&1 || true
}
trap cleanup TERM INT EXIT

nginx -g 'daemon off;' &
nginx_pid=$!

wait -n "$backend_pid" "$nginx_pid"
exit_code=$?

kill "$backend_pid" "$nginx_pid" 2>/dev/null || true
wait || true
exit "$exit_code"
EOF
RUN chmod +x /usr/local/bin/start-fit-dashboard.sh

ENV FIT_DASHBOARD_DOCKER=1
ENV FIT_DASHBOARD_DATA_DIR=/data
ENV FIT_DASHBOARD_DB=/data/fit-dashboard.duckdb

EXPOSE 80
VOLUME ["/data"]

CMD ["/usr/local/bin/start-fit-dashboard.sh"]
