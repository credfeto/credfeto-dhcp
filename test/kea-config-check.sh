#!/bin/bash
# CI: run the render unit tests, then render the Kea config from
# .env.example + the sample reservations (with the IoT leg served, with the
# Servers subnet also served on the management NIC eth0, and with
# DHCP_SERVE empty) and check each with kea-dhcp4 -t, and that the
# ping-check hook is loaded. Runs as root inside an Arch container (see
# .github/workflows/kea-config-check.yml).

set -euo pipefail

pacman -Sy --noconfirm --needed kea python iproute2 > /dev/null

python3 /repo/test/test_render.py

ip link add eth1 type dummy
ip link set eth1 up
# The management NIC; the container normally has one already.
if ! ip link show eth0 > /dev/null 2>&1; then
    ip link add eth0 type dummy
    ip link set eth0 up
fi

work=$(mktemp -d)
sed 's/^# DHCP_LEG_IOT_IFACE=eth1$/DHCP_LEG_IOT_IFACE=eth1/' /repo/.env.example > "${work}/served.env"
sed 's/^DHCP_SERVE=.*/DHCP_SERVE=/' "${work}/served.env" > "${work}/empty.env"
sed 's/^DHCP_SERVE=.*/DHCP_SERVE=iot,servers/' "${work}/served.env" > "${work}/mgmt.env"
echo "DHCP_LEG_SERVERS_IFACE=eth0" >> "${work}/mgmt.env"

status=0
for variant in served mgmt empty; do
    echo "== ${variant}"
    python3 /repo/lib/render.py --repo /repo --env "${work}/${variant}.env" \
        --reservations /repo/test/reservations.sample.csv --out "${work}/${variant}"
    if ! python3 /repo/test/has_hook.py "${work}/${variant}/kea-dhcp4.conf" libdhcp_ping_check.so; then
        echo "::error::${variant}: the ping-check hook is missing from the rendered config"
        status=1
    fi
    if kea-dhcp4 -t "${work}/${variant}/kea-dhcp4.conf"; then
        echo "${variant}: kea-dhcp4 -t passed"
    else
        echo "::error::${variant}: kea-dhcp4 -t rejected the rendered config"
        status=1
    fi
done
exit "${status}"
