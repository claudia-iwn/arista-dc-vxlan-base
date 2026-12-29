#!/usr/bin/env python3
"""Remove stale SSH host keys from known_hosts for lab addresses.

Every redeploy regenerates container host keys, so the same mgmt IP
on the clab bridge comes back with a fresh key and strict host key
checking fails with "REMOTE HOST IDENTIFICATION HAS CHANGED".

The address set comes from one of (first given wins, default is the
lab):

    --lab NAME      mgmt IPv4 addresses of a running lab via
                    `clab inspect` (default: arista-dc-vxlan-base)
    --subnet CIDR   every address in the network, e.g. 172.20.20.0/24
    --range A B     every address from A to B inclusive
    --ips a,b,c     explicit comma-separated IPv4 addresses

The script reports which entries exist, asks for confirmation, then
removes them with `ssh-keygen -R` (which also handles hashed entries
and multi-host lines). `ssh-keygen` leaves a `<known_hosts>.old`
backup next to the file.

Usage (from the repo root, via uv like the other scripts here;
stdlib only, so no extra dependencies are needed):

    uv run python scripts/clean-known-hosts.py                  # running lab
    uv run python scripts/clean-known-hosts.py --lab my-lab
    uv run python scripts/clean-known-hosts.py --subnet 172.20.20.0/24
    uv run python scripts/clean-known-hosts.py --range 172.20.20.9 172.20.20.20
    uv run python scripts/clean-known-hosts.py --ips 172.20.20.9,172.20.20.10
    uv run python scripts/clean-known-hosts.py --dry-run        # report only
    uv run python scripts/clean-known-hosts.py --yes            # skip prompt
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_LAB = "arista-dc-vxlan-base"
MAX_ADDRESSES = 4096


# ------------------------------------------------------------ address sets

def _parse_ip(text: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address(text)
    except ValueError:
        raise SystemExit(f"Not an IPv4 address: {text!r}")


def expand_ips(text: str) -> list[ipaddress.IPv4Address]:
    addresses = [_parse_ip(part.strip()) for part in text.split(",") if part.strip()]
    if not addresses:
        raise SystemExit("--ips given but no addresses parsed.")
    return addresses


def expand_range(start: str, end: str) -> list[ipaddress.IPv4Address]:
    first, last = _parse_ip(start), _parse_ip(end)
    if int(first) > int(last):
        raise SystemExit(f"--range start {start} is after end {end}.")
    if int(last) - int(first) + 1 > MAX_ADDRESSES:
        raise SystemExit(
            f"--range spans more than {MAX_ADDRESSES} addresses; narrow it down."
        )
    return [ipaddress.IPv4Address(n) for n in range(int(first), int(last) + 1)]


def expand_subnet(cidr: str) -> list[ipaddress.IPv4Address]:
    try:
        network = ipaddress.IPv4Network(cidr, strict=False)
    except ValueError:
        raise SystemExit(f"Not a valid IPv4 CIDR: {cidr!r}")
    if network.num_addresses > MAX_ADDRESSES:
        raise SystemExit(
            f"--subnet {cidr} spans more than {MAX_ADDRESSES} addresses; "
            "narrow it down or use --range."
        )
    return list(network)


def _flatten_inspect(data: Any) -> list[dict[str, Any]]:
    """Normalise `clab inspect --format json` output to a flat entry list.

    Current containerlab returns a lab-grouped dict
    ({"<lab>": [...]}); older output is a bare list; a top-level
    `containers` key is also accepted.
    """
    if isinstance(data, dict) and isinstance(data.get("containers"), list):
        return data["containers"]
    if isinstance(data, dict):
        return [entry for group in data.values() if isinstance(group, list) for entry in group]
    if isinstance(data, list):
        return data
    return []


def lab_ips(lab: str) -> list[ipaddress.IPv4Address]:
    """Mgmt IPv4 addresses of a running lab, via `clab inspect`."""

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
    addresses: list[ipaddress.IPv4Address] = []
    for entry in entries:
        container = entry.get("name", "")
        address = entry.get("ipv4_address", "")
        if not container.startswith(prefix) or not address:
            continue
        try:
            addresses.append(_parse_ip(address.split("/")[0]))
        except SystemExit:
            raise
        except ValueError:
            continue
    if not addresses:
        raise SystemExit(f"No management IPs found for lab {lab!r} via clab inspect.")
    return addresses


# ------------------------------------------------------------- known_hosts

def _ssh_keygen(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["ssh-keygen", *args], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        raise SystemExit("`ssh-keygen` not found on PATH.")


def find_entries(
    addresses: list[ipaddress.IPv4Address], known_hosts: Path
) -> list[ipaddress.IPv4Address]:
    """Addresses that currently have an entry in known_hosts."""
    found = []
    for address in addresses:
        if _ssh_keygen(["-F", str(address), "-f", str(known_hosts)]).returncode == 0:
            found.append(address)
    return found


def remove_entries(
    addresses: list[ipaddress.IPv4Address], known_hosts: Path
) -> tuple[list[str], list[str]]:
    """Remove entries with `ssh-keygen -R`; return (removed, failed)."""
    removed: list[str] = []
    failed: list[str] = []
    for address in addresses:
        proc = _ssh_keygen(["-R", str(address), "-f", str(known_hosts)])
        if proc.returncode == 0:
            removed.append(str(address))
        else:
            failed.append(str(address))
            print(f"  FAILED {address}: {(proc.stderr or proc.stdout).strip()}")
    return removed, failed


# --------------------------------------------------------------------- main

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove stale SSH host keys from known_hosts for lab addresses."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--lab", metavar="NAME",
                        help="Running lab to take mgmt IPs from "
                             f"(default when no source is given: {DEFAULT_LAB}).")
    source.add_argument("--subnet", metavar="CIDR",
                        help="Every address in the network, e.g. 172.20.20.0/24.")
    source.add_argument("--range", nargs=2, metavar=("START", "END"),
                        help="Every address from START to END inclusive.")
    source.add_argument("--ips", metavar="a,b,c",
                        help="Comma-separated IPv4 addresses.")
    parser.add_argument("--known-hosts", default=str(Path.home() / ".ssh" / "known_hosts"),
                        help="Path to known_hosts (default: ~/.ssh/known_hosts).")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be removed, change nothing.")
    parser.add_argument("--yes", action="store_true",
                        help="Remove without asking for confirmation.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.lab:
        addresses = lab_ips(args.lab)
        source_desc = f"lab {args.lab!r}"
    elif args.subnet:
        addresses = expand_subnet(args.subnet)
        source_desc = f"subnet {args.subnet}"
    elif args.range:
        addresses = expand_range(*args.range)
        source_desc = f"range {args.range[0]}-{args.range[1]}"
    elif args.ips:
        addresses = expand_ips(args.ips)
        source_desc = "--ips"
    else:
        addresses = lab_ips(DEFAULT_LAB)
        source_desc = f"lab {DEFAULT_LAB!r} (default)"

    # De-duplicate, keep numeric order.
    addresses = sorted(set(addresses), key=int)

    known_hosts = Path(args.known_hosts).expanduser()
    if not known_hosts.is_file():
        print(f"No known_hosts file at {known_hosts}; nothing to clean.")
        return 0

    print(f"Scanning {known_hosts} for {len(addresses)} address(es) from {source_desc} ...")
    found = find_entries(addresses, known_hosts)
    if not found:
        print("No entries found; known_hosts is already clean for these addresses.")
        return 0

    print(f"Found host key entries for {len(found)} address(es):")
    for address in found:
        print(f"  {address}")

    if args.dry_run:
        print("Dry run: nothing removed.")
        return 0
    if not args.yes:
        try:
            answer = input(f"Remove these {len(found)} entr{'y' if len(found) == 1 else 'ies'}? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("Aborted; nothing removed.")
            return 0

    removed, failed = remove_entries(found, known_hosts)
    print(f"Removed {len(removed)} entr{'y' if len(removed) == 1 else 'ies'}"
          + (f"; {len(failed)} failed." if failed else "."))
    if failed:
        print(f"ssh-keygen left a backup at {known_hosts}.old.")
        return 1
    print(f"ssh-keygen left a backup at {known_hosts}.old.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
