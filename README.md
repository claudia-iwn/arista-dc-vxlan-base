# Arista cEOS DC VXLAN Base, Containerlab (remote-deployable)

A bare-bones Arista data-center topology for containerlab that can be deployed straight from this GitHub repository, no clone, no build step, no custom images:

```bash
clab deploy -t https://github.com/claudia-iwn/arista-dc-vxlan-base
```

Containerlab clones this repo into the current directory and auto-finds the single `*.clab.yml` in the root (`arista-dc-vxlan-base.clab.yml`). Subsequent commands (`inspect`, `destroy`) must use the local clone path, not the URL.

## What this is (and is not)

**Base topology only.** The switches boot **unconfigured**, this repo contains no `startup-config` files, no underlay/VXLAN/EVPN/MLAG EOS configuration, and no fabric IP addressing for the hosts. It gives you the wiring so you can build and test a design on top of it. Management addresses are assigned dynamically by containerlab/Docker (see [Topology](#topology)). Persist switch configs with `clab save` after configuring them.

## Topology

16 nodes, 28 links, all data links at MTU 9214.

| Group | Nodes | SSH (published host port) | Notes |
|---|---|---|---|
| Spines | `spine1`, `spine2` | `23121`, `23122` |  |
| Leaves | `leaf1`–`leaf4` | `23131`–`23134` | MLAG pairs: 1+2, 3+4 |
| Border | `border1`, `border2` | `23135`, `23136` |  |
| External | `external1`, `external2` | `23151`, `23152` | cEOS as edge routers |
| Single-homed hosts | `host1`–`host4` | `24141`–`24144` | One per leaf, on leaf `eth1` |
| Dual-homed hosts | `mlag-host`, `mlag-host2` | `24149`, `24150` | One LACP `bond0` per leaf pair, on leaf `eth5` |

Management addressing: there is no `mgmt:` block and no active `mgmt-ipv4`, so containerlab's defaults apply (Docker bridge `clab`, `172.20.20.0/24`, gateway `172.20.20.1`), the file does not force a management network on hosts with a custom containerlab/Docker setup, and Docker assigns each node a management address dynamically from the shared `clab` network, so there is no fixed address to collide with another lab. Use `clab inspect` to see the assigned addresses. The topology file contains commented-out `mgmt-ipv4` lines as a pinned-address example only; uncomment the whole set together to pin addresses, and make sure they fit the management subnet containerlab actually uses.

Host behaviour: the topology `exec` brings up `eth1` (MTU 1500) on single-homed hosts, or builds the `802.3ad`/`bond0` LACP bond on the dual-homed hosts, then installs `openssh` + `shadow` via `apk`, creates the local `admin` account and starts `sshd` (see [Access and credentials](#access-and-credentials)). No fabric IPs, routes, LLDP or iperf are configured, see [Adding tools to a host](#adding-tools-to-a-host) for on-demand installs. Container names are `clab-arista-dc-vxlan-base-<node>`.

## Access and credentials

Lab defaults only, change them before connecting anything untrusted.

| Node type | User | Password | Connect (from the lab host) |
|---|---|---|---|
| cEOS switches (`spine*`, `leaf*`, `border*`, `external*`) | `admin` | `admin` | `ssh -p 23131 admin@localhost` (published host port) or `ssh admin@<mgmt IP>` from `clab inspect` |
| Alpine hosts (`host*`, `mlag-host*`) | `admin` | `admin` | `ssh -p 24141 admin@localhost` (published host port) or `ssh admin@<mgmt IP>` from `clab inspect` |

cEOS: containerlab creates the `admin` user with password `admin` when it deploys a cEOS node. The CLI opens at user privilege; `en` raises to privilege 15.

Alpine hosts: the topology `exec` does all of this inside the stock `alpine:latest` container on every deploy, `apk add openssh shadow`, `adduser` for `admin`, `chpasswd` to set the password, host-key generation, and `sshd` started in the background. No custom image, no bind mount. The hosts therefore need outbound internet access on first deploy for the `apk` install; without it, SSH will not come up and `docker exec` (as root) is the fallback. Root SSH login is disabled (`PermitRootLogin no`).

## Topology diagram

See [`topology.md`](topology.md) for a Mermaid diagram of all 16 nodes and 28 links, with published SSH ports and interface pairs on every link. [`topology-phase1.jpg`](topology-phase1.jpg) shows the phase 1 overlay as drawn: underlay `/31` subnets on every link, Loopback0/Loopback1 addresses, VLAN→VNI mapping, MLAG peer links and the host subnets. Management IPs are assigned dynamically, get them from `clab inspect` after deploy.

## Minimum needed, versions and prerequisites

Before deploying you need exactly three things on the host: **Docker**, **containerlab**, and a locally loaded **`ceos:latest`** image. The `alpine:latest` host image is the only thing pulled automatically. Nothing else is required to deploy the base topology.

| Requirement | Version / form | Notes |
|---|---|---|
| Docker (daemon running) | Any recent Docker Engine | Containerlab runs on Docker. Install Docker Engine via the [containerlab install guide's quick setup](https://containerlab.dev/install/) or [Docker's install docs](https://docs.docker.com/engine/install/). Verify with `docker version` / `docker ps`. |
| containerlab (`clab`) | ≥ 0.48.2 for Git-URL deploy; example used **0.70.2** | Install from the [containerlab install guide](https://containerlab.dev/install/) (its quick setup also installs Docker). Remote deploy via `-t <repo URL>` was added in 0.48.2. Newer versions reconcile in place on re-deploy. |
| `ceos:latest` | `:latest` tag | **Must already be loaded locally**, cEOS-lab is not pullable from a public registry. Download the archive from Arista's website (free account required, sign up with a **business email address**, not Gmail/Yahoo), then verify, import and tag it as `ceos:latest` following [`Arista-cEOS-Docker-Import-How-To.md`](Arista-cEOS-Docker-Import-How-To.md). Check with `docker image ls \| grep -i ceos`. |
| `alpine:latest` | `:latest` tag | Pulled automatically by Docker on first deploy. No build, no key bind, no custom image. Hosts need outbound internet on first deploy: `exec` runs `apk add openssh shadow` to provide SSH login. |

Intentionally **not** used, unlike the earlier draft of this lab:

- No pinned `ceos:4.37.1F`, `:latest` is what most lab hosts already have loaded.
- No custom `netlab-host:*` image, no `Dockerfile`, no SSH public-key bind mount (the old absolute `/home/<user>/...` bind broke remote deploys on any other host).
- No `startup-config` files, no per-kind image overrides, each node names its own `kind`/`image`, and management addresses are assigned dynamically (no `mgmt-ipv4` pins).

`:latest` trades reproducibility for ubiquity: two deploys a month apart may pull different Alpine/cEOS builds. Pin `image:` to a digest/tag if you need bit-for-bit repeatability.

## Deploy

### From the repository URL (the point of this repo)

Recommended layout: keep remote-deployed labs under one parent folder (`github-remote`), separate from hand-written local labs. Containerlab clones each repo into a subfolder of its current directory, so deploy from the parent and the clone lands in `github-remote/arista-dc-vxlan-base/`:

```bash
mkdir -p ~/containerlab/github-remote
cd ~/containerlab/github-remote
clab deploy -t https://github.com/claudia-iwn/arista-dc-vxlan-base
```

This clones the repo (shallow, `--depth 1`) into `./arista-dc-vxlan-base/` and deploys the single `*.clab.yml` found in its root. Re-running the same command fetches the latest `main` instead of re-cloning. The result:

```
~/containerlab/github-remote/
└── arista-dc-vxlan-base/          # repo clone (containerlab creates this)
    ├── arista-dc-vxlan-base.clab.yml
    ├── README.md
    ├── topology.md
    └── clab-arista-dc-vxlan-base/ # lab state: TLS certs, saved configs
```

The `clab-arista-dc-vxlan-base/` state directory is created inside the clone, next to the topology file (its name follows `clab-<lab name>`, not the repo). One `github-remote/<repo>` folder per remote lab keeps URL deploys tidy and makes it obvious where each lab's topology and saved configs live.

### From a local clone

```bash
mkdir -p ~/containerlab/github-remote
cd ~/containerlab/github-remote
git clone https://github.com/claudia-iwn/arista-dc-vxlan-base.git
cd arista-dc-vxlan-base
clab deploy
```

## Operate

Work inside the cloned directory (or pass `-t` with the local file path) for short commands, a bare `clab deploy`/`destroy` run from the parent directory fails with "no topology files found", exactly as with the `clab-via-remote` lab.

`inspect` is the exception: a bare `clab inspect` only works when the current directory contains a `*.clab.yml` (it fails with "No topology files matching the pattern *.clab.yml or *.clab.yaml found." from anywhere else). To inspect this lab from anywhere, select it by name or list all labs instead:

```bash
clab inspect --name arista-dc-vxlan-base   # this lab, from anywhere
clab inspect --all                          # every lab on the host
```

```bash
cd ~/containerlab/github-remote/arista-dc-vxlan-base
clab inspect                                # also works from the clone root
clab destroy -y                             # this lab only
clab destroy -a -y                          # all labs (does not remove lab directories)
clab deploy -t https://github.com/claudia-iwn/arista-dc-vxlan-base --reconfigure
                                            # clean redeploy from the remote (wipes saved configs)
```

To configure and keep switch state: configure via the EOS CLI (SSH via the published host port, or the mgmt IP from `clab inspect`, or `docker exec -it clab-arista-dc-vxlan-base-leaf1 Cli`), then `clab save` before redeploying.

### Stale SSH host keys after a redeploy

Every redeploy regenerates container host keys, so SSH to a mgmt IP fails with "REMOTE HOST IDENTIFICATION HAS CHANGED". `scripts/clean-known-hosts.py` removes the stale entries; run it with `uv run` like the other scripts in this repo (stdlib only, so no extra dependencies are needed). With no arguments it takes the mgmt IPs of the running lab from `clab inspect`; a range, subnet, or explicit IP list also works:

```bash
uv run python scripts/clean-known-hosts.py                       # running lab, ask first
uv run python scripts/clean-known-hosts.py --subnet 172.20.20.0/24 --dry-run
uv run python scripts/clean-known-hosts.py --range 172.20.20.9 172.20.20.20 --yes
```

Removal uses `ssh-keygen -R`, so hashed entries and multi-host lines are handled, and a `<known_hosts>.old` backup is left next to the file.

## Adding tools to a host

Hosts are stock `alpine:latest` with `sleep infinity`, plus `openssh` and `shadow` already installed by the topology `exec` (SSH login as `admin`/`admin`, see [Access and credentials](#access-and-credentials)). Install anything else on demand inside a running container, changes do not survive redeploy, which is fine for a base lab:

```bash
docker exec -it clab-arista-dc-vxlan-base-host1 sh
# inside the host:
apk add --no-cache iproute2 iperf3 tcpdump lldpd   # as needed
ip -br addr; ip route
# LLDP on the data interface only (not eth0/management):
lldpd -I eth1
```

Fabric IP addresses/routes, VLANs and gateways are your design to add, the topology deliberately leaves `eth1`/`bond0` unaddressed.

## Design and build

The base topology boots unconfigured. The design docs and build script in this repo build the underlay and overlay on top of it.

**Clone the repo first if you want to build or verify the underlay.** Deploying from the URL is enough for the bare topology, but the build and verification work needs the scripts and docs in a local working copy. Clone into `github-remote/arista-dc-vxlan-base/` (see [Deploy, from a local clone](#from-a-local-clone)), then run `uv sync` from the clone root. The build script lives in `src/arista_dc_lab_vxlan_base_topology/underlay.py`, exposed as the `underlay` command by `pyproject.toml`, and reads `addressing-plan.yml` from the repo root. Post-build validation for OSPF and eBGP `/31` is built in `validate.py`, exposed as the `validate` command. If the lab was built with the other protocol, `validate` stops early with a wrong-mode message instead of failing every adjacency check. Validation for eBGP unnumbered is still planned. Break/fix practice is built in `breakfix.py`, exposed as the `breakfix` command: it applies one controlled fault at a time to a lab that passes `validate`, confirms the symptom, and waits while you diagnose and fix it. The phase 1 overlay (single tenant, L2-only VXLAN, static HER flood list, MLAG) is built by `overlay.py`, exposed as the `overlay` command: it reads the overlay section of `addressing-plan.yml` plus the host-to-leaf attachment map from the topology file, configures the four leaves, sets the host IPs, and verifies MLAG state, the VNI table and a host ping matrix (including the negative cross-VLAN check).

- [`addressing-plan.yml`](addressing-plan.yml): source of truth for every loopback, link, ASN, tenant, VLAN and VNI.
- [`addressing-and-numbering-plan.md`](addressing-and-numbering-plan.md): how the numbering reads at a glance.
- [`underlay-options.md`](underlay-options.md): three underlay variants, each with a Mermaid diagram. Option A is OSPF area 0 on `/31` links (`--mode ospf`). Option B is unnumbered eBGP over IPv6 link-locals (`--mode ebgp-unnumbered`). Option C is eBGP over `/31` links (`--mode ebgp`).
- [`overlay-options.md`](overlay-options.md): overlay design. The top of the file records phase 1 (single tenant, L2-only VXLAN, static HER flood list, MLAG); the recommended end-state design below it is VXLAN/EVPN with two tenants, three VLANs each, one L3VNI per tenant.

Build the underlay from the repo root after `uv sync`:

```bash
uv run underlay --mode ospf --dry-run    # narrate and print config, change nothing
uv run underlay --mode ospf              # guided: confirm, apply, verify per device
uv run underlay --mode ebgp --yes        # apply everything, no prompts
uv run underlay --mode ebgp-unnumbered --yes  # unnumbered eBGP, apply everything
uv run validate --mode ospf              # post-build checks for a built OSPF underlay
uv run validate --mode ebgp              # post-build checks for a built eBGP /31 underlay
uv run validate --mode ebgp-unnumbered   # post-build checks for a built unnumbered eBGP underlay
uv run breakfix --mode ospf --list       # break/fix scenarios for a passing OSPF lab
uv run breakfix --mode ospf              # pick a fault, diagnose and fix it, then re-verify
uv run overlay --dry-run                 # narrate the phase 1 overlay configs, change nothing
uv run overlay --yes                     # apply the overlay to the four leaves + host IPs, verify
```

The script discovers management IPs with `clab inspect` at run time. Hosts are not configured. Their Loopback0 addresses `.33` to `.38` stay reserved for possible future VXLAN host-to-host use. Use `--configure-hosts` to set them on `lo` anyway. Switches are saved with `write memory` by default, use `--no-save` for running-config only. `write memory` persists inside the container, run `clab save` afterwards to export the configs for a redeploy.

## Repository layout

```
.
├── README.md
├── topology.md                     # Mermaid diagram with SSH ports and interfaces
├── topology-phase1.jpg              # phase 1 overlay diagram (underlay /31s, VTEPs, VLANs, MLAG)
├── addressing-plan.yml             # numbering source of truth
├── addressing-and-numbering-plan.md
├── underlay-options.md
├── overlay-options.md
├── src/arista_dc_lab_vxlan_base_topology/underlay.py  # guided underlay build script
├── src/arista_dc_lab_vxlan_base_topology/overlay.py   # phase 1 L2-only VXLAN overlay build+verify
├── src/arista_dc_lab_vxlan_base_topology/validate.py  # post-build OSPF and eBGP /31 validation
├── src/arista_dc_lab_vxlan_base_topology/breakfix.py  # guided break/fix troubleshooting practice
├── scripts/build-topology-diagram.js # rebuildable source for topology-phase1.jpg
├── scripts/clean-known-hosts.py    # drop stale SSH host keys after a redeploy
├── tests/test_parsers.py           # parser regression tests pinned to real EOS output
├── pyproject.toml                  # uv project, netmiko + pyyaml
├── Arista-cEOS-Docker-Import-How-To.md  # how to download, verify, import and tag ceos:latest
├── .gitignore
└── arista-dc-vxlan-base.clab.yml   # the only topology file (root = remote auto-find)
```

`.gitignore` excludes the generated `clab-arista-dc-vxlan-base/` lab directory and Python build artifacts. Keep exactly one `*.clab.yml` at the root so repo-URL deploy auto-find works; put extra experiments in subdirectories and deploy them by explicit file URL/path.

## Status

The base topology deploys from the repository URL. The underlay build script passes dry-run checks for all three modes. A live OSPF apply was verified (`external2` `FULL` to both borders); the OSPF validation script is built and mock-tested, with a full-fabric validation run pending. The eBGP `/31` underlay (`underlay --mode ebgp`) is live-validated end to end: `validate --mode ebgp` passes every check. Validation for eBGP unnumbered is still planned. Overlay phase 1 (single tenant, VLANs 101–103, L2-only VXLAN, static HER flood list, MLAG) is designed in [overlay-options.md](overlay-options.md) and built by `overlay.py`: dry-run renders correct per-leaf configs and the 15 parser regression tests pass, but the live apply on the VPS is still pending — run `uv run overlay --yes` there after pulling this commit, then confirm the verify stage reports MLAG Active, all three VNIs per leaf, and the full host ping matrix.
