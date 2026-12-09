"""
Logging: everything goes on the "portpatrol" logger (and its children
portpatrol.audit / .auth / .poller / .db). It always writes to stderr (the
systemd journal under gunicorn) and, when syslog is on (Settings page), to syslog:

  syslog server empty -> the local /dev/log socket
  syslog server set   -> udp or tcp to server:port

Every syslog line carries the app name "PortPatrol" in its header, so the
receiver files it under PortPatrol and not under the first word of the text:

  rfc5424 (default) <PRI>1 2026-12-09T14:03:07.123Z host PortPatrol 1234 - - INFO portpatrol.audit: LOGIN ...
  rfc3164           <PRI>Dec  9 14:03:07 host PortPatrol[1234]: INFO portpatrol.audit: LOGIN ...
  local /dev/log    <PRI>PortPatrol[1234]: INFO ...   (the local daemon adds time and host)

The syslog settings live in the database (Settings page) and are applied by
apply_syslog whenever they change, in every process.

Audit lines (portpatrol.audit) carry an event word first (LOGIN, SWITCH_ADD,
SWITCH_DOWN, ...) and key=value fields after it. Never log a password, an
SNMP community string, a session id or a database URL.
"""
import logging
import logging.handlers
import os
import socket
import sys
import time
from datetime import datetime, timezone

APP_NAME = "PortPatrol"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_FACILITIES = {name: getattr(logging.handlers.SysLogHandler, "LOG_" + name.upper())
               for name in ("local0", "local1", "local2", "local3", "local4",
                            "local5", "local6", "local7", "user", "daemon")}


def _header_safe(text: str, limit: int) -> str:
    """A syslog header field: printable ASCII, no spaces, at most limit chars."""
    out = "".join(c for c in text if 33 <= ord(c) <= 126)[:limit]
    return out or "-"


class SyslogFormatter(logging.Formatter):
    """Everything after <PRI>: a header naming the app, then the line.

    style: "rfc5424", "rfc3164", or "local" (the /dev/log socket: just the
    PortPatrol[pid]: tag, the local daemon stamps time and host itself)."""

    BODY = "%(levelname)s %(name)s: %(message)s"

    def __init__(self, style: str = "rfc5424"):
        super().__init__(self.BODY)
        self.style = style
        self.hostname = _header_safe(socket.gethostname(), 255)

    def format(self, record):
        body = super().format(record).replace("\n", " ")
        pid = os.getpid()
        if self.style == "rfc5424":
            ts = datetime.fromtimestamp(record.created, timezone.utc)
            stamp = ts.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (ts.microsecond // 1000)
            return "1 %s %s %s %d - - %s" % (stamp, self.hostname, APP_NAME, pid, body)
        tag = "%s[%d]: " % (APP_NAME, pid)
        if self.style == "rfc3164":
            t = time.localtime(record.created)
            stamp = "%s %2d %02d:%02d:%02d" % (_MONTHS[t.tm_mon - 1], t.tm_mday,
                                               t.tm_hour, t.tm_min, t.tm_sec)
            return "%s %s %s%s" % (stamp, self.hostname.split(".")[0], tag, body)
        return tag + body


class EventsOnly(logging.Filter):
    """Syslog detail "events": the audit lines (one per change of state, at any
    level) and any warning or error from the rest of the app, such as a poll
    that failed. Routine information lines stay in the journal."""

    def filter(self, record):
        return record.name == "portpatrol.audit" or record.levelno >= logging.WARNING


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
            msg = ("<%d>%s\n" % (prio, self.format(record))).encode("utf-8")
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
    """A syslog handler for (host, port, protocol, facility, format), or None."""
    host, port, protocol, facility_name, fmt = target[:5]
    facility = _FACILITIES.get(facility_name, logging.handlers.SysLogHandler.LOG_LOCAL0)
    if host:
        if protocol == "tcp":
            handler = TcpSyslogHandler((host, port), facility)
        else:
            handler = logging.handlers.SysLogHandler(address=(host, port), facility=facility,
                                                     socktype=socket.SOCK_DGRAM)
            handler.append_nul = False         # a trailing NUL shows up as junk remotely
        handler.setFormatter(SyslogFormatter(fmt))
        return handler
    for addr in ("/dev/log", "/var/run/syslog"):
        if not os.path.exists(addr):      # Python 3.11+ no longer fails here on its own
            continue
        try:
            handler = logging.handlers.SysLogHandler(address=addr, facility=facility)
        except OSError:
            continue
        handler.setFormatter(SyslogFormatter("local"))
        return handler
    return None


def apply_syslog(values: dict) -> None:
    """Settings listener: (re)build the syslog handler when its settings change."""
    log = logging.getLogger("portpatrol")
    target = ((values["syslog_host"], values["syslog_port"], values["syslog_protocol"],
               values["syslog_facility"], values["syslog_format"], values["syslog_detail"])
              if values["syslog_enabled"] else None)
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
            if target[5] == "events":
                handler.addFilter(EventsOnly())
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
        log.info("syslog: sending %s to %s", target[5], "%s:%s/%s (%s)" % (target[:3] + target[4:5])
                 if target[0] else "this server's syslog")
