"""Regression tests for overlay config generation and host IP application.

Three live-lab failures from 2026-12-30 are pinned here:

1. The static HER flood list must be a SPACE-separated VTEP list (the
   old lab's proven configlet syntax). A comma-separated list is
   rejected by cEOS with "Invalid input detected" — all four leaves
   failed on `vxlan vlan 101 flood vtep 10.0.1.11,10.0.1.12,10.0.1.13`.
2. apply_host_ip must fail loudly (with the apply output and the
   resulting address table) when the IPv4 address did not land on the
   host interface, instead of silently reporting success.
3. The generated MLAG block must use the control-SVI form proven on
   this cEOS image in the old HER lab (Vlan4094 SVI, `local-interface`
   + `peer-address <peer /31>`). The `peer-address heartbeat <mgmt IP>`
   form is CLI-accepted but leaves `show mlag` state "Disabled"
   (peer-address 0.0.0.0, local-interface empty) on all four leaves.

Run from the repo root:

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from arista_dc_lab_vxlan_base_topology import overlay  # noqa: E402
from arista_dc_lab_vxlan_base_topology.common import load_plan  # noqa: E402

PLAN_PATH = Path(__file__).resolve().parents[1] / "addressing-plan.yml"
LAB_NAME = "arista-dc-vxlan-base"

MGMT = {f"leaf{i}": f"172.20.20.{130 + i}" for i in range(1, 5)}


class FakeConn:
    """Minimal netmiko stand-in: returns canned outputs in call order."""

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.commands: list[str] = []

    def send_command(self, cmd: str) -> str:
        self.commands.append(cmd)
        return self.outputs.pop(0) if self.outputs else ""

    def disconnect(self) -> None:
        pass


class BuildLeafConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = load_plan(PLAN_PATH)
        self.attachments = overlay.topology_attachments(LAB_NAME)

    def test_flood_vtep_list_is_space_separated(self):
        # Each leaf floods to the other three leaves' Loopback1 VTEPs,
        # space-separated and never comma-separated (cEOS rejects commas).
        lines, _ = overlay.build_leaf_config(self.plan, "leaf1", MGMT, self.attachments)
        for vlan_id in (101, 102, 103):
            self.assertIn(
                f"   vxlan vlan {vlan_id} flood vtep 10.0.1.12 10.0.1.13 10.0.1.14",
                lines,
            )
        lines, _ = overlay.build_leaf_config(self.plan, "leaf4", MGMT, self.attachments)
        for vlan_id in (101, 102, 103):
            self.assertIn(
                f"   vxlan vlan {vlan_id} flood vtep 10.0.1.11 10.0.1.12 10.0.1.13",
                lines,
            )

    def test_no_flood_line_contains_a_comma(self):
        for node in ("leaf1", "leaf2", "leaf3", "leaf4"):
            lines, _ = overlay.build_leaf_config(self.plan, node, MGMT, self.attachments)
            flood_lines = [ln for ln in lines if "flood vtep" in ln]
            self.assertEqual(len(flood_lines), 3, f"{node}: expected 3 flood lines")
            for line in flood_lines:
                self.assertNotIn(",", line, f"{node}: comma in flood line: {line!r}")

    def test_vni_mapping_lines(self):
        lines, _ = overlay.build_leaf_config(self.plan, "leaf1", MGMT, self.attachments)
        self.assertIn("   vxlan vlan 101 vni 10101", lines)
        self.assertIn("   vxlan vlan 102 vni 10102", lines)
        self.assertIn("   vxlan vlan 103 vni 10103", lines)

    def test_mlag_block_uses_control_svi_form(self):
        # The proven form (old HER lab configlets on this same cEOS image):
        # VLAN 4094 control SVI per leaf, `mlag configuration` names it
        # with `local-interface Vlan4094` + `peer-address <peer /31>`.
        # The `peer-address heartbeat <mgmt IP>` form leaves the MLAG
        # state "Disabled" and must not appear anywhere.
        expected = {
            "leaf1": ("MLAG-LEAF12", "10.255.254.0/31", "10.255.254.1"),
            "leaf2": ("MLAG-LEAF12", "10.255.254.1/31", "10.255.254.0"),
            "leaf3": ("MLAG-LEAF34", "10.255.254.8/31", "10.255.254.9"),
            "leaf4": ("MLAG-LEAF34", "10.255.254.9/31", "10.255.254.8"),
        }
        for node, (domain, my_ctrl, peer_ctrl) in expected.items():
            lines, _ = overlay.build_leaf_config(self.plan, node, MGMT, self.attachments)
            self.assertIn("vlan 4094", lines)
            self.assertIn("interface Vlan4094", lines)
            self.assertIn(f"   ip address {my_ctrl}", lines)
            self.assertIn("   local-interface Vlan4094", lines)
            self.assertIn(f"   peer-address {peer_ctrl.split('/')[0]}", lines)
            self.assertIn(f"   domain-id {domain}", lines)
            self.assertIn("   peer-link Port-Channel100", lines)
            self.assertIn("no spanning-tree vlan-id 4094", lines)
            heartbeat = [ln for ln in lines if "heartbeat" in ln]
            self.assertEqual(heartbeat, [], f"{node}: heartbeat line leaked: {heartbeat}")

    def test_mlag_control_addresses_come_from_the_plan(self):
        # The plan is the source of truth: overlay.mlag[].control must
        # carry both ends of a /31 per pair, or build_leaf_config must
        # refuse to generate an MLAG block.
        for pair in overlay.mlag_pairs(self.plan):
            self.assertIn("control", pair, f"plan pair {pair['domain_id']} lacks control addresses")
            for switch in pair["switches"]:
                self.assertIn(switch, pair["control"], f"plan pair {pair['domain_id']} missing control for {switch}")


class ApplyHostIpTests(unittest.TestCase):
    def test_raises_when_ipv4_missing_after_apply(self):
        conn = FakeConn(["", "3: eth1    inet6 fe80::a8c1:abff:fe47:c264/64 scope link"])
        with mock.patch.object(overlay, "_connect", return_value=conn):
            with self.assertRaises(RuntimeError) as ctx:
                overlay.apply_host_ip(
                    "host1", "172.20.20.141", "192.168.101.33", 24, "eth1"
                )
        self.assertIn("192.168.101.33", str(ctx.exception))

    def test_returns_output_when_ipv4_present(self):
        conn = FakeConn([
            "",
            "3: eth1    inet 192.168.101.33/24 scope global eth1\n"
            "3: eth1    inet6 fe80::a8c1:abff:fe47:c264/64 scope link",
        ])
        with mock.patch.object(overlay, "_connect", return_value=conn):
            out = overlay.apply_host_ip(
                "host1", "172.20.20.141", "192.168.101.33", 24, "eth1"
            )
        self.assertIn("192.168.101.33", out)

    def test_retries_with_sudo_when_kernel_denies(self):
        # Live failure 2026-12-30: the alpine hosts' `admin` account is
        # not root, so `ip addr add` gets RTNETLINK EPERM. apply_host_ip
        # must retry through the NOPASSWD sudo rule the topology exec
        # installs, and succeed when the sudo attempt lands the address.
        conn = FakeConn([
            "ip: RTNETLINK answers: Operation not permitted",
            "",
            "3: eth1    inet 192.168.101.33/24 scope global eth1\n"
            "3: eth1    inet6 fe80::a8c1:abff:fe47:c264/64 scope link",
        ])
        with mock.patch.object(overlay, "_connect", return_value=conn):
            out = overlay.apply_host_ip(
                "host1", "172.20.20.141", "192.168.101.33", 24, "eth1"
            )
        self.assertIn("192.168.101.33", out)
        self.assertTrue(conn.commands[1].startswith("sudo ip link set"), conn.commands[1])
        self.assertIn("sudo ip addr add 192.168.101.33/24", conn.commands[1])


if __name__ == "__main__":
    unittest.main()