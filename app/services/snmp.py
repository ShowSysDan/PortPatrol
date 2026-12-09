"""Read-only SNMP v2c polling of one switch: name, ports, error counters, optics.

Pure SNMP: no database, no Flask. Settings (timeout, retries) are passed in by
the poller. NETGEAR M4250 / M4350 optics OIDs; see README -> "What is read".
"""
import re
import time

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
OID_IF_OPER = "1.3.6.1.2.1.2.2.1.8"           # 1 = link up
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
# Module inventory, read from each SFP's ID EEPROM (same ifIndex rows).
# Column 6 (part) was confirmed on a switch; 2, 5 and 9 follow the same
# NETGEAR box-services MIB table (boxsSfpInfoTable).
SFP_INFO = "1.3.6.1.4.1.4526.10.43.1.19.1"
OID_SFP_VENDOR = SFP_INFO + ".2"              # e.g. NETGEAR, FINISAR CORP.
OID_SFP_SERIAL = SFP_INFO + ".5"
OID_OPT_PART = SFP_INFO + ".6"                # e.g. AXM761
OID_SFP_TYPE = SFP_INFO + ".9"                # compliance, e.g. 10GBase-SR
TEMP_SCALE = 10.0
POWER_SCALE = 1000.0

# Limits on what one switch may send back. An M4350 stack has a few hundred
# interfaces. A device that keeps answering past these (a hostile or broken
# agent) fails its poll instead of growing memory or stalling the poller.
MAX_ROWS = 4096                  # rows per table column
MAX_TEXT = 255                   # characters kept of sysName, sysDescr, ifName, ifAlias
MAX_MODULE_TEXT = 64             # characters kept of a module's vendor, part, serial, type
MAX_INDEX = 2 ** 31 - 1          # ifIndex is 1..2^31-1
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


async def _get(engine, target, community, *oids):
    err_indication, err_status, _i, var_binds = await get_cmd(
        engine, CommunityData(community, mpModel=1), target, ContextData(),
        *(ObjectType(ObjectIdentity(oid)) for oid in oids))
    if err_indication:
        raise RuntimeError(str(err_indication))
    if err_status:
        raise RuntimeError(err_status.prettyPrint())
    return [_text(value) for _oid, value in var_binds]


async def _walk(engine, target, community, base_oid):
    """Walk one table column. Returns {index: value}.

    Only rows of the form base_oid.<ifIndex> are kept. More than MAX_ROWS
    replies (counting the ones skipped) fails the walk."""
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
            if rest.isdigit() and 1 <= int(rest) <= MAX_INDEX:
                rows[int(rest)] = _text(value)       # plain, capped text: nothing large is kept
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


def _number(value, scale=1.0):
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value))
    return float(match.group()) / scale if match else None


async def poll_switch(engine, ip, community, timeout=3.0, retries=1):
    """One full poll. Raises RuntimeError if the switch does not answer.

    Returns {"name", "description",
             "ports":   {ifIndex: {"name", "alias", "link_up", "rx_errors", "tx_errors"}},
             "optics":  {ifIndex: {"rx_dbm", "tx_dbm", "temp_c", "los"}},
             "modules": {ifIndex: {"vendor", "part", "serial", "type"}} or None}
    "modules" lists installed SFP / SFP+ modules (with or without diagnostics);
    None means the inventory table could not be read this time.
    """
    target = await _target(ip, timeout, retries)
    name, description = await _get(engine, target, community, OID_SYS_NAME, OID_SYS_DESCR)

    names = await _walk(engine, target, community, OID_IF_NAME)
    aliases = await _walk(engine, target, community, OID_IF_ALIAS)
    oper = await _walk(engine, target, community, OID_IF_OPER)
    rx = await _walk(engine, target, community, OID_IN_ERRORS)
    tx = await _walk(engine, target, community, OID_OUT_ERRORS)

    ports = {}
    for index in sorted(rx):
        ports[index] = {
            "name": names.get(index) or "port %d" % index,
            "alias": aliases.get(index, ""),
            "link_up": oper.get(index) == "1",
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
    return {"name": name, "description": description, "ports": ports, "optics": optics,
            "modules": modules}
