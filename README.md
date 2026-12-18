# credfeto-dhcp

ISC Kea DHCPv4, run natively (Arch package `kea`, systemd, no containers) on six Arch VMs in a hot-standby HA cluster, to take DHCP off OPNsense. It can serve every network, Servers included (see [Served networks](#served-networks)); adding another network is a config change.

Each VM checks this repo out in root's home directory and runs `./update`, like the other credfeto service repos. The fleet baseline (credfeto-setup-arch-vm: SSH, firewalld, telegraf, journal upload, patching) is already on the hosts.

## Hosts

| Host | HA role | Management (eth0) | Client legs (every served network) |
| --- | --- | --- | --- |
| dhcp-01.servers.lan | backup | 192.168.150.61 | 192.168.x.246 |
| dhcp-02.servers.lan | backup | 192.168.150.62 | 192.168.x.247 |
| dhcp-03.servers.lan | backup | 192.168.150.63 | 192.168.x.248 |
| dhcp-04.servers.lan | primary | 192.168.150.64 | 192.168.x.249 |
| dhcp-05.servers.lan | standby | 192.168.150.65 | 192.168.x.250 |
| dhcp-06.servers.lan | backup | 192.168.150.66 | 192.168.x.251 |

## Served networks

| Name | Network | Subnet | Lease |
| --- | --- | --- | --- |
| `dns` | DNS VLAN 2 | 192.168.42.0/24 | 7 days |
| `printers` | Printers VLAN 4 | 192.168.66.0/24 | 7 days |
| `iot` | IoT VLAN 5 | 192.168.34.0/24 | 7 days |
| `cctv` | CCTV VLAN 6 | 192.168.60.0/24 | 7 days |
| `mainwifi` | MainWifi VLAN 8 | 192.168.80.0/24 | 1 day |
| `mainwired` | MainWired VLAN 28 | 192.168.28.0/24 | 7 days |
| `work` | Work VLAN 9 | 192.168.90.0/24 | 7 days |
| `media` | Media VLAN 15 | 192.168.15.0/24 | 1 day |
| `guest` | Guest VLAN 26 | 192.168.26.0/24 | 4 hours |
| `storage` | Storage VLAN 22 | 192.168.220.0/24 | 7 days |
| `servers` | Servers VLAN 3 | 192.168.150.0/24 | 7 days |

Every pool is `.41 - .245`, and the subnet `id` is the third octet. MainWifi keeps dnsmasq's 1-day lease, and Media
(TVs that come and go) uses the same. Media is 192.168.15.0/24, not 192.168.150.0/24, which Servers already uses. Guest
(VLAN 26) is 192.168.26.0/24 with a 4-hour lease, so the pool doesn't fill with stale guest leases.

### Servers: served on the management NIC

Servers (VLAN 3, 192.168.150.0/24) is the hosts' own management network, on eth0. A second NIC in the same subnet would
mean asymmetric routing and ARP flux, so it is served on eth0 itself: set `DHCP_LEG_SERVERS_IFACE=eth0` with no `_MAC` or
`_ADDRESS`, and add `servers` to `DHCP_SERVE`. Then:

- no networkd file is written: eth0 keeps its existing static config;
- eth0 stays in its own firewalld zone, which gets the `dhcp` service (removed again when `servers` is no longer served,
  only if `./update` added it);
- Kea listens on eth0 too, and the leg address is this host's management address from `config/ha.json`.

eth0 is refused for any other leg. `servers` is in `config/subnets.json` but only served where a host's `.env` says so.

**Before serving `servers`:** the hosts' own addresses (192.168.150.61-66) and every other static host on VLAN 3 inside
`.41 - .245` must be reserved in `local/reservations.csv` first, then the cut-over is: one backup host, the rest of the
backups, dhcp-05, dhcp-04 last, and only then turn off dnsmasq DHCP on VLAN 3.

**Reserve in-pool static hosts.** Kea pings a free address before offering it (see Ping check below), but a host that
is switched off doesn't answer. Any host with a static address inside a pool (for example dns-01..06,
192.168.42.101-106) needs a line in `local/reservations.csv`, or Kea can hand its address to another client.

## What lives where

| File | Committed | Contents |
| --- | --- | --- |
| `config/subnets.json` | yes | Each network: id, subnet, pool, routers, DNS servers, NTP, lease time, and the optional `domain-name` / `domain-search` |
| `config/ha.json` | yes | The HA peers: name, management address, role, and the peer port |
| `.env` | **no** | This host: `DHCP_HOST_NAME` (optional, its full name; defaults to the node name), `DHCP_SERVE` and one `DHCP_LEG_<NAME>_MAC` / `_ADDRESS` per leg (or `DHCP_LEG_<NAME>_IFACE=eth0` for the management NIC). See `.env.example` |
| `local/reservations.csv` | **no** | Static reservations, `mac,ip,hostname[,description]` per line (`#` comments). The site's MACs and names never go in the repo |

`./update` works, and serves the pool, when `local/reservations.csv` is missing or empty. A reservation outside every served subnet is skipped with a warning.

The optional fourth column, `description`, says what the device is, where it lives and who owns it. Use normal CSV
quoting when it contains a comma:

```text
# mac,ip,hostname[,description]
02:00:00:00:34:01,192.168.34.10,sample-printer,"Sample printer, conservatory"
02:00:00:00:34:02,192.168.34.11,sample-sensor
```

A description is rendered into the reservation as `"user-context": {"description": "..."}`, which Kea returns from
`reservation-get` and the lease commands. A row without one (or with an empty one) gets no `user-context`, so
three-column files render exactly as before.

## ./update

Idempotent, run by `credfeto-dhcp-update.timer` every 15 minutes (randomised) and by hand:

1. `git pull --ff-only`, then re-runs the pulled copy.
2. `pacman -S --needed kea python`.
3. Renders the Kea, networkd and telegraf config into a temp directory (`lib/render.py`).
4. Validates it with `kea-dhcp4 -t`. A rejected config is not installed; the running one stays.
5. Installs only what changed: the leg networkd `.network` and `.link` files, the firewalld zones, HA rules and management-zone DHCP, the telegraf input, the Kea sandbox drop-in and the timer.
6. Applies Kea: a changed hook set (HA peers, roles, port) or sandbox restarts it, anything else is a `config-reload` over the control socket. A restart that fails puts the previous config back and starts Kea on it, so Kea is never left stopped.

## Kea

- `kea-dhcp4` only (no DHCPv6, no DDNS: names come from credfeto-dns).
- Raw sockets on the client legs only, never on eth0.
- Leases in a memfile (`/var/lib/kea/kea-leases4.csv`) with LFC every hour.
- **HA peers are full host names** (`dhcp-04.servers.lan`), matched against this host's full name (`DHCP_HOST_NAME`, else `uname -n`) with no short-name fallback: `./update` fails, leaving the running config in place, if the name isn't in `config/ha.json`. Peers use the hosts' `servers.lan` zone names, so set each host's node name to match before deploying; if a host is ever renamed again, update `config/ha.json` in the same change.
- **HA:** `libdhcp_ha.so` and `libdhcp_lease_cmds.so`, hot-standby. dhcp-04 is primary, dhcp-05 standby, the other four backups: they receive every lease update and can be promoted. Peer traffic uses the management addresses on TCP 8000, through the DHCPv4 server's own HTTP listener (`http-dedicated-listener`), so there is no control agent.
  - `heartbeat-delay` 10 s: how often the active servers check each other.
  - `max-response-delay` 60 s: how long without a heartbeat before the partner counts as unresponsive.
  - `max-ack-delay` 5 s and `max-unacked-clients` 5: the standby also has to see 5 clients go unanswered for over 5 s before it takes over (`partner-down`), so a brief network blip between the peers doesn't cause a failover.
- **Ping check:** `libdhcp_ping_check.so` pings a free address (one ICMP echo, 100 ms timeout) before offering it. An address that answers is not offered: Kea declines it, logs `PING_CHECK_...` and offers the next free one. This guards statically addressed hosts that sit inside a pool but have no reservation. It is skipped for reserved or active leases, and for a renewing owner within 60 s (`ping-cltt-secs`) of its last lease. A declined lease reaches the HA peers through `libdhcp_ha.so`'s `lease4_server_decline` callout. The parameters are the ARM defaults, set explicitly in `lib/render.py`. Reserve any in-pool static host in `local/reservations.csv` anyway: a host that is switched off doesn't answer a ping.
- **Per subnet:** `authoritative`, `match-client-id: false` (clients are identified by MAC, so a device that changes or drops its client-id keeps one lease), `valid-lifetime` from `config/subnets.json` (7 days, MainWifi and Media 1 day, Guest 4 hours), renew and rebind at Kea's defaults (50% and 87.5%).
- **Options:** `routers`, all six DNS servers (rotated per subnet so the load spreads), `ntp-servers` (the subnet's router, which runs ntpd), plus `domain-name` and `domain-search` only where the subnet sets them. IoT sends neither: IoT clients are refused every `*.lan` zone, so a search domain only adds refused lookups. Never use `internal` or `markridgwell.com` as a search domain.
- **Control socket:** `/run/kea/kea4-ctrl-socket`. `/usr/local/libexec/credfeto-dhcp/keactl.py <command> [json-arguments]` sends one command, for example `keactl.py status-get`.
- **Logging:** the journal, at INFO. INFO logs each offer and lease allocation, release and decline per client. Setting `DHCP_LOG_PACKETS=1` in `.env` also logs every received packet (`kea-dhcp4.packets` at debug level 40); expect a lot more volume.
- **Sandbox:** `systemd/kea-dhcp4.service.d/hardening.conf` (NoNewPrivileges, CAP_NET_RAW (raw DHCP and ping-check ICMP sockets) and CAP_NET_BIND_SERVICE only, `ProtectSystem=strict` with write access to `/var/lib/kea`, `/run/kea` and `/run/lock/kea` only, kernel and device protections, the `@system-service` system call filter, and address families including `AF_PACKET` for the raw sockets). `systemd-analyze security` scores the merged unit 1.6 OK, against 6.7 for the package's unit alone.

## Network legs and firewall

Each served network has its own NIC (eth1, later eth2 and so on), untagged inside the guest. `./update` writes `/etc/systemd/network/30-credfeto-dhcp-<name>.network`, matched by MAC, with the static address only: no gateway, no DNS, no IPv6 RA, no link-local addressing, and no forwarding. eth0 belongs to the baseline and is never touched.

**Stable leg names.** The hosts boot with `net.ifnames=0`, so kernel names follow probe order: removing a NIC from the VM renames every later one (eth3 becomes eth2) at the next boot. So `./update` also writes `/etc/systemd/network/30-credfeto-dhcp-<name>.link`, matched by MAC, naming the leg's NIC `dhcp-<name>` (at most 15 characters; the render fails on a subnet name that would be longer). `net.ifnames=0` only turns off `NamePolicy=`, so the explicit `Name=` still applies, and the `30-` prefix sorts before `99-default.link`. The Kea interfaces, each subnet's `interface`, `legs.txt` and the firewalld zone binding use `dhcp-<name>` once the NIC has it, and until then the name the MAC has now, so nothing breaks before the rename. A zone keeps only its leg's current name. Files for legs no longer served are removed. eth0 and a subnet served on it get no `.link` file.

A `.link` name only applies when the device appears, so **reboot each host once** after the first `./update` that writes them (or the NIC re-appears another way); `./update` warns for each leg that still has its kernel name. Kea listens on the old `ethN` names until the next `./update` after that reboot (the timer runs 5 minutes after boot), once; from then on removing a NIC changes no leg's name, Kea binding or zone.

firewalld:

- **A zone per leg** (`dhcp-<name>`, target REJECT) bound to that interface. It allows only the `dhcp` service, with no masquerade and no forwarding.
- **Ping-check replies** need no rule: the echo reply to Kea's own echo request is a reply on a connection the host started, which firewalld accepts before any zone's target applies.
- **The HA port** gets one rich rule per other peer on eth0's zone, accepting TCP 8000 from that peer's management address only. Rules for peers that have left `config/ha.json` are removed. Nothing else on eth0's zone changes.

## Monitoring

`./update` installs `/etc/telegraf/telegraf.d/kea.conf`, an exec input running `kea_telegraf.py` every 30 s over the control socket, and adds telegraf to group `kea` so it can reach the socket. Kea creates the socket 0770.

| Measurement | Tags | Fields |
| --- | --- | --- |
| `kea` | `subnet=<name>` | `total_addresses`, `assigned_addresses`, `declined_addresses` |
| `kea` | `subnet=all` | `pkt4_discover_received`, `pkt4_request_received`, `pkt4_offer_sent`, `pkt4_ack_sent`, `pkt4_nak_sent`, `pkt4_receive_drop` |
| `kea_ha` | `role` | `state` (string, for example `hot-standby`, `partner-down`, `waiting`), `in_partner_down` (0 or 1) |

The alert rules live in credfeto-monitoring.

## Adding a network

1. Add the subnet to `config/subnets.json`: a new `id` (by convention the VLAN's third octet), subnet, pool, routers, the six DNS servers rotated to start from a different server, `ntp-servers` = the router, and `domain-name` / `domain-search` if that network should get them (`<vlan>.lan` once its zone exists, with search `<zone>, lan`).
2. Give each DHCP VM a NIC on the VLAN (untagged in the guest).
3. On each host, add `DHCP_LEG_<NAME>_MAC` and `DHCP_LEG_<NAME>_ADDRESS` to `.env`, without adding the name to `DHCP_SERVE` yet, and run `./update`.
4. Cut over (below).

## Cutover and rollback, per network

Staging: with the network not yet in `DHCP_SERVE`, Kea runs (and HA keeps the peers in step) but serves nothing on it.

1. Copy the current dnsmasq lease file off OPNsense.
2. Add the network to `DHCP_SERVE` on dhcp-04 and dhcp-05 first, run `./update` on both, and check `keactl.py status-get` shows them `hot-standby`.
3. Stop OPNsense serving DHCP on that interface.
4. On dhcp-04 (the primary), import the leases: `/usr/local/libexec/credfeto-dhcp/lease_import.py <dnsmasq.leases>`. Use `--dry-run` first. It adds only leases for served subnets that haven't expired, and HA passes them to the other peers.
5. Add the network to `DHCP_SERVE` on the four backups and run `./update`.
6. Check that clients renew (journal: `DHCP4_LEASE_ALLOC`) and that the `kea` metrics show assigned addresses.

**Rollback:** remove the network from `DHCP_SERVE` on all six hosts, run `./update` (Kea then stops serving it), and re-enable DHCP for it on OPNsense. Clients keep their addresses until the lease runs out and renew from OPNsense.

## Promoting a backup

Roles live in `config/ha.json`. To replace the primary or standby, change the roles there (exactly one `primary` and one `standby`; everyone else is `backup`) and merge. Every host picks it up on its next `./update`, which restarts Kea because the hook set changed. A host's own name (`DHCP_HOST_NAME`) never changes.

## Changelog

View [changelog][changelog].

## Contributing

See [contributing guidelines][contributing].

## Security

See [security policy][security].

## Licence

This project is licensed under the [MIT Licence][licence].

[changelog]: CHANGELOG.md
[contributing]: CONTRIBUTING.md
[licence]: LICENSE
[security]: SECURITY.md
