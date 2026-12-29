# Addressing and Numbering Plan (`arista-dc-vxlan-base`)

Machine-readable source of truth: [`addressing-plan.yml`](addressing-plan.yml). This document explains the choices; if the two disagree, the YAML wins and this document should be fixed. The underlay build script (`uv run underlay --mode ospf|ebgp|ebgp-unnumbered`) generates all configuration from the YAML.

## Design goal: the address tells you where you are

Every range is chosen so a ping target or a route-table entry can be read at a glance. It shows the device, the address kind, and the link. The backbone of the scheme is the **last octet of Loopback0**:

| Last octet | Role | Devices |
|---|---|---|
| `.1`, `.2` | Spines | `spine1`, `spine2` |
| `.11`–`.14` | Leaves | `leaf1`–`leaf4` |
| `.21`, `.22` | Borders | `border1`, `border2` |
| `.33`–`.38` | Hosts | `host1`–`host4`, `mlag-host`, `mlag-host2` |
| `.61`, `.62` | External routers | `external1`, `external2` |

Seeing `10.0.0.13` anywhere means leaf3. Seeing `10.0.1.13` means leaf3's Loopback1. Seeing `10.1.3.1` means "the leaf3 side of a spine–leaf link". Seeing AS `65013` means leaf3.

## Loopback0 `10.0.0.0/24`, /32 each

Identity and router ID for switches. Switches use it on `Loopback0`. Hosts do not need one. The host addresses `.33` to `.38` are reserved for possible future VXLAN host-to-host use.

| Node | Loopback0 | Node | Loopback0 |
|---|---|---|---|
| spine1 | 10.0.0.1 | host1 | 10.0.0.33 |
| spine2 | 10.0.0.2 | host2 | 10.0.0.34 |
| leaf1 | 10.0.0.11 | host3 | 10.0.0.35 |
| leaf2 | 10.0.0.12 | host4 | 10.0.0.36 |
| leaf3 | 10.0.0.13 | mlag-host | 10.0.0.37 |
| leaf4 | 10.0.0.14 | mlag-host2 | 10.0.0.38 |
| border1 | 10.0.0.21 | external1 | 10.0.0.61 |
| border2 | 10.0.0.22 | external2 | 10.0.0.62 |

## Loopback1 `10.0.1.0/24`, /32 each (switches only)

Same last octet as Loopback0, one subnet up. This is the **VTEP source address** for VXLAN in the overlay design (see [overlay-options.md](overlay-options.md)). Only leaf Loopback1 is used as a VTEP source; spine/border Loopback1 are kept for symmetry and future use, and are advertised in both underlay variants so they are always reachable for troubleshooting. **External routers and hosts have no Loopback1**. Externals are edge routers. Hosts are endpoints.

## ASNs (private, `65000 + Loopback0 last octet`)

One private ASN per switch (eBGP everywhere in the underlay eBGP variant; the overlay EVPN design reuses the leaf ASN). Hosts have no ASN.

| Node | ASN | Node | ASN |
|---|---|---|---|
| spine1 | 65001 | border1 | 65021 |
| spine2 | 65002 | border2 | 65022 |
| leaf1 | 65011 | external1 | 65061 |
| leaf2 | 65012 | external2 | 65062 |
| leaf3 | 65013 | | |
| leaf4 | 65014 | | |

## Point-to-point link addressing (OSPF variant only)

The OSPF and eBGP variants number every switch-to-switch link with a `/31` (RFC 3021: both host bits used, no network/broadcast waste). Only the `ebgp-unnumbered` variant leaves these interfaces **unnumbered** (IPv6 link-locals only). See [underlay-options.md](underlay-options.md).

The third octet names the link class and the far-end device. Within each pair, the first-named device takes the even host bit and the second-named device takes the odd one:

| Class | Range | Pattern |
|---|---|---|
| Spine ↔ leaf | `10.1.<leaf#>.{0,1}` / `10.1.<leaf#>.{2,3}` | `.0`=spine1, `.1`=leaf, `.2`=spine2, `.3`=leaf |
| Spine ↔ border | `10.2.<border#>.{0,1}` / `10.2.<border#>.{2,3}` | same rule |
| Border ↔ external | `10.3.<ext#>.{0,1}` / `10.3.<ext#>.{2,3}` | `.0`=border1, `.1`=external, `.2`=border2, `.3`=external |

Example: `10.1.3.3` = leaf3's side of the spine2↔leaf3 link (`Ethernet4` on both ends). The full per-link table is in `addressing-plan.yml` (`links:`).

## Links that are never numbered

- **Leaf peer links** (`Ethernet6`/`Ethernet7` between MLAG pairs): Layer 2 only, MLAG peer link. No IP, no underlay protocol, in any variant.
- **Leaf ↔ host links** (leaf `Ethernet1`/`Ethernet5` ↔ host `eth1`/`eth2`/`bond0`): unaddressed in the underlay. Hosts are addressed in the overlay phase from the tenant VLAN subnets.

## Management addressing (deliberately dynamic)

No `mgmt:` block and no `mgmt-ipv4` pins in the topology file: containerlab/Docker assign each node's management address dynamically from the shared `clab` network. `underlay.py` therefore discovers management IPs with `clab inspect` at run time instead of assuming them. The management IP is not part of this plan. Loopback0 is the stable address you ping and troubleshoot by.

## Tenants, VLANs and VNIs

End-user space is `192.168.0.0/16`. Two tenants, three VLANs each. The VLAN id is the subnet's third octet (`192.168.<vlan>.0/24`, gateway `.1`), and the VNI encodes tenant + VLAN:

```
VNI = tenant_id × 10000 + VLAN id
     (tenant portion: 5 digits, VLAN portion: 4 digits)
```

| Tenant | VLAN | Subnet | Gateway | VNI |
|---|---|---|---|---|
| 1 (`tenant-a`) | 101 | 192.168.101.0/24 | 192.168.101.1 | 10101 |
| 1 (`tenant-a`) | 102 | 192.168.102.0/24 | 192.168.102.1 | 10102 |
| 1 (`tenant-a`) | 103 | 192.168.103.0/24 | 192.168.103.1 | 10103 |
| 2 (`tenant-b`) | 201 | 192.168.201.0/24 | 192.168.201.1 | 20201 |
| 2 (`tenant-b`) | 202 | 192.168.202.0/24 | 192.168.202.1 | 20202 |
| 2 (`tenant-b`) | 203 | 192.168.203.0/24 | 192.168.203.1 | 20203 |

One L3VNI per tenant carries inter-VLAN routing within that tenant only. Tenant-a uses `30001`. Tenant-b uses `30002`. Full overlay design: [overlay-options.md](overlay-options.md).
