"""Shared helpers for the arista-dc-vxlan-base lab tooling.

One place for the pieces every entry point needs, so underlay.py,
validate.py, breakfix.py and overlay.py stay in step:

  * plan loading and the plan views (find_plan, load_plan,
    switch_nodes, host_nodes, neighbours_by_node)
  * discovery via `clab inspect` (discover_mgmt_ips / discover_nodes)
  * SSH connections (_connect) and the checked config push
    (send_config_checked)
  * the interactive prompt, the interface-name alias helper, and the
    per-mode summary text (MODE_SUMMARIES)

Keep this module stdlib-only at import time; netmiko and pyyaml are
imported lazily inside the functions that need them, so importing
common never fails on a missing dependency until it is used.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, TextIO

SWITCH_USERNAME = "admin"
SWITCH_PASSWORD = "admin"
HOST_USERNAME = "admin"
HOST_PASSWORD = "admin"

# One summary per underlay mode, shared by the build (underlay.py) and
# the validation run (validate.py) so the two can never disagree.
# Describes what the build sets up and what a passing validation proves.
MODE_SUMMARIES: dict[str, str] = {
    "ospf": (
        "OSPF area 0.0.0.0 runs on every /31 point-to-point link between "
        "spines, leaves, borders, and externals, with Loopback0 as router-id "
        "and loopbacks advertised passively, plus maximum-paths 2 for ECMP "
        "across both spines and IP MTU 9214 on every link. Validation "
        "proves: every adjacency FULL, every loopback reachable from every "
        "switch, ECMP across both spines, and identical OSPF databases. "
        "The fabric is transport only — no VXLAN, EVPN, MLAG, or tenant "
        "addressing yet. From here you can add static HER for BUM without a "
        "control plane, HER with EVPN for ARP suppression and learned MACs, "
        "or VXLAN for one tenant, multiple tenants, or no tenant separation, "
        "where a no-tenant build drops tenant boundaries and per-tenant "
        "L3VNIs, putting all VLANs in one shared routing domain with one "
        "shared L3VNI and one common route target, so any VLAN can route to "
        "any other and there is no tenant isolation."
    ),
    "ebgp": (
        "eBGP runs on every /31 point-to-point link with a unique ASN per "
        "switch, Loopback0 and Loopback1 advertised as /32 networks plus "
        "each /31 link subnet, maximum-paths 2 for ECMP across both spines, "
        "and IP MTU 9214 on every link. Validation proves: every neighbour "
        "Established at the expected remote AS, every loopback reachable "
        "from every switch, ECMP across both spines, and the switch's own "
        "loopback /32s and /31 link subnets in the BGP table. The fabric is "
        "transport only — no VXLAN, EVPN, MLAG, or tenant addressing yet. "
        "From here you can add static HER for BUM without a control plane, "
        "HER with EVPN for ARP suppression and learned MACs, or VXLAN for "
        "one tenant, multiple tenants, or no tenant separation, where a "
        "no-tenant build drops tenant boundaries and per-tenant L3VNIs, "
        "putting all VLANs in one shared routing domain with one shared "
        "L3VNI and one common route target, so any VLAN can route to any "
        "other and there is no tenant isolation."
    ),
    "ebgp-unnumbered": (
        "eBGP runs over IPv6 link-locals on every link interface through "
        "the UNDERLAY peer group, with no IPv4 address on any link "
        "interface, Loopback0 and Loopback1 advertised as /32 networks, "
        "and IP MTU 9214 on every link. Validation proves: every interface "
        "neighbour Established at the expected remote AS, no IPv4 on any "
        "link interface, every loopback reachable from every switch, ECMP "
        "across both spines, and the switch's own loopback /32s in the BGP "
        "table. The fabric is transport only — no VXLAN, EVPN, MLAG, or "
        "tenant addressing yet. From here you can add static HER for BUM "
        "without a control plane, HER with EVPN for ARP suppression and "
        "learned MACs, or VXLAN for one tenant, multiple tenants, or no "
        "tenant separation, where a no-tenant build drops tenant VRFs and "
        "per-tenant L3VNIs, putting all VLANs in one shared routing domain "
        "with one shared L3VNI and one common route target, so any VLAN "
        "can route to any other and there is no tenant isolation."
    ),
}


# ---------------------------------------------------------------- plan

def plan_path_type(value: str) -> Path:
    """argparse ``type=`` for --plan: reject a missing file with an
    argparse error (standard `usage: ... error:` formatting, exit 2)
    instead of letting load_plan raise FileNotFoundError later."""
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"plan file not found: {value}")
    return path


def find_plan(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise SystemExit(f"--plan file not found: {explicit}")
        return path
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
    try:
        with path.open() as fh:
            plan = yaml.safe_load(fh)
    except OSError as exc:
        raise SystemExit(f"cannot read plan {path}: {exc}") from None
    except yaml.YAMLError as exc:
        raise SystemExit(f"plan {path} is not valid YAML: {exc}") from None
    if not isinstance(plan, dict):
        raise SystemExit(f"plan {path} is empty or not a mapping")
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


def discover_nodes(lab: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ({node: mgmt IPv4}, {node: state}) via `clab inspect`.

    Falls back to `--all` like the older discovery helpers. The state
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


def discover_mgmt_ips(lab: str) -> dict[str, str]:
    """Return {node: mgmt IPv4} via `clab inspect`, falling back to --all."""
    return discover_nodes(lab)[0]


# ------------------------------------------------------------- connection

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


def send_config_checked(conn: Any, lines: list[str], node: str) -> str:
    """Push config lines, raising on the first EOS rejection.

    Netmiko's default send_config_set has no error pattern, so rejected
    lines pass silently and leave a half-applied device looking like a
    success. `error_pattern` makes send_config_set raise on the first
    rejected line; the output is scanned afterwards as well, because a
    rejection can also arrive between prompts.
    """
    try:
        output = conn.send_config_set(
            lines, error_pattern=r"(?m)^%|Invalid input|Incomplete command"
        )
    except Exception as exc:
        raise RuntimeError(f"EOS rejected config on {node}: {exc}") from exc
    bad = [
        line.strip()
        for line in output.splitlines()
        if line.strip().startswith("%")
        or "Invalid input" in line
        or "Incomplete command" in line
    ]
    if bad:
        raise RuntimeError(f"EOS rejected config on {node}: {'; '.join(bad)}")
    return output


def _iface_alias(name: str) -> str:
    lower = name.lower()
    if lower.startswith("ethernet"):
        return f"et{lower[8:]}"
    if lower.startswith("loopback"):
        return f"lo{lower[8:]}"
    return lower


def prompt(question: str, default: bool = True) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{question} {suffix} ").strip().lower()
    except EOFError:
        return default
    if not answer:
        return default
    return answer in ("y", "yes")


class Tee:
    """Mirror writes to the real stdout and a log file.

    After close() the tee detaches: sys.stdout is restored to the real
    stream and any further write/flush goes to the real stream only.
    A closed Tee never raises on the closed log file, so interpreter
    shutdown (or a stray write) cannot produce a traceback.
    """

    def __init__(self, stream: TextIO, path: Path):
        self._stream = stream
        self._file: TextIO | None = path.open("a", encoding="utf-8")

    def write(self, data: str) -> int:
        self._stream.write(data)
        if self._file is not None:
            try:
                self._file.write(data)
            except ValueError:
                pass  # file closed underneath us; real stream still got it
        return len(data)

    def flush(self) -> None:
        self._stream.flush()
        if self._file is not None:
            try:
                self._file.flush()
            except ValueError:
                pass  # file already closed (interpreter shutdown flush)

    def close(self) -> None:
        # Restore the real stdout before closing, so a later flush at
        # interpreter shutdown does not hit the closed file.
        if sys.stdout is self:
            sys.stdout = self._stream  # type: ignore[assignment]
        try:
            if self._file is not None:
                self._file.flush()
        finally:
            if self._file is not None:
                self._file.close()
                self._file = None


def start_tee(path: Path) -> Tee:
    """Replace sys.stdout with a Tee writing to `path` (created)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tee = Tee(sys.stdout, path)
    sys.stdout = tee  # type: ignore[assignment]
    return tee