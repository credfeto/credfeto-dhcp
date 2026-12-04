#!/usr/bin/env python3
"""Print Kea statistics and HA state as influx line protocol for telegraf.

Run by telegraf's exec input. Reads statistic-get-all and status-get over
kea-dhcp4's control socket and prints one "kea" line per subnet (tag
subnet = the subnet name, from the subnet's user-context) and one
server-wide line (subnet="all"), plus a "kea_ha" line with this server's
HA state. Prints nothing (and exits 0) when Kea is not answering, so a
stopped daemon shows up as missing data, not as a telegraf error flood.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import keactl  # noqa: E402  pylint: disable=wrong-import-position

SUBNET_STATS = (
    "total-addresses",
    "assigned-addresses",
    "declined-addresses",
)
SERVER_STATS = (
    "pkt4-discover-received",
    "pkt4-request-received",
    "pkt4-offer-sent",
    "pkt4-ack-sent",
    "pkt4-nak-sent",
    "pkt4-receive-drop",
)
SUBNET_RE = re.compile(r"^subnet\[(\d+)\]\.(.+)$")


def tag_value(value):
    """Escape a tag value for line protocol."""
    return re.sub(r"([ ,=])", r"\\\1", str(value))


def field(name):
    """Line protocol field name: dashes become underscores."""
    return name.replace("-", "_")


def latest(samples):
    """The newest sample's value from a Kea statistic."""
    return samples[0][0] if samples else 0


def subnet_names():
    """Map subnet id to its name, from the running config."""
    answer = keactl.send("config-get")
    if isinstance(answer, list):
        answer = answer[0]
    names = {}
    dhcp4 = answer.get("arguments", {}).get("Dhcp4", {})
    for subnet in dhcp4.get("subnet4", []):
        name = subnet.get("user-context", {}).get("name", subnet["id"])
        names[str(subnet["id"])] = name
    return names


def lines():
    """The line protocol lines for this server."""
    answer = keactl.send("statistic-get-all")
    if isinstance(answer, list):
        answer = answer[0]
    stats = answer.get("arguments", {})
    names = subnet_names()
    per_subnet = {}
    server = {}
    for key, samples in stats.items():
        match = SUBNET_RE.match(key)
        if match and match.group(2) in SUBNET_STATS:
            per_subnet.setdefault(match.group(1), {})[
                field(match.group(2))
            ] = latest(samples)
        elif key in SERVER_STATS:
            server[field(key)] = latest(samples)
    out = []
    for subnet_id, values in sorted(per_subnet.items()):
        name = tag_value(names.get(subnet_id, subnet_id))
        body = ",".join(f"{k}={v}i" for k, v in sorted(values.items()))
        out.append(f"kea,subnet={name} {body}")
    if server:
        body = ",".join(f"{k}={v}i" for k, v in sorted(server.items()))
        out.append(f"kea,subnet=all {body}")
    out.extend(ha_lines())
    return out


def ha_lines():
    """This server's HA state, from status-get."""
    answer = keactl.send("status-get")
    if isinstance(answer, list):
        answer = answer[0]
    result = []
    for relationship in answer.get("arguments", {}).get(
        "high-availability", []
    ):
        local = relationship.get("ha-servers", {}).get("local", {})
        state = local.get("state", "unknown")
        role = local.get("role", "unknown")
        result.append(
            f"kea_ha,role={tag_value(role)} "
            f'state="{state}",in_partner_down={int(state == "partner-down")}i'
        )
    return result


def main():
    """Print the lines; quiet when Kea is down."""
    try:
        for line in lines():
            print(line)
    except (OSError, ValueError, KeyError, IndexError) as error:
        print(f"kea_telegraf: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
