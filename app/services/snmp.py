"""Read-only SNMP v2c polling of one switch: name, ports, error counters, optics.

Pure SNMP: no database, no Flask. Settings (timeout, retries) are passed in by
the poller. NETGEAR M4250 / M4350 optics OIDs; see README -> "What is read".
"""
import re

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
OID_OPT_PART = "1.3.6.1.4.1.4526.10.43.1.19.1.6"
TEMP_SCALE = 10.0
POWER_SCALE = 1000.0

_targets = {}     # (ip, timeout, retries) -> transport; one event loop (the poller's)


async def _target(ip, timeout, retries):
    key = (ip, timeout, retries)
    if key not in _targets:
        _targets[key] = await UdpTransportTarget.create((ip, 161), timeout=timeout, retries=retries)
    return _targets[key]


async def _get(engine, target, community, *oids):
    err_indication, err_status, _i, var_binds = await get_cmd(
        engine, CommunityData(community, mpModel=1), target, ContextData(),
        *(ObjectType(ObjectIdentity(oid)) for oid in oids))
    if err_indication:
        raise RuntimeError(str(err_indication))
    if err_status:
        raise RuntimeError(err_status.prettyPrint())
    return [str(value).strip() for _oid, value in var_binds]


async def _walk(engine, target, community, base_oid):
    """Walk one table column. Returns {index: value}."""
    rows = {}
    async for err_indication, err_status, _i, var_binds in bulk_walk_cmd(
        engine, CommunityData(community, mpModel=1), target, ContextData(),
        0, 25, ObjectType(ObjectIdentity(base_oid)), lexicographicMode=False,
    ):
        if err_indication:
            raise RuntimeError(str(err_indication))
        if err_status:
            raise RuntimeError(err_status.prettyPrint())
        for oid, value in var_binds:
            rows[int(str(oid).rsplit(".", 1)[1])] = value
    return rows


def _number(value, scale=1.0):
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value))
    return float(match.group()) / scale if match else None


async def poll_switch(engine, ip, community, timeout=3.0, retries=1):
    """One full poll. Raises RuntimeError if the switch does not answer.

    Returns {"name", "description",
             "ports":  {ifIndex: {"name", "alias", "link_up", "rx_errors", "tx_errors"}},
             "optics": {ifIndex: {"rx_dbm", "tx_dbm", "temp_c", "los", "part"}}}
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
            "name": str(names.get(index, "port %d" % index)),
            "alias": str(aliases.get(index, "")).strip(),
            "link_up": str(oper.get(index, "")) == "1",
            "rx_errors": int(rx[index]),
            "tx_errors": int(tx.get(index, 0)),
        }

    optics = {}
    try:
        opt_rx = await _walk(engine, target, community, OID_OPT_RX)
        opt_tx = await _walk(engine, target, community, OID_OPT_TX) if opt_rx else {}
        opt_temp = await _walk(engine, target, community, OID_OPT_TEMP) if opt_rx else {}
        opt_los = await _walk(engine, target, community, OID_OPT_LOS) if opt_rx else {}
        opt_part = await _walk(engine, target, community, OID_OPT_PART) if opt_rx else {}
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
            "los": str(opt_los.get(index, "")).strip() == "1",
            "part": str(opt_part.get(index, "")).strip(),
        }
    return {"name": name, "description": description, "ports": ports, "optics": optics}
