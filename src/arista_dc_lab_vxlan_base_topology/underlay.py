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
import re
import time
from pathlib import Path
from typing import Any

from .common import (
    MODE_SUMMARIES,
    _connect,
    _iface_alias,
    discover_mgmt_ips,
    find_plan,
    host_nodes,
    load_plan,
    neighbours_by_node,
    plan_path_type,
    prompt,
    send_config_checked,
    switch_nodes,
)

# MODE_SUMMARIES, the plan helpers (find_plan, load_plan, switch_nodes,
# host_nodes, neighbours_by_node), discovery (discover_mgmt_ips),
# _connect, _iface_alias, prompt, and send_config_checked live in
# common.py now. They are imported here so existing
# `from .underlay import ...` callers (validate.py, breakfix.py) keep
# working.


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

def apply_switch(
    node: str, mgmt_ip: str, lines: list[str], mode: str,
    verify: bool = True, save: bool = True, backup_dir: Path | None = None,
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
        if backup_dir is not None:
            # Pre-apply snapshot so the previous state can be diffed or
            # pasted back if the new config turns out wrong.
            backup_dir.mkdir(parents=True, exist_ok=True)
            running = conn.send_command("show running-config")
            (backup_dir / f"{node}.cfg").write_text(running, encoding="utf-8")
        # send_config_checked raises on the first EOS-rejected line
        # (Netmiko's default is no error pattern, so errors otherwise
        # pass silently and leave a half-applied device looking like a
        # success).
        send_config_checked(conn, lines, node)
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


# ------------------------------------------------------------------- main

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Guided underlay build for arista-dc-vxlan-base (OSPF /31, eBGP /31, or eBGP unnumbered)."
    )
    parser.add_argument("--mode", required=True, choices=["ospf", "ebgp", "ebgp-unnumbered"],
                        help="Underlay variant to build.")
    parser.add_argument("--plan", type=plan_path_type, default=None,
                        help="Path to addressing-plan.yml.")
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
    parser.add_argument("--backup-dir", default=None,
                        help="Directory in which to save a timestamped pre-apply "
                             "`show running-config` snapshot of each switch, before "
                             "any config is pushed (created only when given).")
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
    backup_dir: Path | None = None
    if args.backup_dir:
        backup_dir = Path(args.backup_dir) / time.strftime("%Y%m%d-%H%M%S")
        print(f"Pre-apply running-config backups: {backup_dir}/<node>.cfg")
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
                node, mgmt[node], lines, args.mode, verify=args.verify, save=args.save,
                backup_dir=backup_dir,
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
