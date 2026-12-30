# Topology diagram, `arista-dc-vxlan-base`

16 nodes, 28 links. Every link is a `veth` pair at MTU **9214**.

A rendered drawing of the phase 1 overlay (underlay `/31` subnets, Loopback0/1, VLAN→VNI, MLAG, host subnets) lives in [`topology-phase1.jpg`](topology-phase1.jpg); its rebuildable source is [`scripts/build-topology-diagram.js`](scripts/build-topology-diagram.js).

No `mgmt-ipv4` is set: there is no `mgmt:` block, so containerlab's default management network applies (`172.20.20.0/24`, `eth0`) and Docker assigns each node a management address dynamically, use `clab inspect` after deploy to see them. The topology file contains commented-out `mgmt-ipv4` lines as a pinned-address example only. Node labels show the published host SSH port instead. Edge labels give the interface pair, e.g. `eth1 – eth3` means `spine1:eth1` ↔ `leaf1:eth3`.

Hosts are stock `alpine:latest` with no fabric IP yet, the topology brings up `eth1` (single-homed) or the LACP `bond0` (dual-homed) and sets up SSH login as `admin`/`admin` (see README).

```mermaid
flowchart TB
    subgraph spines["Spines"]
        spine1["spine1<br/>SSH :23121"]
        spine2["spine2<br/>SSH :23122"]
    end

    subgraph leaves["Leaves, MLAG pairs: leaf1 + leaf2, leaf3 + leaf4"]
        leaf1["leaf1<br/>SSH :23131"]
        leaf2["leaf2<br/>SSH :23132"]
        leaf3["leaf3<br/>SSH :23133"]
        leaf4["leaf4<br/>SSH :23134"]
    end

    subgraph edge["Border / external"]
        border1["border1<br/>SSH :23135"]
        border2["border2<br/>SSH :23136"]
        external1["external1<br/>SSH :23151"]
        external2["external2<br/>SSH :23152"]
    end

    subgraph hosts["Hosts (stock Alpine)"]
        host1["host1<br/>SSH :24141"]
        host2["host2<br/>SSH :24142"]
        host3["host3<br/>SSH :24143"]
        host4["host4<br/>SSH :24144"]
        mlag_host["mlag-host<br/>SSH :24149<br/>bond0 (LACP)"]
        mlag_host2["mlag-host2<br/>SSH :24150<br/>bond0 (LACP)"]
    end

    %% Spine <-> leaf uplinks
    spine1 -- "eth1 – eth3" --> leaf1
    spine1 -- "eth2 – eth3" --> leaf2
    spine2 -- "eth1 – eth4" --> leaf1
    spine2 -- "eth2 – eth4" --> leaf2
    spine1 -- "eth3 – eth3" --> leaf3
    spine1 -- "eth4 – eth3" --> leaf4
    spine2 -- "eth3 – eth4" --> leaf3
    spine2 -- "eth4 – eth4" --> leaf4

    %% Spine <-> border
    spine1 -- "eth5 – eth3" --> border1
    spine2 -- "eth5 – eth4" --> border1
    spine1 -- "eth6 – eth3" --> border2
    spine2 -- "eth6 – eth4" --> border2

    %% Border <-> external
    border1 -- "eth1 – eth1" --> external1
    border2 -- "eth1 – eth2" --> external1
    border1 -- "eth2 – eth1" --> external2
    border2 -- "eth2 – eth2" --> external2

    %% Leaf peer links (MLAG)
    leaf1 -- "eth6 – eth6" --> leaf2
    leaf1 -- "eth7 – eth7" --> leaf2
    leaf3 -- "eth6 – eth6" --> leaf4
    leaf3 -- "eth7 – eth7" --> leaf4

    %% Single-homed hosts: one per leaf, leaf eth1
    leaf1 -- "eth1 – eth1" --> host1
    leaf2 -- "eth1 – eth1" --> host2
    leaf3 -- "eth1 – eth1" --> host3
    leaf4 -- "eth1 – eth1" --> host4

    %% Dual-homed hosts: one LACP bond per leaf pair, leaf eth5
    leaf1 -- "eth5 – eth1" --> mlag_host
    leaf2 -- "eth5 – eth2" --> mlag_host
    leaf3 -- "eth5 – eth1" --> mlag_host2
    leaf4 -- "eth5 – eth2" --> mlag_host2
```

## Reading the diagram

- **Leaf ports:** `eth1` = single-homed host, `eth3`/`eth4` = spine uplinks, `eth5` = dual-homed host, `eth6`/`eth7` = MLAG peer link.
- **Spine ports:** `eth1`–`eth4` = leaves, `eth5`/`eth6` = borders.
- **Border ports:** `eth1`/`eth2` = externals, `eth3`/`eth4` = spines.
- Management IPs are dynamic (no `mgmt-ipv4` pins), see `clab inspect` after deploy.
