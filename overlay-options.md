# Overlay Options (`arista-dc-vxlan-base`)

Design notes for the overlay phases, built on top of any underlay variant ([underlay-options.md](underlay-options.md)). Numbering comes from [`addressing-plan.yml`](addressing-plan.yml) and [addressing-and-numbering-plan.md](addressing-and-numbering-plan.md). Phase 1 now has a build script (`overlay.py`, `uv run overlay`); the later phases remain design-only.

## Phase 1 (current build): L2-only VXLAN, flood and learn

**Status: built, live validation pending.** `overlay.py` (`uv run overlay`) builds this phase on the eBGP `/31` underlay: VLANs + Vxlan1 + MLAG on the four leaves, host IPs, preflight VTEP reachability check, then per-leaf and cross-device verify (MLAG state, VNI table, host ping matrix with the negative cross-VLAN check). Dry-run and the parser test suite pass; the live apply runs on the VPS.

**Scope (decided).** One tenant (`tenant-a`) and its three VLANs (101–103 → VNI 10101–10103), **L2 only — no routing** (no SVI, no L3VNI, no VRF). Hosts are addressed statically inside `192.168.10x.0/24`. MAC learning is flood-and-learn (data-plane). This is a strict subset of the [recommended design](#recommended-design-vxlanevpn-leaf-as-vtep-and-gateway) below; the EVPN control plane, L3VNI and the second tenant arrive in later phases. Underlay is the eBGP `/31` variant (`underlay --mode ebgp`), built and validated first — the repo rule is not to configure the overlay on an unvalidated underlay.

**BUM options — we will likely build all three, starting with 1.** The three models for how BUM traffic is distributed and how MACs are learned. All three keep the same encapsulation and the same VLAN/VNI numbering; they differ only in the replication mechanism and the learning source:

| # | Option | BUM path | MAC learning | Underlay impact | Phase |
|---|---|---|---|---|---|
| 1 | **Static HER flood list** (ingress replication) | Ingress leaf replicates BUM as unicast to the other three VTEPs (`vxlan flood vtep`) | Data-plane (flood-and-learn) | None — the eBGP `/31` underlay already gives VTEP reachability | **Phase 1 (start here)** |
| 2 | **Multicast underlay** (PIM-SM + RP) | Per-VNI multicast group; VTEPs join via IGMP; underlay PIM-SM delivers | Data-plane (flood-and-learn) | New: PIM SM + an RP on the underlay links | Phase 2 (likely) |
| 3 | **EVPN control plane** (Type-2 / Type-3) | Same HER data plane, but the flood list comes from Type-3 IMET routes and MACs from Type-2 routes | Control-plane (MP-BGP) | None beyond the underlay | Final design (section below) |

Notes:

- **Head-end replication is required for VXLAN over MLAG** (Arista EOS 4.37 docs), so option 1's data plane is the foundation regardless of which BUM option ends up running. Option 3 keeps the same HER data plane and only replaces the static flood lists and flood-learned MACs with control-plane ones — it is an evolution of option 1, not a different data plane.
- Option 2 is additive, not a replacement: it layers on top of option 1's VLAN/VNI/flood-list work. One community lab reports the multicast data plane unsupported on **vEOS-lab**; cEOS may differ, so verify on this build before relying on it.
- Phase 1 uses static `vxlan flood vtep` lists (deterministic). EOS 4.37 also offers `vxlan flood vtep learned data-plane`; not used in phase 1.

**Phase 1 decisions.**

- **BUM:** option 1, static HER. Each leaf's flood list for every VNI is the other three leaves' Loopback1 (`10.0.1.11`–`.14`). All four leaves carry all three VLANs, so the list is uniform and no per-leaf scoping is needed.
- **MLAG:** in phase 1, on leaf1+leaf2 and leaf3+leaf4 (peer-link Ethernet6/7, keepalive over a dedicated control SVI, VLAN 4094, one /31 per pair from `addressing-plan.yml`). The `peer-address heartbeat <mgmt IP>` form is CLI-accepted on cEOS but leaves `show mlag` state "Disabled" (observed live 2026-12-30); the control-SVI form (`local-interface Vlan4094` + `peer-address <peer /31>`) is what the old HER lab proved on this image.
- **Host → VLAN mapping (spread):** host1→101, host2→102, host3→103, host4→101; mlag-host→102, mlag-host2→103. That gives VLAN 101 a pure cross-leaf test (leaf1↔leaf4, no MLAG) and VLANs 102/103 an MLAG+VXLAN test. Adjust as needed; the numbering itself stays in `addressing-plan.yml`.
- **Host addressing:** static, starting at `.33` in each `192.168.10x.0/24` (matching the Loopback0/1 host range `.33`–`.38`).
- **First tests:** same-VLAN cross-leaf ping (host1↔host4 on VLAN 101, traversing VXLAN via the spines), a negative cross-VLAN check (host1↔host2 must not bridge — no routing yet), the MLAG bond behaviour for the dual-homed hosts (host2↔mlag-host, host3↔mlag-host2), and a negative host→external check (no host can reach external1/external2 Loopback0s: phase 1 has no SVI/L3VNI and the hosts have no default route, so the overlay and the underlay/external space are deliberately unreachable from each other). All of these are asserted by `overlay --verify-only`.

## Recommended design: VXLAN/EVPN, leaf as VTEP and gateway

- **Leaves are VTEPs.** Each leaf's Loopback1 (`10.0.1.11`–`.14`) is the VXLAN source IP. Spines and borders forward underlay traffic only. No VXLAN endpoint, no tenant state. This keeps the overlay state proportional to leaf count, which is the standard leaf-spine pattern.
- **L2VNIs per VLAN**, one per tenant VLAN (VNI = tenant × 10000 + VLAN id):

  | Tenant | VLAN | VNI | Subnet |
  |---|---|---|---|
  | 1 (`tenant-a`) | 101 | 10101 | 192.168.101.0/24 |
  | 1 (`tenant-a`) | 102 | 10102 | 192.168.102.0/24 |
  | 1 (`tenant-a`) | 103 | 10103 | 192.168.103.0/24 |
  | 2 (`tenant-b`) | 201 | 20201 | 192.168.201.0/24 |
  | 2 (`tenant-b`) | 202 | 20202 | 192.168.202.0/24 |
  | 2 (`tenant-b`) | 203 | 20203 | 192.168.203.0/24 |

- **One L3VNI per tenant.** Tenant-a uses `30001`. Tenant-b uses `30002`. Each L3VNI carries inter-VLAN routing within that tenant only. Leaf SVIs are the tenant gateways (`.1` in each subnet). Hosts get addresses from the tenant VLAN subnets in the overlay phase; the leaf↔host links stay as configured by the topology (single-homed `eth1`, dual-homed LACP `bond0`).
- **Control plane: EVPN**, eBGP between leaves (spine as route reflector is not needed at this scale. Direct leaf-to-leaf eBGP sessions over the underlay are fine for 4 leaves; revisit if the fabric grows). Leaves reuse their underlay ASN. RD = `Loopback1:<VNI>`; RT import/export = `<tenant-id>:<VLAN>` (e.g. `1:101`), so tenant-a's three VLANs share a tenant boundary and tenant-b is isolated by its RT.
- **No inter-tenant routing by default.** Tenant-a and tenant-b do not route to each other; both reach `external1`/`external2` via the borders. Add an explicit inter-tenant policy only if a use case appears.
- **MLAG** on leaf pairs (1+2, 3+4) over the unnumbered peer links (Ethernet6/7). Dual-homed hosts (`mlag-host`, `mlag-host2`) bond `eth1`/`eth2` in LACP mode 802.3ad to both leaves of the pair; single-homed hosts attach to one leaf. MLAG peer keepalive rides a dedicated control SVI (VLAN 4094, /31 per pair), the form proven on this cEOS image in the old HER lab.
- **Data plane:** head-end replication for BUM traffic, ARP suppression via EVPN Type-2 routes, symmetric routing. The ingress VTEP replicates BUM packets to the remote VTEPs, so no IP multicast or rendezvous point is needed in the underlay. Flood-and-learn is the alternative, but it would require underlay multicast, so do not switch to it without adding PIM/RP. The gateway is the SVI `.1`, not the VTEP Loopback1. Loopback1 stays transport-only. Keep `maximum-paths 2` underlay ECMP so VXLAN packets can traverse either spine.

## Verified options for the next build step

Checked against the EOS 4.37 VXLAN and EVPN documentation and Arista's VXLAN control-plane summary. The tenant portion in the VNI (`tenant × 10000 + VLAN`) is this repo's numbering choice, not an EOS requirement.

- **Static HER.** Head-end replication with a CLI-configured flood list (`vxlan flood vtep`), shown by EOS as Flood List Source: CLI. MACs are learned in the data plane from flooded unknown-unicast traffic. No IP multicast and no EVPN, so no ARP suppression and no Type-2 or Type-5 routes.
- **HER with EVPN.** Same head-end replication, but the flood list comes from EVPN Type-3 (IMET) routes (Flood List Source: EVPN) and MAC learning runs through EVPN. Type-2 MAC/IP advertisements give ARP suppression and proxy, and Type-5 routes carry prefixes for distributed gateways.
- **One tenant.** One tenant VRF carrying every VLAN, one L3VNI for that VRF, and one shared route target, so all VLANs route to each other inside the tenant.
- **Multiple tenants.** One VRF and one L3VNI per tenant, a unique VNI per VLAN, and separate route targets per tenant, so tenants do not route to each other by default. This is the two-tenant design in the addressing plan (`30001` and `30002`).
- **No tenant.** Not an EOS mode, just the absence of tenant separation. Drop the tenant VRFs and per-tenant L3VNIs and put every VLAN in one shared routing domain with one shared L3VNI and one common route target. Any VLAN can then route to any other, and there is no tenant isolation. This differs from L2-only VXLAN without EVPN, which has no fabric routing at all and needs a separate gateway mechanism.

## Alternative (not recommended for this lab)

- **L2-only VXLAN (no EVPN):** simpler, but gateway and routing need a separate mechanism (centralized gateway or per-leaf SVI with routed underlay). It loses ARP suppression and Type-5 route propagation, and tenant isolation becomes a VLAN-stickiness problem. EVPN is only marginally more config here and is the pattern this lab exists to learn.

## What the overlay build must still decide

- MLAG system MAC / peer IP (control-SVI keepalive over VLAN 4094) and LACP system priority per host.
- DHCP relay vs. static host addressing in the tenant subnets (recommend static for lab determinism, starting at `.10`).
- Whether `external1`/`external2` act as an upstream eBGP peer (they already have ASNs `65061`/`65062` and underlay sessions to the borders) and which tenant traffic may egress.
- EVPN route-reflector decision if leaves grow beyond 4.
- Host Loopback0 addresses `.33` to `.38` stay reserved and unconfigured unless VXLAN host-to-host use appears.

Build order: underlay first (validated), then MLAG, then VXLAN/EVPN, then host addressing. Do not configure the overlay on top of an unvalidated underlay. Every overlay symptom becomes ambiguous.
