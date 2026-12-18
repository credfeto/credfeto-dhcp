# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!--
Please ADD ALL Changes to the UNRELEASED SECTION and not a specific release
-->

## [Unreleased]
### Security
### Added
- MainWired VLAN 28 subnet (192.168.28.0/24) for the admin laptops on a cable (#23)
### Fixed
- Leg NICs get stable `dhcp-<subnet>` names from MAC-matched systemd .link files (#21)
- Set persist-credentials: false on repo-owned actions/checkout steps
### Changed
### Deprecated
### Removed
- The untagged `lan` subnet (192.168.10.0/24): VLAN 1 is being emptied (#19)
### Deployment Changes

<!--
Releases that have at least been deployed to staging, BUT NOT necessarily released to live.  Changes should be moved from [Unreleased] into here as they are merged into the appropriate release branch
-->

## [0.0.1] - 2026-12-09
### Added
- Kea ping-check hook: ping a free address before offering it, so in-pool statics are skipped (#6)
- Native Kea DHCPv4 hot-standby HA on the six dhcp VMs, rendered and applied by ./update (#1)
- IoT subnet (VLAN 5) with per-host leg, firewalld zone and reservations kept out of the repo
- Kea systemd sandbox, telegraf statistics input and a dnsmasq lease import script
- CI renders the sample config and validates it with kea-dhcp4 -t
- Serve LAN, DNS, Printers, CCTV, MainWifi, Work and Storage subnets as well as IoT (#4)
- Serve the Servers subnet (VLAN 3) on the management NIC eth0, keeping its firewalld zone (#8)
- Media subnet (VLAN 15, 192.168.15.0/24) for the TVs, with a one-day lease (#10)
- Guest subnet (VLAN 26, 192.168.26.0/24) for guest Wi-Fi, with a four-hour lease (#12)
- Optional reservation description column, rendered as Kea user-context (#14)
### Changed
- SDK - Updated DotNet SDK to 11.0.101

## [0.0.0] - Project created