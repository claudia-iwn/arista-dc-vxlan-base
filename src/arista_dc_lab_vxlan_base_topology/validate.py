"""Post-build validation for the arista-dc-vxlan-base underlay.

This runs after `underlay` has built a variant and every device is
configured, so it can assert things the per-device `--verify` in
`underlay.py` cannot: adjacencies, loopback reachability, ECMP, and
OSPF database consistency.

Currently OSPF (`--mode ospf`), eBGP over /31 (`--mode ebgp`), and
unnumbered eBGP over IPv6 link-locals (`--mode ebgp-unnumbered`).

Checks, in order:

1. Discovery: all 16 nodes present in `clab inspect` with management
   IPs (and `running`, when the state field is reported).
2. Process/binding:
   - OSPF: every loopback and link interface appears in
     `show ip ospf interface brief`.
   - eBGP: router-id and local AS number in `show bgp summary`
     match the plan.
3. Adjacencies: every expected neighbour is `FULL` (OSPF) or
   `Established` (eBGP), with the expected peer AS in the eBGP case.
4. Loopback reachability: from every switch, ping every other
   switch's Loopback0 and Loopback1.
5. ECMP: from `border1`, `show ip route 10.0.0.11` has two next hops,
   one via each spine.
6. Direct `/31` ping: `10.1.1.1` from `spine1` (leaf1's address on
   the spine1-leaf1 link).
7. MTU: IP MTU 9214 on every underlay link interface.
8. Mode-specific state:
   - OSPF: database consistency, every switch reports the same LSA
     set, with one Router LSA per switch.
   - eBGP: the switch's own Loopback0 and Loopback1 /32s and each
     /31 link subnet are present in `show ip bgp` (the `network`
     statements). eBGP has no link-state database; loopback
     reachability proves the advertisements propagate.
   - eBGP-unnumbered: only the Loopback0/Loopback1 /32s are
     advertised (there are no /31 subnets), and every link interface
     carries an IPv6 link-local address and no IPv4 address.
6b. Direct link check (unnumbered only): from `border1`, the route to
    `leaf1` has two next hops, one out of each spine link interface.

Hosts are not checked: host Loopback0 addresses live on Linux `lo`
only and are not reachable from the fabric.

Usage (from the repo root, after `uv sync`):

    uv run validate --mode ospf
    uv run validate --mode ebgp
    uv run validate --mode ebgp-unnumbered

Run after every switch has been built. Adjacency checks retry for
about 15 seconds, so sessions still converging after the last node
are given time to come up.

If the lab was built with the other protocol, validation stops early
with a wrong-mode message instead of failing every adjacency check.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import subprocess
import time
from typing import Any

from .underlay import (
    _connect,
    _flatten_inspect,
    _iface_alias,
    find_plan,
    host_nodes,
    load_plan,
    neighbours_by_node,
    switch_nodes,
)

# One short summary per mode, printed in the run summary. Describes what
# a passing run proves and what overlay builds can sit on top of it.
MODE_SUMMARIES: dict[str, str] = {
    "ospf": (
        "OSPF area 0.0.0.0 is validated end to end, with all adjacencies FULL, "
        "every loopback reachable from every switch, ECMP across both spines, "
        "IP MTU 9214 on every link, and identical OSPF databases on all switches. "
        "The fabric is therefore a working transport for an overlay, but it still "
        "has no VXLAN, EVPN, MLAG, or tenant addressing. The next build step can be "
        "static HER, HER with EVPN, or VXLAN for one tenant, multiple tenants, or no "
        "tenant separation, where a no-tenant build drops tenant boundaries and "
        "per-tenant L3VNIs, putting all VLANs in one shared routing domain with one shared L3VNI and one common route target, so any VLAN can route to any other and there is no tenant isolation."
    ),
    "ebgp": (
        "eBGP over /31 links is validated end to end, with every neighbour "
        "Established at the expected remote AS, every loopback reachable "
        "from every switch, ECMP across both spines, IP MTU 9214 on every "
        "link, and the switch's own loopback /32s and /31 link subnets present in the BGP table. "
        "The fabric is therefore a working transport for an overlay, but it "
        "still has no VXLAN, EVPN, MLAG, or tenant addressing. The next "
        "build step can be static HER, HER with EVPN, or VXLAN for one "
        "tenant, multiple tenants, or no tenant separation, where a "
        "no-tenant build drops tenant boundaries and per-tenant L3VNIs, "
        "putting all VLANs in one shared routing domain with one shared "
        "L3VNI and one common route target, so any VLAN can route to any "
        "other and there is no tenant isolation."
    ),
    "ebgp-unnumbered": (
        "Unnumbered eBGP over IPv6 link-locals is validated end to end, "
        "with every interface neighbour Established at the expected remote "
        "AS, no IPv4 address on any link interface, every loopback reachable "
        "from every switch, ECMP across both spines, IP MTU 9214 on every "
        "link, and the switch's own loopback /32s present in the BGP table. "
        "The fabric is therefore a working transport for an overlay, but it "
        "still has no VXLAN, EVPN, MLAG, or tenant addressing. The next "
        "build step can be static HER, HER with EVPN, or VXLAN for one "
        "tenant, multiple tenants, or no tenant separation, where a "
        "no-tenant build drops tenant boundaries and per-tenant L3VNIs, "
        "putting all VLANs in one shared routing domain with one shared "
        "L3VNI and one common route target, so any VLAN can route to any "
        "other and there is no tenant isolation."
    ),
}


# --------------------------------------------------------------- discovery

def _discover(lab: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ({node: mgmt IPv4}, {node: state}) via `clab inspect`.

    Falls back to `--all` like `underlay.discover_mgmt_ips`. The state
    mapping is empty when the inspect output carries no state field;
    callers must not fail on missing state, only on missing IPs.
    """

    def run(args: list[str]) -> list[dict[str, Any]] | None:
        try:
            proc = subprocess.run(args, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            raise SystemExit("`clab` not found on PATH. Install containerlab first.")
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        try:
            return _flatten_inspect(json.loads(proc.stdout))
        except json.JSONDecodeError:
            return None

    entries = run(["clab", "inspect", "--name", lab, "--format", "json"])
    if entries is None:
        entries = run(["clab", "inspect", "--all", "--format", "json"])
        if entries is None:
            raise SystemExit(f"clab inspect failed for lab {lab!r} (is the lab deployed?)")
    prefix = f"clab-{lab}-"
    mgmt: dict[str, str] = {}
    states: dict[str, str] = {}
    for entry in entries:
        container = entry.get("name", "")
        address = entry.get("ipv4_address", "")
        if not container.startswith(prefix) or not address:
            continue
        node = container[len(prefix):]
        mgmt[node] = address.split("/")[0]
        if entry.get("state"):
            states[node] = str(entry["state"])
    if not mgmt:
        raise SystemExit(f"No nodes found for lab {lab!r} via clab inspect.")
    return mgmt, states


# ---------------------------------------------------------------- parsers

_NEIGHBOUR_ROW = re.compile(
    r"^\s*(\d+\.\d+\.\d+\.\d+)\s+\d+\s+\S+\s+\d+\s+(\S+)\s+\S+\s+"
    r"(\d+\.\d+\.\d+\.\d+)\s+(\S+)\s*$",
    re.MULTILINE,
)


def parse_ospf_neighbors(text: str) -> dict[str, dict[str, str]]:
    """Parse `show ip ospf neighbor` into {router-id: state/address/interface}."""
    return {
        m.group(1): {"state": m.group(2), "address": m.group(3), "interface": m.group(4)}
        for m in _NEIGHBOUR_ROW.finditer(text)
    }


def parse_bgp_summary(
    text: str,
) -> tuple[str | None, int | None, dict[str, dict[str, str]]]:
    """Parse `show bgp summary` (EOS 4.37 format).

    Returns (router-id, local AS, {neighbour IP: {as, state}}). The
    header reads `Router identifier <ip>, local AS number <asn>` in
    both formats. The row shape depends on terminal width:

    Narrow (interactive SSH, `terminal width` default):

        [Description ...] Neighbor V AS MsgRcvd MsgSent InQ OutQ
        Up/Down State PfxRcd PfxAcc PfxAdv

    so the IP may not be the first token (the `description` lines in
    the generated config put one there) and the State column is the
    ninth token after the IP; `Estab` means Established.

    Wide (`terminal width 511`, which Netmiko sets in
    `session_preparation`):

        Neighbor AS Session State AFI/SAFI AFI/SAFI State
        NLRI Rcd NLRI Acc NLRI Adv

    so the AS is the second token after the IP and the State column
    is the third. The wide header carries `Session State`, which
    selects this layout.
    """
    header = re.search(
        r"Router identifier\s+(\d+\.\d+\.\d+\.\d+),\s*local AS number\s+(\d+)",
        text,
    )
    router_id = header.group(1) if header else None
    local_as = int(header.group(2)) if header else None
    wide = "Session State" in text
    neighbours: dict[str, dict[str, str]] = {}
    ip = re.compile(r"^\d+\.\d+\.\d+\.\d+$")
    for line in text.splitlines():
        tokens = line.split()
        start = next((i for i, t in enumerate(tokens) if ip.match(t)), None)
        if wide:
            # Need IP, AS, State. Trailing NLRI columns may be
            # omitted for neighbours that have never connected.
            if start is None or len(tokens) - start < 3:
                continue
            if not tokens[start + 1].isdigit():
                continue
            neighbours[tokens[start]] = {
                "as": tokens[start + 1],
                "state": tokens[start + 2],
            }
            continue
        # Need only up to the State column (start + 8). Trailing
        # PfxRcd/PfxAcc/PfxAdv columns may be omitted for neighbours
        # that have never connected, and requiring them dropped those
        # rows entirely, reporting a down neighbour as `absent`.
        if start is None or len(tokens) - start < 9:
            continue
        if tokens[start + 1] not in ("4", "6") or not tokens[start + 2].isdigit():
            continue
        neighbours[tokens[start]] = {
            "as": tokens[start + 2],
            "state": tokens[start + 8],
        }
    return router_id, local_as, neighbours


def bgp_established(observed: dict[str, dict[str, str]], address: str) -> bool:
    """True when `address` appears in `show bgp summary` as Established."""
    row = observed.get(address)
    return row is not None and row["state"] in ("Estab", "Established", "estab", "established")


def parse_unnumbered_neighbors(text: str) -> dict[str, dict[str, str]]:
    """Parse `show bgp summary` for unnumbered (interface) BGP sessions.

    Neighbours are keyed by their IPv6 link-local address with the
    interface as scope, e.g. ``fe80::250:56ff:fe00:1%Ethernet1``. The
    actual link-local address is auto-generated, so this returns
    {interface scope as printed: {as, state}} and callers match scopes
    against the plan's interface names. AS/state token positions follow
    the same wide/narrow split as `parse_bgp_summary`.
    """
    wide = "Session State" in text
    neighbours: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        tokens = line.split()
        start = next(
            (i for i, t in enumerate(tokens) if ":" in t and "%" in t), None
        )
        if start is None:
            continue
        scope = tokens[start].rsplit("%", 1)[-1]
        if wide:
            if len(tokens) - start < 3 or not tokens[start + 1].isdigit():
                continue
            row = {"as": tokens[start + 1], "state": tokens[start + 2]}
        else:
            if len(tokens) - start < 9:
                continue
            if tokens[start + 1] not in ("4", "6") or not tokens[start + 2].isdigit():
                continue
            row = {"as": tokens[start + 2], "state": tokens[start + 8]}
        # One interface can show several link-local addresses, one of
        # which may be stuck in Connect while another is Established.
        # Keep the Established row, not whichever address prints last.
        existing = neighbours.get(scope)
        if existing and _bgp_state_rank(existing["state"]) > _bgp_state_rank(row["state"]):
            continue
        neighbours[scope] = row
    return neighbours


def _bgp_state_rank(state: str) -> int:
    """Rank BGP session states so Established wins over Connect/Idle."""
    return 2 if state in ("Estab", "Established") else 1 if state in ("Active", "OpenSent", "OpenConfirm") else 0


def _iface_equal(expected: str, observed: str) -> bool:
    return expected.lower() == observed.lower() or _iface_alias(expected) == observed.lower()


def missing_bound_interfaces(expected: list[str], brief: str) -> list[str]:
    """Expected interfaces absent from `show ip ospf interface brief`.

    Accepts full names (Ethernet1) and abbreviations (Et1, Lo0).
    """
    tokens = {
        token.lower()
        for row in brief.splitlines()
        for token in row.split()
    }
    return [
        iface for iface in expected
        if iface.lower() not in tokens and _iface_alias(iface) not in tokens
    ]


def parse_ip_mtu(text: str) -> int | None:
    """IP MTU from `show interface EthernetX`, or None if not reported."""
    match = re.search(r"IP MTU\s+(\d+)", text) or re.search(r"(?m)^\s*MTU\s+(\d+)", text)
    return int(match.group(1)) if match else None


def parse_route_next_hops(text: str) -> list[tuple[str, str]]:
    """All `via <ip>, <interface>` next hops in a `show ip route` reply."""
    return re.findall(r"via\s+(\d+\.\d+\.\d+\.\d+),\s*(\S+)", text)


_DB_SECTION_KEYWORDS = (
    ("ASBR Summary", "ASBR Summary"),
    ("Summary", "Summary"),
    ("Network", "Network"),
    ("Router", "Router"),
    ("NSSA", "NSSA"),
    ("External", "External"),
)


def parse_ospf_database(text: str) -> set[tuple[str, str, str]]:
    """LSA set from `show ip ospf database` as (type, LS ID, advertiser).

    EOS prints one section per LSA type, headed by e.g.
    ``Router Link States (Area 0.0.0.0)``, followed by rows of
    ``Link ID / ADV Router / Age / Seq# / Checksum / Link count``.
    Rows carry no type column, so the section header sets the type.
    """
    result: set[tuple[str, str, str]] = set()
    section: str | None = None
    row = re.compile(r"^\s*(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+\S+")
    for line in text.splitlines():
        header = next(
            (kind for keyword, kind in _DB_SECTION_KEYWORDS if keyword in line and "Link States" in line),
            None,
        )
        if header:
            section = header
            continue
        if section:
            match = row.match(line)
            if match:
                result.add((section, match.group(1), match.group(2)))
    return result


def ping_ok(text: str) -> bool:
    """True when a ping reply shows no packet loss / a 100% success rate."""
    match = re.search(r"(\d+)% packet loss", text)
    if match:
        return int(match.group(1)) == 0
    match = re.search(r"Success rate is (\d+) percent", text)
    if match:
        return int(match.group(1)) == 100
    return False


# --------------------------------------------------------------- plan views

def expected_bound_interfaces(plan: dict[str, Any], node: str) -> list[str]:
    """Loopback0, Loopback1 (if any), and every link interface for a node."""
    interfaces = ["Loopback0"]
    if node in plan.get("loopback1", {}):
        interfaces.append("Loopback1")
    interfaces.extend(nb["interface"] for nb in neighbours_by_node(plan).get(node, []))
    return interfaces


def loopback_targets(plan: dict[str, Any], source: str) -> list[tuple[str, str, str]]:
    """(node, kind, ip) for every other switch's Loopback0 and Loopback1."""
    targets: list[tuple[str, str, str]] = []
    for node in switch_nodes(plan):
        if node == source:
            continue
        targets.append((node, "Loopback0", plan["loopback0"][node]))
        if node in plan.get("loopback1", {}):
            targets.append((node, "Loopback1", plan["loopback1"][node]))
    return targets


def ecmp_expected_next_hops(plan: dict[str, Any], source: str, peers: list[str]) -> set[str]:
    """Peer p2p addresses for the given peer nodes on `source`'s links."""
    return {
        nb["peer_p2p_ip"]
        for nb in neighbours_by_node(plan).get(source, [])
        if nb["peer"] in peers and nb.get("peer_p2p_ip")
    }


# ------------------------------------------------------------------- checks

def _ping(conn: Any, ip: str) -> str:
    """Single ping with a bounded timeout, falling back to a plain ping."""
    out = conn.send_command(f"ping {ip} repeat 1 timeout 2")
    if "Invalid input" in out or "Incomplete command" in out:
        out = conn.send_command(f"ping {ip}")
    return out


def check_adjacencies(
    conn: Any, plan: dict[str, Any], node: str, attempts: int = 6, delay: float = 3.0
) -> tuple[bool, str]:
    expected = neighbours_by_node(plan).get(node, [])
    problems: list[str] = []
    for attempt in range(attempts):
        observed = parse_ospf_neighbors(conn.send_command("show ip ospf neighbor"))
        problems = []
        for nb in expected:
            peer_id = plan["loopback0"][nb["peer"]]
            got = observed.get(peer_id)
            if got is None:
                problems.append(f"{peer_id} ({nb['peer']}) absent")
            elif got["state"] != "FULL":
                problems.append(f"{peer_id} ({nb['peer']}) is {got['state']}, not FULL")
            elif not _iface_equal(nb["interface"], got["interface"]):
                problems.append(
                    f"{peer_id} ({nb['peer']}) on {got['interface']}, expected {nb['interface']}"
                )
            elif nb.get("peer_p2p_ip") and got["address"] != nb["peer_p2p_ip"]:
                problems.append(
                    f"{peer_id} ({nb['peer']}) address {got['address']}, "
                    f"expected {nb['peer_p2p_ip']}"
                )
        if not problems:
            break
        if attempt < attempts - 1:
            time.sleep(delay)
    if problems:
        return False, "; ".join(problems)
    return True, f"{len(expected)} neighbour(s) FULL"


def check_bgp_process(
    conn: Any, plan: dict[str, Any], node: str
) -> tuple[bool, str]:
    """Router-id and local AS in `show bgp summary` match the plan."""
    router_id, local_as, _neighbours = parse_bgp_summary(
        conn.send_command("show bgp summary")
    )
    problems = []
    if router_id != plan["loopback0"][node]:
        problems.append(f"router-id {router_id}, expected {plan['loopback0'][node]}")
    if local_as != plan["asns"][node]:
        problems.append(f"local AS {local_as}, expected {plan['asns'][node]}")
    if problems:
        return False, "; ".join(problems)
    return True, f"router-id {router_id}, AS {local_as}"


def check_bgp_adjacencies(
    conn: Any, plan: dict[str, Any], node: str, attempts: int = 6, delay: float = 3.0
) -> tuple[bool, str]:
    """Every expected /31 neighbour is Established at the expected AS.

    Retried for up to about 15 seconds: BGP sessions on the far side of
    a node can still be converging when validation starts, and a
    neighbour that is not listed yet (or not Established yet) is not
    proof of a bad config.
    """
    expected = neighbours_by_node(plan).get(node, [])
    problems: list[str] = []
    last_summary = ""
    for attempt in range(attempts):
        last_summary = conn.send_command("show bgp summary")
        _router_id, _local_as, observed = parse_bgp_summary(last_summary)
        problems = []
        for nb in expected:
            address = nb.get("peer_p2p_ip")
            if not address:
                problems.append(f"{nb['peer']} has no /31 address in plan")
                continue
            got = observed.get(address)
            if got is None:
                problems.append(f"{address} ({nb['peer']}) absent")
            elif not bgp_established(observed, address):
                problems.append(f"{address} ({nb['peer']}) is {got['state']}, not Established")
            elif got["as"] != str(plan["asns"][nb["peer"]]):
                problems.append(
                    f"{address} ({nb['peer']}) AS {got['as']}, "
                    f"expected {plan['asns'][nb['peer']]}"
                )
        if not problems:
            break
        if attempt < attempts - 1:
            time.sleep(delay)
    if problems:
        # Include the raw summary so a parse problem is distinguishable
        # from neighbours that are genuinely not listed.
        return False, "; ".join(problems) + f" (last `show bgp summary`:\n{last_summary.strip()})"
    return True, f"{len(expected)} neighbour(s) Established"


def check_unnumbered_adjacencies(
    conn: Any, plan: dict[str, Any], node: str, attempts: int = 6, delay: float = 3.0
) -> tuple[bool, str]:
    """Every expected interface neighbour is Established at the expected AS.

    Sessions are keyed by IPv6 link-local scope, so each expected link
    interface must appear in `show bgp summary` with the peer's ASN and
    an Established state. Retried like `check_bgp_adjacencies`; the raw
    summary is included on failure.
    """
    expected = neighbours_by_node(plan).get(node, [])
    problems: list[str] = []
    last_summary = ""
    for attempt in range(attempts):
        last_summary = conn.send_command("show bgp summary")
        observed = parse_unnumbered_neighbors(last_summary)
        problems = []
        for nb in expected:
            got = next(
                (row for scope, row in observed.items()
                 if _iface_equal(nb["interface"], scope)),
                None,
            )
            if got is None:
                problems.append(f"{nb['interface']} ({nb['peer']}) absent")
            elif got["state"] not in ("Estab", "Established", "estab", "established"):
                problems.append(
                    f"{nb['interface']} ({nb['peer']}) is {got['state']}, not Established"
                )
            elif got["as"] != str(plan["asns"][nb["peer"]]):
                problems.append(
                    f"{nb['interface']} ({nb['peer']}) AS {got['as']}, "
                    f"expected {plan['asns'][nb['peer']]}"
                )
        if not problems:
            break
        if attempt < attempts - 1:
            time.sleep(delay)
    if problems:
        return False, "; ".join(problems) + f" (last `show bgp summary`:\n{last_summary.strip()})"
    return True, f"{len(expected)} interface neighbour(s) Established"


def check_bgp_advertisements(
    conn: Any, plan: dict[str, Any], node: str, mode: str = "ebgp"
) -> tuple[bool, str]:
    """The switch's own Loopback0/Loopback1 /32s are in BGP, plus the /31
    link subnets in `--mode ebgp`.

    The /31 subnets matter for return traffic: replies to a ping sent
    from a /31 interface address need a route to that address, which
    only exists when the /31 network is advertised. Unnumbered links
    have no IPv4 subnets to advertise.
    """
    prefixes = [f"{plan['loopback0'][node]}/32"]
    if node in plan.get("loopback1", {}):
        prefixes.append(f"{plan['loopback1'][node]}/32")
    if mode == "ebgp":
        plen = plan["underlay"]["ebgp"]["prefix_length"]
        for nb in neighbours_by_node(plan).get(node, []):
            base = ipaddress.ip_network(f"{nb['p2p_ip']}/{plen}", strict=False)
            prefixes.append(f"{base.network_address}/{plen}")
    missing = [
        prefix for prefix in prefixes
        if "BGP routing table entry for" not in conn.send_command(f"show ip bgp {prefix}")
    ]
    if missing:
        return False, f"not in BGP table: {', '.join(missing)}"
    return True, f"own prefixes advertised: {', '.join(prefixes)}"


def check_unnumbered_links(
    conn: Any, plan: dict[str, Any], node: str
) -> tuple[bool, str]:
    """Every link interface has an IPv6 link-local address and no IPv4.

    `show interface` reports an `Internet address is` line only when an
    IPv4 address is configured, and an `IPv6 address is` line when
    `ipv6 enable` has produced a link-local address.
    """
    problems: list[str] = []
    for nb in neighbours_by_node(plan).get(node, []):
        iface = nb["interface"]
        output = conn.send_command(f"show interface {iface}")
        if "Internet address is" in output:
            problems.append(f"{iface} has an IPv4 address")
        if "IPv6 address is" not in output and "fe80::" not in output:
            problems.append(f"{iface} has no IPv6 link-local address")
    if problems:
        return False, "; ".join(problems)
    return True, "no IPv4 on link interfaces; IPv6 link-local on all"


def check_loopback_reachability(
    conn: Any, plan: dict[str, Any], node: str
) -> tuple[bool, str]:
    failed = [
        f"{target} {kind} {ip}"
        for target, kind, ip in loopback_targets(plan, node)
        if not ping_ok(_ping(conn, ip))
    ]
    if failed:
        return False, f"unreachable: {', '.join(failed)}"
    total = len(loopback_targets(plan, node))
    return True, f"all {total} loopback ping(s) ok"


def check_ecmp(conn: Any, plan: dict[str, Any], source: str, dest: str) -> tuple[bool, str]:
    expected = ecmp_expected_next_hops(plan, source, ["spine1", "spine2"])
    observed = {ip for ip, _iface in parse_route_next_hops(
        conn.send_command(f"show ip route {plan['loopback0'][dest]}")
    )}
    if observed == expected and len(observed) == 2:
        return True, f"two next hops via spines: {', '.join(sorted(observed))}"
    return False, f"next hops {sorted(observed)} != expected {sorted(expected)}"


def check_ecmp_unnumbered(
    conn: Any, plan: dict[str, Any], source: str, dest: str
) -> tuple[bool, str]:
    """Two next hops to `dest`, one out of each spine link interface.

    Next hops are IPv6 link-locals (RFC 8950 next-hop origin), so the
    check keys on the egress interfaces instead of next-hop addresses.
    """
    expected = {
        nb["interface"]
        for nb in neighbours_by_node(plan).get(source, [])
        if nb["peer"] in ("spine1", "spine2")
    }
    output = conn.send_command(f"show ip route {plan['loopback0'][dest]}")
    hops = re.findall(r"via\s+(\S+),\s*(\S+)", output)
    observed = {iface for _next_hop, iface in hops}
    if len(hops) == 2 and observed == expected:
        return True, f"two next hops via spine links: {', '.join(sorted(observed))}"
    return False, f"next hops {sorted(hops)} != expected interfaces {sorted(expected)}"


def check_direct_p2p(conn: Any, plan: dict[str, Any], source: str, peer: str) -> tuple[bool, str]:
    ip = next(
        (nb["peer_p2p_ip"] for nb in neighbours_by_node(plan).get(source, []) if nb["peer"] == peer),
        None,
    )
    if not ip:
        return False, f"no p2p address for {source} -> {peer} in plan"
    if ping_ok(_ping(conn, ip)):
        return True, f"ping {ip} ({peer}) ok"
    return False, f"ping {ip} ({peer}) failed"


def check_mtu(conn: Any, plan: dict[str, Any], node: str) -> tuple[bool, str]:
    expected = plan["underlay"].get("mtu", 9214)
    bad: list[str] = []
    for nb in neighbours_by_node(plan).get(node, []):
        iface = nb["interface"]
        mtu = parse_ip_mtu(conn.send_command(f"show interface {iface}"))
        if mtu != expected:
            bad.append(f"{iface} MTU {mtu}, expected {expected}")
    if bad:
        return False, "; ".join(bad)
    return True, f"IP MTU {expected} on all link interfaces"


def check_node(
    conn: Any, plan: dict[str, Any], node: str, mode: str
) -> tuple[list[tuple[str, bool, str]], set[tuple[str, str, str]] | None]:
    """Run the per-node checks for `mode`.

    Returns (checks, LSA set). The LSA set is only collected for OSPF;
    eBGP has no link-state database, so it returns None.
    """
    checks: list[tuple[str, bool, str]] = []
    if mode == "ospf":
        brief = conn.send_command("show ip ospf interface brief")
        missing = missing_bound_interfaces(expected_bound_interfaces(plan, node), brief)
        checks.append((
            "OSPF interface binding",
            not missing,
            f"missing: {', '.join(missing)}" if missing else "all interfaces bound",
        ))
        checks.append(("OSPF adjacencies", *check_adjacencies(conn, plan, node)))
    elif mode == "ebgp":
        checks.append(("BGP process", *check_bgp_process(conn, plan, node)))
        checks.append(("BGP adjacencies", *check_bgp_adjacencies(conn, plan, node)))
        checks.append(("BGP advertisements", *check_bgp_advertisements(conn, plan, node)))
    else:  # mode == "ebgp-unnumbered"
        checks.append(("BGP process", *check_bgp_process(conn, plan, node)))
        checks.append(("BGP adjacencies", *check_unnumbered_adjacencies(conn, plan, node)))
        checks.append(("BGP advertisements", *check_bgp_advertisements(conn, plan, node, mode)))
        checks.append(("Unnumbered links", *check_unnumbered_links(conn, plan, node)))
    checks.append(("Loopback reachability", *check_loopback_reachability(conn, plan, node)))
    if node == "border1":
        if mode == "ebgp-unnumbered":
            checks.append(("ECMP to leaf1", *check_ecmp_unnumbered(conn, plan, "border1", "leaf1")))
        else:
            checks.append(("ECMP to leaf1", *check_ecmp(conn, plan, "border1", "leaf1")))
    if node == "spine1" and mode in ("ospf", "ebgp"):
        checks.append(("Direct /31 ping to leaf1", *check_direct_p2p(conn, plan, "spine1", "leaf1")))
    checks.append(("Link MTU", *check_mtu(conn, plan, node)))
    if mode == "ospf":
        return checks, parse_ospf_database(conn.send_command("show ip ospf database"))
    return checks, None


def detect_protocol_presence(
    conn: Any, plan: dict[str, Any], node: str
) -> tuple[bool, bool]:
    """Return (ospf_present, bgp_present) for one switch.

    OSPF counts as present when an expected interface is bound in
    `show ip ospf interface brief` or `show ip ospf` reports a router
    ID / area count. eBGP counts as present when `show bgp summary`
    carries the `Router identifier` header. Both can be present when
    one build was applied on top of another; neither can be present
    when the switch was never built.
    """
    router_id, _local_as, _neighbours = parse_bgp_summary(
        conn.send_command("show bgp summary")
    )
    bgp_present = router_id is not None
    brief = conn.send_command("show ip ospf interface brief")
    missing = missing_bound_interfaces(expected_bound_interfaces(plan, node), brief)
    ospf_text = conn.send_command("show ip ospf")
    ospf_present = (
        len(missing) < len(expected_bound_interfaces(plan, node))
        or "Router ID is" in ospf_text
        or "Number of areas" in ospf_text
    )
    return ospf_present, bgp_present


# --------------------------------------------------------------------- main

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate a built underlay (OSPF, eBGP /31, or eBGP unnumbered)."
    )
    parser.add_argument("--mode", required=True, choices=["ospf", "ebgp", "ebgp-unnumbered"],
                        help="Underlay variant to validate.")
    parser.add_argument("--plan", default=None, help="Path to addressing-plan.yml.")
    parser.add_argument("--lab", default="arista-dc-vxlan-base", help="Containerlab lab name.")
    parser.add_argument("--only", default=None, help="Comma-separated node names to validate.")
    parser.add_argument("--fail-fast", action="store_true",
                        help="Stop at the first failed node instead of continuing with the rest.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    plan = load_plan(find_plan(args.plan))
    only = {n.strip() for n in args.only.split(",")} if args.only else None
    switches = [n for n in switch_nodes(plan) if not only or n in only]

    print(f"=== Underlay validation: {args.mode.upper()} (plan: {args.plan or 'addressing-plan.yml'}) ===")

    failures: list[str] = []

    print("\n--- Discovery ---")
    mgmt, states = _discover(args.lab)
    required = switch_nodes(plan) + host_nodes(plan)
    missing_nodes = [n for n in required if n not in mgmt]
    if missing_nodes:
        failures.append("discovery")
        print(f"FAIL discovery: nodes missing management IPs: {', '.join(missing_nodes)}")
    else:
        not_running = [
            n for n in required if n in states and states[n].lower() != "running"
        ]
        if not_running:
            failures.append("discovery")
            print(f"FAIL discovery: nodes not running: {', '.join(not_running)}")
        else:
            print(f"PASS discovery: all {len(required)} nodes present with management IPs")

    # Wrong-mode guard: validating an OSPF build as eBGP (or the reverse)
    # otherwise fails every adjacency check while reachability passes.
    # Probe one switch and stop early when the requested protocol is
    # absent and the other one is clearly present. Both present (one
    # build applied on top of another) and neither present (never built)
    # fall through to the normal per-node checks.
    probe = next((node for node in switches if node in mgmt), None)
    if probe is not None:
        try:
            conn = _connect("arista_eos", mgmt[probe])
            try:
                conn.enable()
                if not conn.check_enable_mode():
                    raise RuntimeError("Failed to enter privileged EXEC mode (no # prompt after enable).")
                ospf_present, bgp_present = detect_protocol_presence(conn, plan, probe)
            finally:
                conn.disconnect()
        except Exception as exc:
            print(f"  (wrong-mode probe on {probe} skipped: {exc})")
        else:
            expected_protocol = "BGP" if args.mode in ("ebgp", "ebgp-unnumbered") else "OSPF"
            if args.mode in ("ebgp", "ebgp-unnumbered") and ospf_present and not bgp_present:
                other, other_name = "ospf", "OSPF"
            elif args.mode == "ospf" and bgp_present and not ospf_present:
                other, other_name = "ebgp", "eBGP"
            else:
                other, other_name = None, None
            if other is not None:
                print(f"FAIL wrong mode: {probe} appears to be built with {other_name}, "
                      f"not {expected_protocol}.")
                print(f"  No {expected_protocol} process was found, but {other_name} is running.")
                print(f"  Re-run with `uv run validate --mode {other}`, or destroy/redeploy "
                      f"and build with `uv run underlay --mode {args.mode}`.")
                return 1
            if ospf_present and bgp_present:
                print(f"  Note: {probe} reports both OSPF and BGP. One build may have been "
                      "applied on top of the other; normal checks follow.")

    databases: dict[str, set[tuple[str, str, str]]] = {}
    stopped_early = False
    for index, node in enumerate(switches, 1):
        if node not in mgmt:
            failures.append(node)
            print(f"\n[{index}/{len(switches)}] {node} ({args.lab}): FAIL no management IP, skipped")
            continue
        print(f"\n[{index}/{len(switches)}] {node} ({mgmt[node]})")
        conn = _connect("arista_eos", mgmt[node])
        try:
            conn.enable()
            if not conn.check_enable_mode():
                raise RuntimeError("Failed to enter privileged EXEC mode (no # prompt after enable).")
            checks, database = check_node(conn, plan, node, args.mode)
            if database is not None:
                databases[node] = database
        except Exception as exc:
            failures.append(node)
            print(f"  FAIL connection/checks: {exc}")
            if args.fail_fast:
                stopped_early = True
                break
            continue
        finally:
            conn.disconnect()
        node_failed = False
        for name, ok, detail in checks:
            print(f"  {'PASS' if ok else 'FAIL'} {name}: {detail}")
            if not ok:
                failures.append(f"{node}: {name}")
                node_failed = True
        if node_failed and args.fail_fast:
            stopped_early = True
            break

    if args.mode == "ospf" and not stopped_early and databases:
        print("\n--- OSPF database consistency ---")
        _check_databases(databases, switches, plan, failures)

    print("\n=== Summary ===")
    print(f"{'What was validated' if not failures else 'What a passing run proves'} ({args.mode}):")
    print(f"    {MODE_SUMMARIES[args.mode]}")
    if failures:
        print(f"Failures ({len(failures)}):")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(f"All checks passed ({args.mode}). Safe to persist with `clab save`.")
    return 0


def _check_databases(
    databases: dict[str, set[tuple[str, str, str]]],
    switches: list[str],
    plan: dict[str, Any],
    failures: list[str],
) -> None:
    if set(databases) != set(switches):
        failures.append("ospf database")
        missing = [n for n in switches if n not in databases]
        print(f"FAIL OSPF database: no database collected from: {', '.join(missing)}")
        return
    router_count = len(switch_nodes(plan))
    unique = {tuple(sorted(database)) for database in databases.values()}
    if len(unique) != 1:
        failures.append("ospf database")
        print(f"FAIL OSPF database: {len(unique)} distinct LSA sets across {len(databases)} switch(es)")
        return
    router_lsas = {row for row in next(iter(databases.values())) if row[0] == "Router"}
    if len(router_lsas) == router_count:
        print(f"PASS OSPF database: identical LSA set on {len(databases)} switch(es), "
              f"{router_count} Router LSA(s)")
    else:
        failures.append("ospf database")
        print(f"FAIL OSPF database: {len(router_lsas)} Router LSA(s), expected {router_count}")


if __name__ == "__main__":
    raise SystemExit(main())
