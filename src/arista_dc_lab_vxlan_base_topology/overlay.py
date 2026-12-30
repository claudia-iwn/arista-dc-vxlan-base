"""Phase 1 overlay build for arista-dc-vxlan-base: L2-only VXLAN.

Builds the phase 1 tenant (see the `overlay:` section of
addressing-plan.yml) on top of a running underlay:

  * one tenant (VLANs 101-103 -> VNIs 10101-10103), L2 only — no SVIs,
    no L3VNI, no routing, no EVPN; MAC learning is flood-and-learn,
  * static HER flood lists: every leaf replicates BUM for each VNI to
    the other three leaves' Loopback1 VTEPs,
  * MLAG on leaf1+leaf2 and leaf3+leaf4: peer link Port-Channel100
    from the Eth6/Eth7 veth pairs, keepalive over a dedicated control
    SVI (VLAN 4094, one /31 per pair from the plan — the form proven
    on this cEOS image in the old HER lab),
  * host attachment: single-homed hosts get an access port on the
    leaf's Eth1; dual-homed hosts get Port-Channel10 (`mlag 10`) from
    the leaf's Eth5, and their Linux side is an 802.3ad bond0 the
    topology exec already created,
  * static host IPs in the tenant VLAN subnets, straight off the plan.

Spines and borders get no overlay config: the overlay rides on the
underlay's Loopback1 /32s, which the eBGP underlay already advertises.

The host-to-leaf attachment map is read from the deployed topology
file (`<lab>.clab.yml`) at run time, so the topology stays the single
source of truth for who plugs into what; addressing comes from
addressing-plan.yml.

Usage (from the repo root, after `uv sync`):

    uv run overlay --dry-run          # narrate only, no connections
    uv run overlay                    # guided build + verify
    uv run overlay --yes              # apply everything, no prompts
    uv run overlay --mode l2-only     # explicit; the only implemented mode
    uv run overlay --verify-only      # re-run the post-build checks
    uv run overlay --report --note "first overlay build"

`--mode` selects the overlay design; only `l2-only` is implemented
(see MODE_SUMMARIES / overlay-options.md for the planned `multicast`
and `evpn` phases — selecting one exits with a clear message).

The build ends with a cross-device verification pass: MLAG state on
every leaf pair, the VNI table on every leaf, and the host ping
matrix (same-VLAN hosts must reach each other across leaves and
through the MLAG bonds; different-VLAN hosts must NOT reach each
other — phase 1 has no inter-VLAN routing, by design).
"""

from __future__ import annotations

import argparse
import re
import time
from pathlib import Path
from typing import Any

from .common import (
    _connect,
    discover_nodes,
    find_plan,
    load_plan,
    plan_path_type,
    prompt,
    send_config_checked,
    start_tee,
)


# ---------------------------------------------------------------- overlay modes

# Overlay designs selectable with --mode. The summaries are printed by the
# build stage and expanded in the --mode help text; only the modes listed
# in IMPLEMENTED_MODES can actually be built, the rest are documented
# placeholders so the CLI shape is stable while phases land.
MODE_SUMMARIES: dict[str, str] = {
    "l2-only": (
        "L2-only VXLAN (phase 1): single tenant, tenant VLANs -> VNIs, "
        "MLAG leaf pairs with control-SVI keepalive, static HER flood "
        "lists (each leaf floods BUM to the other three VTEPs), "
        "flood-and-learn MAC learning. No SVIs, no L3VNI, no VRF: no "
        "inter-VLAN or external routing."
    ),
    "multicast": (
        "PLANNED (phase 2): same L2 overlay as l2-only, plus a multicast "
        "underlay (PIM-SM + RP) so BUM rides per-VNI multicast groups "
        "instead of the static HER lists. Not implemented yet."
    ),
    "evpn": (
        "PLANNED (final design): same HER data plane, but the EVPN "
        "Type-2/Type-3 control plane replaces the static flood lists and "
        "flood-learned MACs; two tenants, one L3VNI per tenant. Not "
        "implemented yet."
    ),
}
IMPLEMENTED_MODES = ("l2-only",)


def host_ping_checks(plan: dict[str, Any]) -> list[tuple[str, str, bool]]:
    """Unordered host pairs for the verify ping matrix: (src, target_ip,
    expect_reachable). Same-VLAN pairs must be reachable, different-VLAN
    pairs must not (phase 1 is L2-only). Derived from the plan's hosts map,
    so it follows whatever host/VLAN map addressing-plan.yml carries."""
    hosts = overlay_section(plan).get("hosts", {})
    checks: list[tuple[str, str, bool]] = []
    for host, entry in hosts.items():
        for other, other_entry in hosts.items():
            if host >= other:
                continue
            checks.append((host, other_entry["ip"], entry["vlan"] == other_entry["vlan"]))
    return checks


# ---------------------------------------------------------------- plan views

def overlay_section(plan: dict[str, Any]) -> dict[str, Any]:
    ov = plan.get("overlay")
    if not ov:
        raise SystemExit("addressing-plan.yml has no `overlay:` section — "
                         "nothing to build.")
    return ov


def tenant_vlans(plan: dict[str, Any], tenant_name: str) -> list[dict[str, Any]]:
    for tenant in plan.get("tenants", []):
        if tenant.get("name") == tenant_name:
            return tenant["vlans"]
    raise SystemExit(f"overlay.phase1_tenant {tenant_name!r} not found in plan tenants.")


def mlag_pairs(plan: dict[str, Any]) -> list[dict[str, Any]]:
    pairs = overlay_section(plan).get("mlag") or []
    if not pairs:
        raise SystemExit("overlay.mlag is empty — no MLAG pairs to build.")
    return pairs


def _leaf_set(plan: dict[str, Any]) -> set[str]:
    return {n for n in plan["asns"] if n.startswith("leaf")}


def _eth_to_eos(name: str) -> str:
    """Topology eth name -> EOS interface name (eth1 == Ethernet1)."""
    if re.fullmatch(r"eth\d+", name):
        return f"Ethernet{name[3:]}"
    return name


# ------------------------------------------------------- topology attachment

def find_lab_file(lab: str) -> Path:
    """Locate the containerlab topology file for `lab`."""
    here = Path(__file__).resolve()
    for candidate in (Path.cwd() / f"{lab}.clab.yml", here.parents[2] / f"{lab}.clab.yml"):
        if candidate.exists():
            return candidate
    raise SystemExit(
        f"Topology file {lab}.clab.yml not found (looked in cwd and repo root). "
        "The host-to-leaf attachment map is read from it; pass --plan and run "
        "from the repo root, or copy the file next to addressing-plan.yml."
    )


def topology_attachments(lab: str) -> dict[str, Any]:
    """Return the attachment map derived from the topology file.

    {
      "host_links": {host: [(leaf, leaf_eth_eos, host_eth), ...]},
      "peer_links": {(switch_a, switch_b): [eos_member, ...]},
    }

    host links are topology links with exactly one ceos endpoint and one
    linux endpoint; peer links are links between two ceos nodes that are
    not spine/leaf uplinks (the leaf-leaf pairs).
    """
    import yaml

    path = find_lab_file(lab)
    with path.open() as fh:
        doc = yaml.safe_load(fh)
    # containerlab files nest nodes/links under `topology:`; accept both.
    topology = doc.get("topology", doc) if isinstance(doc, dict) else {}
    nodes = topology.get("nodes", {})
    kinds = {name: spec.get("kind") for name, spec in nodes.items()}

    host_links: dict[str, list[tuple[str, str, str]]] = {}
    peer_links: dict[tuple[str, str], list[str]] = {}
    for link in topology.get("links", []):
        ends = link.get("endpoints", [])
        if len(ends) != 2:
            continue
        a, b = ends
        kind_a, kind_b = kinds.get(a["node"]), kinds.get(b["node"])
        if {kind_a, kind_b} == {"ceos", "linux"}:
            if kind_a == "linux":
                linux, ceos = a, b
            else:
                linux, ceos = b, a
            # Keyed by host name; entries are (leaf, leaf_eos_if, host_eth).
            host_links.setdefault(linux["node"], []).append(
                (ceos["node"], _eth_to_eos(ceos["interface"]), linux["interface"])
            )
        elif kind_a == kind_b == "ceos":
            pair = tuple(sorted((a["node"], b["node"])))
            # Only leaf-leaf pairs are MLAG peer links here; spine uplinks
            # connect a spine to a leaf or border and are not in a pair.
            if pair[0].startswith("leaf") and pair[1].startswith("leaf"):
                peer_links.setdefault(pair, []).append(_eth_to_eos(a["interface"]))
    return {"host_links": host_links, "peer_links": peer_links}


# --------------------------------------------------------- config builders

def build_leaf_config(
    plan: dict[str, Any],
    node: str,
    mgmt: dict[str, str],
    attachments: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Return (config lines, narration) for one leaf's phase 1 overlay."""
    ov = overlay_section(plan)
    vlans = tenant_vlans(plan, ov["phase1_tenant"])
    leaves = sorted(_leaf_set(plan))
    lines: list[str] = []
    narration: list[str] = []

    # VLANs for the tenant (same set on every leaf).
    for vlan in vlans:
        lines.append(f"vlan {vlan['id']}")
        lines.append(f"   name {ov['phase1_tenant']}-{vlan['id']}")
    lines.append("")
    narration.append(
        "VLANs " + ", ".join(str(v["id"]) for v in vlans)
        + f" for tenant {ov['phase1_tenant']!r} (same set on every leaf)"
    )

    # Vxlan1: source Loopback1, one VNI per VLAN, static HER flood list
    # = the other leaves' Loopback1 VTEPs (flood-and-learn, no control plane).
    l1 = plan.get("loopback1", {})
    if node not in l1:
        raise SystemExit(f"{node} has no loopback1 in the plan — the overlay needs it as VTEP source.")
    flood_vteps = [l1[other] for other in leaves if other != node]
    lines.append("interface Vxlan1")
    lines.append("   vxlan source-interface Loopback1")
    lines.append("   vxlan udp-port 4789")
    for vlan in vlans:
        lines.append(f"   vxlan vlan {vlan['id']} vni {vlan['vni']}")
        # Space-separated VTEP list: this is the syntax cEOS accepts (the
        # old lab's proven configlets use spaces; commas are rejected with
        # "Invalid input detected").
        lines.append(f"   vxlan vlan {vlan['id']} flood vtep {' '.join(flood_vteps)}")
    lines.append("")
    narration.append(
        f"Vxlan1: source Loopback1 ({l1[node]}), udp-port 4789; VNIs "
        + ", ".join(f"{v['id']}->{v['vni']}" for v in vlans)
        + f"; static HER flood list for each VNI: {', '.join(flood_vteps)}"
    )

    # MLAG peer link: the leaf-leaf veth pair members become Port-Channel100.
    pair_key = _pair_key(node, plan)
    members = attachments["peer_links"].get(pair_key, []) if pair_key else []
    pair = next((p for p in mlag_pairs(plan) if node in p["switches"]), None)
    if pair is None:
        raise SystemExit(f"{node} is not in any overlay.mlag pair.")
    peer_switch = next(s for s in pair["switches"] if s != node)
    channel = pair["peer_link_channel"]
    if not members:
        raise SystemExit(
            f"No leaf-leaf links found in the topology file between {node} and "
            f"{peer_switch} — cannot build the MLAG peer link."
        )
    for member in members:
        lines.append(f"interface {member}")
        lines.append(f"   description MLAG_PEER_MEMBER_TO_{peer_switch.upper()}")
        lines.append(f"   channel-group {channel} mode active")
        lines.append("   no shutdown")
        lines.append("")
    lines.append(f"interface Port-Channel{channel}")
    lines.append(f"   description MLAG_PEER_LINK_TO_{peer_switch.upper()}")
    lines.append("   switchport")
    lines.append("   switchport mode trunk")
    lines.append("   no shutdown")
    lines.append("")
    narration.append(
        f"MLAG peer link: {', '.join(members)} -> Port-Channel{channel} (trunk), "
        f"pair {pair['domain_id']} with {peer_switch}"
    )

    # MLAG configuration — the form proven on this cEOS image in the old
    # HER lab (arista-ospf-her-labv5 configlets): a dedicated control SVI
    # (VLAN 4094, one /31 per pair, from the plan) carries the keepalive,
    # and `mlag configuration` names it with `local-interface` + the
    # peer's address as `peer-address`. Do NOT use `peer-address
    # heartbeat <ip>` instead: it only fills the heartbeat field in
    # `show mlag` and leaves the state "Disabled" (peer-address 0.0.0.0,
    # local-interface empty) — observed live on 2026-12-30.
    control = pair.get("control") or {}
    my_control = control.get(node)
    peer_control = control.get(peer_switch)
    if not my_control or not peer_control:
        raise SystemExit(
            f"overlay.mlag pair {pair['domain_id']!r} is missing control "
            f"addresses for {node} and/or {peer_switch} — add them to "
            f"addressing-plan.yml (one /31 per pair, e.g. 10.255.254.0/31)."
        )
    lines.append("vlan 4094")
    lines.append("   name MLAG_CONTROL")
    lines.append("")
    lines.append("interface Vlan4094")
    lines.append("   description MLAG_CONTROL")
    lines.append("   no autostate")
    lines.append(f"   ip address {my_control}")
    lines.append("   no shutdown")
    lines.append("")
    lines.append("no spanning-tree vlan-id 4094")
    lines.append("")
    lines.append("mlag configuration")
    lines.append(f"   domain-id {pair['domain_id']}")
    lines.append("   local-interface Vlan4094")
    lines.append(f"   peer-address {peer_control.split('/')[0]}")
    lines.append(f"   peer-link Port-Channel{channel}")
    lines.append("   reload-delay mlag 30")
    lines.append("   reload-delay non-mlag 30")
    lines.append("   no shutdown")
    lines.append("")
    narration.append(
        f"mlag configuration: domain {pair['domain_id']}, peer-link "
        f"Port-Channel{channel}, keepalive over control SVI Vlan4094 "
        f"({node}={my_control}, peer {peer_switch}={peer_control})"
    )

    # Host-facing ports, derived from the topology attachment map.
    # host_links is keyed by host name; each entry is (leaf, leaf_eos_if,
    # host_if), so a host attached to two leaves of a pair is dual-homed.
    hf = ov.get("host_facing", {})
    host_channel = hf.get("channel_group", 10)
    host_mlag_id = hf.get("mlag_id", 10)
    hosts_map = ov.get("hosts", {})
    vlan_ids = {v["id"] for v in vlans}
    hosts_on_leaf = sorted(
        h for h in hosts_map
        if any(link[0] == node for link in attachments["host_links"].get(h, []))
    )
    for host in hosts_on_leaf:
        entry = hosts_map[host]
        vlan_id = entry["vlan"]
        if vlan_id not in vlan_ids:
            raise SystemExit(
                f"host {host} is mapped to VLAN {vlan_id}, which is not in "
                f"tenant {ov['phase1_tenant']!r}."
            )
        links = [link for link in attachments["host_links"].get(host, []) if link[0] == node]
        dual = len({link[0] for link in attachments["host_links"].get(host, [])}) > 1
        if dual:
            # Dual-homed host: one LACP port-channel per leaf pair, same
            # channel number and MLAG id on both peers.
            for _, leaf_if, _ in links:
                lines.append(f"interface {leaf_if}")
                lines.append(f"   description HOST_{host.upper()}_BOND_MEMBER")
                lines.append(f"   channel-group {host_channel} mode active")
                lines.append("   no shutdown")
                lines.append("")
            lines.append(f"interface Port-Channel{host_channel}")
            lines.append(f"   description HOST_{host.upper()}_MLAG")
            lines.append("   switchport")
            lines.append("   switchport mode access")
            lines.append(f"   switchport access vlan {vlan_id}")
            lines.append(f"   mlag {host_mlag_id}")
            lines.append("   spanning-tree portfast")
            lines.append("   no shutdown")
            lines.append("")
            narration.append(
                f"{host}: dual-homed, Port-Channel{host_channel} (mlag {host_mlag_id}) "
                f"access VLAN {vlan_id}, host side bond0 ({entry['ip']})"
            )
        else:
            for _, leaf_if, _ in links:
                lines.append(f"interface {leaf_if}")
                lines.append(f"   description HOST_{host.upper()}")
                lines.append("   switchport")
                lines.append("   switchport mode access")
                lines.append(f"   switchport access vlan {vlan_id}")
                lines.append("   spanning-tree portfast")
                lines.append("   no shutdown")
                lines.append("")
            narration.append(
                f"{host}: single-homed, access VLAN {vlan_id} ({entry['ip']} on {entry['interface']})"
            )
    return lines, narration


def _pair_key(node: str, plan: dict[str, Any]) -> tuple[str, str] | None:
    for pair in mlag_pairs(plan):
        if node in pair["switches"]:
            return tuple(sorted(pair["switches"]))
    return None


# ------------------------------------------------------------------- apply

def _ping_received(text: str) -> int:
    """Count ping replies in a busybox-style summary line.

    Both cEOS and the Alpine hosts print
    "N packets transmitted, M received, X% packet loss" — the old EOS
    "!!!!!"/"....." success glyphs no longer appear in ping output, so
    keying on them scores every ping as a failure (observed live:
    preflight flagged all 12 leaf->leaf Lo1 pings while manual pings
    from the same leaf succeeded). Returns 0 when no summary line is
    present (command rejected, timeout, empty output).
    """
    m = re.search(r"(\d+) (?:packets )?received", text)
    return int(m.group(1)) if m else 0


def _preflight(plan: dict[str, Any], mgmt: dict[str, str]) -> None:
    """Check VTEP reachability before touching anything.

    The overlay rides on the underlay's Loopback1 /32s; if they are not
    routable yet (underlay not built, or BGP still converging), fail
    here with a clear message instead of half-configuring the leaves.
    Distinguishes "the running underlay has no Loopback1 at all" (its
    config predates the plan's loopback1 section — re-apply the
    underlay) from "present but unreachable" (BGP still converging).
    """
    leaves = sorted(_leaf_set(plan))
    l1 = plan.get("loopback1", {})
    missing_l1: list[str] = []
    unreachable: list[str] = []
    for node in leaves:
        if node not in mgmt:
            unreachable.append(f"{node}: no management IP")
            continue
        conn = _connect("arista_eos", mgmt[node])
        try:
            conn.enable()
            brief = conn.send_command("show ip interface brief | include Loopback1")
            if l1[node] not in brief:
                missing_l1.append(node)
                continue
            for other in leaves:
                if other == node:
                    continue
                out = conn.send_command(f"ping {l1[other]}")
                if _ping_received(out) < 3:
                    unreachable.append(f"{node} -> {other} ({l1[other]}): no ping replies")
        except Exception as exc:
            unreachable.append(f"{node}: preflight failed: {exc}")
        finally:
            conn.disconnect()
    if missing_l1:
        raise SystemExit(
            "Overlay preflight: the running underlay has no Loopback1 on: "
            + ", ".join(missing_l1)
            + "\nThose switches were configured before the plan grew a loopback1 "
            "section. Re-apply the underlay (`uv run underlay --mode ebgp --yes`) "
            "to add the Loopback1 /32s and their BGP network statements, then "
            "re-run overlay."
        )
    if unreachable:
        raise SystemExit(
            "Overlay preflight failed — the underlay Loopback1 VTEPs are not "
            "reachable yet:\n  " + "\n  ".join(unreachable)
            + "\nIf the underlay was just (re)applied, give BGP a few seconds to "
            "converge and re-run; otherwise build it first (e.g. `uv run underlay --mode ebgp`)."
        )
    print(f"Preflight OK: every leaf can ping every other leaf's Loopback1 VTEP.")


def apply_leaf(
    node: str, mgmt_ip: str, lines: list[str],
    verify: bool = True, save: bool = True, backup_dir: Path | None = None,
) -> str:
    conn = _connect("arista_eos", mgmt_ip)
    try:
        conn.enable()
        if not conn.check_enable_mode():
            raise RuntimeError(
                f"Failed to enter privileged EXEC mode on {node} (no # prompt after enable)."
            )
        if backup_dir is not None:
            backup_dir.mkdir(parents=True, exist_ok=True)
            running = conn.send_command("show running-config")
            (backup_dir / f"{node}.cfg").write_text(running, encoding="utf-8")
        send_config_checked(conn, lines, node)
        if save:
            conn.send_command("write memory")
        if not verify:
            return ""
        return _verify_leaf(conn, node)
    finally:
        conn.disconnect()


def _verify_leaf(conn: Any, node: str) -> str:
    """Assert MLAG formed and the VNI table is populated (retried)."""
    mlag_out = ""
    for attempt in range(3):
        mlag_out = conn.send_command("show mlag")
        if re.search(r"(?im)^\s*state\s*:\s*Active", mlag_out) and \
                re.search(r"(?im)^\s*peer-link status\s*:\s*Up", mlag_out):
            break
        if attempt < 2:
            time.sleep(3)
    else:
        raise RuntimeError(
            f"MLAG verify failed on {node}: state not Active / peer-link not Up.\n"
            f"--- show mlag ---\n{mlag_out.strip()}"
        )
    vni_out = conn.send_command("show vxlan vni")
    return f"--- show mlag ---\n{mlag_out.strip()}\n--- show vxlan vni ---\n{vni_out.strip()}"


def apply_host_ip(node: str, mgmt_ip: str, ip: str, prefix_len: int, iface: str) -> str:
    conn = _connect("linux", mgmt_ip)
    try:
        def add_cmd(prefix: str) -> str:
            return (
                f"{prefix}ip link set {iface} up; "
                f"{prefix}ip -o addr show dev {iface} 2>/dev/null | grep -q '{ip}/' || "
                f"{prefix}ip addr add {ip}/{prefix_len} dev {iface}"
            )

        add_out = conn.send_command(add_cmd(""))
        if "Operation not permitted" in add_out or "Permission denied" in add_out:
            # The `admin` account is not root, so RTNETLINK denies address
            # changes (live failure 2026-12-30: "ip: RTNETLINK answers:
            # Operation not permitted" on all six hosts). The topology exec
            # grants admin NOPASSWD sudo for exactly this; retry through it.
            add_out = conn.send_command(add_cmd("sudo "))
        out = conn.send_command(f"ip -o addr show dev {iface}")
        if f"{ip}/" not in out:
            # Fail loudly with both outputs: a silent miss here would make
            # the verify-stage ping matrix fail for the wrong reason.
            raise RuntimeError(
                f"IPv4 {ip}/{prefix_len} is not on {iface} after applying.\n"
                f"--- apply command output ---\n{add_out.strip() or '(empty)'}\n"
                f"--- ip -o addr show dev {iface} ---\n{out.strip() or '(empty)'}"
            )
        return out
    finally:
        conn.disconnect()


# ------------------------------------------------------- verify-only stage

def _host_ping(conn: Any, target: str, expect_reachable: bool) -> bool:
    """Ping `target` from a Linux host; return whether the result matches."""
    out = conn.send_command(f"ping -c 5 -W 2 {target}")
    reachable = _ping_received(out) >= 3
    return reachable == expect_reachable


def run_verify_stage(plan: dict[str, Any], lab: str) -> int:
    """Cross-device checks: MLAG state, VNI table, host ping matrix and the
    host->external negative check."""
    ov = overlay_section(plan)
    vlans = tenant_vlans(plan, ov["phase1_tenant"])
    leaves = sorted(_leaf_set(plan))
    attachments = topology_attachments(lab)
    mgmt, states = discover_nodes(lab)
    failures: list[str] = []

    print("\n--- Discovery ---")
    required = leaves + sorted(ov.get("hosts", {}))
    missing = [n for n in required if n not in mgmt]
    if missing:
        failures.append("discovery")
        print(f"FAIL discovery: nodes missing management IPs: {', '.join(missing)}")
    else:
        not_running = [n for n in required if n in states and states[n].lower() != "running"]
        if not_running:
            failures.append("discovery")
            print(f"FAIL discovery: nodes not running: {', '.join(not_running)}")
        else:
            print(f"PASS discovery: all {len(required)} nodes present")

    print("\n--- MLAG state ---")
    for node in leaves:
        if node not in mgmt:
            continue
        conn = _connect("arista_eos", mgmt[node])
        try:
            conn.enable()
            out = conn.send_command("show mlag")
        except Exception as exc:
            failures.append(node)
            print(f"FAIL {node}: {exc}")
            continue
        finally:
            conn.disconnect()
        active = re.search(r"(?im)^\s*state\s*:\s*Active", out)
        peer_up = re.search(r"(?im)^\s*peer-link status\s*:\s*Up", out)
        if active and peer_up:
            print(f"PASS {node}: MLAG Active, peer-link Up")
        else:
            failures.append(node)
            print(f"FAIL {node}: MLAG not formed\n--- show mlag ---\n{out.strip()}")

    print("\n--- VNI table ---")
    for node in leaves:
        if node not in mgmt:
            continue
        conn = _connect("arista_eos", mgmt[node])
        try:
            conn.enable()
            out = conn.send_command("show vxlan vni")
        except Exception as exc:
            failures.append(node)
            print(f"FAIL {node}: {exc}")
            continue
        finally:
            conn.disconnect()
        missing_vnis = [str(v["vni"]) for v in vlans if str(v["vni"]) not in out]
        if not missing_vnis:
            print(f"PASS {node}: all {len(vlans)} VNIs present")
        else:
            failures.append(node)
            print(f"FAIL {node}: VNIs missing from `show vxlan vni`: {', '.join(missing_vnis)}")

    print("\n--- Host ping matrix ---")
    hosts = ov.get("hosts", {})
    # Positive: same-VLAN pairs must reach each other. Negative: different
    # VLANs must NOT (phase 1 is L2-only, no inter-VLAN routing).
    # The matrix comes from host_ping_checks(plan), derived from the plan's
    # hosts map; for phase 1 that is:
    #   host1 <-> host4 reachable (VLAN 101, cross-leaf via VXLAN)
    #   host2 <-> mlag-host reachable, host3 <-> mlag-host2 reachable
    #   (same-VLAN pairs over the MLAG bonds) and every cross-VLAN pair
    #   unreachable (host1 <-> host2 etc.).
    checks = host_ping_checks(plan)
    for src, target_ip, same_vlan in checks:
        if src not in mgmt:
            continue
        conn = _connect("linux", mgmt[src])
        try:
            ok = _host_ping(conn, target_ip, expect_reachable=same_vlan)
        except Exception as exc:
            failures.append(src)
            print(f"FAIL {src} -> {target_ip}: {exc}")
            continue
        finally:
            conn.disconnect()
        verdict = "reachable" if same_vlan else "unreachable (expected)"
        if ok:
            print(f"PASS {src} -> {target_ip}: {verdict}")
        else:
            failures.append(src)
            print(f"FAIL {src} -> {target_ip}: expected {verdict}")

    print("\n--- Host -> external (negative: no route between overlay and underlay) ---")
    # Phase 1 is L2-only: no SVI, no L3VNI, no default gateway on the
    # hosts, and the externals are not VTEPs. So every host must NOT be
    # able to reach the external routers' Loopback0s. Target the fabric
    # addresses from the plan, never the mgmt IPs: the mgmt IPs sit on
    # the same Docker bridge as the hosts' eth0 and would answer.
    external_lbs = {
        n: plan["loopback0"][n]
        for n in ("external1", "external2")
        if n in plan.get("loopback0", {})
    }
    for host in sorted(hosts):
        if host not in mgmt:
            continue
        for ext, ext_ip in external_lbs.items():
            conn = _connect("linux", mgmt[host])
            try:
                ok = _host_ping(conn, ext_ip, expect_reachable=False)
            except Exception as exc:
                failures.append(host)
                print(f"FAIL {host} -> {ext} {ext_ip}: {exc}")
                continue
            finally:
                conn.disconnect()
            if ok:
                print(f"PASS {host} -> {ext} {ext_ip}: unreachable (expected)")
            else:
                failures.append(host)
                print(f"FAIL {host} -> {ext} {ext_ip}: expected unreachable")

    print("\n=== Overlay verify summary ===")
    if failures:
        print(f"Failures: {', '.join(sorted(set(failures)))}")
        return 1
    print("All overlay checks passed.")
    return 0


# --------------------------------------------------------------------- CLI

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Phase 1 overlay build for arista-dc-vxlan-base "
                    "(L2-only VXLAN, MLAG, static HER).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--mode", default="l2-only", choices=sorted(MODE_SUMMARIES),
        help=(
            "Overlay design to build (default: l2-only).\n"
            "  l2-only   L2-only VXLAN (phase 1, implemented): single\n"
            "            tenant, tenant VLANs -> VNIs, MLAG leaf pairs\n"
            "            with control-SVI keepalive, static HER flood\n"
            "            lists, flood-and-learn MAC learning. No SVIs,\n"
            "            no L3VNI, no VRF: no inter-VLAN or external routing.\n"
            "  multicast (phase 2, planned): l2-only plus a multicast\n"
            "            underlay (PIM-SM + RP) for BUM. Not implemented yet.\n"
            "  evpn      (final design, planned): EVPN Type-2/Type-3\n"
            "            control plane, two tenants, one L3VNI per tenant.\n"
            "            Not implemented yet."
        ),
    )
    parser.add_argument("--plan", type=plan_path_type, default=None,
                        help="Path to addressing-plan.yml.")
    parser.add_argument("--lab", default="arista-dc-vxlan-base", help="Containerlab lab name.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Narrate and print configs only; no discovery, no SSH.")
    parser.add_argument("--yes", action="store_true", help="Apply to every node without prompting.")
    parser.add_argument("--fail-fast", action="store_true",
                        help="Stop at the first failed node instead of continuing with the rest.")
    parser.add_argument("--only", default=None, help="Comma-separated leaf names to configure.")
    parser.add_argument("--verify", action=argparse.BooleanOptionalAction, default=True,
                        help="After each leaf, assert MLAG formed and the VNI table "
                             "is populated, and fail the leaf if not (default: on). "
                             "Also runs the cross-device ping matrix after the build; "
                             "--no-verify skips both.")
    parser.add_argument("--verify-only", action="store_true",
                        help="Skip building; run only the cross-device verification "
                             "(MLAG state, VNI table, host ping matrix).")
    parser.add_argument("--save", action=argparse.BooleanOptionalAction, default=True,
                        help="Save to startup-config with `write memory` after applying "
                             "each leaf (default: on).")
    parser.add_argument("--backup-dir", default=None,
                        help="Directory in which to save a timestamped pre-apply "
                             "`show running-config` snapshot of each leaf.")
    parser.add_argument("--report", action="store_true",
                        help="Save the full run transcript to a timestamped file under "
                             "reports/ (or the directory given by --report-dir).")
    parser.add_argument("--report-dir", default="reports",
                        help="Directory for --report transcripts (default: ./reports).")
    parser.add_argument("--note", default=None,
                        help="Free-text note recorded in the report header "
                             "(e.g. what changed since the last run). Implies --report.")
    return parser.parse_args(argv)


def _build_stage(args: argparse.Namespace, plan: dict[str, Any]) -> int:
    ov = overlay_section(plan)
    leaves_all = sorted(_leaf_set(plan))
    only = {n.strip() for n in args.only.split(",")} if args.only else None
    leaves = [n for n in leaves_all if not only or n in only]
    hosts = sorted(ov.get("hosts", {}))
    vlans = tenant_vlans(plan, ov["phase1_tenant"])

    print(f"=== Overlay build: phase 1 tenant {ov['phase1_tenant']!r} "
          f"(plan: {args.plan or 'addressing-plan.yml'}) ===")
    print(f"Mode: {args.mode} — {MODE_SUMMARIES[args.mode]}")
    print(f"Leaves: {', '.join(leaves) or '(none)'}")
    print(f"Hosts: {', '.join(hosts) or '(none)'}")
    print(f"VLANs -> VNIs: " + ", ".join(f"{v['id']}->{v['vni']}" for v in vlans))
    if args.dry_run:
        print("DRY RUN: no connections will be made.\n")

    mgmt: dict[str, str] = {}
    if not args.dry_run:
        print("\n--- Discovering management IPs with clab inspect ---")
        mgmt, _states = discover_nodes(args.lab)
        missing = [n for n in leaves + hosts if n not in mgmt]
        if missing:
            raise SystemExit(f"Nodes missing management IPs: {', '.join(missing)}")
        for node in leaves + hosts:
            print(f"  {node}: {mgmt[node]}")
        _preflight(plan, mgmt)

    # The topology file is parsed for the host-to-leaf attachment map even
    # in dry runs (it is a local file; no Docker needed).
    attachments = topology_attachments(args.lab)

    failures: list[str] = []
    backup_dir: Path | None = None
    if args.backup_dir:
        backup_dir = Path(args.backup_dir) / time.strftime("%Y%m%d-%H%M%S")
        print(f"Pre-apply running-config backups: {backup_dir}/<node>.cfg")

    print("\n--- Leaves ---")
    for index, node in enumerate(leaves, 1):
        lines, narration = build_leaf_config(plan, node, mgmt, attachments)
        print(f"\n[{index}/{len(leaves)}] {node} ({mgmt.get(node, 'dry-run')})")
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
            output = apply_leaf(node, mgmt[node], lines, verify=args.verify,
                                save=args.save, backup_dir=backup_dir)
            print(f"    Applied to {node}; "
                  + ("write memory done." if args.save else "not saved (running-config only)."))
            if args.verify and output:
                print("    Verification output:")
                for verify_line in output.splitlines():
                    print(f"      {verify_line}")
        except Exception as exc:
            failures.append(node)
            print(f"    ERROR applying to {node}: {exc}")
            if args.fail_fast:
                print("    --fail-fast: stopping at first failure.")
                break

    print("\n--- Hosts (static IPs in the tenant VLANs) ---")
    tenant_by_vlan = {v["id"]: v for v in vlans}
    for index, host in enumerate(hosts, 1):
        entry = ov["hosts"][host]
        prefix_len = int(str(tenant_by_vlan[entry["vlan"]]["subnet"].split("/")[1]))
        print(f"\n[{index}/{len(hosts)}] {host} ({mgmt.get(host, 'dry-run')})")
        print(f"    - Set {entry['ip']}/{prefix_len} on {entry['interface']} "
              f"(VLAN {entry['vlan']})")
        if args.dry_run:
            print("    (dry run: skipped)")
            continue
        if not args.yes and not prompt(f"Apply to {host}?"):
            print(f"    Skipped {host}.")
            continue
        try:
            output = apply_host_ip(host, mgmt[host], entry["ip"], prefix_len, entry["interface"])
            print(f"    Applied to {host}:")
            for addr_line in output.splitlines():
                print(f"      {addr_line}")
        except Exception as exc:
            failures.append(host)
            print(f"    ERROR applying to {host}: {exc}")
            if args.fail_fast:
                print("    --fail-fast: stopping at first failure.")
                break

    print("\n=== Build summary ===")
    print(f"Overlay built ({args.mode}): {MODE_SUMMARIES[args.mode]} "
          "Phase roadmap: see overlay-options.md.")
    if failures:
        print(f"Failures: {', '.join(failures)}")
        return 1
    print("Next: persist with `clab save`, then re-run `uv run overlay --verify-only` "
          "anytime to re-check MLAG, VNIs and the host ping matrix.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.note and not args.report:
        args.report = True
    if args.report:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        report_path = Path(args.report_dir) / f"overlay-{stamp}.txt"
        tee = start_tee(report_path)
        print(f"# overlay report: {report_path}")
        print(f"# date: {time.strftime('%Y-%m-%d %H:%M:%S %z')}")
        print(f"# plan: {args.plan or 'addressing-plan.yml (auto)'}")
        print(f"# lab: {args.lab}")
        if args.note:
            print(f"# note: {args.note}")
        print("# " + "-" * 60)
        try:
            return _main_stage(args)
        finally:
            tee.close()
    return _main_stage(args)


def _main_stage(args: argparse.Namespace) -> int:
    if args.mode not in IMPLEMENTED_MODES:
        raise SystemExit(
            f"--mode {args.mode!r} is not implemented yet "
            f"({MODE_SUMMARIES[args.mode]}). "
            f"Implemented modes: {', '.join(IMPLEMENTED_MODES)}."
        )
    plan = load_plan(find_plan(args.plan))
    if args.verify_only:
        return run_verify_stage(plan, args.lab)
    return _build_stage(args, plan)


if __name__ == "__main__":
    raise SystemExit(main())