"""Regression tests for the EOS output parsers in validate.py.

The parsers turn live `show` output into structured data; a silent
format change on an EOS upgrade would make every check fail (or worse,
pass) at once. These fixtures pin the accepted formats so a parser
change that breaks one is caught locally, before a lab run.

Fixtures mirror the formats documented in each parser's docstring:
`show bgp summary` in the narrow (interactive) and wide (Netmiko,
`terminal width 511`) layouts, `show ip ospf neighbor`,
`show ip ospf database`, `show interface`, `show ip route`, and ping
replies.

Run from the repo root:

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from arista_dc_lab_vxlan_base_topology.validate import (  # noqa: E402
    bgp_established,
    missing_bound_interfaces,
    parse_bgp_summary,
    parse_ip_mtu,
    parse_ospf_database,
    parse_ospf_neighbors,
    parse_route_next_hops,
    parse_unnumbered_neighbors,
    ping_ok,
)
from arista_dc_lab_vxlan_base_topology.common import find_plan, load_plan  # noqa: E402
from arista_dc_lab_vxlan_base_topology.overlay import (  # noqa: E402
    MODE_SUMMARIES,
    host_ping_checks,
    main,
)

BGP_SUMMARY_NARROW = """\
Router identifier 10.0.0.11, local AS number 65011

Neighbor                V   AS MsgRcvd MsgSent InQ OutQ Up/Down  State PfxRcd PfxAcc PfxAdv
  10.1.1.1              4  65001 120     240   0   0   0d2h    Estab 3       3       0
  10.1.2.1              4  65012   0       0   0   0   never     Idle  0       0       0
"""

BGP_SUMMARY_WIDE = """\
Router identifier 10.0.0.11, local AS number 65011

 Neighbor        AS  Session State AFI/SAFI AFI/SAFI State
                                   NLRI Rcd NLRI Acc NLRI Adv
 10.1.1.1       65001  Estab     unicast   unicast   Estab   3   3   0
 10.1.2.1       65012  Idle      unicast   unicast   Idle    0   0   0
"""

UNNUMBERED_NARROW = """\
Router identifier 10.0.0.11, local AS number 65011

Neighbor                V   AS MsgRcvd MsgSent InQ OutQ Up/Down  State PfxRcd PfxAcc PfxAdv
  fe80::250:56ff:fe00:1%Ethernet3  6  65001  40   60   0   0   0d1h  Estab 0  0  0
  fe80::250:56ff:fe00:2%Ethernet4  6  65012  0    0    0   0   never Idle   0  0  0
"""

UNNUMBERED_WIDE = """\
Router identifier 10.0.0.11, local AS number 65011

 Neighbor        AS  Session State AFI/SAFI AFI/SAFI State
                                   NLRI Rcd NLRI Acc NLRI Adv
 fe80::250:56ff:fe00:1%Ethernet3  65001  Estab  unicast  unicast  Estab  0  0  0
 fe80::250:56ff:fe00:2%Ethernet4  65012  Idle   unicast  unicast  Idle   0  0  0
"""

UNNUMBERED_WIDE_DUPLICATE_SCOPE = """\
Router identifier 10.0.0.11, local AS number 65011

 Neighbor        AS  Session State AFI/SAFI AFI/SAFI State
                                   NLRI Rcd NLRI Acc NLRI Adv
 fe80::250:56ff:fe00:1%Ethernet3  65001  Idle   unicast  unicast  Idle   0  0  0
 fe80::250:56ff:fe00:9%Ethernet3  65001  Estab  unicast  unicast  Estab  0  0  0
"""

# EOS 4.37 `show ip ospf neighbor`: eight columns — Neighbor ID,
# Instance, VRF, Pri, State, Dead Time, Address, Interface. On the
# /31 point-to-point links of this lab State reads plain `FULL` (no
# DR election); the broadcast variant below pins the role suffixes.
OSPF_NEIGHBOR = """\
Neighbor ID     Instance VRF      Pri State   Dead Time  Address  Interface
10.0.0.1          1        default  1   FULL    00:00:35  10.1.1.0  Ethernet3
10.0.0.2          1        default  1   FULL    00:00:38  10.1.2.0  Ethernet3
"""

OSPF_NEIGHBOR_BROADCAST = """\
Neighbor ID     Instance VRF      Pri State    Dead Time  Address  Interface
10.0.0.3          1        default  1   FULL/DR  00:00:39  10.1.3.0  Vlan4093
10.0.0.4          1        default  1   FULL/BDR 00:00:31  10.1.4.0  Vlan4094
"""

OSPF_DATABASE = """\
OSPF Router with ID (10.0.0.11) (Process ID 1)

                Router Link States (Area 0.0.0.0)

Link ID         ADV Router      Age  Seq#       Checksum  Link count
10.0.0.11       10.0.0.11       120 0x80000001 0x9A1B2C3D 3
10.0.0.1         10.0.0.1        118 0x70000005 0x4E5F6071 6

                Summary Link States (Area 0.0.0.0)

Link ID         ADV Router      Age  Seq#       Checksum  Link count
10.1.1.0         10.0.0.11       100 0x80000002 0x11223344 1
"""

INTERFACE_SHOW = """\
Ethernet1 is up, line protocol is up
  Hardware is Euclidean, address is 00:50:56:00:00:01
  Internet address is 10.1.1.1/31
  IP MTU 9214 bytes
"""

ROUTE_SHOW = """\
BGP routing table information (BGP version 4, BGP local AS number is 65011)
O*IA  10.0.0.11/32 [110/2]
        via 10.1.1.2, Ethernet1
        via 10.1.2.2, Ethernet2
"""

PING_LOSS = """\
Sending 5, 100-byte ICMP Echos to 10.0.0.11, timeout is 2 seconds:
!!!!!
Success rate is 100 percent (5/5), round-trip min/avg/max = 1/2/4 ms
"""

PING_PARTIAL = """\
Sending 5, 100-byte ICMP Echos to 10.0.0.11, timeout is 2 seconds:
!!...
--- 10.0.0.11 ping statistics ---
5 packets transmitted, 2 received, 60% packet loss
"""


class TestParseBgpSummary(unittest.TestCase):
    def test_narrow(self):
        router_id, local_as, neighbours = parse_bgp_summary(BGP_SUMMARY_NARROW)
        self.assertEqual(router_id, "10.0.0.11")
        self.assertEqual(local_as, 65011)
        self.assertEqual(neighbours["10.1.1.1"], {"as": "65001", "state": "Estab"})
        self.assertEqual(neighbours["10.1.2.1"], {"as": "65012", "state": "Idle"})
        self.assertTrue(bgp_established(neighbours, "10.1.1.1"))
        self.assertFalse(bgp_established(neighbours, "10.1.2.1"))
        self.assertFalse(bgp_established(neighbours, "10.9.9.9"))

    def test_wide(self):
        router_id, local_as, neighbours = parse_bgp_summary(BGP_SUMMARY_WIDE)
        self.assertEqual(router_id, "10.0.0.11")
        self.assertEqual(local_as, 65011)
        self.assertEqual(neighbours["10.1.1.1"], {"as": "65001", "state": "Estab"})
        self.assertEqual(neighbours["10.1.2.1"], {"as": "65012", "state": "Idle"})

    def test_no_bgp_process(self):
        router_id, local_as, neighbours = parse_bgp_summary("%Error: no such session")
        self.assertIsNone(router_id)
        self.assertIsNone(local_as)
        self.assertEqual(neighbours, {})

    def test_bgp_established_spellings(self):
        row = {"as": "65001", "state": "Established"}
        self.assertTrue(bgp_established({"1.2.3.4": row}, "1.2.3.4"))


class TestParseUnnumberedNeighbors(unittest.TestCase):
    def test_narrow(self):
        neighbours = parse_unnumbered_neighbors(UNNUMBERED_NARROW)
        self.assertEqual(set(neighbours), {"Ethernet3", "Ethernet4"})
        self.assertEqual(neighbours["Ethernet3"]["state"], "Estab")
        self.assertEqual(neighbours["Ethernet4"]["state"], "Idle")

    def test_wide(self):
        neighbours = parse_unnumbered_neighbors(UNNUMBERED_WIDE)
        self.assertEqual(neighbours["Ethernet3"]["state"], "Estab")
        self.assertEqual(neighbours["Ethernet4"]["state"], "Idle")

    def test_duplicate_scope_keeps_established(self):
        # One interface can print several link-local addresses, one of
        # which may be stuck in Connect/Idle; the Established row wins.
        neighbours = parse_unnumbered_neighbors(UNNUMBERED_WIDE_DUPLICATE_SCOPE)
        self.assertEqual(neighbours["Ethernet3"]["state"], "Estab")


class TestParseOspfNeighbors(unittest.TestCase):
    def test_rows(self):
        neighbours = parse_ospf_neighbors(OSPF_NEIGHBOR)
        self.assertEqual(
            neighbours["10.0.0.1"],
            {"state": "FULL", "address": "10.1.1.0", "interface": "Ethernet3"},
        )
        self.assertEqual(
            neighbours["10.0.0.2"],
            {"state": "FULL", "address": "10.1.2.0", "interface": "Ethernet3"},
        )

    def test_hms_dead_time_and_role_suffixes_parse(self):
        # Dead Time is hms (`00:00:35`) and broadcast segments carry
        # DR/BDR role suffixes in State; the row regex must handle both
        # without silently parsing zero neighbours (a too-strict column
        # match here makes every OSPF check fail at once).
        self.assertEqual(len(parse_ospf_neighbors(OSPF_NEIGHBOR)), 2)
        broadcast = parse_ospf_neighbors(OSPF_NEIGHBOR_BROADCAST)
        self.assertEqual(broadcast["10.0.0.3"]["state"], "FULL/DR")
        self.assertEqual(broadcast["10.0.0.3"]["interface"], "Vlan4093")
        self.assertEqual(broadcast["10.0.0.4"]["state"], "FULL/BDR")


class TestParseOspfDatabase(unittest.TestCase):
    def test_sections_become_types(self):
        lsas = parse_ospf_database(OSPF_DATABASE)
        self.assertIn(("Router", "10.0.0.11", "10.0.0.11"), lsas)
        self.assertIn(("Router", "10.0.0.1", "10.0.0.1"), lsas)
        self.assertIn(("Summary", "10.1.1.0", "10.0.0.11"), lsas)
        self.assertEqual(len(lsas), 3)


class TestMiscParsers(unittest.TestCase):
    def test_parse_ip_mtu_primary(self):
        self.assertEqual(parse_ip_mtu(INTERFACE_SHOW), 9214)

    def test_parse_ip_mtu_fallback(self):
        self.assertEqual(parse_ip_mtu("  MTU 1500 bytes"), 1500)
        self.assertIsNone(parse_ip_mtu("no mtu here"))

    def test_parse_route_next_hops(self):
        hops = parse_route_next_hops(ROUTE_SHOW)
        self.assertEqual(hops, [("10.1.1.2", "Ethernet1"), ("10.1.2.2", "Ethernet2")])

    def test_ping_ok(self):
        self.assertTrue(ping_ok(PING_LOSS))  # 100 percent success
        self.assertFalse(ping_ok(PING_PARTIAL))  # 60% packet loss
        self.assertFalse(ping_ok("nothing useful"))

    def test_missing_bound_interfaces_aliases(self):
        brief = "Et1  unranked  1  10.1.1.1\nLo0  local  1  10.0.0.11\n"
        self.assertEqual(missing_bound_interfaces(["Ethernet1", "Loopback0"], brief), [])
        self.assertEqual(
            missing_bound_interfaces(["Ethernet1", "Loopback0", "Ethernet9"], brief),
            ["Ethernet9"],
        )


class OverlayPingMatrixTest(unittest.TestCase):
    """The host ping matrix the overlay verify stage asserts, pinned to
    the phase 1 host/VLAN map in addressing-plan.yml."""

    @classmethod
    def setUpClass(cls):
        cls.plan = load_plan(find_plan(None))
        cls.hosts = cls.plan["overlay"]["hosts"]
        cls.checks = host_ping_checks(cls.plan)

    def test_every_unordered_host_pair_once(self):
        pairs = {(src, tgt) for src, tgt, _ in self.checks}
        self.assertEqual(len(pairs), len(self.checks))
        n = len(self.hosts)
        self.assertEqual(len(self.checks), n * (n - 1) // 2)

    def test_phase1_expectations(self):
        got = {(src, tgt): expect for src, tgt, expect in self.checks}
        ip = {h: e["ip"] for h, e in self.hosts.items()}
        # same-VLAN pairs must reach each other ...
        self.assertTrue(got[("host1", ip["host4"])])       # VLAN 101, cross-leaf
        self.assertTrue(got[("host2", ip["mlag-host"])])   # VLAN 102, over MLAG
        self.assertTrue(got[("host3", ip["mlag-host2"])])  # VLAN 103, over MLAG
        # ... different-VLAN pairs must NOT bridge (L2-only, no routing)
        self.assertFalse(got[("host1", ip["host2"])])

    def test_expectation_tracks_vlan(self):
        vlan = {h: e["vlan"] for h, e in self.hosts.items()}
        name_of_ip = {e["ip"]: h for h, e in self.hosts.items()}
        for src, tgt_ip, expect in self.checks:
            self.assertEqual(expect, vlan[src] == vlan[name_of_ip[tgt_ip]])

    def test_mode_gate(self):
        self.assertIn("l2-only", MODE_SUMMARIES)
        for mode in ("multicast", "evpn"):
            with self.assertRaises(SystemExit):
                main(["--mode", mode, "--dry-run"])

    def test_l2_only_dry_run_exits_zero(self):
        self.assertEqual(main(["--mode", "l2-only", "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()