#!/usr/bin/env bash
# Install / update PortPatrol: Python venv, .env and the systemd service.
#   sudo bash install.sh
# Run from the PortPatrol checkout. Safe to run again: an existing venv is
# updated, an existing .env is never changed.
#
# First run, no .env yet: asks for the database connection and writes .env
# (chmod 600). Without a terminal it writes .env with placeholders and stops,
# so you can fill it in and run it again. Everything else is set after
# signing in, on the Settings page.
set -euo pipefail

APP_NAME="portpatrol"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR"
SERVICE_FILE="/etc/systemd/system/${APP_NAME}.service"
ENV_FILE="${APP_DIR}/.env"

info()  { echo "[INFO]  $*"; }
warn()  { echo "[WARN]  $*" >&2; }
error() { echo "[ERROR] $*" >&2; exit 1; }

[[ "$EUID" -eq 0 ]] || error "Run with sudo: sudo bash install.sh"
RUN_USER="${SUDO_USER:-}"
[[ -n "$RUN_USER" ]] || error "Could not determine the run user. Run via sudo, not as root directly."
id "$RUN_USER" &>/dev/null || error "User '$RUN_USER' does not exist."
as_user() { sudo -u "$RUN_USER" -H "$@"; }

[[ -f "${APP_DIR}/run.py" ]]       || error "run.py not found in ${APP_DIR}. Run install.sh from the PortPatrol directory."
[[ -f "${APP_DIR}/.env.example" ]] || error ".env.example not found in ${APP_DIR}."
command -v python3 >/dev/null      || error "python3 not found. Install it: sudo apt install -y python3 python3-venv"

# ---- Python virtualenv --------------------------------------------------------
if [[ ! -x "${APP_DIR}/venv/bin/python" ]]; then
  python3 -c "import ensurepip, venv" 2>/dev/null \
    || error "Python's venv module is missing. Install it: sudo apt install -y python3-venv"
  info "Creating venv/ (as ${RUN_USER})"
  as_user python3 -m venv "${APP_DIR}/venv"
fi
info "Installing Python packages"
as_user "${APP_DIR}/venv/bin/pip" install --quiet --upgrade pip
as_user "${APP_DIR}/venv/bin/pip" install --quiet -r "${APP_DIR}/requirements.txt"

# ---- .env -----------------------------------------------------------------------
# ask VAR "Question" "default" [secret]: reads from the terminal into VAR.
ask() {
  local __var="$1" __q="$2" __def="${3:-}" __secret="${4:-}" __ans=""
  if [[ -n "$__secret" ]]; then
    read -r -s -p "  ${__q}: " __ans </dev/tty; echo >/dev/tty
  else
    read -r -p "  ${__q}${__def:+ [${__def}]}: " __ans </dev/tty
  fi
  printf -v "$__var" '%s' "${__ans:-$__def}"
}

if [[ -f "$ENV_FILE" ]]; then
  info ".env exists, leaving it as it is"
else
  PP_DB_HOST="" PP_DB_PORT="5432" PP_DB_NAME="" PP_DB_USER="portpatrol" PP_DB_PASSWORD=""
  PP_AUTH_SCHEMA="shared" PP_BIND="0.0.0.0:5070"
  if [[ -r /dev/tty ]] && { : </dev/tty; } 2>/dev/null; then
    echo
    info "No .env yet. It only needs the database (Enter keeps the [default])."
    ask PP_DB_HOST     "Database host"
    ask PP_DB_PORT     "Database port" "$PP_DB_PORT"
    ask PP_DB_NAME     "Database name"
    ask PP_DB_USER     "Database user" "$PP_DB_USER"
    ask PP_DB_PASSWORD "Database password (not shown)" "" secret
    ask PP_AUTH_SCHEMA "Shared sign-in schema" "$PP_AUTH_SCHEMA"
    ask PP_BIND        "Listen address" "$PP_BIND"
    echo
  else
    warn "No terminal to ask on: writing .env with placeholders."
  fi
  export PP_DB_HOST PP_DB_PORT PP_DB_NAME PP_DB_USER PP_DB_PASSWORD PP_AUTH_SCHEMA PP_BIND
  # Values travel in the environment (never on a command line) and are written
  # by Python, so passwords with quotes, $ or # need no shell escaping.
  ( umask 077; "${APP_DIR}/venv/bin/python" - "${APP_DIR}/.env.example" "$ENV_FILE" <<'PY'
import os, re, sys
from urllib.parse import quote

src, dst = sys.argv[1], sys.argv[2]
e = os.environ.get
SAFE = re.compile(r"^[A-Za-z0-9._~:/@%+=,-]*$")

def val(v):
    """Bare when safe, else single-quoted (read the same by systemd and
    python-dotenv, and dotenv does no ${...} expansion inside single quotes)."""
    if SAFE.match(v):
        return v
    if "'" in v or "\\" in v or "\n" in v:
        sys.exit("[ERROR] Values can't contain ' or \\ or a line break.")
    return "'" + v + "'"

host, name = e("PP_DB_HOST", ""), e("PP_DB_NAME", "")
if host and name:
    url = "postgresql://%s:%s@%s:%s/%s" % (
        quote(e("PP_DB_USER", ""), safe=""), quote(e("PP_DB_PASSWORD", ""), safe=""),
        host, e("PP_DB_PORT", "5432"), quote(name, safe=""))
else:
    url = None                                   # keep the placeholder from .env.example

values = {
    "DATABASE_URL": url,
    "AUTH_DB_SCHEMA": e("PP_AUTH_SCHEMA") or None,
    "PORTPATROL_BIND": e("PP_BIND") or None,
}
out = []
for line in open(src, encoding="utf-8").read().splitlines():
    m = re.match(r"^#?\s?([A-Z_]+)=", line)
    if m and values.get(m.group(1)) is not None:
        line = "%s=%s" % (m.group(1), val(values.pop(m.group(1))))
    out.append(line)
with open(dst, "w", encoding="utf-8") as fh:
    fh.write("\n".join(out) + "\n")
print("ok" if url else "placeholder")
PY
  ) > "${APP_DIR}/.env.result" || { rm -f "$ENV_FILE" "${APP_DIR}/.env.result"; error "Could not write .env"; }
  RESULT="$(cat "${APP_DIR}/.env.result")"; rm -f "${APP_DIR}/.env.result"
  chown "$RUN_USER": "$ENV_FILE"; chmod 600 "$ENV_FILE"
  info "Wrote ${ENV_FILE} (chmod 600)"
  if [[ "$RESULT" != "ok" ]]; then
    error "DATABASE_URL still needs filling in. Edit ${ENV_FILE}, then run: sudo bash install.sh"
  fi
fi

grep -qE '^[[:space:]]*DATABASE_URL=.*(PASSWORD@DBHOST|@DBHOST)' "$ENV_FILE" \
  && error "DATABASE_URL in ${ENV_FILE} is still the example. Fill it in, then run this again."

chmod 600 "${APP_DIR}/.env"
chown "$RUN_USER" "${APP_DIR}/.env"

BIND="$(grep -E '^[[:space:]]*PORTPATROL_BIND=' "${APP_DIR}/.env" | tail -n1 | cut -d= -f2- | tr -d '"'"'"' [:space:]' || true)"
BIND="${BIND:-0.0.0.0:5070}"
BIND_RE='^[][0-9A-Za-z.:-]+:[0-9]+$'     # host:port, IPv6 as [::1]:5070
[[ "$BIND" =~ $BIND_RE ]] || error "PORTPATROL_BIND '${BIND}' is not host:port."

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
# Install requirements.txt on every start, so "git pull" + "systemctl restart"
# picks up new or changed packages. Packages already installed need no network.
# The leading "-": if pip fails (say PyPI is unreachable) the failure is logged
# and PortPatrol starts with the packages it already has.
ExecStartPre=-${APP_DIR}/venv/bin/pip install --quiet --no-input --disable-pip-version-check -r ${APP_DIR}/requirements.txt
TimeoutStartSec=300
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
# Sandboxing that leaves the app's own folder (venv, pip cache) writable.
# ProtectHome is not used: the app and its venv live in a home folder.
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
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
info "Done. Open http://<this server>:${BIND##*:}, sign in as a PortPatrol admin and"
info "check Settings (SNMP community, syslog server, ...). Logs: sudo journalctl -u ${APP_NAME} -f"
