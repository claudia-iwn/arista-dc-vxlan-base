"""Regression tests for overlay ping-result parsing and the preflight gate.

The overlay preflight and the verify-stage host ping matrix both decide
reachability from ping output. Modern cEOS prints busybox-style ping
summaries — "5 packets transmitted, 5 received, 0% packet loss" — with
no "!!!" glyphs anywhere, so keying on the old EOS success format scores
every ping as a failure. That false negative was observed live on
2026-12-30: preflight flagged all 12 leaf->leaf Loopback1 pings while a
manual ping from leaf1 to leaf2 succeeded. The fixtures below pin the
accepted format, including the exact cEOS output captured from the live
lab, and the preflight gate against both outcomes.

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

# Captured verbatim from cEOS (leaf1# ping 10.0.1.12, 2026-12-30):
# busybox-style summary, no "!!!" glyphs anywhere in the output.
CEOS_PING_OK = """PING 10.0.1.12 (10.0.1.12) 72(100) bytes of data.
80 bytes from 10.0.1.12: icmp_seq=1 ttl=63 time=0.949 ms
80 bytes from 10.0.1.12: icmp_seq=2 ttl=63 time=0.770 ms
80 bytes from 10.0.1.12: icmp_seq=3 ttl=63 time=0.748 ms
80 bytes from 10.0.1.12: icmp_seq=4 ttl=63 time=0.813 ms
80 bytes from 10.0.1.12: icmp_seq=5 ttl=63 time=0.723 ms

--- 10.0.1.12 ping statistics ---
5 packets transmitted, 5 received, 0% packet loss, time 4ms
rtt min/avg/max/mdev = 0.723/0.800/0.949/0.079 ms, ipg/ewma 1.008/0.871 ms
"""

CEOS_PING_FAIL = """PING 10.0.1.13 (10.0.1.13) 72(100) bytes of data.

--- 10.0.1.13 ping statistics ---
5 packets transmitted, 0 received, 100% packet loss, time 10001ms
"""


class FakeConn:
    """Minimal stand-in for the netmiko connection the preflight uses."""

    def __init__(self, ping_output: str) -> None:
        self.ping_output = ping_output
        self.commands: list[str] = []

    def enable(self) -> None:
        pass

    def send_command(self, cmd: str) -> str:
        self.commands.append(cmd)
        if "include Loopback1" in cmd:
            # Every leaf's own VTEP address present, as on a configured lab.
            return ("Lo1  unassigned  up  up  10.0.1.11/32 10.0.1.12/32 "
                    "10.0.1.13/32 10.0.1.14/32")
        if cmd.startswith("ping "):
            return self.ping_output
        return ""

    def disconnect(self) -> None:
        pass


class PingParsingTests(unittest.TestCase):
    def test_ceos_busybox_success_summary(self):
        self.assertEqual(overlay._ping_received(CEOS_PING_OK), 5)

    def test_busybox_failure_summary(self):
        self.assertEqual(overlay._ping_received(CEOS_PING_FAIL), 0)

    def test_no_summary_line_counts_zero(self):
        self.assertEqual(overlay._ping_received(""), 0)
        self.assertEqual(overlay._ping_received("Invalid input"), 0)


class PreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = load_plan(PLAN_PATH)
        self.mgmt = {f"leaf{i}": f"172.20.20.{130 + i}" for i in range(1, 5)}

    def test_preflight_accepts_busybox_success_output(self):
        with mock.patch.object(
            overlay, "_connect", return_value=FakeConn(CEOS_PING_OK)
        ):
            overlay._preflight(self.plan, self.mgmt)  # must not raise

    def test_preflight_flags_unreachable_pings(self):
        with mock.patch.object(
            overlay, "_connect", return_value=FakeConn(CEOS_PING_FAIL)
        ):
            with self.assertRaises(SystemExit) as ctx:
                overlay._preflight(self.plan, self.mgmt)
        self.assertIn("not reachable", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()