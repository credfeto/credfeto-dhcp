#!/usr/bin/env python3
"""Unit tests for lib/render.py: legs on their own NIC and on eth0."""

import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "lib"))

import render  # noqa: E402 pylint: disable=wrong-import-position,import-error

BASE_ENV = {
    "DHCP_HOST_NAME": "dhcp-04.servers.lan",
    "DHCP_LEG_IOT_ADDRESS": "192.168.34.249/24",
    "DHCP_LEG_IOT_IFACE": "eth1",
    "DHCP_LEG_IOT_MAC": "52:54:00:00:00:34",
}


class RenderCase(unittest.TestCase):
    """Render into a temp directory from a generated .env."""

    def setUp(self):
        # pylint: disable-next=consider-using-with
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out")

    def tearDown(self):
        self.tmp.cleanup()

    def run_render(self, reservations=None, **overrides):
        """Render with BASE_ENV plus overrides (None removes a key).

        reservations, if given, is the text of the reservations CSV.
        """
        env = dict(BASE_ENV)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        env_path = os.path.join(self.tmp.name, ".env")
        with open(env_path, "w", encoding="utf-8") as handle:
            handle.writelines(f"{key}={value}\n" for key, value in env.items())
        csv_path = os.path.join(self.tmp.name, "none.csv")
        if reservations is not None:
            csv_path = os.path.join(self.tmp.name, "reservations.csv")
            with open(csv_path, "w", encoding="utf-8") as handle:
                handle.write(reservations)
        render.render(REPO, env_path, csv_path, self.out)

    def read(self, name):
        """A rendered file's text."""
        with open(os.path.join(self.out, name), encoding="utf-8") as handle:
            return handle.read()


class RenderTest(RenderCase):
    """Subnets, legs and reservations."""

    def test_servers_on_management_nic(self):
        """servers on eth0: Kea listens there; no networkd file or zone."""
        self.run_render(
            DHCP_SERVE="iot,servers", DHCP_LEG_SERVERS_IFACE="eth0"
        )
        config = json.loads(self.read("kea-dhcp4.conf"))["Dhcp4"]
        self.assertEqual(
            config["interfaces-config"]["interfaces"], ["eth1", "eth0"]
        )
        servers = [
            s
            for s in config["subnet4"]
            if s["user-context"]["name"] == "servers"
        ]
        self.assertEqual(servers[0]["interface"], "eth0")
        self.assertEqual(servers[0]["id"], 150)
        self.assertEqual(self.read("legs.txt"), "iot eth1\n")
        self.assertEqual(self.read("mgmt-legs.txt"), "servers eth0\n")
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.out, "networkd"))),
            ["iot.link", "iot.network"],
        )

    def test_media_leg(self):
        """media on its own NIC: subnet 15, a networkd file and a zone leg."""
        self.run_render(
            DHCP_SERVE="iot,media",
            DHCP_LEG_MEDIA_ADDRESS="192.168.15.249/24",
            DHCP_LEG_MEDIA_IFACE="eth2",
            DHCP_LEG_MEDIA_MAC="52:54:00:00:00:15",
        )
        config = json.loads(self.read("kea-dhcp4.conf"))["Dhcp4"]
        self.assertEqual(
            config["interfaces-config"]["interfaces"], ["eth1", "eth2"]
        )
        media = [
            s
            for s in config["subnet4"]
            if s["user-context"]["name"] == "media"
        ][0]
        self.assertEqual(media["id"], 15)
        self.assertEqual(media["subnet"], "192.168.15.0/24")
        self.assertEqual(media["interface"], "eth2")
        self.assertEqual(media["valid-lifetime"], 86400)
        self.assertEqual(
            media["pools"], [{"pool": "192.168.15.41 - 192.168.15.245"}]
        )
        self.assertEqual(self.read("legs.txt"), "iot eth1\nmedia eth2\n")
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.out, "networkd"))),
            ["iot.link", "iot.network", "media.link", "media.network"],
        )
        network = self.read(os.path.join("networkd", "media.network"))
        self.assertIn("MACAddress=52:54:00:00:00:15", network)
        self.assertIn("Address=192.168.15.249/24", network)

    def test_guest_leg(self):
        """guest on its own NIC: subnet 26, 4-hour lease, networkd, zone."""
        self.run_render(
            DHCP_SERVE="iot,guest",
            DHCP_LEG_GUEST_ADDRESS="192.168.26.249/24",
            DHCP_LEG_GUEST_IFACE="eth2",
            DHCP_LEG_GUEST_MAC="52:54:00:00:00:26",
        )
        config = json.loads(self.read("kea-dhcp4.conf"))["Dhcp4"]
        self.assertEqual(
            config["interfaces-config"]["interfaces"], ["eth1", "eth2"]
        )
        guest = [
            s
            for s in config["subnet4"]
            if s["user-context"]["name"] == "guest"
        ][0]
        self.assertEqual(guest["id"], 26)
        self.assertEqual(guest["subnet"], "192.168.26.0/24")
        self.assertEqual(guest["interface"], "eth2")
        self.assertEqual(guest["valid-lifetime"], 14400)
        self.assertEqual(
            guest["pools"], [{"pool": "192.168.26.41 - 192.168.26.245"}]
        )
        self.assertEqual(self.read("legs.txt"), "iot eth1\nguest eth2\n")
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.out, "networkd"))),
            ["guest.link", "guest.network", "iot.link", "iot.network"],
        )
        network = self.read(os.path.join("networkd", "guest.network"))
        self.assertIn("MACAddress=52:54:00:00:00:26", network)
        self.assertIn("Address=192.168.26.249/24", network)

    def test_no_management_leg(self):
        """Without servers, mgmt-legs.txt is empty."""
        self.run_render(DHCP_SERVE="iot")
        self.assertEqual(self.read("mgmt-legs.txt"), "")
        self.assertEqual(self.read("legs.txt"), "iot eth1\n")

    def test_management_leg_refuses_mac_or_address(self):
        """IFACE=eth0 must not also carry a MAC or address."""
        for key, value in (
            ("DHCP_LEG_SERVERS_MAC", "52:54:00:00:01:50"),
            ("DHCP_LEG_SERVERS_ADDRESS", "192.168.150.249/24"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(
                render.RenderError, "leave"
            ):
                self.run_render(
                    DHCP_SERVE="servers",
                    DHCP_LEG_SERVERS_IFACE="eth0",
                    **{key: value},
                )

    def test_management_nic_only_for_its_own_subnet(self):
        """eth0 only serves the subnet holding this host's address."""
        with self.assertRaisesRegex(render.RenderError, "outside"):
            self.run_render(
                DHCP_SERVE="iot",
                DHCP_LEG_IOT_IFACE="eth0",
                DHCP_LEG_IOT_MAC=None,
                DHCP_LEG_IOT_ADDRESS=None,
            )

    def iot_reservations(self, text):
        """Render IoT with the given reservations CSV; its reservations."""
        self.run_render(reservations=text, DHCP_SERVE="iot")
        config = json.loads(self.read("kea-dhcp4.conf"))["Dhcp4"]
        return config["subnet4"][0]["reservations"]

    def test_reservation_with_description(self):
        """A fourth column renders as user-context.description."""
        reservations = self.iot_reservations(
            "02:00:00:00:34:01,192.168.34.10,printer,Sample printer\n"
        )
        self.assertEqual(
            reservations,
            [
                {
                    "hw-address": "02:00:00:00:34:01",
                    "ip-address": "192.168.34.10",
                    "hostname": "printer",
                    "user-context": {"description": "Sample printer"},
                }
            ],
        )

    def test_reservation_without_description(self):
        """No, or an empty, description: no user-context key."""
        reservations = self.iot_reservations(
            "02:00:00:00:34:01,192.168.34.10,three\n"
            "02:00:00:00:34:02,192.168.34.11,empty,\n"
            '02:00:00:00:34:03,192.168.34.12,quoted,""\n'
            "02:00:00:00:34:04,192.168.34.13,blank,  \n"
        )
        self.assertEqual(len(reservations), 4)
        for entry in reservations:
            self.assertNotIn("user-context", entry)

    def test_reservation_quoted_description_with_comma(self):
        """Normal CSV quoting keeps a comma inside the description."""
        reservations = self.iot_reservations(
            "02:00:00:00:34:01,192.168.34.10,printer,"
            '"Xerox C320 printer, conservatory"\n'
        )
        self.assertEqual(
            reservations[0]["user-context"],
            {"description": "Xerox C320 printer, conservatory"},
        )

    def test_reservation_unquoted_comma_refused(self):
        """More than four fields (an unquoted comma) is an error."""
        with self.assertRaisesRegex(render.RenderError, "quote"):
            self.iot_reservations(
                "02:00:00:00:34:01,192.168.34.10,printer,Printer, hall\n"
            )

    def test_three_column_file_renders_as_before(self):
        """A three-column file renders byte-for-byte as before #14."""
        self.run_render(
            reservations=(
                "# mac,ip,hostname\n"
                "02:00:00:00:34:01,192.168.34.10,sample-printer\n"
                "02:00:00:00:34:02,192.168.34.11,sample-sensor\n"
            ),
            DHCP_SERVE="iot",
        )
        expected = (
            '        "reservations": [\n'
            "          {\n"
            '            "hw-address": "02:00:00:00:34:01",\n'
            '            "ip-address": "192.168.34.10",\n'
            '            "hostname": "sample-printer"\n'
            "          },\n"
            "          {\n"
            '            "hw-address": "02:00:00:00:34:02",\n'
            '            "ip-address": "192.168.34.11",\n'
            '            "hostname": "sample-sensor"\n'
            "          }\n"
            "        ],\n"
            '        "user-context": {\n'
            '          "name": "iot"\n'
            "        }\n"
        )
        self.assertIn(expected, self.read("kea-dhcp4.conf"))

    def test_mac_on_management_nic_refused(self):
        """A MAC leg whose NIC turns out to be eth0 is still refused."""
        original = render.interface_for_mac
        render.interface_for_mac = lambda mac: "eth0"
        try:
            with self.assertRaisesRegex(
                render.RenderError, "is the management NIC"
            ):
                self.run_render(
                    DHCP_SERVE="servers",
                    DHCP_LEG_SERVERS_MAC="52:54:00:00:01:50",
                    DHCP_LEG_SERVERS_ADDRESS="192.168.150.249/24",
                )
        finally:
            render.interface_for_mac = original


class StableNameTest(RenderCase):
    """Each own-NIC leg's .link file and its fixed dhcp-<name> name."""

    def test_link_file(self):
        """Each own-NIC leg gets a .link naming its NIC dhcp-<name>."""
        self.run_render(DHCP_SERVE="iot")
        self.assertEqual(
            self.read(os.path.join("networkd", "iot.link")),
            "# Managed by credfeto-dhcp ./update: the 'iot' DHCP leg.\n"
            "# A fixed name tied to the MAC, so removing another NIC never\n"
            "# renames this one. Applies when the NIC appears (reboot).\n"
            "[Match]\n"
            "MACAddress=52:54:00:00:00:34\n"
            "\n"
            "[Link]\n"
            "Name=dhcp-iot\n",
        )

    def test_management_leg_has_no_link_file(self):
        """A subnet served on eth0 never gets a .link: eth0 keeps its name."""
        self.run_render(
            DHCP_SERVE="servers",
            DHCP_LEG_SERVERS_IFACE="eth0",
            DHCP_LEG_IOT_MAC=None,
            DHCP_LEG_IOT_ADDRESS=None,
            DHCP_LEG_IOT_IFACE=None,
        )
        self.assertEqual(os.listdir(os.path.join(self.out, "networkd")), [])

    def test_stable_names_fit_the_kernel_limit(self):
        """Every subnet in the repo gets a name within IFNAMSIZ (15)."""
        with open(
            os.path.join(REPO, "config", "subnets.json"), encoding="utf-8"
        ) as handle:
            names = list(json.load(handle))
        for name in names:
            self.assertLessEqual(len(render.stable_name(name)), 15)
        self.assertEqual(render.stable_name("mainwifi"), "dhcp-mainwifi")

    def test_stable_name_too_long_refused(self):
        """A subnet name that makes dhcp-<name> over 15 chars is refused."""
        with self.assertRaisesRegex(render.RenderError, "longer than 15"):
            render.stable_name("elevenchars")

    def _fake_sys_net(self, nics):
        """Point render at a fake /sys/class/net holding nics {name: mac}."""
        base = os.path.join(self.tmp.name, "sys-class-net")
        for iface, mac in nics.items():
            os.makedirs(os.path.join(base, iface))
            path = os.path.join(base, iface, "address")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(mac + "\n")
        original = render.SYS_NET
        render.SYS_NET = base
        self.addCleanup(setattr, render, "SYS_NET", original)

    def _leg_iface(self):
        """Render iot with no IFACE override; return Kea's interface."""
        self.run_render(DHCP_SERVE="iot", DHCP_LEG_IOT_IFACE=None)
        config = json.loads(self.read("kea-dhcp4.conf"))["Dhcp4"]
        self.assertEqual(
            config["interfaces-config"]["interfaces"],
            [config["subnet4"][0]["interface"]],
        )
        return config["subnet4"][0]["interface"]

    def test_before_reboot_uses_the_kernel_name(self):
        """Until the .link applies, the leg is found by MAC (ethN)."""
        self._fake_sys_net(
            {"eth0": "52:54:00:00:01:50", "eth3": "52:54:00:00:00:34"}
        )
        self.assertEqual(self._leg_iface(), "eth3")
        self.assertEqual(self.read("legs.txt"), "iot eth3\n")

    def test_after_reboot_uses_the_stable_name(self):
        """Once the NIC is dhcp-<name>, Kea, legs.txt and the zone use it."""
        self._fake_sys_net(
            {"eth0": "52:54:00:00:01:50", "dhcp-iot": "52:54:00:00:00:34"}
        )
        self.assertEqual(self._leg_iface(), "dhcp-iot")
        self.assertEqual(self.read("legs.txt"), "iot dhcp-iot\n")

    def test_stable_name_with_another_mac_is_ignored(self):
        """dhcp-<name> holding a different MAC is not this leg's NIC."""
        self._fake_sys_net(
            {"dhcp-iot": "52:54:00:00:00:99", "eth2": "52:54:00:00:00:34"}
        )
        self.assertEqual(self._leg_iface(), "eth2")


if __name__ == "__main__":
    unittest.main()
