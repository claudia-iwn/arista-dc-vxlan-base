# Underlay Options (`arista-dc-vxlan-base`)

Two interchangeable underlay designs, both built by one guided script from [`addressing-plan.yml`](addressing-plan.yml):

```bash
uv run underlay --mode ospf --dry-run   # narrate + print config, change nothing
uv run underlay --mode ospf             # guided: confirm, apply, verify per device
uv run underlay --mode ebgp --yes       # apply everything, no prompts
```

The script discovers management IPs with `clab inspect`, walks device by device (spines, leaves, borders, externals), narrates each step, shows the config, applies it with Netmiko, writes memory, and runs a verification `show` before moving on. Hosts are not configured. Their Loopback0 addresses (`10.0.0.33` to `.38`) are reserved for possible future VXLAN host-to-host use. Use `--configure-hosts` to set them on `lo` anyway.

Shared by both variants: Loopback0/Loopback1 addressing, router IDs from Loopback0, MLAG peer links and leaf↔host links unnumbered, `maximum-paths 2` / ECMP where applicable, and the per-device private ASNs (`65000 + Loopback0 last octet`).

## Option A. OSPF area 0 with /31 links (recommended starting point)

- Single area `0.0.0.0`, process 1. Every switch-to-switch link gets a `/31` from `10.1/10.2/10.3` (see [addressing-and-numbering-plan.md](addressing-and-numbering-plan.md)).
- Loopbacks are OSPF-passive (advertised, not adjacency-forming); link interfaces are active.
- **Why start here:** simplest to learn and troubleshoot, deterministic adjacencies, `show ip ospf neighbor` / `show ip route` answer most questions immediately, and it exercises the same Loopback0/1 foundation the overlay needs.

Example (spine1, OSPF):

```
interface Ethernet1
   no switchport
   ip address 10.1.1.0/31
   ip ospf 1 area 0.0.0.0
!
router ospf 1
   router-id 10.0.0.1
   passive-interface default
   no passive-interface Ethernet1
   maximum-paths 2
```

## Option B. eBGP unnumbered (IPv6 link-locals)

- **No IPv4 address on any link interface.** Sessions run over IPv6 link-local addresses (RFC 5549 / RFC 8950): each interface gets `ipv6 enable`, a peer group (`UNDERLAY`) binds the interface to its neighbour's ASN, and IPv4 prefixes (Loopback0/Loopback1 `/32`s) are advertised with IPv6 next hops.
- Every switch has its own private ASN, so every session is eBGP. This also matches how production fabrics often run EVPN control plane (eBGP everywhere), and it removes link-IP allocation entirely. Only loopbacks need addresses.

Example (spine1, eBGP unnumbered):

```
ipv6 unicast-routing
interface Ethernet1
   no switchport
   ipv6 enable
!
router bgp 65001
   router-id 10.0.0.1
   no bgp default ipv4-unicast
   neighbor UNDERLAY peer group
   neighbor interface Ethernet1 peer-group UNDERLAY remote-as 65011
   address-family ipv4
      neighbor UNDERLAY activate
      neighbor UNDERLAY next-hop address-family ipv6 originate
   address-family ipv6
      neighbor UNDERLAY activate
   network 10.0.0.1/32
   network 10.0.1.1/32
```

Note: EOS requires a peer group for interface neighbours, and IPv6 routing must be enabled even though no global IPv6 addressing is used. The link-locals are the transport. This is the fiddliest part of the variant; the script generates it, but read the generated config in `--dry-run` before applying.

## Comparison

| | OSPF /31 | eBGP unnumbered |
|---|---|---|
| Link addressing | `/31` per link (`10.1/10.2/10.3`) | None (IPv6 link-locals only) |
| Neighbour discovery | Hello packets | IPv6 router advertisements + static ASN per interface |
| Adjacency check | `show ip ospf neighbor` (Full) | `show bgp summary` (Established) |
| Route learning | LSAs, single area | BGP updates, per-device ASN |
| ECMP | `maximum-paths 2` | Built in (equal-cost paths) |
| Troubleshooting | `show ip route`, `show ip ospf database` | `show bgp ipv4 unicast`, `show ipv6 route`, `show ipv6 neighbors` |
| Fit | Learning, debugging, simpler mental model | Production-like, no IP sprawl, matches EVPN eBGP control plane |

## Validation plan (per scenario)

A dedicated test/validation script per variant is planned. The build script comes first. Planned checks, in order:

1. **Discovery:** `clab inspect --name arista-dc-vxlan-base` shows all 16 nodes `running` with management IPs.
2. **Adjacencies.** Every switch reports its expected neighbours.
- OSPF: all `Full`.
- eBGP: all `Established` in the `UNDERLAY` peer group.
3. **Loopback reachability (both variants).** Ping every switch Loopback0 and Loopback1 from every switch. Loopbacks are the only stable addresses in either variant, so this is the reachability proof for both.
4. **ECMP.** From `border1`, `show ip route 10.0.0.11` shows two next hops, one via each spine, in both variants.
5. **Variant-specific reachability:**
- *OSPF:* also ping across a `/31` link directly (e.g. `10.1.1.1` from spine1) and confirm OSPF database consistency with `show ip ospf database | count`.
- *eBGP unnumbered:* there are **no link IPv4 addresses to ping**. Reachability across an unnumbered link is proven indirectly: ping the peer's Loopback0 and confirm the route's next hop is an IPv6 link-local (`fe80::…%EthernetX`) in `show ip route` / `show bgp ipv4 unicast`. Confirm IPv6 adjacency with `show ipv6 neighbors` on the link interface and that RA-based discovery found the peer (`show ipv6 nd ra interfaces`).
6. **Negative check (eBGP).** `show ip interface brief` shows no IPv4 address on any underlay link interface. Only loopbacks.
7. **Host check (only with `--configure-hosts`).** From each host itself, ping its own `lo` Loopback0 (`10.0.0.33` to `.38`) and confirm with `ip -o addr show dev lo`. The `lo` address is local only and is not reachable from the switches.

Persist a validated build with `clab save` before destroying or reconfiguring.
