# Arista cEOS DC VXLAN Base — Containerlab (remote-deployable)

A bare-bones Arista data-center topology for containerlab that can be
deployed straight from this GitHub repository — no clone, no build step,
no custom images:

```bash
clab deploy -t https://github.com/claudia-iwn/clab-arista-dc-vxlan-base
```

Containerlab clones this repo into the current directory and auto-finds
the single `*.clab.yml` in the root (`arista-dc-vxlan-base.clab.yml`).
Subsequent commands (`inspect`, `destroy`) must use the local clone path,
not the URL.

## What this is (and is not)

**Base topology only.** The switches boot **unconfigured** — this repo
contains no `startup-config` files, no underlay/VXLAN/EVPN/MLAG EOS
configuration, and no fabric IP addressing for the hosts. It gives you
the wiring and the management addressing so you can build and test a
design on top of it. Persist switch configs with `clab save` after
configuring them.

## Topology

16 nodes, 28 links, all data links at MTU 9214.

| Group | Nodes | Management IPv4 (172.20.20.0/24) | Notes |
|---|---|---|---|
| Spines | `spine1`, `spine2` | `.121`, `.122` | SSH published as `23121`, `23122` |
| Leaves | `leaf1`–`leaf4` | `.131`–`.134` | SSH `23131`–`23134`; MLAG pairs: 1+2, 3+4 |
| Border | `border1`, `border2` | `.135`, `.136` | SSH `23135`, `23136` |
| External | `external1`, `external2` | `.151`, `.152` | SSH `23151`, `23152` (cEOS as edge routers) |
| Single-homed hosts | `host1`–`host4` | `.141`–`.144` | One per leaf, on leaf `eth1` |
| Dual-homed hosts | `mlag-host`, `mlag-host2` | `.149`, `.150` | One LACP `bond0` per leaf pair, on leaf `eth5` |

Management network: Docker bridge `clab`, `172.20.20.0/24`
(`mgmt:` block in the topology file). All management IPs are static.

Host behaviour is deliberately minimal: the topology `exec` only brings
up `eth1` (MTU 1500) on single-homed hosts, or builds the
`802.3ad`/`bond0` LACP bond on the dual-homed hosts. No fabric IPs,
routes, SSH, LLDP or iperf are configured — see
[Adding tools to a host](#adding-tools-to-a-host) for on-demand installs.
Container names are `clab-arista-dc-vxlan-base-<node>`.

## Topology diagram

See [`topology.md`](topology.md) for a Mermaid diagram of all 16 nodes
and 28 links, with management IPs and interface pairs on every link.

## Minimum needed — versions and prerequisites

This is the complete list. Nothing else is required to deploy the base
topology.

| Requirement | Version / form | Notes |
|---|---|---|
| containerlab (`clab`) | ≥ 0.48.2 for Git-URL deploy; example used **0.70.2** | Remote deploy via `-t <repo URL>` was added in 0.48.2. Newer versions reconcile in place on re-deploy. |
| Docker (daemon running) | Any recent Docker Engine | Containerlab runs on Docker. Verify with `docker version` / `docker ps`. |
| `ceos:latest` | `:latest` tag | **Must already be loaded locally** — cEOS-lab is a licensed Arista image, not pullable from a public registry. Check with `docker image ls \| grep -i ceos`; load it from your Arista tarball if absent. |
| `alpine:latest` | `:latest` tag | Pulled automatically by Docker on first deploy. No build, no key bind, no custom image. |

Intentionally **not** used, unlike the earlier draft of this lab:

- No pinned `ceos:4.37.1F` — `:latest` is what most lab hosts already have loaded.
- No custom `netlab-host:*` image, no `Dockerfile`, no SSH public-key
  bind mount (the old absolute `/home/<user>/...` bind broke remote
  deploys on any other host).
- No `startup-config` files, no per-kind image overrides — each node
  names its own `kind`/`image`/`mgmt-ipv4`.

`:latest` trades reproducibility for ubiquity: two deploys a month apart
may pull different Alpine/cEOS builds. Pin `image:` to a digest/tag if
you need bit-for-bit repeatability.

## Deploy

### From the repository URL (the point of this repo)

```bash
mkdir -p ~/containerlab/github-lab && cd ~/containerlab/github-lab
clab deploy -t https://github.com/claudia-iwn/clab-arista-dc-vxlan-base
```

This clones the repo into `./clab-arista-dc-vxlan-base/` and deploys
from there. Re-running the same command fetches the latest `main`
instead of re-cloning.

### From a local clone

```bash
git clone https://github.com/claudia-iwn/clab-arista-dc-vxlan-base.git
cd clab-arista-dc-vxlan-base
clab deploy
```

## Operate

Work inside the cloned directory (or pass `-t` with the local file path)
for short commands — a bare `clab deploy`/`destroy` run from the parent
directory fails with "no topology files found", exactly as with the
`clab-via-remote` lab.

```bash
cd clab-arista-dc-vxlan-base
clab inspect
clab inspect --all          # from anywhere
clab destroy -y             # this lab only
clab destroy -a -y          # all labs (does not remove lab directories)
clab deploy -t https://github.com/claudia-iwn/clab-arista-dc-vxlan-base --reconfigure
                            # clean redeploy from the remote (wipes saved configs)
```

To configure and keep switch state: configure via the EOS CLI (SSH to
`172.20.20.13x` / published host port, or `docker exec -it
clab-arista-dc-vxlan-base-leaf1 Cli`), then `clab save` before
redeploying.

## Adding tools to a host

Hosts are stock `alpine:latest` with `sleep infinity`. Install what you
need, when you need it, inside a running container — changes do not
survive redeploy, which is fine for a base lab:

```bash
docker exec -it clab-arista-dc-vxlan-base-host1 sh
# inside the host:
apk add --no-cache iproute2 iperf3 tcpdump lldpd openssh   # as needed
ip -br addr; ip route
# LLDP on the data interface only (not eth0/management):
lldpd -I eth1
```

Fabric IP addresses/routes, VLANs and gateways are your design to add —
the topology deliberately leaves `eth1`/`bond0` unaddressed.

## Repository layout

```
.
├── README.md
└── arista-dc-vxlan-base.clab.yml   # the only topology file (root = remote auto-find)
```

`.gitignore` excludes the generated `clab-arista-dc-vxlan-base/` lab
directory. Keep exactly one `*.clab.yml` at the root so repo-URL deploy
auto-find works; put extra experiments in subdirectories and deploy them
by explicit file URL/path.

## Status

YAML parsed and structurally checked (node/link/image/IP inventory)
when this repo was created. No live deploy was performed at creation
time — Docker was not running on the authoring machine and no cEOS image
was present there. Verify on your lab host with the deploy command
above before relying on it.
