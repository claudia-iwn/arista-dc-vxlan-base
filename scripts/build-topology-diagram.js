// Rebuildable source for topology-phase1.jpg.
//
// The diagram is a data-driven drawing: every box, connector and label is
// generated from the tables below, which mirror addressing-plan.yml. When the
// plan changes (new VLAN, new host, new link), edit the tables here and
// regenerate.
//
// This file builds the misterdiagram engine command list. Run it with any MCP
// client that exposes the misterdiagram server (the engine.batch command takes
// exactly the array produced by buildCommands()):
//
//   const cmds = require("./build-topology-diagram.js").buildCommands();
//   // send [{command:"file.new"},{command:"page.size",...},...engine.batch]
//
// Geometry is in inches, y-up (misterdiagram page coordinates). Page is
// 17 x 12. Host-to-leaf attachment and /31 subnets come from
// addressing-plan.yml; keep the two in sync.

"use strict";

// ---------------------------------------------------------------- geometry

const PAGE = { width: 17, height: 12 };

// Node boxes: x/y are the bottom-left corner, y-up.
const BOXES = [
  // id,            x,    y,   w,   h,   fill,      lines: [text, size, bold]
  { id: "spine1", x: 5.9, y: 6.4, w: 2.5, h: 1.0, fill: "#C9D7E8", lines: [
    ["spine1", 11, true], ["eBGP AS 65001", 8, false],
    ["Lo0 10.0.0.1  ·  Lo1 10.0.1.1", 8, false],
    ["Eth1-4 -> leaf1-4  ·  Eth5-6 -> border1/2", 8, false]] },
  { id: "spine2", x: 9.0, y: 6.4, w: 2.5, h: 1.0, fill: "#C9D7E8", lines: [
    ["spine2", 11, true], ["eBGP AS 65002", 8, false],
    ["Lo0 10.0.0.2  ·  Lo1 10.0.1.2", 8, false],
    ["Eth1-4 -> leaf1-4  ·  Eth5-6 -> border1/2", 8, false]] },

  { id: "leaf1", x: 1.6, y: 3.9, w: 2.6, h: 1.6, fill: "#D5E8D4", lines: [
    ["leaf1", 11, true], ["AS 65011  ·  MLAG-LEAF12 with leaf2", 8, false],
    ["Lo0 10.0.0.11  ·  VTEP Lo1 10.0.1.11", 8, false],
    ["host Eth1/Eth5  ·  peer Eth6/7 -> Po100", 8, false],
    ["VLAN 101-103 -> VNI 10101-10103", 8, false]] },
  { id: "leaf2", x: 4.8, y: 3.9, w: 2.6, h: 1.6, fill: "#D5E8D4", lines: [
    ["leaf2", 11, true], ["AS 65012  ·  MLAG-LEAF12 with leaf1", 8, false],
    ["Lo0 10.0.0.12  ·  VTEP Lo1 10.0.1.12", 8, false],
    ["host Eth1/Eth5  ·  peer Eth6/7 -> Po100", 8, false],
    ["VLAN 101-103 -> VNI 10101-10103", 8, false]] },
  { id: "leaf3", x: 8.0, y: 3.9, w: 2.6, h: 1.6, fill: "#D5E8D4", lines: [
    ["leaf3", 11, true], ["AS 65013  ·  MLAG-LEAF34 with leaf4", 8, false],
    ["Lo0 10.0.0.13  ·  VTEP Lo1 10.0.1.13", 8, false],
    ["host Eth1/Eth5  ·  peer Eth6/7 -> Po100", 8, false],
    ["VLAN 101-103 -> VNI 10101-10103", 8, false]] },
  { id: "leaf4", x: 11.2, y: 3.9, w: 2.6, h: 1.6, fill: "#D5E8D4", lines: [
    ["leaf4", 11, true], ["AS 65014  ·  MLAG-LEAF34 with leaf3", 8, false],
    ["Lo0 10.0.0.14  ·  VTEP Lo1 10.0.1.14", 8, false],
    ["host Eth1/Eth5  ·  peer Eth6/7 -> Po100", 8, false],
    ["VLAN 101-103 -> VNI 10101-10103", 8, false]] },

  { id: "border1", x: 3.4, y: 8.0, w: 2.2, h: 0.9, fill: "#E2D9EC", lines: [
    ["border1", 10, true], ["AS 65021  ·  Lo0 10.0.0.21", 8, false],
    ["Eth1/2 -> external1/2  ·  Eth3/4 -> spines", 8, false]] },
  { id: "border2", x: 11.4, y: 8.0, w: 2.2, h: 0.9, fill: "#E2D9EC", lines: [
    ["border2", 10, true], ["AS 65022  ·  Lo0 10.0.0.22", 8, false],
    ["Eth1/2 -> external1/2  ·  Eth3/4 -> spines", 8, false]] },

  { id: "external1", x: 0.6, y: 9.6, w: 2.2, h: 0.9, fill: "#F0E6CC", lines: [
    ["external1", 9, true], ["AS 65061  ·  Lo0 10.0.0.61", 8, false],
    ["Eth1/2 -> border1/2", 8, false]] },
  { id: "external2", x: 14.2, y: 9.6, w: 2.2, h: 0.9, fill: "#F0E6CC", lines: [
    ["external2", 9, true], ["AS 65062  ·  Lo0 10.0.0.62", 8, false],
    ["Eth1/2 -> border1/2", 8, false]] },

  // Hosts are coloured by tenant VLAN; see the footer legend.
  { id: "host1", x: 0.9, y: 1.3, w: 2.2, h: 1.5, fill: "#BDD7EE", lines: [
    ["host1", 10, true], ["VLAN 101 -> VNI 10101", 8, false],
    ["192.168.101.33", 8, false], ["leaf1 Eth1", 8, false]] },
  { id: "host4", x: 13.65, y: 1.3, w: 2.2, h: 1.5, fill: "#BDD7EE", lines: [
    ["host4", 10, true], ["VLAN 101 -> VNI 10101", 8, false],
    ["192.168.101.34", 8, false], ["leaf4 Eth1", 8, false]] },
  { id: "host2", x: 6.0, y: 1.3, w: 2.2, h: 1.5, fill: "#FFE699", lines: [
    ["host2", 10, true], ["VLAN 102 -> VNI 10102", 8, false],
    ["192.168.102.33", 8, false], ["leaf2 Eth1", 8, false]] },
  { id: "mlag-host", x: 3.45, y: 1.3, w: 2.2, h: 1.5, fill: "#FFE699", lines: [
    ["mlag-host", 10, true], ["VLAN 102 -> VNI 10102", 8, false],
    ["192.168.102.34", 8, false], ["bond0 -> leaf1+leaf2 Eth5", 8, false],
    ["(Po10, mlag 10)", 8, false]] },
  { id: "host3", x: 8.55, y: 1.3, w: 2.2, h: 1.5, fill: "#F4B183", lines: [
    ["host3", 10, true], ["VLAN 103 -> VNI 10103", 8, false],
    ["192.168.103.33", 8, false], ["leaf3 Eth1", 8, false]] },
  { id: "mlag-host2", x: 11.1, y: 1.3, w: 2.2, h: 1.5, fill: "#F4B183", lines: [
    ["mlag-host2", 10, true], ["VLAN 103 -> VNI 10103", 8, false],
    ["192.168.103.34", 8, false], ["bond0 -> leaf3+leaf4 Eth5", 8, false],
    ["(Po10, mlag 10)", 8, false]] },

  // Text carriers (no fill, no outline) for the title and the footer legend.
  { id: "title", x: 4.6, y: 10.75, w: 7.8, h: 1.0, fill: null, lines: [
    ["arista-dc-vxlan-base  —  phase 1 overlay topology", 14, true],
    ["L2-only VXLAN (flood-and-learn, static HER flood lists)  ·  MLAG leaf pairs  ·  eBGP /31 underlay  ·  host subnets 192.168.10x.0/24", 9, false]] },
  { id: "legend", x: 0.6, y: 0.25, w: 15.8, h: 0.85, fill: null, lines: [
    ["Underlay: eBGP over /31 p2p links (grey solid lines, label = /31 subnet)  ·  Loopback0 = BGP router-id  ·  Loopback1 = VXLAN VTEP source (leaf .11-.14)", 7.5, false],
    ["Overlay: VLAN->VNI 101->10101, 102->10102, 103->10103 (tenant-a)  ·  MLAG: leaf1+leaf2 = MLAG-LEAF12, leaf3+leaf4 = MLAG-LEAF34, peer-link Po100 (Eth6/7, red dashed) + keepalive over control SVI Vlan4094  ·  host fill = VLAN (blue 101, yellow 102, orange 103)", 7.5, false]] },
];

// Connectors. kind: "underlay" (grey solid), "peer" (red dashed),
// "host" (VLAN-coloured). label is drawn on the connector itself.
const LINKS = [
  // spine <-> leaf, /31 subnets from addressing-plan.yml links:
  { from: "spine1", to: "leaf1", kind: "underlay", label: "10.1.1.0/31" },
  { from: "spine1", to: "leaf2", kind: "underlay", label: "10.1.2.0/31" },
  { from: "spine1", to: "leaf3", kind: "underlay", label: "10.1.3.0/31" },
  { from: "spine1", to: "leaf4", kind: "underlay", label: "10.1.4.0/31" },
  { from: "spine2", to: "leaf1", kind: "underlay", label: "10.1.1.2/31" },
  { from: "spine2", to: "leaf2", kind: "underlay", label: "10.1.2.2/31" },
  // label moved to EXTRA_LABELS: the connector-text midpoints of this link
  // and spine1->leaf4 coincide; a free-standing carrier keeps them apart.
  { from: "spine2", to: "leaf3", kind: "underlay", label: null },
  { from: "spine2", to: "leaf4", kind: "underlay", label: "10.1.4.2/31" },
  // spine <-> border:
  { from: "spine1", to: "border1", kind: "underlay", label: "10.2.1.0/31" },
  { from: "spine1", to: "border2", kind: "underlay", label: "10.2.2.0/31" },
  { from: "spine2", to: "border1", kind: "underlay", label: "10.2.1.2/31" },
  { from: "spine2", to: "border2", kind: "underlay", label: "10.2.2.2/31" },
  // border <-> external:
  { from: "border1", to: "external1", kind: "underlay", label: "10.3.1.0/31" },
  { from: "border1", to: "external2", kind: "underlay", label: "10.3.2.0/31" },
  { from: "border2", to: "external1", kind: "underlay", label: "10.3.1.2/31" },
  { from: "border2", to: "external2", kind: "underlay", label: "10.3.2.2/31" },
  // MLAG peer links (L2 only, no IP):
  { from: "leaf1", to: "leaf2", kind: "peer", label: "MLAG peer-link Po100 (L2 only)" },
  { from: "leaf3", to: "leaf4", kind: "peer", label: "MLAG peer-link Po100 (L2 only)" },
  // host attachment, coloured by VLAN:
  { from: "leaf1", to: "host1", kind: "host", vlan: 101, label: "" },
  { from: "leaf4", to: "host4", kind: "host", vlan: 101, label: "" },
  { from: "leaf2", to: "host2", kind: "host", vlan: 102, label: "" },
  { from: "leaf1", to: "mlag-host", kind: "host", vlan: 102, label: "" },
  { from: "leaf2", to: "mlag-host", kind: "host", vlan: 102, label: "" },
  { from: "leaf3", to: "host3", kind: "host", vlan: 103, label: "" },
  { from: "leaf4", to: "mlag-host2", kind: "host", vlan: 103, label: "" },
  { from: "leaf3", to: "mlag-host2", kind: "host", vlan: 103, label: "" },
];

const HOST_VLANS = { 101: "#2E75B6", 102: "#BF9000", 103: "#C55A11" };
const UNDERLAY = { color: "#808080", weight: 1, units: "pt", pattern: 1 };
const PEER = { color: "#C00000", weight: 2, units: "pt", pattern: 2 };

// Free-standing labels (no box behind them) for links whose connector-text
// midpoint would collide with a neighbour's. x/y is the centre of the text.
const EXTRA_LABELS = [
  { x: 9.55, y: 5.62, text: "10.1.3.2/31", size: 7, color: "#404040" },
];

// ------------------------------------------------------------- command list

function buildCommands() {
  const cmds = [
    { command: "file.new", params: {} },
    { command: "page.size", params: { width: PAGE.width, height: PAGE.height } },
  ];
  const nameOf = {};
  for (const box of BOXES) {
    cmds.push({
      command: "shape.draw.rect",
      as: "box_" + box.id,
      params: {
        x: box.x, y: box.y, width: box.w, height: box.h,
        fill: box.fill ? { color: box.fill } : { pattern: 0 },
        line: { color: box.fill ? "#A6A6A6" : "#FFFFFF", pattern: box.fill ? 1 : 0, weight: 1, units: "pt" },
      },
    });
    // Multi-paragraph text: first line bold where flagged, rest plain.
    cmds.push({
      command: "shape.text",
      params: {
        id: "$box_" + box.id,
        paragraphs: box.lines.map(([text, size, bold]) => ({
          align: box.id === "title" || box.id === "legend" ? 0 : 1,
          runs: [{ text, size, bold }],
        })),
      },
    });
  }
  for (const link of LINKS) {
    const style = link.kind === "underlay" ? UNDERLAY
      : link.kind === "peer" ? PEER
      : { color: HOST_VLANS[link.vlan], weight: 1, units: "pt", pattern: 1 };
    cmds.push({
      command: "connector.add",
      as: "ln_" + link.from + "_" + link.to,
      params: { from: "$box_" + link.from, to: "$box_" + link.to, line: style },
    });
    // Kill the default white fill behind connector text so labels read clean.
    cmds.push({ command: "format.fill", params: { id: "$ln_" + link.from + "_" + link.to, pattern: 0 } });
    if (link.label) {
      cmds.push({
        command: "shape.text",
        params: {
          id: "$ln_" + link.from + "_" + link.to,
          paragraphs: [{ align: 1, runs: [{ text: link.label, size: 7, color: "#404040" }] }],
        },
      });
    }
  }
  for (const lab of EXTRA_LABELS) {
    cmds.push({
      command: "shape.draw.rect",
      as: "lbl_" + lab.text.replace(/[^A-Za-z0-9]/g, "_"),
      params: {
        x: lab.x - 0.6, y: lab.y - 0.13, width: 1.2, height: 0.26,
        fill: { pattern: 0 }, line: { pattern: 0 },
      },
    });
    cmds.push({
      command: "shape.text",
      params: {
        id: "$lbl_" + lab.text.replace(/[^A-Za-z0-9]/g, "_"),
        paragraphs: [{ align: 1, runs: [{ text: lab.text, size: lab.size, color: lab.color }] }],
      },
    });
  }
  return cmds;
}

module.exports = { buildCommands, PAGE, BOXES, LINKS };

if (require.main === module) {
  // node scripts/build-topology-diagram.js > /tmp/commands.json
  process.stdout.write(JSON.stringify(buildCommands(), null, 1) + "\n");
}
