"""
Logging: everything goes on the "portpatrol" logger (and its children
portpatrol.audit / .auth / .poller / .db). It always writes to stderr (the
systemd journal under gunicorn) and, when syslog is on (Settings page), to syslog:

  syslog server empty -> the local /dev/log socket
  syslog server set   -> udp or tcp to server:port

The syslog settings live in the database (Settings page) and are applied by
apply_syslog whenever they change, in every process.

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
    """stderr (the journal) now. The syslog handler is added by apply_syslog
    once the settings can be read from the database, and replaced whenever
    an admin changes them on the Settings page."""
    log = logging.getLogger("portpatrol")
    log.setLevel(logging.DEBUG if app.debug else logging.INFO)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(stream)


_syslog = {"handler": None, "target": None}


def _open(target):
    """A syslog handler for (host, port, protocol, facility), or None."""
    host, port, protocol, facility_name = target
    facility = _FACILITIES.get(facility_name, logging.handlers.SysLogHandler.LOG_LOCAL0)
    if host:
        if protocol == "tcp":
            return TcpSyslogHandler((host, port), facility)
        return logging.handlers.SysLogHandler(address=(host, port), facility=facility,
                                              socktype=socket.SOCK_DGRAM)
    for addr in ("/dev/log", "/var/run/syslog"):
        try:
            return logging.handlers.SysLogHandler(address=addr, facility=facility)
        except OSError:
            continue
    return None


def apply_syslog(values: dict) -> None:
    """Settings listener: (re)build the syslog handler when its settings change."""
    log = logging.getLogger("portpatrol")
    target = ((values["syslog_host"], values["syslog_port"], values["syslog_protocol"],
               values["syslog_facility"]) if values["syslog_enabled"] else None)
    if target == _syslog["target"]:
        return
    old = _syslog["handler"]
    handler = None
    if target is not None:
        try:
            handler = _open(target)
        except OSError as exc:
            log.warning("syslog: could not open handler: %s", exc)
        if handler is not None:
            handler.setFormatter(logging.Formatter("PortPatrol: %(levelname)s %(name)s: %(message)s"))
            log.addHandler(handler)
    if old is not None:
        log.removeHandler(old)
        old.close()
    _syslog.update(handler=handler, target=target)
    if target is None:
        log.info("syslog: off (service journal only)")
    elif handler is None:
        log.info("syslog: no local socket; service journal only")
    else:
        log.info("syslog: sending to %s", "%s:%s/%s" % target[:3] if target[0]
                 else "this server's syslog")
