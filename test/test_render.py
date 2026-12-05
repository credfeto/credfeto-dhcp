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


class RenderTest(unittest.TestCase):
    """Render into a temp directory from a generated .env."""

    def setUp(self):
        # pylint: disable-next=consider-using-with
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out")

    def tearDown(self):
        self.tmp.cleanup()

    def run_render(self, **overrides):
        """Render with BASE_ENV plus overrides (None removes a key)."""
        env = dict(BASE_ENV)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        env_path = os.path.join(self.tmp.name, ".env")
        with open(env_path, "w", encoding="utf-8") as handle:
            handle.writelines(f"{key}={value}\n" for key, value in env.items())
        render.render(
            REPO, env_path, os.path.join(self.tmp.name, "none.csv"), self.out
        )

    def read(self, name):
        """A rendered file's text."""
        with open(os.path.join(self.out, name), encoding="utf-8") as handle:
            return handle.read()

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
            ["iot.network"],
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
            ["iot.network", "media.network"],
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
            ["guest.network", "iot.network"],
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


if __name__ == "__main__":
    unittest.main()
