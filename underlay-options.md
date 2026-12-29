# Underlay Options (`arista-dc-vxlan-base`)

Three interchangeable underlay designs, all built by one guided script from [`addressing-plan.yml`](addressing-plan.yml):

```bash
uv run underlay --mode ospf --dry-run    # narrate + print config, change nothing
uv run underlay --mode ospf              # guided: confirm, apply, verify per device
uv run underlay --mode ebgp --yes        # apply everything, no prompts
uv run underlay --mode ebgp-unnumbered --yes  # unnumbered eBGP, apply everything
```

The script discovers management IPs with `clab inspect`, walks device by device (spines, leaves, borders, externals), narrates each step, shows the config, applies it with Netmiko, writes memory, and runs a verification `show` before moving on. Hosts are not configured. Their Loopback0 addresses (`10.0.0.33` to `.38`) are reserved for possible future VXLAN host-to-host use. Use `--configure-hosts` to set them on `lo` anyway.

Shared by all variants: Loopback0/Loopback1 addressing, router IDs from Loopback0, MLAG peer links and leaf↔host links unnumbered, `maximum-paths 2` / ECMP where applicable, IP MTU 9214 on every routed link interface (the topology veths are already 9214, but EOS routed interfaces default to an IP MTU of 1500), and the per-device private ASNs (`65000 + Loopback0 last octet`).

## Not in the underlay: HER and IP multicast

The underlay job is L3 unicast reachability to Loopback0 and Loopback1, plus MTU headroom for VXLAN. Head-end replication (HER) and IP multicast are overlay decisions, made on the leaves as VTEPs:

- **HER** replicates broadcast, unknown-unicast and multicast (BUM) traffic at the ingress VTEP to every remote VTEP. No IP multicast is needed anywhere.
- **Flood-and-learn** forwards BUM traffic to a multicast group instead. That would need underlay multicast (PIM and a rendezvous point), which none of the three variants configures.

Neither belongs in `underlay.py`. The overlay recommendation is HER (see [overlay-options.md](overlay-options.md)), so the underlay stays unicast-only.

## Option A. OSPF area 0 with /31 links (recommended starting point)

- Single area `0.0.0.0`, process 1. Every switch-to-switch link gets a `/31` from `10.1/10.2/10.3` (see [addressing-and-numbering-plan.md](addressing-and-numbering-plan.md)).
- Loopbacks are OSPF-passive (advertised, not adjacency-forming); link interfaces are active.
- **Why start here:** simplest to learn and troubleshoot, deterministic adjacencies, `show ip ospf neighbor` / `show ip route` answer most questions immediately, and it exercises the same Loopback0/1 foundation the overlay needs.

Example (spine1, OSPF):

```
interface Ethernet1
   no switchport
   mtu 9214
   ip address 10.1.1.0/31
   ip ospf area 0.0.0.0
   ip ospf network point-to-point
!
interface Loopback0
   ip address 10.0.0.1/32
   ip ospf area 0.0.0.0
!
router ospf 1
   router-id 10.0.0.1
   passive-interface default
   no passive-interface Ethernet1
   maximum-paths 2
```

The interface line is `ip ospf area 0.0.0.0` with no process number. EOS supports one OSPF instance, and `ip ospf 1 area ...` is rejected silently if the config output is not checked. Loopbacks get the same `ip ospf area` line and stay passive via `passive-interface default`, so their `/32`s are advertised without forming adjacencies.


Diagram (underlay only). MLAG peer links and host links carry no underlay protocol and are omitted.

```mermaid
flowchart TB
    %% Option A: OSPF area 0.0.0.0, /31 links
    subgraph Spines ["Spines"]
        spine1["spine1<br/>LO0 10.0.0.1 (router-id)"]
        spine2["spine2<br/>LO0 10.0.0.2 (router-id)"]
    end
    subgraph Leaves ["Leaves"]
        leaf1["leaf1<br/>LO0 10.0.0.11 (router-id)"]
        leaf2["leaf2<br/>LO0 10.0.0.12 (router-id)"]
        leaf3["leaf3<br/>LO0 10.0.0.13 (router-id)"]
        leaf4["leaf4<br/>LO0 10.0.0.14 (router-id)"]
    end
    subgraph Borders_externals ["Borders and externals"]
        border1["border1<br/>LO0 10.0.0.21 (router-id)"]
        border2["border2<br/>LO0 10.0.0.22 (router-id)"]
        external1["external1<br/>LO0 10.0.0.61 (router-id)"]
        external2["external2<br/>LO0 10.0.0.62 (router-id)"]
    end

    spine1 -- "Et1 10.1.1.0/31 - Et3 10.1.1.1/31" --> leaf1
    spine1 -- "Et2 10.1.2.0/31 - Et3 10.1.2.1/31" --> leaf2
    spine2 -- "Et1 10.1.1.2/31 - Et4 10.1.1.3/31" --> leaf1
    spine2 -- "Et2 10.1.2.2/31 - Et4 10.1.2.3/31" --> leaf2
    spine1 -- "Et3 10.1.3.0/31 - Et3 10.1.3.1/31" --> leaf3
    spine1 -- "Et4 10.1.4.0/31 - Et3 10.1.4.1/31" --> leaf4
    spine2 -- "Et3 10.1.3.2/31 - Et4 10.1.3.3/31" --> leaf3
    spine2 -- "Et4 10.1.4.2/31 - Et4 10.1.4.3/31" --> leaf4
    spine1 -- "Et5 10.2.1.0/31 - Et3 10.2.1.1/31" --> border1
    spine1 -- "Et6 10.2.2.0/31 - Et3 10.2.2.1/31" --> border2
    spine2 -- "Et5 10.2.1.2/31 - Et4 10.2.1.3/31" --> border1
    spine2 -- "Et6 10.2.2.2/31 - Et4 10.2.2.3/31" --> border2
    border1 -- "Et1 10.3.1.0/31 - Et1 10.3.1.1/31" --> external1
    border1 -- "Et2 10.3.2.0/31 - Et1 10.3.2.1/31" --> external2
    border2 -- "Et1 10.3.1.2/31 - Et2 10.3.1.3/31" --> external1
    border2 -- "Et2 10.3.2.2/31 - Et2 10.3.2.3/31" --> external2
```

## Option B. eBGP unnumbered (IPv6 link-locals), `--mode ebgp-unnumbered`

- **No IPv4 address on any link interface.** Sessions run over IPv6 link-local addresses (RFC 5549 / RFC 8950): each interface gets `ipv6 enable`, a peer group (`UNDERLAY`) binds the interface to its neighbour's ASN, and IPv4 prefixes (Loopback0/Loopback1 `/32`s) are advertised with IPv6 next hops.
- Every switch has its own private ASN, so every session is eBGP. This also matches how production fabrics often run EVPN control plane (eBGP everywhere), and it removes link-IP allocation entirely. Only loopbacks need addresses.

Example (spine1, eBGP unnumbered):

```
ipv6 unicast-routing
ip routing ipv6 interfaces
interface Ethernet1
   no switchport
   mtu 9214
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
      maximum-paths 2
      network 10.0.0.1/32
      network 10.0.1.1/32
   address-family ipv6
      neighbor UNDERLAY activate
```

Note: EOS requires a peer group for interface neighbours, and IPv6 routing must be enabled even though no global IPv6 addressing is used. The link-locals are the transport. `ip routing ipv6 interfaces` enables addressless forwarding, so IPv4 packets can leave an interface that only has an IPv6 link-local address. Without it, direct-neighbour pings work but every transit route blackholes even with all sessions `Established`. This is the fiddliest part of the variant; the script generates it, but read the generated config in `--dry-run` before applying.

Phantom neighbours: interface-neighbour discovery creates a BGP entry for every link-local address EOS has seen on the interface, not only the peer's current one. Entries for addresses that never complete a session stay in `Connect`/`NotEstd` indefinitely and show up in `show bgp summary` and in SuzieQ as neighbours with no peer router-id. They appear even on a single fresh build in cEOS, and the same address can appear under two different interfaces, which no real peer can do. They are harmless: one `Established` row per interface is the real session, and `validate` keeps that row when duplicates share an interface scope. To clear them cosmetically, `clear bgp interface EthernetX` briefly drops the real session on that interface as well and re-discovers the current peer.


Diagram (underlay only). No IPv4 addresses on link interfaces. MLAG peer links and host links carry no underlay protocol and are omitted.

```mermaid
flowchart TB
    %% Option B: eBGP unnumbered, IPv6 link-locals
    subgraph Spines ["Spines"]
        spine1["spine1<br/>LO0 10.0.0.1<br/>AS 65001"]
        spine2["spine2<br/>LO0 10.0.0.2<br/>AS 65002"]
    end
    subgraph Leaves ["Leaves"]
        leaf1["leaf1<br/>LO0 10.0.0.11<br/>AS 65011"]
        leaf2["leaf2<br/>LO0 10.0.0.12<br/>AS 65012"]
        leaf3["leaf3<br/>LO0 10.0.0.13<br/>AS 65013"]
        leaf4["leaf4<br/>LO0 10.0.0.14<br/>AS 65014"]
    end
    subgraph Borders_externals ["Borders and externals"]
        border1["border1<br/>LO0 10.0.0.21<br/>AS 65021"]
        border2["border2<br/>LO0 10.0.0.22<br/>AS 65022"]
        external1["external1<br/>LO0 10.0.0.61<br/>AS 65061"]
        external2["external2<br/>LO0 10.0.0.62<br/>AS 65062"]
    end

    spine1 -- "Et1 fe80::%Et1 - Et3 fe80::%Et3 (AS 65001-65011)" --> leaf1
    spine1 -- "Et2 fe80::%Et2 - Et3 fe80::%Et3 (AS 65001-65012)" --> leaf2
    spine2 -- "Et1 fe80::%Et1 - Et4 fe80::%Et4 (AS 65002-65011)" --> leaf1
    spine2 -- "Et2 fe80::%Et2 - Et4 fe80::%Et4 (AS 65002-65012)" --> leaf2
    spine1 -- "Et3 fe80::%Et3 - Et3 fe80::%Et3 (AS 65001-65013)" --> leaf3
    spine1 -- "Et4 fe80::%Et4 - Et3 fe80::%Et3 (AS 65001-65014)" --> leaf4
    spine2 -- "Et3 fe80::%Et3 - Et4 fe80::%Et4 (AS 65002-65013)" --> leaf3
    spine2 -- "Et4 fe80::%Et4 - Et4 fe80::%Et4 (AS 65002-65014)" --> leaf4
    spine1 -- "Et5 fe80::%Et5 - Et3 fe80::%Et3 (AS 65001-65021)" --> border1
    spine1 -- "Et6 fe80::%Et6 - Et3 fe80::%Et3 (AS 65001-65022)" --> border2
    spine2 -- "Et5 fe80::%Et5 - Et4 fe80::%Et4 (AS 65002-65021)" --> border1
    spine2 -- "Et6 fe80::%Et6 - Et4 fe80::%Et4 (AS 65002-65022)" --> border2
    border1 -- "Et1 fe80::%Et1 - Et1 fe80::%Et1 (AS 65021-65061)" --> external1
    border1 -- "Et2 fe80::%Et2 - Et1 fe80::%Et1 (AS 65021-65062)" --> external2
    border2 -- "Et1 fe80::%Et1 - Et2 fe80::%Et2 (AS 65022-65061)" --> external1
    border2 -- "Et2 fe80::%Et2 - Et2 fe80::%Et2 (AS 65022-65062)" --> external2
```

## Option C. eBGP over /31 links, `--mode ebgp`

- Same `/31` addresses as the OSPF variant (`10.1/10.2/10.3` from the plan). Each link interface gets its `p2p_ip`, and neighbours are defined by peer IPv4 address (`neighbor <peer-ip> remote-as <ASN>`, activated in the IPv4 address family). No peer group, no IPv6.
- Every switch has its own private ASN, so every session is eBGP, matching the EVPN control plane the overlay uses. Loopback0/Loopback1 are advertised as `/32` networks, `maximum-paths 2` gives ECMP across both spines. Each `/31` link subnet is advertised too: a router forwarding to a loopback sends from its `/31` interface address, and without the `/31` in BGP the destination has no route back to that source, so every multi-hop ping fails even though the loopback `/32`s propagate. OSPF does not need this, because it advertises connected networks.
- **Why add it:** eBGP without the link-local discovery complexity of Option B. You get BGP everywhere plus pingable link addresses for troubleshooting, at the cost of keeping the `10.1/10.2/10.3` allocation in the plan.

Example (spine1, eBGP /31):

```
interface Ethernet1
   no switchport
   mtu 9214
   ip address 10.1.1.0/31
!
router bgp 65001
   router-id 10.0.0.1
   no bgp default ipv4-unicast
   neighbor 10.1.1.1 remote-as 65011
   neighbor 10.1.1.1 description Ethernet1 -> leaf1
   address-family ipv4
      neighbor 10.1.1.1 activate
      maximum-paths 2
   network 10.0.0.1/32
   network 10.0.1.1/32
   network 10.1.1.0/31
   network 10.1.2.0/31
   network 10.1.3.0/31
   network 10.1.4.0/31
   network 10.2.1.0/31
   network 10.2.2.0/31
```


Diagram (underlay only). Same `/31` addresses as Option A, BGP sessions instead of OSPF. MLAG peer links and host links carry no underlay protocol and are omitted.

```mermaid
flowchart TB
    %% Option C: eBGP over /31 links
    subgraph Spines ["Spines"]
        spine1["spine1<br/>LO0 10.0.0.1<br/>AS 65001"]
        spine2["spine2<br/>LO0 10.0.0.2<br/>AS 65002"]
    end
    subgraph Leaves ["Leaves"]
        leaf1["leaf1<br/>LO0 10.0.0.11<br/>AS 65011"]
        leaf2["leaf2<br/>LO0 10.0.0.12<br/>AS 65012"]
        leaf3["leaf3<br/>LO0 10.0.0.13<br/>AS 65013"]
        leaf4["leaf4<br/>LO0 10.0.0.14<br/>AS 65014"]
    end
    subgraph Borders_externals ["Borders and externals"]
        border1["border1<br/>LO0 10.0.0.21<br/>AS 65021"]
        border2["border2<br/>LO0 10.0.0.22<br/>AS 65022"]
        external1["external1<br/>LO0 10.0.0.61<br/>AS 65061"]
        external2["external2<br/>LO0 10.0.0.62<br/>AS 65062"]
    end

    spine1 -- "Et1 10.1.1.0/31 - Et3 10.1.1.1/31 (AS 65001-65011)" --> leaf1
    spine1 -- "Et2 10.1.2.0/31 - Et3 10.1.2.1/31 (AS 65001-65012)" --> leaf2
    spine2 -- "Et1 10.1.1.2/31 - Et4 10.1.1.3/31 (AS 65002-65011)" --> leaf1
    spine2 -- "Et2 10.1.2.2/31 - Et4 10.1.2.3/31 (AS 65002-65012)" --> leaf2
    spine1 -- "Et3 10.1.3.0/31 - Et3 10.1.3.1/31 (AS 65001-65013)" --> leaf3
    spine1 -- "Et4 10.1.4.0/31 - Et3 10.1.4.1/31 (AS 65001-65014)" --> leaf4
    spine2 -- "Et3 10.1.3.2/31 - Et4 10.1.3.3/31 (AS 65002-65013)" --> leaf3
    spine2 -- "Et4 10.1.4.2/31 - Et4 10.1.4.3/31 (AS 65002-65014)" --> leaf4
    spine1 -- "Et5 10.2.1.0/31 - Et3 10.2.1.1/31 (AS 65001-65021)" --> border1
    spine1 -- "Et6 10.2.2.0/31 - Et3 10.2.2.1/31 (AS 65001-65022)" --> border2
    spine2 -- "Et5 10.2.1.2/31 - Et4 10.2.1.3/31 (AS 65002-65021)" --> border1
    spine2 -- "Et6 10.2.2.2/31 - Et4 10.2.2.3/31 (AS 65002-65022)" --> border2
    border1 -- "Et1 10.3.1.0/31 - Et1 10.3.1.1/31 (AS 65021-65061)" --> external1
    border1 -- "Et2 10.3.2.0/31 - Et1 10.3.2.1/31 (AS 65021-65062)" --> external2
    border2 -- "Et1 10.3.1.2/31 - Et2 10.3.1.3/31 (AS 65022-65061)" --> external1
    border2 -- "Et2 10.3.2.2/31 - Et2 10.3.2.3/31 (AS 65022-65062)" --> external2
```

## Comparison

| | OSPF /31 | eBGP /31 | eBGP unnumbered |
|---|---|---|---|
| Link addressing | `/31` per link (`10.1/10.2/10.3`) | `/31` per link (`10.1/10.2/10.3`) | None (IPv6 link-locals only) |
| Neighbour discovery | Hello packets | Static neighbour by peer IPv4 address | IPv6 router advertisements + static ASN per interface |
| Adjacency check | `show ip ospf neighbor` (Full) | `show bgp summary` (Established) | `show bgp summary` (Established) |
| Route learning | LSAs, single area | BGP updates, per-device ASN | BGP updates, per-device ASN |
| ECMP | `maximum-paths 2` | `maximum-paths 2` | Built in (equal-cost paths) |
| Troubleshooting | `show ip route`, `show ip ospf database` | `show ip route`, `show bgp ipv4 unicast` | `show bgp ipv4 unicast`, `show ipv6 route`, `show ipv6 neighbors` |
| Fit | Learning, debugging, simpler mental model | eBGP everywhere, pingable links, no IPv6 discovery | Production-like, no IP sprawl, matches EVPN eBGP control plane |

## Validation plan (per scenario)

The build script already does per-device local checks with `--verify` (default on): every `ip ospf area` interface must appear in `show ip ospf interface brief`, and the BGP process plus its neighbours must appear in `show bgp summary`. Those checks catch a rejected config line immediately. They cannot check adjacencies, because a device applied before its peers legitimately has none yet.

**Validation is built** in `src/arista_dc_lab_vxlan_base_topology/validate.py`, exposed as the `validate` command:

```bash
uv run validate --mode ospf              # built OSPF underlay
uv run validate --mode ebgp              # built eBGP /31 underlay
uv run validate --mode ebgp-unnumbered   # built unnumbered eBGP underlay
```

It checks, in order:

1. **Discovery:** `clab inspect` shows all 16 nodes with management IPs (and `running`, when the state field is reported).
2. **Process/binding:** OSPF, every loopback and link interface appears in `show ip ospf interface brief`. eBGP, router-id and local AS number in `show bgp summary` match the plan.
3. **Adjacencies:** OSPF, every switch reports all expected neighbours as `FULL`, on the expected interface and `/31` address. eBGP, every `/31` neighbour is `Established` at the expected remote AS.
4. **Loopback reachability:** from every switch, ping every other switch's Loopback0 and Loopback1. Loopbacks are the only stable addresses, so this is the reachability proof.
5. **ECMP:** from `border1`, `show ip route 10.0.0.11` shows two next hops, one via each spine.
6. **Direct `/31` ping:** `10.1.1.1` from `spine1` (leaf1's address on the spine1-leaf1 link).
7. **MTU:** `show interface EthernetX` shows IP MTU 9214 on every underlay link interface.
8. **Mode-specific state:** OSPF, every switch reports the same LSA set, with one Router LSA per switch. eBGP, the switch's own Loopback0 and Loopback1 `/32`s are present in `show ip bgp` (the `network` statements). eBGP has no link-state database, so loopback reachability is what proves the `/32` advertisements propagate.

`validate` exits non-zero on any failure and reports PASS/FAIL per check. Use `--only <node,...>` to validate a subset and `--fail-fast` to stop at the first failed node. Hosts are not checked: host Loopback0 addresses live on Linux `lo` only and are not reachable from the fabric.

**Still planned for eBGP unnumbered:**

- **Adjacencies:** all `Established` in the `UNDERLAY` peer group over IPv6 link-locals.
- **ECMP:** same `border1` to `10.0.0.11` two-next-hop check.
- **Unnumbered links:** there are **no link IPv4 addresses to ping**. Ping the peer's Loopback0 and confirm the route's next hop is an IPv6 link-local (`fe80::…%EthernetX`) in `show ip route` / `show bgp ipv4 unicast`. Confirm IPv6 adjacency with `show ipv6 neighbors` on the link interface and that RA-based discovery found the peer (`show ipv6 nd ra interfaces`). Negative check: `show ip interface brief` shows no IPv4 address on any underlay link interface, only loopbacks.
- **Host check (only with `--configure-hosts`):** from each host itself, ping its own `lo` Loopback0 (`10.0.0.33` to `.38`) and confirm with `ip -o addr show dev lo`.

Persist a validated build with `clab save` before destroying or reconfiguring.
