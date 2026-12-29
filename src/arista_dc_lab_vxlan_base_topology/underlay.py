"""Guided underlay build for arista-dc-vxlan-base.

Walks the user device by device, narrating what will be configured
(hostname, loopbacks, each neighbour interface and the routing
protocol), shows the generated EOS config, asks for confirmation,
applies it over SSH with Netmiko (elevating to privileged EXEC with
`enable()` first, then testing it with `check_enable_mode()`), saves
it with `write memory` unless `--no-save` is given, and verifies the
result before moving on.

Three underlay variants, selected with --mode:

  ospf            OSPF area 0.0.0.0 on /31 point-to-point links,
                  router-id = Loopback0.
  ebgp            eBGP over /31 point-to-point links: same p2p_ip
                  addresses as OSPF, neighbours by peer IPv4 address,
                  Loopback0/Loopback1 advertised as /32 networks plus
                  each /31 link subnet (so replies route back to /31
                  source addresses), IPv4 unicast only.
  ebgp-unnumbered Unnumbered eBGP: no IPv4 on link interfaces,
                  sessions run over IPv6 link-locals (RFC 5549 / 8950)
                  via a peer group, Loopback0/Loopback1 advertised as
                  /32 networks.

Management IPs are discovered at run time with
`clab inspect --name <lab> --format json`, so the script works with
dynamically assigned addresses. Hosts are not configured. Their
Loopback0 addresses (.33-.38) are reserved in the plan for possible
future VXLAN host-to-host use. Pass --configure-hosts to set them
on the Linux `lo` interface anyway.

Usage (from the repo root, after `uv sync`):

    uv run underlay --mode ospf --dry-run    # narrate only, no changes
    uv run underlay --mode ospf              # guided, confirm per device
    uv run underlay --mode ebgp --yes        # apply everything, no prompts

`--verify` (default on) asserts the local state right after each
apply: every `ip ospf area` interface appears in
`show ip ospf interface brief`, and the BGP process plus its
neighbours appear in `show bgp summary`. It fails the device if not.
Full adjacency, route and ECMP checks are a post-build validation
pass (see underlay-options.md): they cannot be asserted per device,
since a device applied before its peers legitimately has no
adjacencies yet.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

SWITCH_USERNAME = "admin"
SWITCH_PASSWORD = "admin"
HOST_USERNAME = "admin"
HOST_PASSWORD = "admin"

# One short summary per mode, printed in the run summary. Describes what
# the build sets up and what overlay builds can sit on top of it.
MODE_SUMMARIES: dict[str, str] = {
    "ospf": (
        "OSPF area 0.0.0.0 runs on every /31 point-to-point link between spines, "
        "leaves, borders, and externals, with Loopback0 as router-id and loopbacks "
        "advertised passively, plus maximum-paths 2 for ECMP across both spines and "
        "IP MTU 9214 on every link. This build is transport only, so there is no "
        "VXLAN, EVPN, MLAG, or tenant addressing yet. From here you can add static "
        "HER for BUM without a control plane, HER with EVPN for ARP suppression and "
        "learned MACs, or VXLAN for one tenant, multiple tenants, or no tenant "
        "separation, where a no-tenant build drops tenant boundaries and per-tenant "
        "L3VNIs, putting all VLANs in one shared routing domain with one shared L3VNI and one common route target, so any VLAN can route to any other and there is no tenant isolation."
    ),
    "ebgp": (
        "eBGP runs on every /31 point-to-point link with a unique ASN per switch, "
        "Loopback0 and Loopback1 advertised as /32 networks plus each /31 link subnet, "
        "maximum-paths 2 for "
        "ECMP across both spines, and IP MTU 9214 on every link. This build is "
        "transport only, so there is no VXLAN, EVPN, MLAG, or tenant addressing yet. "
        "From here you can add static HER for BUM without a control plane, HER with "
        "EVPN for ARP suppression and learned MACs, or VXLAN for one tenant, multiple "
        "tenants, or no tenant separation, where a no-tenant build drops tenant "
        "boundaries and per-tenant L3VNIs, putting all VLANs in one shared routing domain with one shared L3VNI and one common route target, so any VLAN can route to any other and there is no tenant isolation."
    ),
    "ebgp-unnumbered": (
        "eBGP runs over IPv6 link-locals on every link interface through the "
        "UNDERLAY peer group, with no IPv4 address on any link interface, Loopback0 "
        "and Loopback1 advertised as /32 networks, and IP MTU 9214 on every link. "
        "This build is transport only, so there is no VXLAN, EVPN, MLAG, or tenant "
        "addressing yet. From here you can add static HER for BUM without a control "
        "plane, HER with EVPN for ARP suppression and learned MACs, or VXLAN for one "
        "tenant, multiple tenants, or no tenant separation, where a no-tenant build "
        "drops tenant VRFs and per-tenant L3VNIs, putting all VLANs in one shared "
        "routing domain with one shared L3VNI and one common route target, so any "
        "VLAN can route to any other and there is no tenant isolation."
    ),
}


# ---------------------------------------------------------------- plan

def find_plan(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    here = Path(__file__).resolve()
    candidates = [Path.cwd() / "addressing-plan.yml", here.parents[2] / "addressing-plan.yml"]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise SystemExit(
        "addressing-plan.yml not found (looked in cwd and repo root). "
        "Pass --plan <path>."
    )


def load_plan(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        raise SystemExit("PyYAML is required: run `uv sync` (or pip install pyyaml).")
    with path.open() as fh:
        plan = yaml.safe_load(fh)
    for key in ("loopback0", "asns", "links", "underlay"):
        if key not in plan:
            raise SystemExit(f"addressing plan {path} is missing required key: {key}")
    return plan


def switch_nodes(plan: dict[str, Any]) -> list[str]:
    return list(plan["asns"].keys())


def host_nodes(plan: dict[str, Any]) -> list[str]:
    return [n for n in plan["loopback0"] if n not in plan["asns"]]


def neighbours_by_node(plan: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    neighbours: dict[str, list[dict[str, Any]]] = {}
    for link in plan["links"]:
        ends = link["endpoints"]
        if len(ends) != 2:
            raise SystemExit(f"link {link.get('name')!r} does not have exactly 2 endpoints")
        a, b = ends
        neighbours.setdefault(a["node"], []).append({**a, "peer": b["node"], "peer_p2p_ip": b.get("p2p_ip")})
        neighbours.setdefault(b["node"], []).append({**b, "peer": a["node"], "peer_p2p_ip": a.get("p2p_ip")})
    return neighbours


# ------------------------------------------------------------ discovery

def _flatten_inspect(data: Any) -> list[dict[str, Any]] | None:
    """Normalize `clab inspect --format json` into a flat list of entries.

    Current containerlab groups entries by lab name:
    ``{"<lab>": [{...}, ...]}``. Older output is a bare list. Accept
    both, plus a top-level ``containers`` key, and drop anything that
    is not an entry dict.
    """
    if isinstance(data, list):
        return [e for e in data if isinstance(e, dict)]
    if isinstance(data, dict):
        if isinstance(data.get("containers"), list):
            return [e for e in data["containers"] if isinstance(e, dict)]
        flat: list[dict[str, Any]] = []
        for value in data.values():
            if isinstance(value, list):
                flat.extend(e for e in value if isinstance(e, dict))
        return flat
    return None


def discover_mgmt_ips(lab: str) -> dict[str, str]:
    """Return {node: mgmt IPv4} via `clab inspect`, falling back to --all."""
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
    entries = [e for e in entries if str(e.get("name", "")).startswith(prefix)]
    result: dict[str, str] = {}
    for entry in entries:
        container = entry.get("name", "")
        address = entry.get("ipv4_address", "")
        if not container.startswith(prefix) or not address:
            continue
        result[container[len(prefix):]] = address.split("/")[0]
    if not result:
        raise SystemExit(f"No nodes found for lab {lab!r} via clab inspect.")
    return result


# -------------------------------------------------------- config builders

def build_switch_config(
    plan: dict[str, Any], node: str, mode: str
) -> tuple[list[str], list[str]]:
    """Return (config lines, human-readable narration) for one switch."""
    neighbours = neighbours_by_node(plan).get(node, [])
    l0 = plan["loopback0"][node]
    l1 = plan.get("loopback1", {}).get(node)
    asn = plan["asns"][node]
    mtu = plan["underlay"].get("mtu", 9214)
    lines: list[str] = [
        "aaa authorization exec default local",
        "username admin privilege 15 secret admin",
        f"hostname {node}",
        "ip routing",
    ]
    narration = [
        "base: admin privilege 15 with aaa authorization exec default local, "
        "so logins land at privileged EXEC (#)",
        f"hostname {node}; ip routing enabled",
    ]
    lines.append("interface Loopback0")
    lines.append(f"   ip address {l0}/32")
    narration.append(f"Loopback0 {l0}/32 (router ID)")
    if l1:
        lines.append("interface Loopback1")
        lines.append(f"   ip address {l1}/32")
        narration.append(f"Loopback1 {l1}/32 (VTEP source, overlay use)")

    if mode == "ospf":
        cfg = plan["underlay"]["ospf"]
        process, area, plen = cfg["process"], cfg["area"], cfg["prefix_length"]
        # Loopbacks join the area (passive via passive-interface default
        # below) so their /32s are advertised; without an `ip ospf area`
        # line they stay out of OSPF entirely.
        lines.append("interface Loopback0")
        lines.append(f"   ip ospf area {area}")
        narration.append(f"Loopback0 in OSPF area {area} (passive, advertised)")
        if l1:
            lines.append("interface Loopback1")
            lines.append(f"   ip ospf area {area}")
            narration.append(f"Loopback1 in OSPF area {area} (passive, advertised)")
        for nb in neighbours:
            lines.append(f"interface {nb['interface']}")
            lines.append("   no switchport")
            lines.append(f"   mtu {mtu}")
            lines.append(f"   ip address {nb['p2p_ip']}/{plen}")
            # EOS 4.37: `ip ospf area <id>` takes no process number
            # (single OSPF instance). `ip ospf 1 area ...` is rejected.
            lines.append(f"   ip ospf area {area}")
            lines.append("   ip ospf network point-to-point")
            narration.append(
                f"{nb['interface']} -> {nb['peer']}: {nb['p2p_ip']}/{plen}, "
                f"OSPF process {process} area {area}"
            )
        lines.append(f"router ospf {process}")
        lines.append(f"   router-id {l0}")
        lines.append("   passive-interface default")
        for nb in neighbours:
            lines.append(f"   no passive-interface {nb['interface']}")
        lines.append(f"   maximum-paths {cfg.get('maximum_paths', 1)}")
        narration.append(
            f"OSPF process {process}, router-id {l0}, area {area} on all "
            f"{len(neighbours)} link interfaces (loopbacks passive), "
            f"maximum-paths {cfg.get('maximum_paths', 1)}"
        )
    elif mode == "ebgp-unnumbered":
        pg = plan["underlay"]["ebgp-unnumbered"]["peer_group"]
        lines.append("ipv6 unicast-routing")
        # Addressless forwarding: without this, IPv4 packets forwarded
        # out an interface that only has an IPv6 link-local address are
        # blackholed, so direct-neighbour pings work but every transit
        # route fails even though all BGP sessions are Established.
        lines.append("ip routing ipv6 interfaces")
        narration.append(
            "ipv6 unicast-routing and ip routing ipv6 interfaces enabled "
            "(BGP runs over IPv6 link-locals; IPv4 forwarding over "
            "LLA-only interfaces)"
        )
        for nb in neighbours:
            lines.append(f"interface {nb['interface']}")
            lines.append("   no switchport")
            lines.append(f"   mtu {mtu}")
            lines.append("   ipv6 enable")
            narration.append(
                f"{nb['interface']} -> {nb['peer']}: no IPv4 address, "
                f"ipv6 enable, eBGP unnumbered (peer-group {pg}, remote-as {plan['asns'][nb['peer']]})"
            )
        lines.append(f"router bgp {asn}")
        lines.append(f"   router-id {l0}")
        lines.append("   no bgp default ipv4-unicast")
        lines.append(f"   neighbor {pg} peer group")
        lines.append(f"   neighbor {pg} send-community standard extended large")
        for nb in neighbours:
            lines.append(
                f"   neighbor interface {nb['interface']} peer-group {pg} "
                f"remote-as {plan['asns'][nb['peer']]}"
            )
        lines.append("   address-family ipv4")
        lines.append(f"      neighbor {pg} activate")
        lines.append(f"      neighbor {pg} next-hop address-family ipv6 originate")
        # Without this, BGP keeps one best path per prefix and the RIB
        # installs a single next hop even when two equal-cost paths
        # (via both spines) exist.
        lines.append(
            f"      maximum-paths {plan['underlay']['ebgp-unnumbered'].get('maximum_paths', 1)}"
        )
        # `network` belongs to an address family. It must stay inside
        # address-family ipv4: after `address-family ipv6` the same
        # line is parsed as an IPv6 network and EOS rejects the IPv4
        # addresses.
        lines.append(f"      network {l0}/32")
        if l1:
            lines.append(f"      network {l1}/32")
        lines.append("   address-family ipv6")
        lines.append(f"      neighbor {pg} activate")
        narration.append(
            f"eBGP AS {asn}, router-id {l0}; peer-group {pg} over IPv6 "
            f"link-locals (RFC 8950 next hops); advertising {l0}/32"
            + (f" and {l1}/32" if l1 else "")
        )
    elif mode == "ebgp":
        cfg = plan["underlay"]["ebgp"]
        plen = cfg["prefix_length"]
        for nb in neighbours:
            lines.append(f"interface {nb['interface']}")
            lines.append("   no switchport")
            lines.append(f"   mtu {mtu}")
            lines.append(f"   ip address {nb['p2p_ip']}/{plen}")
            narration.append(
                f"{nb['interface']} -> {nb['peer']}: {nb['p2p_ip']}/{plen}, "
                f"eBGP /31 (neighbour by IPv4, remote-as {plan['asns'][nb['peer']]})"
            )
        lines.append(f"router bgp {asn}")
        lines.append(f"   router-id {l0}")
        lines.append("   no bgp default ipv4-unicast")
        for nb in neighbours:
            lines.append(f"   neighbor {nb['peer_p2p_ip']} remote-as {plan['asns'][nb['peer']]}")
            lines.append(f"   neighbor {nb['peer_p2p_ip']} description {nb['interface']} -> {nb['peer']}")
        lines.append("   address-family ipv4")
        for nb in neighbours:
            lines.append(f"      neighbor {nb['peer_p2p_ip']} activate")
        lines.append(f"      maximum-paths {cfg.get('maximum_paths', 1)}")
        lines.append(f"   network {l0}/32")
        if l1:
            lines.append(f"   network {l1}/32")
        # Advertise the /31 link subnets as well. BGP neighbours peer by
        # their /31 address, and a router forwarding a ping to a loopback
        # sends from its /31 interface address. Without the /31s in BGP
        # the destination has no route back to that source address and
        # every multi-hop ping fails even though the loopback /32s
        # propagate fine. (OSPF does not need this: it advertises
        # connected networks.)
        for nb in neighbours:
            base = ipaddress.ip_network(f"{nb['p2p_ip']}/{plen}", strict=False)
            lines.append(f"   network {base.network_address}/{plen}")
        narration.append(
            f"eBGP AS {asn}, router-id {l0}; IPv4 /31 neighbours by address, "
            f"maximum-paths {cfg.get('maximum_paths', 1)}; advertising {l0}/32"
            + (f" and {l1}/32" if l1 else "")
            + f", plus each /31 link subnet so replies route back to /31 source addresses"
        )
    else:  # pragma: no cover - argparse restricts the choice
        raise SystemExit(f"Unknown mode: {mode}")
    narration.append(
        f"IP MTU {mtu} on all {len(neighbours)} link interfaces "
        "(EOS routed-interface default is 1500)"
    )
    return lines, narration


def host_lo_command(ip: str) -> str:
    return f"ip -o addr show dev lo | grep -q '{ip}/32' || ip addr add {ip}/32 dev lo"


# ------------------------------------------------------------------ apply

def _connect(device_type: str, host: str):
    try:
        from netmiko import ConnectHandler
    except ImportError:
        raise SystemExit("Netmiko is required: run `uv sync` (or pip install netmiko).")
    username = SWITCH_USERNAME if device_type == "arista_eos" else HOST_USERNAME
    password = SWITCH_PASSWORD if device_type == "arista_eos" else HOST_PASSWORD
    kwargs: dict[str, Any] = dict(
        device_type=device_type, host=host, username=username, password=password,
        timeout=30, global_delay_factor=1.0,
    )
    if device_type == "arista_eos":
        # Enable password for conn.enable(); no-op if already at privilege 15.
        kwargs["secret"] = SWITCH_PASSWORD
    return ConnectHandler(**kwargs)


def apply_switch(
    node: str, mgmt_ip: str, lines: list[str], mode: str,
    verify: bool = True, save: bool = True,
) -> str:
    conn = _connect("arista_eos", mgmt_ip)
    try:
        # Login lands at user EXEC (>) on a fresh deploy and
        # `configure terminal` is privileged EXEC only, so elevate first.
        conn.enable()
        if not conn.check_enable_mode():
            raise RuntimeError(
                f"Failed to enter privileged EXEC mode on {node} (no # prompt after enable)."
            )
        # error_pattern makes send_config_set raise ConfigInvalidException
        # on the first rejected line (Netmiko's default is no pattern, so
        # errors otherwise pass silently and leave a half-applied device
        # looking like a success).
        try:
            config_output = conn.send_config_set(
                lines, error_pattern=r"(?m)^%|Invalid input|Incomplete command"
            )
        except Exception as exc:
            raise RuntimeError(f"EOS rejected config on {node}: {exc}") from exc
        bad = [
            line.strip()
            for line in config_output.splitlines()
            if line.strip().startswith("%")
            or "Invalid input" in line
            or "Incomplete command" in line
        ]
        if bad:
            raise RuntimeError(
                f"EOS rejected config on {node}: {'; '.join(bad)}"
            )
        if save:
            conn.send_command("write memory")
        if not verify:
            return ""
        if mode == "ospf":
            return _verify_ospf(conn, node, lines)
        return _verify_bgp(conn, node, lines)
    finally:
        conn.disconnect()


def _ospf_bound_interfaces(lines: list[str]) -> list[str]:
    """Interfaces given an `ip ospf area` line in the generated config."""
    bound: list[str] = []
    current = ""
    for line in lines:
        if line.startswith("interface "):
            current = line.split(None, 1)[1].strip()
        elif current and line.strip().startswith("ip ospf area") and current not in bound:
            bound.append(current)
    return bound


def _iface_alias(name: str) -> str:
    lower = name.lower()
    if lower.startswith("ethernet"):
        return f"et{lower[8:]}"
    if lower.startswith("loopback"):
        return f"lo{lower[8:]}"
    return lower


def _verify_ospf(conn: Any, node: str, lines: list[str]) -> str:
    """Assert every OSPF-bound interface shows up in `show ip ospf interface`.

    Local binding only: a device applied before its peers legitimately
    has no FULL neighbours yet, so adjacency and routes are checked by
    the post-build validation, not here. A missing interface here means
    the `ip ospf area` line was rejected or never applied.
    """
    expected = _ospf_bound_interfaces(lines)
    brief = ""
    missing = expected
    for attempt in range(3):
        brief = conn.send_command("show ip ospf interface brief")
        # Accept full names (Ethernet1, Loopback0) and EOS abbreviations
        # (Et1, Lo0) as tokens anywhere in the brief output.
        tokens = {
            token.lower()
            for row in brief.splitlines()
            for token in row.split()
        }
        missing = [
            i for i in expected
            if i.lower() not in tokens and _iface_alias(i) not in tokens
        ]
        if not missing:
            break
        if attempt < 2:
            time.sleep(2)
    if missing:
        raise RuntimeError(
            f"OSPF verify failed on {node}: interfaces not bound in "
            f"`show ip ospf interface brief`: {', '.join(missing)} "
            f"(expected: {', '.join(expected)}). "
            f"`ip ospf area` lines were not applied.\n"
            f"--- show ip ospf interface brief ---\n{brief.strip()}"
        )
    return conn.send_command("show ip ospf neighbor")


def _verify_bgp(conn: Any, node: str, lines: list[str]) -> str:
    """Assert the BGP process is up with its router-id and neighbours listed.

    Local only: neighbours are listed (Idle/Active) before they reach
    Established, which depends on peers being configured first. Retried
    like the OSPF verify, so a process that is still coming up right
    after `send_config_set` does not fail the node. On failure the raw
    `show bgp summary` and the running `router bgp` section are included,
    so the output shows whether the config landed at all.
    """
    expected_ips = [
        m.group(1)
        for line in lines
        if (m := re.match(r"\s*neighbor (\d+\.\d+\.\d+\.\d+) remote-as", line))
    ]
    summary = ""
    missing: list[str] = []
    for attempt in range(3):
        summary = conn.send_command("show bgp summary")
        # EOS 4.37 prints `Router identifier <ip>, local AS number <asn>`
        # (no `BGP` prefix).
        if "Router identifier" in summary and "local AS number" in summary:
            missing = [ip for ip in expected_ips if ip not in summary]
            if not missing:
                return summary
        if attempt < 2:
            time.sleep(2)
    try:
        running = conn.send_command("show running-config | section router bgp")
    except Exception:
        running = "(running-config section unavailable)"
    if "Router identifier" not in summary or "local AS number" not in summary:
        raise RuntimeError(
            f"BGP verify failed on {node}: no BGP process in `show bgp summary`.\n"
            f"--- show bgp summary ---\n{summary.strip()}\n"
            f"--- show running-config | section router bgp ---\n{running.strip()}"
        )
    raise RuntimeError(
        f"BGP verify failed on {node}: neighbours missing from "
        f"`show bgp summary`: {', '.join(missing)}.\n"
        f"--- show bgp summary ---\n{summary.strip()}\n"
        f"--- show running-config | section router bgp ---\n{running.strip()}"
    )


def apply_host(node: str, mgmt_ip: str, ip: str) -> str:
    conn = _connect("linux", mgmt_ip)
    try:
        conn.send_command(host_lo_command(ip))
        return conn.send_command("ip -o addr show dev lo")
    finally:
        conn.disconnect()


def prompt(question: str, default: bool = True) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{question} {suffix} ").strip().lower()
    except EOFError:
        return default
    if not answer:
        return default
    return answer in ("y", "yes")


# ------------------------------------------------------------------- main

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Guided underlay build for arista-dc-vxlan-base (OSPF /31, eBGP /31, or eBGP unnumbered)."
    )
    parser.add_argument("--mode", required=True, choices=["ospf", "ebgp", "ebgp-unnumbered"],
                        help="Underlay variant to build.")
    parser.add_argument("--plan", default=None, help="Path to addressing-plan.yml.")
    parser.add_argument("--lab", default="arista-dc-vxlan-base", help="Containerlab lab name.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Narrate and print configs only; no discovery, no SSH.")
    parser.add_argument("--yes", action="store_true", help="Apply to every node without prompting.")
    parser.add_argument("--fail-fast", action="store_true",
                        help="Stop at the first failed node instead of continuing with the rest.")
    parser.add_argument("--only", default=None, help="Comma-separated node names to configure.")
    parser.add_argument("--configure-hosts", action="store_true",
                        help="Also set reserved host Loopback0 addresses on lo. "
                             "Off by default. Reserved for future VXLAN host-to-host use.")
    parser.add_argument("--verify", action=argparse.BooleanOptionalAction, default=True,
                        help="After each node, assert local state (OSPF interfaces bound "
                             "/ BGP process and neighbours present) and fail the node "
                             "if not (default: on). Use --no-verify to skip.")
    parser.add_argument("--save", action=argparse.BooleanOptionalAction, default=True,
                        help="Save to startup-config with `write memory` after applying "
                             "each switch (default: on). --no-save leaves the config "
                             "in running-config only.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    plan = load_plan(find_plan(args.plan))
    only = {n.strip() for n in args.only.split(",")} if args.only else None
    switches = [n for n in switch_nodes(plan) if not only or n in only]
    hosts = [n for n in host_nodes(plan) if not only or n in only] if args.configure_hosts else []

    print(f"=== Underlay build: {args.mode.upper()} (plan: {args.plan or 'addressing-plan.yml'}) ===")
    print(f"Switches: {', '.join(switches) or '(none)'}")
    if args.configure_hosts:
        print(f"Hosts: {', '.join(hosts) or '(none)'}")
    else:
        print("Hosts: not configured. Loopback0 reserved in plan (.33-.38) "
              "for possible future VXLAN host-to-host use.")
    if args.dry_run:
        print("DRY RUN: no connections will be made.\n")

    mgmt: dict[str, str] = {}
    if not args.dry_run:
        print("\n--- Discovering management IPs with clab inspect ---")
        mgmt = discover_mgmt_ips(args.lab)
        for node in switches + hosts:
            if node not in mgmt:
                raise SystemExit(f"Node {node!r} not found in clab inspect output for lab {args.lab!r}.")
        for node in switches + hosts:
            print(f"  {node}: {mgmt[node]}")

    failures: list[str] = []
    print("\n--- Switches ---")
    for index, node in enumerate(switches, 1):
        lines, narration = build_switch_config(plan, node, args.mode)
        print(f"\n[{index}/{len(switches)}] {node} ({mgmt.get(node, 'dry-run')})")
        for step in narration:
            print(f"    - {step}")
        print("    Config:")
        for line in lines:
            print(f"      {line}")
        if args.dry_run:
            print("    (dry run: skipped)")
            continue
        if not args.yes and not prompt(f"Apply to {node}?"):
            print(f"    Skipped {node}.")
            continue
        try:
            output = apply_switch(
                node, mgmt[node], lines, args.mode, verify=args.verify, save=args.save
            )
            print(
                f"    Applied to {node}; "
                + ("write memory done." if args.save else "not saved (running-config only).")
            )
            if args.verify:
                print("    Verification output:")
                for verify_line in output.splitlines():
                    print(f"      {verify_line}")
        except Exception as exc:  # keep walking the remaining devices
            failures.append(node)
            print(f"    ERROR applying to {node}: {exc}")
            if args.fail_fast:
                print("    --fail-fast: stopping at first failure.")
                break

    if hosts:
        print("\n--- Hosts (Loopback0 on lo; all modes) ---")
        for index, node in enumerate(hosts, 1):
            ip = plan["loopback0"][node]
            print(f"\n[{index}/{len(hosts)}] {node} ({mgmt.get(node, 'dry-run')})")
            print(f"    - Set Loopback0 {ip}/32 on lo: {host_lo_command(ip)}")
            if args.dry_run:
                print("    (dry run: skipped)")
                continue
            if not args.yes and not prompt(f"Apply to {node}?"):
                print(f"    Skipped {node}.")
                continue
            try:
                output = apply_host(node, mgmt[node], ip)
                print(f"    Applied to {node}:")
                for lo_line in output.splitlines():
                    print(f"      {lo_line}")
            except Exception as exc:
                failures.append(node)
                print(f"    ERROR applying to {node}: {exc}")

    print("\n=== Summary ===")
    print(f"{'What this would build' if args.dry_run else 'What was built'} ({args.mode}):")
    print(f"    {MODE_SUMMARIES[args.mode]}")
    if failures:
        print(f"Failures: {', '.join(failures)}")
        return 1
    print(f"Done ({args.mode}). Next: persist with `clab save`, then run the "
          f"underlay validation for {args.mode} (see underlay-options.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
