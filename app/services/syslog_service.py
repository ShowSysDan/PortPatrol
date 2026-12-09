"""
Logging: everything goes on the "portpatrol" logger (and its children
portpatrol.audit / .auth / .poller / .db). It always writes to stderr (the
systemd journal under gunicorn) and, when SYSLOG_ENABLED, to syslog:

  SYSLOG_HOST empty -> the local /dev/log socket
  SYSLOG_HOST set   -> UDP to SYSLOG_HOST:SYSLOG_PORT

Audit lines (portpatrol.audit) carry an event word first (LOGIN, SWITCH_ADD,
SWITCH_DOWN, ...) and key=value fields after it. Never log a password, an
SNMP community string, a session id or a database URL.
"""
import logging
import logging.handlers
import socket
import sys

_FACILITIES = {name: getattr(logging.handlers.SysLogHandler, "LOG_" + name.upper())
               for name in ("local0", "local1", "local2", "local3", "local4",
                            "local5", "local6", "local7", "user", "daemon")}


def configure_logging(app) -> None:
    log = logging.getLogger("portpatrol")
    log.setLevel(logging.DEBUG if app.debug else logging.INFO)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(stream)

    cfg = app.config
    if not cfg.get("SYSLOG_ENABLED", True):
        return
    facility = _FACILITIES.get((cfg.get("SYSLOG_FACILITY") or "").lower(),
                               logging.handlers.SysLogHandler.LOG_LOCAL0)
    host = (cfg.get("SYSLOG_HOST") or "").strip()
    try:
        if host:
            handler = logging.handlers.SysLogHandler(
                address=(host, int(cfg.get("SYSLOG_PORT") or 514)),
                facility=facility, socktype=socket.SOCK_DGRAM)
        else:
            handler = None
            for addr in ("/dev/log", "/var/run/syslog"):
                try:
                    handler = logging.handlers.SysLogHandler(address=addr, facility=facility)
                    break
                except OSError:
                    continue
            if handler is None:
                log.info("syslog: no local socket; logging to stderr only")
                return
    except OSError as exc:
        log.warning("syslog: could not open handler: %s", exc)
        return
    handler.setFormatter(logging.Formatter("PortPatrol: %(levelname)s %(name)s: %(message)s"))
    log.addHandler(handler)
