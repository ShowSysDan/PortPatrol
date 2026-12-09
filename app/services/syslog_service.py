"""
Logging: everything goes on the "portpatrol" logger (and its children
portpatrol.audit / .auth / .poller / .db). It always writes to stderr (the
systemd journal under gunicorn) and, when SYSLOG_ENABLED, to syslog:

  SYSLOG_HOST empty -> the local /dev/log socket
  SYSLOG_HOST set   -> SYSLOG_PROTOCOL (udp, or tcp) to SYSLOG_HOST:SYSLOG_PORT

Audit lines (portpatrol.audit) carry an event word first (LOGIN, SWITCH_ADD,
SWITCH_DOWN, ...) and key=value fields after it. Never log a password, an
SNMP community string, a session id or a database URL.
"""
import logging
import logging.handlers
import socket
import sys
import time

_FACILITIES = {name: getattr(logging.handlers.SysLogHandler, "LOG_" + name.upper())
               for name in ("local0", "local1", "local2", "local3", "local4",
                            "local5", "local6", "local7", "user", "daemon")}


class TcpSyslogHandler(logging.handlers.SysLogHandler):
    """Syslog over TCP, one message per line (RFC 6587 newline framing).

    Unlike the stdlib handler it never blocks for long (3 s connect / send
    timeouts), survives the server being down at startup, and reconnects
    after the server restarts (at most one connection attempt every 30 s,
    lines in between are dropped: they are still in the journal)."""

    RETRY_S = 30

    def __init__(self, address, facility):
        logging.Handler.__init__(self)
        self.address, self.facility = address, facility
        self.socktype, self.unixsocket, self.ident, self.append_nul = socket.SOCK_STREAM, False, "", False
        self.socket, self._next_try = None, 0.0

    def createSocket(self):
        now = time.monotonic()
        if now < self._next_try:
            return
        try:
            self.socket = socket.create_connection(self.address, timeout=3)
            self.socket.settimeout(3)
        except OSError:
            self.socket, self._next_try = None, now + self.RETRY_S

    def _drop(self):
        if self.socket is not None:
            try:
                self.socket.close()
            except OSError:
                pass
        self.socket = None

    def emit(self, record):
        try:
            prio = self.encodePriority(self.facility, self.mapPriority(record.levelname))
            msg = ("<%d>%s\n" % (prio, self.format(record).replace("\n", " "))).encode("utf-8")
            with self.lock:
                for _attempt in (1, 2):
                    if self.socket is None:
                        self.createSocket()
                    if self.socket is None:
                        return
                    try:
                        self.socket.sendall(msg)
                        return
                    except OSError:
                        self._drop()
        except Exception:
            self.handleError(record)

    def close(self):
        with self.lock:
            self._drop()
        logging.Handler.close(self)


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
            address = (host, int(cfg.get("SYSLOG_PORT") or 514))
            if (cfg.get("SYSLOG_PROTOCOL") or "udp") == "tcp":
                handler = TcpSyslogHandler(address, facility)
            else:
                handler = logging.handlers.SysLogHandler(address=address, facility=facility,
                                                         socktype=socket.SOCK_DGRAM)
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
    log.info("syslog: sending to %s", "%s:%s/%s" % (host, cfg.get("SYSLOG_PORT") or 514,
                                                     cfg.get("SYSLOG_PROTOCOL") or "udp")
             if host else "the local syslog socket")
