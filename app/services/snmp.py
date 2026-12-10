"""Read-only SNMP v2c polling of one switch: name, ports, error counters, optics.

Pure SNMP: no database, no Flask. Settings (timeout, retries) are passed in by
the poller. NETGEAR M4250 / M4350 optics OIDs; see README -> "What is read".
"""
import re
import time

from pysnmp.proto.rfc1905 import EndOfMibView, NoSuchInstance, NoSuchObject
from pysnmp.hlapi.v3arch.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    UdpTransportTarget,
    bulk_walk_cmd,
    get_cmd,
)


# Standard MIBs
OID_SYS_DESCR = "1.3.6.1.2.1.1.1.0"
OID_SYS_NAME = "1.3.6.1.2.1.1.5.0"            # the switch's hostname
OID_SYS_UPTIME = "1.3.6.1.2.1.1.3.0"          # TimeTicks (1/100 s) since the agent started
OID_IF_OPER = "1.3.6.1.2.1.2.2.1.8"           # 1 = link up
OID_IF_LAST_CHANGE = "1.3.6.1.2.1.2.2.1.9"    # sysUpTime at the port's last up / down change
OID_IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"
OID_OUT_ERRORS = "1.3.6.1.2.1.2.2.1.20"
OID_IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
OID_IF_ALIAS = "1.3.6.1.2.1.31.1.1.1.18"      # port description

# NETGEAR optics tables (confirmed by walking 1.3.6.1.4.1.4526.10.43 on an M4250/M4350).
# Readings are whole numbers that need scaling. Rows are indexed by ifIndex.
OPTICS = "1.3.6.1.4.1.4526.10.43.1.18.1"
OID_OPT_TEMP = OPTICS + ".2"                  # tenths of a degree C
OID_OPT_TX = OPTICS + ".5"                    # thousandths of a dBm
OID_OPT_RX = OPTICS + ".6"                    # thousandths of a dBm
OID_OPT_LOS = OPTICS + ".8"                   # 1 = loss of signal
# Module inventory, read from each SFP's ID EEPROM (same ifIndex rows):
# boxServicesFiberPortsOpticsInfoTable in NETGEAR-BOXSERVICES-PRIVATE-MIB.
SFP_INFO = "1.3.6.1.4.1.4526.10.43.1.19.1"
OID_SFP_VENDOR = SFP_INFO + ".2"              # e.g. NETGEAR, FINISAR CORP.
OID_SFP_SERIAL = SFP_INFO + ".5"
OID_OPT_PART = SFP_INFO + ".6"                # e.g. AXM761
OID_SFP_TYPE = SFP_INFO + ".9"                # compliance, e.g. 10GBase-SR
# LLDP-MIB (IEEE 802.1AB). What each port's neighbor says about itself.
# lldpRemTable rows are indexed by (time mark, local port number, remote index).
LLDP = "1.0.8802.1.1.2.1"
OID_LLDP_LOC_CHASSIS_TYPE = LLDP + ".3.1.0"
OID_LLDP_LOC_CHASSIS = LLDP + ".3.2.0"        # this switch's own chassis id
OID_LLDP_LOC_PORT_ID = LLDP + ".3.7.1.3"      # local port number -> port id (often ifName)
OID_LLDP_LOC_PORT_DESC = LLDP + ".3.7.1.4"
LLDP_REM = LLDP + ".4.1.1"
OID_LLDP_REM_CHASSIS_TYPE = LLDP_REM + ".4"
OID_LLDP_REM_CHASSIS = LLDP_REM + ".5"
OID_LLDP_REM_PORT_TYPE = LLDP_REM + ".6"
OID_LLDP_REM_PORT = LLDP_REM + ".7"
OID_LLDP_REM_PORT_DESC = LLDP_REM + ".8"
OID_LLDP_REM_SYS_NAME = LLDP_REM + ".9"
OID_LLDP_REM_SYS_DESC = LLDP_REM + ".10"
LLDP_MAC = {"chassis": 4, "port": 3}          # subtype codes meaning "a MAC address"
LLDP_NET = {"chassis": 5, "port": 4}          # "a network address" (IANA family byte first)
MAX_NEIGHBORS = 8                             # per port: more is a hub or a hostile neighbor

TEMP_SCALE = 10.0
POWER_SCALE = 1000.0

# Limits on what one switch may send back. An M4350 stack has a few hundred
# interfaces. A device that keeps answering past these (a hostile or broken
# agent) fails its poll instead of growing memory or stalling the poller.
MAX_ROWS = 4096                  # rows per table column
MAX_TEXT = 255                   # characters kept of sysName, sysDescr, ifName, ifAlias
MAX_MODULE_TEXT = 64             # characters kept of a module's vendor, part, serial, type
MAX_INDEX = 2 ** 31 - 1          # ifIndex is 1..2^31-1
MAX_SUB_ID = 2 ** 32 - 1         # any one part of a multi-part index (LLDP time mark)
MAX_RAW = 64                     # bytes kept of a binary value (chassis / port ids)
TARGET_TTL_S = 600               # hostnames are re-resolved this often

_targets = {}     # ip -> (transport, timeout, retries, created); the poller's event loop only


async def _target(ip, timeout, retries):
    entry = _targets.get(ip)
    if (entry is None or entry[1:3] != (timeout, retries)
            or time.monotonic() - entry[3] > TARGET_TTL_S):
        target = await UdpTransportTarget.create((ip, 161), timeout=timeout, retries=retries)
        _targets[ip] = entry = (target, timeout, retries, time.monotonic())
    return entry[0]


def forget_targets(keep_ips) -> None:
    """Drop cached targets for switches no longer polled."""
    for ip in list(_targets):
        if ip not in keep_ips:
            del _targets[ip]


def _text(value) -> str:
    return str(value).strip()[:MAX_TEXT]


def _octets(value) -> bytes:
    """A value's raw bytes (binary ids such as MAC addresses), capped."""
    raw = value.asOctets() if hasattr(value, "asOctets") else str(value).encode("utf-8", "replace")
    return raw[:MAX_RAW]


def _missing(value) -> bool:
    return isinstance(value, (NoSuchObject, NoSuchInstance, EndOfMibView))


async def _get_raw(engine, target, community, *oids):
    """Values as pysnmp objects; an object the agent does not have is None."""
    err_indication, err_status, _i, var_binds = await get_cmd(
        engine, CommunityData(community, mpModel=1), target, ContextData(),
        *(ObjectType(ObjectIdentity(oid)) for oid in oids))
    if err_indication:
        raise RuntimeError(str(err_indication))
    if err_status:
        raise RuntimeError(err_status.prettyPrint())
    return [None if _missing(value) else value for _oid, value in var_binds]


async def _get(engine, target, community, *oids):
    return [_text("" if value is None else value)
            for value in await _get_raw(engine, target, community, *oids)]


def _index(rest: str, parts: int):
    """The row index after the column OID: an int, or a tuple of `parts`
    ints. None if it is not exactly that shape."""
    pieces = rest.split(".")
    if len(pieces) != parts or not all(p.isdigit() for p in pieces):
        return None
    numbers = tuple(int(p) for p in pieces)
    if parts == 1:
        return numbers[0] if 1 <= numbers[0] <= MAX_INDEX else None
    return numbers if all(n <= MAX_SUB_ID for n in numbers) else None


async def _walk(engine, target, community, base_oid, parts=1, convert=_text):
    """Walk one table column. Returns {index: convert(value)}.

    Only rows of the form base_oid.<index> with exactly `parts` sub-ids are
    kept (an ifIndex when parts is 1, a tuple of ints otherwise). More than
    MAX_ROWS replies (counting the ones skipped) fails the walk."""
    rows = {}
    seen = 0
    prefix = base_oid + "."
    async for err_indication, err_status, _i, var_binds in bulk_walk_cmd(
        engine, CommunityData(community, mpModel=1), target, ContextData(),
        0, 25, ObjectType(ObjectIdentity(base_oid)), lexicographicMode=False,
        maxRows=MAX_ROWS + 1,
    ):
        if err_indication:
            raise RuntimeError(str(err_indication))
        if err_status:
            raise RuntimeError(err_status.prettyPrint())
        for oid, value in var_binds:
            seen += 1
            if seen > MAX_ROWS:
                raise RuntimeError("more than %d rows in %s" % (MAX_ROWS, base_oid))
            rest = str(oid)[len(prefix):] if str(oid).startswith(prefix) else ""
            index = _index(rest, parts)
            if index is not None and not _missing(value):
                rows[index] = convert(value)         # capped text or bytes: nothing large is kept
    return rows


_NOT_PRINTABLE = re.compile(r"[^\x20-\x7e]+")


def _module_text(value) -> str:
    """SFP EEPROM text: printable ASCII only (it is space- or NUL-padded), capped."""
    return _NOT_PRINTABLE.sub(" ", str(value)).strip()[:MAX_MODULE_TEXT]


async def _modules(engine, target, community, ports):
    """{ifIndex: {"vendor", "part", "serial", "type"}} for every port with a
    module that reports a vendor or part number. None if the table could not be
    read (then the stored inventory is left as it was)."""
    try:
        part = await _walk(engine, target, community, OID_OPT_PART)
        vendor = await _walk(engine, target, community, OID_SFP_VENDOR)
        serial = await _walk(engine, target, community, OID_SFP_SERIAL) if part or vendor else {}
        kind = await _walk(engine, target, community, OID_SFP_TYPE) if part or vendor else {}
    except RuntimeError:
        return None
    modules = {}
    for index in set(part) | set(vendor):
        entry = {"vendor": _module_text(vendor.get(index, "")),
                 "part": _module_text(part.get(index, "")),
                 "serial": _module_text(serial.get(index, "")),
                 "type": _module_text(kind.get(index, ""))}
        if index in ports and (entry["vendor"] or entry["part"]):
            modules[index] = entry
    return modules


def _lldp_id(subtype, raw: bytes, kind: str) -> str:
    """A chassis or port id as text: MAC addresses as aa:bb:.., IPv4 network
    addresses dotted, printable text as it is, anything else in hex."""
    if subtype == LLDP_MAC[kind] and len(raw) == 6:
        return ":".join("%02x" % b for b in raw)
    if subtype == LLDP_NET[kind] and len(raw) == 5 and raw[0] == 1:
        return ".".join(str(b) for b in raw[1:])
    text = raw.decode("ascii", "replace")
    if raw and text.isprintable() and "\ufffd" not in text:
        return text.strip()[:MAX_MODULE_TEXT]
    return raw.hex()[:MAX_MODULE_TEXT]


def _int(value):
    text = str(value).strip()
    return int(text) if text.isascii() and text.isdigit() else None


async def _lldp(engine, target, community, ports):
    """{"chassis": this switch's chassis id or "",
        "neighbors": {ifIndex: [{"chassis", "port", "port_desc", "sys_name", "sys_desc"}]}}
    None if the switch has no LLDP-MIB or the table could not be read."""
    try:
        loc_type, loc_chassis = await _get_raw(engine, target, community,
                                               OID_LLDP_LOC_CHASSIS_TYPE, OID_LLDP_LOC_CHASSIS)
        if loc_chassis is None:
            return None
        chassis = _lldp_id(_int(loc_type), _octets(loc_chassis), "chassis")
        rem_chassis = await _walk(engine, target, community, OID_LLDP_REM_CHASSIS, 3, _octets)
        neighbors = {}
        if rem_chassis:
            loc_port = await _walk(engine, target, community, OID_LLDP_LOC_PORT_ID, 1, _octets)
            loc_desc = await _walk(engine, target, community, OID_LLDP_LOC_PORT_DESC)
            rem_ctype = await _walk(engine, target, community, OID_LLDP_REM_CHASSIS_TYPE, 3)
            rem_ptype = await _walk(engine, target, community, OID_LLDP_REM_PORT_TYPE, 3)
            rem_port = await _walk(engine, target, community, OID_LLDP_REM_PORT, 3, _octets)
            rem_pdesc = await _walk(engine, target, community, OID_LLDP_REM_PORT_DESC, 3)
            rem_name = await _walk(engine, target, community, OID_LLDP_REM_SYS_NAME, 3)
            rem_sdesc = await _walk(engine, target, community, OID_LLDP_REM_SYS_DESC, 3)
            # LLDP numbers ports its own way: map each local port number to an
            # ifIndex by its port id or description (usually the ifName), else
            # take the number as the ifIndex.
            by_name = {}
            for index, port in ports.items():
                by_name.setdefault(port["name"], index)
            def if_index(num):
                for candidate in (_module_text(loc_port.get(num, b"").decode("ascii", "replace")),
                                  loc_desc.get(num, "")):
                    if candidate in by_name:
                        return by_name[candidate]
                return num if num in ports else None
            for key in sorted(rem_chassis):
                index = if_index(key[1])
                if index is None or len(neighbors.get(index, ())) >= MAX_NEIGHBORS:
                    continue
                neighbors.setdefault(index, []).append({
                    "chassis": _lldp_id(_int(rem_ctype.get(key, "")), rem_chassis[key], "chassis"),
                    "port": _lldp_id(_int(rem_ptype.get(key, "")), rem_port.get(key, b""), "port"),
                    "port_desc": _module_text(rem_pdesc.get(key, "")),
                    "sys_name": _module_text(rem_name.get(key, "")),
                    "sys_desc": _module_text(rem_sdesc.get(key, "")),
                })
        return {"chassis": chassis, "neighbors": neighbors}
    except RuntimeError:
        return None


def _number(value, scale=1.0):
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value))
    return float(match.group()) / scale if match else None


async def poll_switch(engine, ip, community, timeout=3.0, retries=1):
    """One full poll. Raises RuntimeError if the switch does not answer.

    Returns {"name", "description", "uptime" (TimeTicks or None),
             "ports":   {ifIndex: {"name", "alias", "link_up", "last_change",
                                   "rx_errors", "tx_errors"}},
             "optics":  {ifIndex: {"rx_dbm", "tx_dbm", "temp_c", "los"}},
             "modules": {ifIndex: {"vendor", "part", "serial", "type"}} or None}
    "modules" lists installed SFP / SFP+ modules (with or without diagnostics);
    None means the inventory table could not be read this time.
    "lldp" is _lldp()'s result (None: no LLDP this time). "last_change" is
    ifLastChange (TimeTicks, comparable with "uptime"), or None.
    """
    target = await _target(ip, timeout, retries)
    name, description = await _get(engine, target, community, OID_SYS_NAME, OID_SYS_DESCR)
    (uptime,) = await _get_raw(engine, target, community, OID_SYS_UPTIME)
    uptime = _int(uptime) if uptime is not None else None

    names = await _walk(engine, target, community, OID_IF_NAME)
    aliases = await _walk(engine, target, community, OID_IF_ALIAS)
    oper = await _walk(engine, target, community, OID_IF_OPER)
    rx = await _walk(engine, target, community, OID_IN_ERRORS)
    tx = await _walk(engine, target, community, OID_OUT_ERRORS)
    last_change = await _walk(engine, target, community, OID_IF_LAST_CHANGE)

    ports = {}
    for index in sorted(rx):
        ports[index] = {
            "name": names.get(index) or "port %d" % index,
            "alias": aliases.get(index, ""),
            "link_up": oper.get(index) == "1",
            "last_change": _int(last_change.get(index, "")),
            "rx_errors": int(rx[index]),
            "tx_errors": int(tx.get(index, 0)),
        }

    optics = {}
    try:
        opt_rx = await _walk(engine, target, community, OID_OPT_RX)
        opt_tx = await _walk(engine, target, community, OID_OPT_TX) if opt_rx else {}
        opt_temp = await _walk(engine, target, community, OID_OPT_TEMP) if opt_rx else {}
        opt_los = await _walk(engine, target, community, OID_OPT_LOS) if opt_rx else {}
    except RuntimeError:
        opt_rx = {}          # no optics table; errors are still reported
    for index in opt_rx:
        rx_dbm = _number(opt_rx[index], POWER_SCALE)
        tx_dbm = _number(opt_tx.get(index, ""), POWER_SCALE)
        if index not in ports or (rx_dbm is None and tx_dbm is None):
            continue
        optics[index] = {
            "rx_dbm": rx_dbm,
            "tx_dbm": tx_dbm,
            "temp_c": _number(opt_temp.get(index, ""), TEMP_SCALE),
            "los": opt_los.get(index) == "1",
        }
    modules = await _modules(engine, target, community, ports)
    lldp = await _lldp(engine, target, community, ports)
    return {"name": name, "description": description, "uptime": uptime, "ports": ports,
            "optics": optics, "modules": modules, "lldp": lldp}
