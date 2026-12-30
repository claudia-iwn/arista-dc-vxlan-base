"""Regression tests for overlay config generation and host IP application.

Two live-lab failures from 2026-12-30 are pinned here:

1. The static HER flood list must be a SPACE-separated VTEP list (the
   old lab's proven configlet syntax). A comma-separated list is
   rejected by cEOS with "Invalid input detected" — all four leaves
   failed on `vxlan vlan 101 flood vtep 10.0.1.11,10.0.1.12,10.0.1.13`.
2. apply_host_ip must fail loudly (with the apply output and the
   resulting address table) when the IPv4 address did not land on the
   host interface, instead of silently reporting success.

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


if __name__ == "__main__":
    unittest.main()