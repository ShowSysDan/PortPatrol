#!/usr/bin/env bash
# Install / update the PortPatrol systemd service.
#   sudo bash install.sh
# Run from the PortPatrol checkout after creating venv/ and .env (see README).
set -euo pipefail

APP_NAME="portpatrol"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR"
SERVICE_FILE="/etc/systemd/system/${APP_NAME}.service"

info()  { echo "[INFO]  $*"; }
error() { echo "[ERROR] $*" >&2; exit 1; }

[[ "$EUID" -eq 0 ]] || error "Run with sudo: sudo bash install.sh"
RUN_USER="${SUDO_USER:-}"
[[ -n "$RUN_USER" ]] || error "Could not determine the run user. Run via sudo, not as root directly."
id "$RUN_USER" &>/dev/null || error "User '$RUN_USER' does not exist."

[[ -f "${APP_DIR}/run.py" ]]            || error "run.py not found in ${APP_DIR}. Run install.sh from the PortPatrol directory."
[[ -f "${APP_DIR}/venv/bin/gunicorn" ]] || error "venv not found. Run: python3 -m venv venv && venv/bin/pip install -r requirements.txt"
[[ -f "${APP_DIR}/.env" ]]              || error ".env not found. Copy .env.example to .env and configure it."

chmod 600 "${APP_DIR}/.env"
chown "$RUN_USER" "${APP_DIR}/.env"

BIND="$(grep -E '^[[:space:]]*PORTPATROL_BIND=' "${APP_DIR}/.env" | tail -n1 | cut -d= -f2- | tr -d '"'"'"' [:space:]' || true)"
BIND="${BIND:-0.0.0.0:5070}"
[[ "$BIND" =~ ^[0-9A-Za-z.:\[\]-]+:[0-9]+$ ]] || error "PORTPATROL_BIND '${BIND}' is not host:port."

info "Writing ${SERVICE_FILE} (bind ${BIND})"
cat > "$SERVICE_FILE" <<UNIT
[Unit]
Description=PortPatrol switch port and optics monitor
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
User=${RUN_USER}
Group=${RUN_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
# One worker: it runs the SNMP poller thread. (More workers are safe, since only
# one process per database polls, but they add nothing for this app.)
ExecStart=${APP_DIR}/venv/bin/gunicorn \\
    --workers 1 \\
    --threads 4 \\
    --bind ${BIND} \\
    --timeout 120 \\
    --access-logfile - \\
    --error-logfile - \\
    run:app
Restart=always
RestartSec=10s
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${APP_NAME}

[Install]
WantedBy=multi-user.target
UNIT

info "Reloading systemd"
systemctl daemon-reload
info "Enabling ${APP_NAME}"
systemctl enable "$APP_NAME" --quiet
info "Starting ${APP_NAME}"
systemctl restart "$APP_NAME"
systemctl status "$APP_NAME" --no-pager || true
info "Done. Logs: sudo journalctl -u ${APP_NAME} -f"
