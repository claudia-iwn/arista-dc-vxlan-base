"""Break / fix practice for the arista-dc-vxlan-base underlay.

Applies one controlled fault at a time to a lab that already passes
`validate`, confirms the symptom is visible, then waits while you
diagnose and fix it over SSH. After each fix attempt it re-runs the
`validate` checks on the affected nodes, so a pass means the fabric
really is healthy again, not just that one command looked right.

Modes: OSPF (`--mode ospf`) and eBGP over /31 (`--mode ebgp`), matching
`validate`. The unnumbered eBGP variant follows the same pattern.

Every break is reversible. The script prints the exact fix config for
`--dry-run`, and `restore` at the prompt applies it for you. Breaks
are saved with `write memory` by default, like the build, so the
symptom persists until it is fixed.

Usage (from the repo root, after `uv sync` and a passing `validate`):

    uv run breakfix --mode ospf --list                 # see the scenarios
    uv run breakfix --mode ospf                        # pick one interactively
    uv run breakfix --mode ebgp --scenario ebgp-no-advertisement
    uv run breakfix --mode ospf --all                  # work through all of them
    uv run breakfix --mode ospf --dry-run --all        # print breaks and fixes, change nothing

At the prompt after a break: press Enter to re-check, `hint` for the
next hint, `restore` to apply the fix automatically, `quit` to restore
and move on.
"""

from __future__ import annotations

import argparse
import re
import time
from typing import Any, Callable

from .underlay import (
    _connect,
    discover_mgmt_ips,
    find_plan,
    load_plan,
    neighbours_by_node,
    prompt,
)
from .common import plan_path_type
from .validate import (
    bgp_established,
    check_node,
    missing_bound_interfaces,
    parse_bgp_summary,
    parse_ip_mtu,
    parse_ospf_neighbors,
    parse_route_next_hops,
)

# (broken, detail) for a symptom check on the scenario's primary node.
ExpectBroken = Callable[[Any, dict[str, Any]], tuple[bool, str]]


# ------------------------------------------------------------ symptom checks

def _ospf_neighbor_not_full(conn: Any, plan: dict[str, Any], peer_id: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        got = parse_ospf_neighbors(_conn.send_command("show ip ospf neighbor")).get(peer_id)
        if got is None:
            return True, f"{peer_id} absent from `show ip ospf neighbor`"
        if got["state"] != "FULL":
            return True, f"{peer_id} is {got['state']}, not FULL"
        return False, f"{peer_id} is FULL"
    return check


def _bgp_neighbor_not_established(conn: Any, plan: dict[str, Any], neighbor_ip: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        _rid, _asn, observed = parse_bgp_summary(_conn.send_command("show bgp summary"))
        got = observed.get(neighbor_ip)
        if got is None:
            return True, f"{neighbor_ip} absent from `show bgp summary`"
        if not bgp_established(observed, neighbor_ip):
            return True, f"{neighbor_ip} is {got['state']}, not Established"
        return False, f"{neighbor_ip} is Established"
    return check


def _bgp_neighbor_absent(conn: Any, plan: dict[str, Any], neighbor_ip: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        _rid, _asn, observed = parse_bgp_summary(_conn.send_command("show bgp summary"))
        if neighbor_ip in observed:
            return False, f"{neighbor_ip} still present ({observed[neighbor_ip]['state']})"
        return True, f"{neighbor_ip} absent from `show bgp summary`"
    return check


def _ospf_interface_unbound(conn: Any, plan: dict[str, Any], interface: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        missing = missing_bound_interfaces(
            [interface], _conn.send_command("show ip ospf interface brief")
        )
        if missing:
            return True, f"{interface} missing from `show ip ospf interface brief`"
        return False, f"{interface} bound in OSPF"
    return check


def _interface_mtu(conn: Any, plan: dict[str, Any], interface: str, wrong_mtu: int) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        mtu = parse_ip_mtu(_conn.send_command(f"show interface {interface}"))
        if mtu == wrong_mtu:
            return True, f"{interface} IP MTU is {mtu}, expected {plan['underlay'].get('mtu', 9214)}"
        return False, f"{interface} IP MTU is {mtu}"
    return check


def _route_has_one_next_hop(conn: Any, plan: dict[str, Any], dest: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        hops = parse_route_next_hops(
            _conn.send_command(f"show ip route {plan['loopback0'][dest]}")
        )
        if len(hops) == 1:
            return True, f"only one next hop for {plan['loopback0'][dest]}: {hops[0]}"
        return False, f"{len(hops)} next hop(s) for {plan['loopback0'][dest]}"
    return check


def _ospf_router_id(conn: Any, plan: dict[str, Any], wrong_id: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        match = re.search(r"Router ID is\s+(\d+\.\d+\.\d+\.\d+)",
                          _conn.send_command("show ip ospf"))
        if match and match.group(1) == wrong_id:
            return True, f"Router ID is {wrong_id}"
        return False, f"Router ID is {match.group(1) if match else 'not reported'}"
    return check


def _bgp_router_id(conn: Any, plan: dict[str, Any], wrong_id: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        router_id, _asn, _nbrs = parse_bgp_summary(_conn.send_command("show bgp summary"))
        if router_id == wrong_id:
            return True, f"BGP router-id is {wrong_id}"
        return False, f"BGP router-id is {router_id}"
    return check


def _bgp_advertisement_missing(conn: Any, plan: dict[str, Any], ip: str) -> ExpectBroken:
    def check(_conn: Any, _plan: dict[str, Any]) -> tuple[bool, str]:
        if "BGP routing table entry for" not in _conn.send_command(f"show ip bgp {ip}/32"):
            return True, f"{ip}/32 not in `show ip bgp`"
        return False, f"{ip}/32 present in `show ip bgp`"
    return check


# ------------------------------------------------------------------- apply

def apply_lines(node: str, mgmt_ip: str, lines: list[str], save: bool = True) -> str:
    """Apply config lines to one switch, the same way `underlay` does."""
    conn = _connect("arista_eos", mgmt_ip)
    try:
        conn.enable()
        if not conn.check_enable_mode():
            raise RuntimeError(
                f"Failed to enter privileged EXEC mode on {node} (no # prompt after enable)."
            )
        try:
            output = conn.send_config_set(
                lines, error_pattern=r"(?m)^%|Invalid input|Incomplete command"
            )
        except Exception as exc:
            raise RuntimeError(f"EOS rejected config on {node}: {exc}") from exc
        bad = [
            line.strip() for line in output.splitlines()
            if line.strip().startswith("%")
            or "Invalid input" in line or "Incomplete command" in line
        ]
        if bad:
            raise RuntimeError(f"EOS rejected config on {node}: {'; '.join(bad)}")
        if save:
            conn.send_command("write memory")
        return output
    finally:
        conn.disconnect()


def _apply_all(mgmt: dict[str, str], changes: list[tuple[str, list[str]]],
               save: bool, label: str) -> None:
    for node, lines in changes:
        print(f"    {label} on {node} ({mgmt[node]}):")
        for line in lines:
            print(f"      {line}")
        apply_lines(node, mgmt[node], lines, save=save)
        print(f"    {label} applied to {node}"
              + (" and saved." if save else " (running-config only)."))


def confirm_broken(conn: Any, plan: dict[str, Any], expect: ExpectBroken,
                   attempts: int = 3) -> tuple[bool, str]:
    """Wait for the symptom to show up, retrying like `validate` does."""
    broken, detail = False, ""
    for attempt in range(attempts):
        broken, detail = expect(conn, plan)
        if broken:
            break
        if attempt < attempts - 1:
            time.sleep(2)
    return broken, detail


def run_verification(mgmt: dict[str, str], plan: dict[str, Any],
                     mode: str, nodes: list[str], label: str) -> tuple[bool, list[str]]:
    """Run `validate.check_node` on the given nodes. Returns (passed, failures)."""
    failures: list[str] = []
    print(f"    --- {label} ---")
    for node in nodes:
        conn = _connect("arista_eos", mgmt[node])
        try:
            conn.enable()
            if not conn.check_enable_mode():
                raise RuntimeError("Failed to enter privileged EXEC mode (no # prompt after enable).")
            checks, _database = check_node(conn, plan, node, mode)
        except Exception as exc:
            failures.append(f"{node}: connection/checks: {exc}")
            print(f"    FAIL {node}: {exc}")
            continue
        finally:
            conn.disconnect()
        for name, ok, detail in checks:
            print(f"    {'PASS' if ok else 'FAIL'} {node} {name}: {detail}")
            if not ok:
                failures.append(f"{node}: {name}: {detail}")
    return not failures, failures


# ------------------------------------------------------------------ catalog

def _nb(plan: dict[str, Any], node: str, peer: str) -> dict[str, Any]:
    return next(
        nb for nb in neighbours_by_node(plan).get(node, []) if nb["peer"] == peer
    )


def build_catalog(plan: dict[str, Any], mode: str | None = None) -> list[dict[str, Any]]:
    """Scenario definitions, derived from the addressing plan.

    With `mode` given, only that mode's scenarios are returned (ids
    start with the mode name: `ospf-...` or `ebgp-...`).
    """
    ospf = plan["underlay"]["ospf"]
    area, process = ospf["area"], ospf["process"]
    paths = ospf.get("maximum_paths", 2)
    mtu = plan["underlay"].get("mtu", 9214)
    wrong_id = "10.0.0.99"

    # leaf1 <-> spine1 link, used by most scenarios.
    leaf1_spine1 = _nb(plan, "leaf1", "spine1")
    leaf1_spine2 = _nb(plan, "leaf1", "spine2")
    leaf1_loopback0 = plan["loopback0"]["leaf1"]
    leaf1_ip = leaf1_spine1["p2p_ip"]          # 10.1.1.1
    spine1_ip = leaf1_spine1["peer_p2p_ip"]    # 10.1.1.0
    leaf1_asn, spine1_asn = plan["asns"]["leaf1"], plan["asns"]["spine1"]

    scenarios: list[dict[str, Any]] = [
        {
            "id": "ospf-interface-down",
            "title": "OSPF: link interface shut down",
            "story": (
                "leaf1 lost its adjacency to spine1. Pings to other loopbacks still work "
                "via spine2, so the fabric looks healthy at first glance, but the ECMP "
                "path through spine1 for leaf1 is gone."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}", "   shutdown"]),
            ],
            "fix_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}", "   no shutdown"]),
            ],
            "expect_broken": _ospf_neighbor_not_full(None, plan, plan["loopback0"]["spine1"]),
            "hints": [
                "Start on leaf1: `show ip ospf neighbor` shows which router-id is missing, "
                "and `show ip ospf interface brief` shows whether the interface is even bound.",
                "The interface is bound but the adjacency is gone, so look at the link itself: "
                "`show interfaces status` and `show ip interface brief`.",
                "One side of a link is down. Compare leaf1's interface state with spine1's "
                "same link (`show ip interface brief` on both). The fix is one line on leaf1.",
            ],
            "lesson": (
                "An adjacency needs the interface up on both ends. A single down link only "
                "removes one path here because leaf1 has two spines; `validate` catches it "
                "through the missing adjacency, not through ping failures."
            ),
        },
        {
            "id": "ospf-no-area-line",
            "title": "OSPF: `ip ospf area` missing from a link interface",
            "story": (
                "leaf1 still pings spine2 directly on the /31, and the interface is up/up, "
                "but there is no OSPF adjacency to spine2 and no routes arrive through it."
            ),
            "nodes": ["leaf1", "spine2"],
            "verify_nodes": ["leaf1", "spine2"],
            "break_lines": [
                ("leaf1", [f"interface {leaf1_spine2['interface']}",
                           f"   no ip ospf area {area}",
                           "   no ip ospf network point-to-point"]),
            ],
            "fix_lines": [
                ("leaf1", [f"interface {leaf1_spine2['interface']}",
                           f"   ip ospf area {area}",
                           "   ip ospf network point-to-point"]),
            ],
            "expect_broken": _ospf_neighbor_not_full(None, plan, plan["loopback0"]["spine2"]),
            "hints": [
                "The interface is up/up with an IP, so check the protocol view: "
                "`show ip ospf interface brief` on leaf1, then `show ip ospf neighbor`.",
                "The interface is absent from the OSPF interface list even though its IP is "
                "fine. That means the interface is not joined to OSPF at all.",
                "`show running-config interfaces Ethernet4` on leaf1. The two `ip ospf` lines "
                "the build generates for a link interface are gone; restore both.",
            ],
            "lesson": (
                "Binding is per interface. Without `ip ospf area` the interface carries IP "
                "only, so direct pings work but no hellos are sent and no routes are learned "
                "over the link."
            ),
        },
        {
            "id": "ospf-passive-interface",
            "title": "OSPF: link accidentally made passive",
            "story": (
                "spine1 still shows Ethernet3 in the OSPF interface list and the link is "
                "up/up, but leaf3 never forms an adjacency to spine1 and leaf3's routes "
                "arrive only via spine2."
            ),
            "nodes": ["spine1", "leaf3"],
            "verify_nodes": ["spine1", "leaf3"],
            "break_lines": [
                ("spine1", [f"router ospf {process}",
                            f"   passive-interface {_nb(plan, 'spine1', 'leaf3')['interface']}"]),
            ],
            "fix_lines": [
                ("spine1", [f"router ospf {process}",
                            f"   no passive-interface {_nb(plan, 'spine1', 'leaf3')['interface']}"]),
            ],
            "expect_broken": _ospf_neighbor_not_full(None, plan, plan["loopback0"]["leaf3"]),
            "hints": [
                "On spine1, `show ip ospf interface` shows the state of each interface. "
                "Compare Ethernet3 with the other link interfaces.",
                "Ethernet3 is Passive. Passive interfaces join the area but send no hellos, "
                "so the peer can never form an adjacency with them.",
                "Look at `show running-config router ospf 1`. The build uses "
                "`passive-interface default` plus a `no passive-interface` per link; one of "
                "those negations is missing for Ethernet3. Restore it.",
            ],
            "lesson": (
                "Passive is a per-interface exception to `passive-interface default`. It is "
                "correct for loopbacks and wrong for links, and it fails silently because the "
                "interface still appears in the OSPF interface list."
            ),
        },
        {
            "id": "ospf-loopback-not-advertised",
            "title": "OSPF: Loopback0 not joined to OSPF",
            "story": (
                "leaf1 has all four adjacencies FULL, yet other switches cannot ping "
                "10.0.0.11 and `show ip route 10.0.0.11` is empty everywhere except leaf1 "
                "itself."
            ),
            "nodes": ["leaf1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", ["interface Loopback0", f"   no ip ospf area {area}"]),
            ],
            "fix_lines": [
                ("leaf1", ["interface Loopback0", f"   ip ospf area {area}"]),
            ],
            "expect_broken": _ospf_interface_unbound(None, plan, "Loopback0"),
            "hints": [
                "Adjacencies are all FULL, so this is an advertisement problem, not a link "
                "problem. Check `show ip ospf interface brief` on leaf1.",
                "Loopback0 is missing from the OSPF interface list. An interface not in the "
                "area cannot be advertised, even though `passive-interface default` would "
                "have kept it from forming adjacencies.",
                "`show running-config interfaces Loopback0`. The build puts an `ip ospf area` "
                "line on both loopbacks; it is gone here. Re-add it.",
            ],
            "lesson": (
                "Loopbacks are advertised passively, but they still need an `ip ospf area` "
                "line. Without it the router is present in the LSDB yet its loopback /32 is "
                "invisible to the fabric."
            ),
        },
        {
            "id": "ospf-area-mismatch",
            "title": "OSPF: wrong area on one link interface",
            "story": (
                "leaf1's link to spine1 stopped forming an adjacency after a config edit. "
                "The interface is up/up, the /31 pings work, and the other three adjacencies "
                "on leaf1 are FULL."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}",
                           f"   no ip ospf area {area}",
                           "   ip ospf area 1"]),
            ],
            "fix_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}",
                           "   no ip ospf area 1",
                           f"   ip ospf area {area}"]),
            ],
            "expect_broken": _ospf_neighbor_not_full(None, plan, plan["loopback0"]["spine1"]),
            "hints": [
                "Check `show ip ospf interface` on both ends of the link. Hellos carry the "
                "area, so a mismatch means the two sides never agree on the network.",
                "leaf1's Ethernet3 reports area 1 while spine1's Ethernet1 is in area "
                "0.0.0.0. Interfaces in different areas cannot form an adjacency.",
                "`show running-config interfaces Ethernet3` on leaf1. The build puts every "
                "link in area 0.0.0.0; move this interface back.",
            ],
            "lesson": (
                "Area is part of the hello negotiation. A single interface in the wrong area "
                "is invisible to its peer even though L2 and L3 both work, which is why the "
                "direct /31 ping succeeds."
            ),
        },
        {
            "id": "ospf-mtu-mismatch",
            "title": "OSPF: MTU mismatch on one link",
            "story": (
                "leaf1 and spine1 cannot form an adjacency on Ethernet3/Ethernet1, even "
                "though both interfaces are up/up with correct /31 addresses and the rest of "
                "leaf1's adjacencies are FULL."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}", "   mtu 1500"]),
            ],
            "fix_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}", f"   mtu {mtu}"]),
            ],
            "expect_broken": _interface_mtu(None, plan, leaf1_spine1["interface"], 1500),
            "hints": [
                "When hellos are being sent but no adjacency forms, compare the hello "
                "parameters on both ends: area, network type, and MTU. Start with "
                "`show interface Ethernet3` on leaf1 and `show interface Ethernet1` on spine1.",
                "leaf1's IP MTU is 1500 while spine1's is 9214. OSPF puts the MTU in the "
                "hello and refuses adjacencies across an MTU mismatch.",
                "The build sets `mtu 9214` on every link interface because EOS routed "
                "interfaces default to 1500. Restore it on leaf1's Ethernet3.",
            ],
            "lesson": (
                "MTU is negotiated in the OSPF hello. A mismatch blocks the adjacency even "
                "though pings over the link succeed, because small packets still fit."
            ),
        },
        {
            "id": "ospf-maximum-paths-1",
            "title": "OSPF: ECMP lost on border1",
            "story": (
                "border1 can still reach leaf1, but `show ip route 10.0.0.11` on border1 "
                "shows only one next hop. Everything else looks normal, and every adjacency "
                "is FULL."
            ),
            "nodes": ["border1"],
            "verify_nodes": ["border1"],
            "break_lines": [
                ("border1", [f"router ospf {process}", f"   maximum-paths 1"]),
            ],
            "fix_lines": [
                ("border1", [f"router ospf {process}", f"   maximum-paths {paths}"]),
            ],
            "expect_broken": _route_has_one_next_hop(None, plan, "leaf1"),
            "hints": [
                "The routes are present, just not duplicated. Check `show ip route 10.0.0.11` "
                "on border1 and compare with spine1, which should show two paths.",
                "ECMP is a policy knob, not a protocol state. Look at "
                "`show running-config router ospf 1` on border1.",
                "The build sets `maximum-paths 2` so border1 and the externals can use both "
                "spines. It is back to 1 here. Restore it.",
            ],
            "lesson": (
                "With one path installed, routing still works, so ping checks pass. ECMP "
                "loss is only visible in the route table, which is why `validate` checks "
                "next-hop counts explicitly."
            ),
        },
        {
            "id": "ospf-router-id",
            "title": "OSPF: router-id changed from Loopback0",
            "story": (
                "leaf1's adjacencies all form, but `show ip ospf neighbor` on its peers "
                "shows leaf1 under a router-id that is not 10.0.0.11, and `validate` "
                "reports the adjacency as missing."
            ),
            "nodes": ["leaf1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"router ospf {process}", f"   router-id {wrong_id}"]),
            ],
            "fix_lines": [
                ("leaf1", [f"router ospf {process}", f"   router-id {leaf1_loopback0}"]),
            ],
            "expect_broken": _ospf_router_id(None, plan, wrong_id),
            "hints": [
                "Adjacencies form, so this is identity, not connectivity. Check "
                "`show ip ospf` on leaf1 and compare the Router ID with its Loopback0.",
                "The router-id is 10.0.0.99 instead of Loopback0 10.0.0.11. Every neighbour "
                "table and the LSDB now key leaf1 under the wrong address.",
                "`show running-config router ospf 1` on leaf1. The plan uses Loopback0 as "
                "router-id for every switch. Restore 10.0.0.11.",
            ],
            "lesson": (
                "The router-id is the device's identity in the LSDB and neighbour tables. "
                "Changing it does not break adjacency, but it breaks every check that "
                "matches neighbours by Loopback0, including `validate`."
            ),
        },
        {
            "id": "ebgp-interface-down",
            "title": "eBGP: link interface shut down",
            "story": (
                "leaf1 lost its BGP session to spine1. Loopback pings still work via spine2, "
                "but leaf1's session list on spine1 is missing one neighbour and ECMP "
                "through spine1 is gone for leaf1's routes."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}", "   shutdown"]),
            ],
            "fix_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}", "   no shutdown"]),
            ],
            "expect_broken": _bgp_neighbor_not_established(None, plan, spine1_ip),
            "hints": [
                "Start with `show bgp summary` on leaf1 and spine1. Which neighbour is not "
                "Established, and what state does it report?",
                "A down interface takes the session down with it, and TCP cannot even start. "
                "Check `show interfaces status` on leaf1.",
                "leaf1's Ethernet3 is shut. Compare with spine1's Ethernet1, which is up. "
                "The fix is one line on leaf1.",
            ],
            "lesson": (
                "BGP runs over the link, so an interface shutdown drops the session before "
                "any BGP logic matters. Redundancy keeps pings working, which hides the "
                "fault from reachability-only checks."
            ),
        },
        {
            "id": "ebgp-neighbor-shutdown",
            "title": "eBGP: neighbour shut down in config",
            "story": (
                "leaf1's BGP session to spine1 is stuck in Idle even though the link is "
                "up/up and TCP to the peer works. The other sessions on leaf1 are Established."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}", f"   neighbor {spine1_ip} shutdown"]),
            ],
            "fix_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}", f"   no neighbor {spine1_ip} shutdown"]),
            ],
            "expect_broken": _bgp_neighbor_not_established(None, plan, spine1_ip),
            "hints": [
                "`show bgp summary` on leaf1 shows the state. Idle means the session is "
                "administratively down or not activated, not that the peer is unreachable.",
                "`show bgp neighbor 10.1.1.0` on leaf1 reports the reason the session is "
                "held down. Compare with a working neighbour, for example 10.1.1.2.",
                "`show running-config router bgp 65011` on leaf1. A `shutdown` line was added "
                "under the neighbour. Remove it with the `no` form.",
            ],
            "lesson": (
                "Idle is an administrative state. The link and peer can be perfectly healthy "
                "while the session never starts, because the local config holds it down."
            ),
        },
        {
            "id": "ebgp-wrong-remote-as",
            "title": "eBGP: wrong remote-as",
            "story": (
                "leaf1's session to spine1 never gets past Active/OpenSent. TCP connects, "
                "but the session resets as soon as BGP opens. The other sessions on leaf1 "
                "are Established."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}",
                           f"   neighbor {spine1_ip} remote-as 65099"]),
            ],
            "fix_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}",
                           f"   neighbor {spine1_ip} remote-as {spine1_asn}"]),
            ],
            "expect_broken": _bgp_neighbor_not_established(None, plan, spine1_ip),
            "hints": [
                "Active or OpenSent with TCP up means the BGP OPEN exchange is failing. "
                "`show bgp summary` on leaf1 shows the configured AS for this neighbour.",
                "The configured remote-as is 65099, but spine1 runs 65001. Peers refuse "
                "each other when the AS they expect does not match the AS in the OPEN message.",
                "`show running-config router bgp 65011` on leaf1. Restore remote-as 65001 "
                "for 10.1.1.0.",
            ],
            "lesson": (
                "eBGP authenticates by AS number in the OPEN message. A wrong remote-as "
                "looks like a flapping session, but the cause is a single config value."
            ),
        },
        {
            "id": "ebgp-no-activate",
            "title": "eBGP: neighbour not activated in IPv4",
            "story": (
                "leaf1's session to spine1 stays Idle even though the neighbour is defined "
                "and the link is up. `show bgp summary` lists the neighbour, but it never "
                "moves past Idle."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", ["address-family ipv4",
                           f"   no neighbor {spine1_ip} activate"]),
            ],
            "fix_lines": [
                ("leaf1", ["address-family ipv4",
                           f"   neighbor {spine1_ip} activate"]),
            ],
            "expect_broken": _bgp_neighbor_not_established(None, plan, spine1_ip),
            "hints": [
                "The neighbour is defined but Idle. In this build `no bgp default "
                "ipv4-unicast` is set, so activation is explicit per neighbour. Check "
                "`show running-config router bgp 65011` on leaf1.",
                "The neighbour definition lives under `router bgp`, but activation lives "
                "under `address-family ipv4`. One of the two is missing for 10.1.1.0.",
                "`show bgp neighbor 10.1.1.0` on leaf1 shows no address family. Re-add the "
                "`neighbor 10.1.1.0 activate` line under `address-family ipv4`.",
            ],
            "lesson": (
                "Defining a neighbour and activating it are separate steps when the default "
                "family activation is off. A defined-but-inactive neighbour stays Idle "
                "forever, with no error."
            ),
        },
        {
            "id": "ebgp-no-advertisement",
            "title": "eBGP: loopback /32 not advertised",
            "story": (
                "All of leaf1's sessions are Established, yet other switches cannot ping "
                "10.0.0.11 and `show ip route 10.0.0.11` is empty. leaf1 itself pings "
                "everyone fine."
            ),
            "nodes": ["leaf1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", ["address-family ipv4", f"   no network {leaf1_loopback0}/32"]),
            ],
            "fix_lines": [
                ("leaf1", ["address-family ipv4", f"   network {leaf1_loopback0}/32"]),
            ],
            "expect_broken": _bgp_advertisement_missing(None, plan, leaf1_loopback0),
            "hints": [
                "Sessions are up, so this is about what is sent, not about connectivity. "
                "Check `show ip bgp 10.0.0.11/32` on leaf1 itself.",
                "leaf1 has no entry for its own Loopback0 in the BGP table. Nothing is "
                "advertised, so no peer ever learns it. Compare with 10.0.1.11/32, which "
                "is still advertised.",
                "`show running-config router bgp 65011` on leaf1. The `network 10.0.0.11/32` "
                "line under `address-family ipv4` is gone. Re-add it.",
            ],
            "lesson": (
                "BGP only propagates what `network` statements match. A missing statement "
                "fails silently: sessions stay Established and the prefix simply never "
                "appears anywhere."
            ),
        },
        {
            "id": "ebgp-maximum-paths-1",
            "title": "eBGP: ECMP lost on border1",
            "story": (
                "border1 can still reach leaf1, but `show ip route 10.0.0.11` on border1 "
                "shows only one next hop. Every BGP session in the fabric is Established."
            ),
            "nodes": ["border1"],
            "verify_nodes": ["border1"],
            "break_lines": [
                ("border1", ["address-family ipv4", "   maximum-paths 1"]),
            ],
            "fix_lines": [
                ("border1", ["address-family ipv4", f"   maximum-paths {paths}"]),
            ],
            "expect_broken": _route_has_one_next_hop(None, plan, "leaf1"),
            "hints": [
                "The routes are present, just not duplicated. Check `show ip route 10.0.0.11` "
                "on border1 and compare with spine1, which should show two paths.",
                "ECMP is a policy knob, not a protocol state. Look at "
                "`show running-config router bgp 65021` on border1.",
                "The build sets `maximum-paths 2` under `address-family ipv4` so border1 "
                "and the externals can use both spines. It is back to 1 here. Restore it.",
            ],
            "lesson": (
                "With one path installed, routing still works, so ping checks pass. ECMP "
                "loss is only visible in the route table, which is why `validate` checks "
                "next-hop counts explicitly."
            ),
        },
        {
            "id": "ebgp-router-id",
            "title": "eBGP: router-id changed from Loopback0",
            "story": (
                "All of leaf1's BGP sessions are Established, but `validate` fails the BGP "
                "process check on leaf1. The sessions themselves look perfect."
            ),
            "nodes": ["leaf1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}", f"   router-id {wrong_id}"]),
            ],
            "fix_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}", f"   router-id {leaf1_loopback0}"]),
            ],
            "expect_broken": _bgp_router_id(None, plan, wrong_id),
            "hints": [
                "Sessions are up, so check the header of `show bgp summary` on leaf1 and "
                "compare the Router identifier with its Loopback0.",
                "The router-id is 10.0.0.99 instead of Loopback0 10.0.0.11. The router-id "
                "is a stable identity used for tie-breaking, not a session parameter, so "
                "changing it does not drop sessions.",
                "`show running-config router bgp 65011` on leaf1. The plan uses Loopback0 "
                "as router-id for every switch. Restore 10.0.0.11.",
            ],
            "lesson": (
                "The router-id does not affect session formation, only identity and "
                "deterministic tie-breaking. That makes it a quiet fault: the fabric works, "
                "but the configuration no longer matches the plan."
            ),
        },
        {
            "id": "ebgp-no-neighbor",
            "title": "eBGP: neighbour definition removed",
            "story": (
                "leaf1 has no session to spine1 and `show bgp summary` on leaf1 does not "
                "list 10.1.1.0 at all. The link is up/up with the correct /31 addresses."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}",
                           f"   no neighbor {spine1_ip} remote-as {spine1_asn}"]),
            ],
            "fix_lines": [
                ("leaf1", [f"router bgp {leaf1_asn}",
                           f"   neighbor {spine1_ip} remote-as {spine1_asn}",
                           f"   neighbor {spine1_ip} description "
                           f"{leaf1_spine1['interface']} -> spine1",
                           "address-family ipv4",
                           f"   neighbor {spine1_ip} activate"]),
            ],
            "expect_broken": _bgp_neighbor_absent(None, plan, spine1_ip),
            "hints": [
                "The neighbour is absent from `show bgp summary`, not just down. That means "
                "the neighbour is not defined locally, not that the peer is unreachable.",
                "`show running-config router bgp 65011` on leaf1. The neighbour block for "
                "10.1.1.0 is gone, including its activation.",
                "Restore the whole neighbour: `remote-as` and `description` under "
                "`router bgp`, plus `activate` under `address-family ipv4`.",
            ],
            "lesson": (
                "Removing the neighbour definition removes the session and its activation "
                "with it. A missing row in `show bgp summary` points at local config, "
                "whereas a row in Idle or Active points at state."
            ),
        },
        {
            "id": "ebgp-no-interface-address",
            "title": "eBGP: IP address removed from a link interface",
            "story": (
                "leaf1's session to spine1 is gone and direct pings to 10.1.1.0 fail, "
                "while the interface itself still reports up. The other sessions on leaf1 "
                "are Established."
            ),
            "nodes": ["leaf1", "spine1"],
            "verify_nodes": ["leaf1", "spine1"],
            "break_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}",
                           f"   no ip address {leaf1_ip}/31"]),
            ],
            "fix_lines": [
                ("leaf1", [f"interface {leaf1_spine1['interface']}",
                           f"   ip address {leaf1_ip}/31"]),
            ],
            "expect_broken": _bgp_neighbor_not_established(None, plan, spine1_ip),
            "hints": [
                "The interface is up but has no session. Check `show ip interface brief` on "
                "leaf1: which interfaces actually have an IPv4 address?",
                "Ethernet3 has no address. BGP sessions are keyed by the peer's IPv4 "
                "address, and the local side needs an address on the link to reach it.",
                "`show running-config interfaces Ethernet3` on leaf1. The `ip address "
                "10.1.1.1/31` line is gone. Re-add it.",
            ],
            "lesson": (
                "An interface can be up/up and still carry no L3. For address-based eBGP "
                "that means no TCP, no session, and no direct ping, even though the link "
                "layer looks healthy."
            ),
        },
    ]
    if mode:
        return [s for s in scenarios if s["id"].startswith(mode + "-")]
    return scenarios


# ------------------------------------------------------------------- runner

def _print_scenario(scenario: dict[str, Any], show_fix: bool = True) -> None:
    print(f"\n=== {scenario['id']}: {scenario['title']} ===")
    print(f"Symptom: {scenario['story']}")
    print(f"Affected node(s): {', '.join(scenario['nodes'])}")
    print("Break config:")
    for node, lines in scenario["break_lines"]:
        print(f"  [{node}]")
        for line in lines:
            print(f"    {line}")
    if show_fix:
        print("Fix config:")
        for node, lines in scenario["fix_lines"]:
            print(f"  [{node}]")
            for line in lines:
                print(f"    {line}")
    print("Hints:")
    for index, hint in enumerate(scenario["hints"], 1):
        print(f"  {index}. {hint}")
    print(f"Lesson: {scenario['lesson']}")


def run_scenario(mgmt: dict[str, str], plan: dict[str, Any], scenario: dict[str, Any],
                 mode: str, save: bool, precheck: bool, force: bool, yes: bool) -> str:
    """Run one scenario. Returns 'passed', 'restored', 'skipped' or 'failed'."""
    print(f"\n=== Break / fix: {scenario['id']} ({scenario['title']}) ===")
    print(f"Symptom you will see: {scenario['story']}")

    if precheck and not force:
        passed, failures = run_verification(
            mgmt, plan, mode, scenario["verify_nodes"], "pre-check (lab must pass first)"
        )
        if not passed:
            print("Pre-check failed, so this scenario would be ambiguous. Build with "
                  "`uv run underlay` and confirm with `uv run validate` first, or pass "
                  "--force to break anyway.")
            for failure in failures:
                print(f"  - {failure}")
            return "skipped"

    if not yes and not prompt(f"Apply break to {', '.join(scenario['nodes'])}?"):
        print("Skipped.")
        return "skipped"
    try:
        _apply_all(mgmt, scenario["break_lines"], save, "Break")
    except Exception as exc:
        print(f"ERROR applying break: {exc}")
        return "failed"

    time.sleep(3)
    conn = _connect("arista_eos", mgmt[scenario["nodes"][0]])
    try:
        conn.enable()
        if not conn.check_enable_mode():
            raise RuntimeError("Failed to enter privileged EXEC mode (no # prompt after enable).")
        broken, detail = confirm_broken(conn, plan, scenario["expect_broken"])
    except Exception as exc:
        print(f"ERROR confirming break: {exc}")
        return "failed"
    finally:
        conn.disconnect()
    if broken:
        print(f"Break confirmed: {detail}")
    else:
        print(f"Warning: break applied but symptom not confirmed ({detail}). "
              "Continuing anyway; check the device directly.")

    print("\nDiagnose and fix it over SSH. Suggested first command:")
    print(f"  ssh admin@{mgmt[scenario['nodes'][0]]}  (published host port also works)")
    hint_index = 0
    print(f"Hint 1 of {len(scenario['hints'])}: {scenario['hints'][0]}")
    hint_index = 1
    attempts = 0
    while True:
        try:
            choice = input(
                "breakfix> [Enter=check, hint, restore, quit] "
            ).strip().lower()
        except EOFError:
            choice = "restore"
        if choice == "":
            attempts += 1
            passed, failures = run_verification(
                mgmt, plan, mode, scenario["verify_nodes"], f"check after attempt {attempts}"
            )
            if passed:
                print(f"Fixed. Lesson: {scenario['lesson']}")
                return "passed"
            print("Not fixed yet. Failures:")
            for failure in failures:
                print(f"  - {failure}")
            if attempts >= 3:
                print("Three attempts. `restore` will apply the fix automatically, "
                      "or `hint` for the next hint.")
        elif choice == "hint":
            if hint_index < len(scenario["hints"]):
                print(f"Hint {hint_index + 1} of {len(scenario['hints'])}: "
                      f"{scenario['hints'][hint_index]}")
                hint_index += 1
            else:
                print("No more hints. `restore` applies the fix.")
        elif choice == "restore":
            try:
                _apply_all(mgmt, scenario["fix_lines"], save, "Fix")
            except Exception as exc:
                print(f"ERROR applying fix: {exc}")
                return "failed"
            passed, _failures = run_verification(
                mgmt, plan, mode, scenario["verify_nodes"], "check after restore"
            )
            print(f"Restored. Verification {'passed' if passed else 'still failing'}; "
                  f"lesson: {scenario['lesson']}")
            return "restored" if passed else "failed"
        elif choice in ("quit", "q"):
            print("Restoring the break before leaving ...")
            try:
                _apply_all(mgmt, scenario["fix_lines"], save, "Fix")
            except Exception as exc:
                print(f"ERROR applying fix: {exc}")
                return "failed"
            print(f"Restored. Lesson: {scenario['lesson']}")
            return "restored"
        else:
            print("Commands: Enter to check, `hint`, `restore`, `quit`.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Break / fix practice: apply one controlled fault, fix it, verify."
    )
    parser.add_argument("--mode", required=True, choices=["ospf", "ebgp"],
                        help="Underlay variant the lab is built with.")
    parser.add_argument("--plan", type=plan_path_type, default=None,
                        help="Path to addressing-plan.yml.")
    parser.add_argument("--lab", default="arista-dc-vxlan-base", help="Containerlab lab name.")
    parser.add_argument("--scenario", default=None, help="Scenario id (see --list).")
    parser.add_argument("--all", action="store_true", help="Work through every scenario for the mode.")
    parser.add_argument("--list", action="store_true", help="List scenarios for the mode and exit.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print break and fix configs only; no discovery, no SSH.")
    parser.add_argument("--yes", action="store_true", help="Apply breaks without prompting.")
    parser.add_argument("--force", action="store_true",
                        help="Break even when the pre-check fails.")
    parser.add_argument("--no-precheck", dest="precheck", action="store_false",
                        help="Skip the pre-break `validate` checks on the affected nodes.")
    parser.add_argument("--save", action=argparse.BooleanOptionalAction, default=True,
                        help="Save break and fix config with `write memory` (default: on).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    plan = load_plan(find_plan(args.plan))
    scenarios = build_catalog(plan, args.mode)
    if args.list:
        print(f"Scenarios for {args.mode}:")
        for scenario in scenarios:
            print(f"  {scenario['id']:<32} {scenario['title']} "
                  f"({', '.join(scenario['nodes'])})")
        return 0

    if args.scenario:
        selected = [s for s in scenarios if s["id"] == args.scenario]
        if not selected:
            raise SystemExit(f"Unknown scenario {args.scenario!r} for mode {args.mode}. "
                             f"Use `uv run breakfix --mode {args.mode} --list`.")
    elif args.all:
        selected = scenarios
    elif args.dry_run:
        selected = scenarios
    else:
        print(f"Break / fix scenarios for {args.mode}:")
        for index, scenario in enumerate(scenarios, 1):
            print(f"  {index}. {scenario['id']} - {scenario['title']}")
        try:
            answer = input("Pick a number (or Enter for all): ").strip()
        except EOFError:
            answer = ""
        if not answer:
            selected = scenarios
        elif answer.isdigit() and 1 <= int(answer) <= len(scenarios):
            selected = [scenarios[int(answer) - 1]]
        else:
            raise SystemExit(f"Invalid choice: {answer!r}")

    if args.dry_run:
        print(f"DRY RUN: {len(selected)} scenario(s) for {args.mode}; no connections will be made.")
        for scenario in selected:
            _print_scenario(scenario)
        return 0

    mgmt = discover_mgmt_ips(args.lab)
    for scenario in selected:
        for node in scenario["verify_nodes"]:
            if node not in mgmt:
                raise SystemExit(f"Node {node!r} not found in clab inspect output for lab {args.lab!r}.")

    results: dict[str, str] = {}
    for scenario in selected:
        results[scenario["id"]] = run_scenario(
            mgmt, plan, scenario, args.mode, save=args.save,
            precheck=args.precheck, force=args.force, yes=args.yes,
        )
    print("\n=== Summary ===")
    for scenario_id, result in results.items():
        print(f"  {scenario_id}: {result}")
    return 0 if all(r in ("passed", "restored") for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
