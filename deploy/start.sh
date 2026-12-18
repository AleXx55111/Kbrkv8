#!/bin/sh
# Starts LogFix, and the bundled Grafana when LOGFIX_GRAFANA_MODE=bundled.
# Grafana listens on 127.0.0.1:3000 only; people reach it through LogFix at /grafana.
set -e
cd /srv/backend

if [ "${LOGFIX_GRAFANA_MODE:-off}" = "bundled" ]; then
  if [ ! -x /opt/grafana/bin/grafana ]; then
    echo "LOGFIX_GRAFANA_MODE=bundled but Grafana is not in this image. Rebuild with the current Dockerfile." >&2
  else
    eval "$(python -m app.grafana_env)"
    # Keep the admin password in step with LogFix even if Grafana's database came from an older deploy.
    /opt/grafana/bin/grafana cli --homepath /opt/grafana admin reset-admin-password "$GF_SECURITY_ADMIN_PASSWORD" >/dev/null 2>&1 || true
    (
      while true; do
        /opt/grafana/bin/grafana server --homepath /opt/grafana 2>&1 | sed -u 's/^/[grafana] /'
        echo "[grafana] stopped; restarting in 5s" >&2
        sleep 5
      done
    ) &
  fi
fi

exec python -m app
