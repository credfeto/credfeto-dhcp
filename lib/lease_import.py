#!/usr/bin/env python3
"""Import a dnsmasq lease file into Kea (one-off, at cutover).

Usage: lease_import.py [--dry-run] <dnsmasq.leases>

Each dnsmasq line is "expiry mac ip hostname client-id". Leases whose IP
is in a subnet this host serves are added with lease4-add on this host,
which must be the HA primary (HA then sends them to the other peers).
Leases that have already expired, or are outside every served subnet,
are skipped. The lease file is given on the command line at cutover; it
is never stored in the repo.
"""

import ipaddress
import os
import sys
import time
from argparse import ArgumentParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import keactl  # noqa: E402  pylint: disable=wrong-import-position


def first(answer):
    """Kea answers may come as a one-element list."""
    if isinstance(answer, list):
        return answer[0] if answer else {}
    return answer


def running_subnets():
    """(id, network, valid-lifetime) for each subnet Kea serves."""
    config = first(keactl.send("config-get"))
    dhcp4 = config.get("arguments", {}).get("Dhcp4", {})
    return [
        (
            subnet["id"],
            ipaddress.ip_network(subnet["subnet"]),
            subnet.get("valid-lifetime", 604800),
        )
        for subnet in dhcp4.get("subnet4", [])
    ]


def this_role():
    """This server's HA role, from status-get."""
    status = first(keactl.send("status-get"))
    for relationship in status.get("arguments", {}).get(
        "high-availability", []
    ):
        return relationship.get("ha-servers", {}).get("local", {}).get("role")
    return None


def parse(path):
    """Yield (expiry, mac, ip, hostname) from a dnsmasq lease file."""
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            parts = line.split()
            if len(parts) < 4:
                if parts:
                    print(f"{path}:{number}: skipped (too few fields)")
                continue
            try:
                expiry = int(parts[0])
                address = ipaddress.ip_address(parts[2])
            except ValueError:
                print(f"{path}:{number}: skipped (bad expiry or IP)")
                continue
            hostname = "" if parts[3] == "*" else parts[3]
            yield expiry, parts[1].lower(), address, hostname


def lease_for(entry, subnets, now):
    """The lease4-add arguments for a parsed entry, or None to skip it."""
    expiry, mac, address, hostname = entry
    for subnet_id, network, lifetime in subnets:
        if address not in network:
            continue
        if expiry and expiry <= now:
            return None
        # Keep dnsmasq's expiry; an infinite dnsmasq lease (0) gets a
        # full lifetime from now.
        lease = {
            "ip-address": str(address),
            "hw-address": mac,
            "subnet-id": subnet_id,
            "valid-lft": lifetime,
            "expire": expiry if expiry else now + lifetime,
            "force-create": True,
        }
        if hostname:
            lease["hostname"] = hostname
        return lease
    return None


def main(argv=None):
    """Command line entry point."""
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("leases")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    role = this_role()
    if role != "primary" and not args.dry_run:
        print(f"lease_import: this server is '{role}', not the HA primary")
        return 1
    subnets = running_subnets()
    now = int(time.time())
    added = skipped = failed = 0
    for entry in parse(args.leases):
        lease = lease_for(entry, subnets, now)
        if lease is None:
            skipped += 1
            continue
        if args.dry_run:
            print(f"would add {lease['ip-address']} {lease['hw-address']} "
                  f"{lease.get('hostname', '')}")
            added += 1
            continue
        answer = first(keactl.send("lease4-add", lease))
        if answer.get("result") == 0:
            added += 1
        else:
            failed += 1
            print(f"failed {lease['ip-address']}: {answer.get('text')}")
    print(f"lease_import: {added} added, {skipped} skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
