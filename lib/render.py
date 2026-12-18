#!/usr/bin/env python3
"""Render this host's Kea, networkd and telegraf config from the repo.

Inputs: config/subnets.json and config/ha.json (in the repo), plus the
host-local .env and local/reservations.csv (never committed). Writes into
the output directory:

  kea-dhcp4.conf          the complete kea-dhcp4 configuration
  hooks.json              the hook libraries and their parameters, so
                          ./update can tell a reload from a restart
  networkd/<name>.network one file per served leg on its own NIC
  networkd/<name>.link    one file per served leg on its own NIC: names the
                          NIC dhcp-<name> by its MAC, so removing another NIC
                          never renames it
  legs.txt                "<subnet> <interface>" per served leg on its own NIC
  mgmt-legs.txt           "<subnet> <interface>" per subnet served on the
                          management NIC (no networkd file, no dhcp-* zone)
  peers.txt               "<address>" per other HA peer

Nothing here touches the live system: ./update validates the output with
kea-dhcp4 -t before installing any of it.
"""

import csv
import ipaddress
import json
import os
import re
import sys
from argparse import ArgumentParser

MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
CONTROL_SOCKET = "/run/kea/kea4-ctrl-socket"
LEASE_FILE = "/var/lib/kea/kea-leases4.csv"
VALID_ROLES = ("primary", "standby", "backup")
MGMT_IFACE = "eth0"
SYS_NET = "/sys/class/net"
IFNAMSIZ = 15


class RenderError(Exception):
    """A configuration problem that stops the render."""


def read_env(path):
    """Parse a KEY=value .env file (no quoting rules, # comments)."""
    values = {}
    if not os.path.exists(path):
        raise RenderError(f"{path} not found: copy .env.example")
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"')
    return values


def read_json(path):
    """Load a JSON file."""
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def served_subnets(env, subnets):
    """The subnet names DHCP_SERVE enables, checked against the file."""
    names = [
        name.strip()
        for name in env.get("DHCP_SERVE", "").split(",")
        if name.strip()
    ]
    for name in names:
        if name not in subnets:
            raise RenderError(
                f"DHCP_SERVE names '{name}', which is not in "
                "config/subnets.json"
            )
    return names


def interface_for_mac(mac):
    """The interface whose hardware address is mac, or None."""
    base = SYS_NET
    if not os.path.isdir(base):
        return None
    for iface in sorted(os.listdir(base)):
        try:
            with open(
                os.path.join(base, iface, "address"), encoding="utf-8"
            ) as handle:
                if handle.read().strip().lower() == mac:
                    return iface
        except OSError:
            continue
    return None


def stable_name(name):
    """The fixed interface name a leg's .link file gives its NIC."""
    stable = f"dhcp-{name}"
    if len(stable) > IFNAMSIZ:
        raise RenderError(
            f"interface name '{stable}' for '{name}' is longer than "
            f"{IFNAMSIZ} characters; shorten the subnet name"
        )
    return stable


def mac_of(iface):
    """The hardware address of iface, or None when it doesn't exist."""
    try:
        with open(
            os.path.join(SYS_NET, iface, "address"), encoding="utf-8"
        ) as handle:
            return handle.read().strip().lower()
    except OSError:
        return None


def leg_interface(mac, stable):
    """The leg NIC's current name: its stable name once the .link file has
    renamed it (after a reboot), else whatever name has the MAC now."""
    if mac_of(stable) == mac:
        return stable
    return interface_for_mac(mac)


def leg_for(env, name, mgmt_address):
    """This host's leg for subnet name: (mac, address, interface).

    DHCP_LEG_<NAME>_IFACE=eth0, with no MAC or ADDRESS, serves the subnet
    on the management NIC itself: mac is None (no networkd file is written,
    eth0 stays as it is) and the address is this host's management address
    from config/ha.json. eth0 is refused for any other leg.
    """
    prefix = f"DHCP_LEG_{name.upper().replace('-', '_')}_"
    mac = env.get(prefix + "MAC", "").lower()
    address = env.get(prefix + "ADDRESS", "")
    if env.get(prefix + "IFACE") == MGMT_IFACE:
        if mac or address:
            raise RenderError(
                f"{prefix}IFACE={MGMT_IFACE} serves '{name}' on the "
                f"management NIC: leave {prefix}MAC and {prefix}ADDRESS "
                "unset (its address is this host's address in "
                "config/ha.json)"
            )
        return None, mgmt_address, MGMT_IFACE
    if not MAC_RE.match(mac):
        raise RenderError(f"{prefix}MAC is missing or not a MAC address")
    try:
        ipaddress.ip_interface(address)
    except ValueError as error:
        raise RenderError(
            f"{prefix}ADDRESS is missing or not an address/prefix"
        ) from error
    iface = env.get(prefix + "IFACE") or leg_interface(mac, stable_name(name))
    if not iface:
        raise RenderError(
            f"no interface has MAC {mac} ({prefix}MAC); set {prefix}IFACE "
            "only where the NIC is absent"
        )
    if iface == MGMT_IFACE:
        raise RenderError(
            f"{prefix}MAC is the management NIC ({MGMT_IFACE}); to serve "
            f"'{name}' there, set {prefix}IFACE={MGMT_IFACE} with no MAC or "
            "ADDRESS"
        )
    return mac, address, iface


def check_leg_address(name, subnet, address):
    """The leg address must sit inside the subnet it serves."""
    network = ipaddress.ip_network(subnet["subnet"])
    if ipaddress.ip_interface(address).ip not in network:
        raise RenderError(
            f"leg address {address} for '{name}' is outside {network}"
        )


def read_reservations(path):
    """Rows of (mac, ip, hostname, description) from the host-local CSV.

    The description column is optional; quote it (normal CSV quoting) when
    it contains a comma. Empty hostname or description means none.
    """
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8", newline="") as handle:
        for number, row in enumerate(csv.reader(handle), start=1):
            if not row or row[0].strip().startswith("#"):
                continue
            if not 2 <= len(row) <= 4:
                raise RenderError(
                    f"{path}:{number}: expected mac,ip,hostname[,description]"
                    " (quote a description that contains a comma)"
                )
            mac = row[0].strip().lower()
            if not MAC_RE.match(mac):
                raise RenderError(f"{path}:{number}: bad MAC '{row[0]}'")
            try:
                address = ipaddress.ip_address(row[1].strip())
            except ValueError as error:
                raise RenderError(
                    f"{path}:{number}: bad IP '{row[1]}'"
                ) from error
            hostname = row[2].strip() if len(row) > 2 else ""
            description = row[3].strip() if len(row) > 3 else ""
            rows.append((mac, address, hostname, description))
    return rows


def reservations_for(subnet, rows):
    """Kea reservations for the rows that fall inside subnet."""
    network = ipaddress.ip_network(subnet["subnet"])
    result = []
    for mac, address, hostname, description in rows:
        if address not in network:
            continue
        entry = {"hw-address": mac, "ip-address": str(address)}
        if hostname:
            entry["hostname"] = hostname
        if description:
            entry["user-context"] = {"description": description}
        result.append(entry)
    return result


def option_data(subnet):
    """The DHCP options a subnet sends; domain options only if set."""
    options = [
        {"name": "routers", "data": subnet["routers"]},
        {
            "name": "domain-name-servers",
            "data": ", ".join(subnet["domain-name-servers"]),
        },
        {"name": "ntp-servers", "data": subnet["ntp-servers"]},
    ]
    if subnet.get("domain-name"):
        options.append({"name": "domain-name", "data": subnet["domain-name"]})
    if subnet.get("domain-search"):
        options.append(
            {
                "name": "domain-search",
                "data": ", ".join(subnet["domain-search"]),
            }
        )
    return options


def kea_subnet(name, subnet, iface, rows):
    """The subnet4 entry for one served subnet."""
    return {
        "id": subnet["id"],
        "subnet": subnet["subnet"],
        "interface": iface,
        "pools": [{"pool": subnet["pool"]}],
        "valid-lifetime": subnet.get("valid-lifetime", 604800),
        "authoritative": True,
        "match-client-id": False,
        "option-data": option_data(subnet),
        "reservations": reservations_for(subnet, rows),
        "user-context": {"name": name},
    }


def this_host_name(env):
    """This host's FULL name: DHCP_HOST_NAME if set, else the node name.

    Hosts are identified by their full name only (short names can repeat
    across VLANs), so there is no fallback between the two forms.
    """
    return env.get("DHCP_HOST_NAME", "") or os.uname().nodename


def this_peer(env, ha):
    """This host's entry in config/ha.json's peers."""
    me = this_host_name(env)
    for peer in ha["peers"]:
        if peer["name"] == me:
            return peer
    raise RenderError(
        f"this host's full name '{me}' is not a peer in config/ha.json "
        "(peers are full host names; set DHCP_HOST_NAME or fix ha.json)"
    )


def ha_hooks(env, ha):
    """The lease_cmds and HA hook entries for this host."""
    me = this_host_name(env)
    names = [peer["name"] for peer in ha["peers"]]
    if me not in names:
        raise RenderError(
            f"this host's full name '{me}' is not a peer in config/ha.json "
            "(peers are full host names; set DHCP_HOST_NAME or fix ha.json)"
        )
    roles = [peer["role"] for peer in ha["peers"]]
    if any(role not in VALID_ROLES for role in roles):
        raise RenderError("config/ha.json: role must be one of "
                          + ", ".join(VALID_ROLES))
    if roles.count("primary") != 1 or roles.count("standby") != 1:
        raise RenderError(
            "config/ha.json: hot-standby needs exactly one primary and one "
            "standby"
        )
    peers = [
        {
            "name": peer["name"],
            "url": f"http://{peer['address']}:{ha['port']}/",
            "role": peer["role"],
            "auto-failover": peer["role"] != "backup",
        }
        for peer in ha["peers"]
    ]
    return [
        {"library": "libdhcp_lease_cmds.so"},
        {
            "library": "libdhcp_ha.so",
            "parameters": {
                "high-availability": [
                    {
                        "this-server-name": me,
                        "mode": ha.get("mode", "hot-standby"),
                        "heartbeat-delay": 10000,
                        "max-response-delay": 60000,
                        "max-ack-delay": 5000,
                        "max-unacked-clients": 5,
                        "multi-threading": {
                            "enable-multi-threading": True,
                            "http-dedicated-listener": True,
                            "http-listener-threads": 0,
                            "http-client-threads": 0,
                        },
                        "peers": peers,
                    }
                ]
            },
        },
    ]


def ping_check_hook():
    """The ping-check hook: ICMP-probe a free address before offering it.

    Kea only knows about a statically addressed host when it has a
    reservation, so without this an in-pool static that is switched off
    can have its address handed out. Parameters are the ARM defaults,
    spelt out. An address that answers is declined, and libdhcp_ha.so's
    lease4_server_decline callout sends that declined lease to the peers.
    """
    return {
        "library": "libdhcp_ping_check.so",
        "parameters": {
            "enable-ping-check": True,
            "min-ping-requests": 1,
            "reply-timeout": 100,
            "ping-cltt-secs": 60,
            "ping-channel-threads": 0,
        },
    }


def loggers(env):
    """Journal (stdout) logging at INFO, packets on request."""
    result = [
        {
            "name": "kea-dhcp4",
            "output-options": [{"output": "stdout"}],
            "severity": "INFO",
        }
    ]
    if env.get("DHCP_LOG_PACKETS") == "1":
        result.append(
            {
                "name": "kea-dhcp4.packets",
                "output-options": [{"output": "stdout"}],
                "severity": "DEBUG",
                "debuglevel": 40,
            }
        )
    return result


def network_file(name, mac, address):
    """The systemd-networkd file for one leg: address only."""
    return (
        f"# Managed by credfeto-dhcp ./update: the '{name}' DHCP leg.\n"
        "# Address only: no gateway, no DNS, no RA, no link-local, so the\n"
        "# host never routes or resolves through a client network.\n"
        "[Match]\n"
        f"MACAddress={mac}\n"
        "\n"
        "[Link]\n"
        "RequiredForOnline=no\n"
        "\n"
        "[Network]\n"
        f"Address={address}\n"
        "DHCP=no\n"
        "IPv6AcceptRA=no\n"
        "LinkLocalAddressing=no\n"
        "LLMNR=no\n"
        "MulticastDNS=no\n"
        "IPv4Forwarding=no\n"
        "IPv6Forwarding=no\n"
    )


def link_file(name, mac):
    """The systemd .link file that names one leg's NIC by its MAC.

    udev applies it when the device appears (boot, or a re-trigger), and
    Name= still applies with net.ifnames=0, which only turns off
    NamePolicy=. The 30- prefix sorts before 99-default.link, so this file
    is the one that matches the NIC.
    """
    return (
        f"# Managed by credfeto-dhcp ./update: the '{name}' DHCP leg.\n"
        "# A fixed name tied to the MAC, so removing another NIC never\n"
        "# renames this one. Applies when the NIC appears (reboot).\n"
        "[Match]\n"
        f"MACAddress={mac}\n"
        "\n"
        "[Link]\n"
        f"Name={stable_name(name)}\n"
    )


def plan(repo, env_path, reservations_path):
    """Read every input; return (env, ha, legs, config)."""
    env = read_env(env_path)
    subnets = read_json(os.path.join(repo, "config", "subnets.json"))
    ha = read_json(os.path.join(repo, "config", "ha.json"))
    for name in subnets:
        if not NAME_RE.match(name):
            raise RenderError(f"subnet name '{name}' must match {NAME_RE}")
    rows = read_reservations(reservations_path)
    hooks = ha_hooks(env, ha) + [ping_check_hook()]

    legs = []
    kea_subnets = []
    for name in served_subnets(env, subnets):
        mac, address, iface = leg_for(
            env, name, this_peer(env, ha)["address"]
        )
        check_leg_address(name, subnets[name], address)
        legs.append((name, mac, address, iface))
        kea_subnets.append(kea_subnet(name, subnets[name], iface, rows))
    warn_unused_reservations(rows, kea_subnets)

    config = {
        "Dhcp4": {
            "interfaces-config": {
                "interfaces": [leg[3] for leg in legs],
                "dhcp-socket-type": "raw",
            },
            "control-sockets": [
                {"socket-type": "unix", "socket-name": CONTROL_SOCKET}
            ],
            "lease-database": {
                "type": "memfile",
                "persist": True,
                "name": LEASE_FILE,
                "lfc-interval": 3600,
            },
            "valid-lifetime": 604800,
            "hooks-libraries": hooks,
            "subnet4": kea_subnets,
            "loggers": loggers(env),
        }
    }
    return env, ha, legs, config


def warn_unused_reservations(rows, kea_subnets):
    """Say which reservations fall outside every served subnet."""
    served = [ipaddress.ip_network(s["subnet"]) for s in kea_subnets]
    for mac, address, *_ in rows:
        if not any(address in network for network in served):
            print(
                f"render: reservation {mac} {address} is outside every "
                "served subnet; skipped",
                file=sys.stderr,
            )


def write_text(path, text):
    """Write text to path."""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def render(repo, env_path, reservations_path, out):
    """Render everything into out; raises RenderError on bad input."""
    env, ha, legs, config = plan(repo, env_path, reservations_path)
    os.makedirs(os.path.join(out, "networkd"), exist_ok=True)
    write_text(
        os.path.join(out, "kea-dhcp4.conf"),
        json.dumps(config, indent=2) + "\n",
    )
    write_text(
        os.path.join(out, "hooks.json"),
        json.dumps(config["Dhcp4"]["hooks-libraries"], indent=2,
                   sort_keys=True) + "\n",
    )
    write_text(
        os.path.join(out, "legs.txt"),
        "".join(f"{leg[0]} {leg[3]}\n" for leg in legs if leg[1]),
    )
    write_text(
        os.path.join(out, "mgmt-legs.txt"),
        "".join(f"{leg[0]} {leg[3]}\n" for leg in legs if not leg[1]),
    )
    for name, mac, address, _ in legs:
        if not mac:
            continue
        write_text(
            os.path.join(out, "networkd", f"{name}.network"),
            network_file(name, mac, address),
        )
        write_text(
            os.path.join(out, "networkd", f"{name}.link"),
            link_file(name, mac),
        )
    me = this_host_name(env)
    write_text(
        os.path.join(out, "peers.txt"),
        "".join(
            f"{peer['address']}\n" for peer in ha["peers"]
            if peer["name"] != me
        ),
    )
    write_text(os.path.join(out, "ha-port.txt"), f"{ha['port']}\n")


def main(argv=None):
    """Command line entry point; returns the exit code."""
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--env", required=True)
    parser.add_argument("--reservations", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        render(args.repo, args.env, args.reservations, args.out)
    except (RenderError, KeyError, json.JSONDecodeError) as error:
        print(f"render: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
