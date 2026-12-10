import { e } from "./views.js";

const ZONE_STYLE = {
  "III区": { color: "#1990d6", soft: "#e8f5fd" },
  "IV区": { color: "#e89228", soft: "#fff4e4" },
  "V区": { color: "#d9463e", soft: "#feeceb" },
  "互联网": { color: "#7956c8", soft: "#f2edff" },
};

const CENTER_POS = {
  tangxia: { x: 500, y: 295 },
  jidi: { x: 390, y: 455 },
  guizhou: { x: 610, y: 455 },
};

// Zone hub layout modeled directly after the South Grid "3+1+X" radial topology diagram
const ZONE_HUBS = [
  // 棠下 (top)
  { center: "tangxia", zone: "III区", x: 376, y: 215, angleStart: -162, angleEnd: -108, r: 162 },
  { center: "tangxia", zone: "IV区", x: 500, y: 175, angleStart: -130, angleEnd: -50, r: 145 },
  { center: "tangxia", zone: "V区", x: 624, y: 215, angleStart: -72, angleEnd: -8, r: 175 },
  { center: "tangxia", zone: "互联网", x: 695, y: 310, angleStart: -18, angleEnd: 12, r: 145 },
  // 基地 (bottom-left)
  { center: "jidi", zone: "互联网", x: 305, y: 315, angleStart: 168, angleEnd: 198, r: 145 },
  { center: "jidi", zone: "V区", x: 268, y: 435, angleStart: 142, angleEnd: 206, r: 185 },
  { center: "jidi", zone: "IV区", x: 332, y: 558, angleStart: 108, angleEnd: 176, r: 158 },
  { center: "jidi", zone: "III区", x: 448, y: 578, angleStart: 62, angleEnd: 116, r: 140 },
  // 贵州 (bottom-right)
  { center: "guizhou", zone: "III区", x: 732, y: 425, angleStart: -22, angleEnd: 28, r: 165 },
  { center: "guizhou", zone: "IV区", x: 676, y: 552, angleStart: 4, angleEnd: 74, r: 162 },
  { center: "guizhou", zone: "互联网", x: 558, y: 578, angleStart: 68, angleEnd: 102, r: 135 },
];

// Core business badges positioned along center <-> zone links (from customer PDF)
const BIZ_PINS = [
  { name: "电网管理平台", zone: "IV区", center: "tangxia", x: 452, y: 234 },
  { name: "95598", zone: "IV区", center: "tangxia", x: 548, y: 234 },
  { name: "南网在线", zone: "V区", center: "tangxia", x: 598, y: 274 },
  { name: "统一物联网", zone: "III区", center: "tangxia", x: 410, y: 262 },
  { name: "南网在线", zone: "V区", center: "jidi", x: 325, y: 392 },
  { name: "95598", zone: "IV区", center: "jidi", x: 336, y: 492 },
  { name: "电网管理平台", zone: "IV区", center: "jidi", x: 392, y: 518 },
  { name: "统一物联网", zone: "III区", center: "jidi", x: 446, y: 520 },
  { name: "统一物联网", zone: "III区", center: "guizhou", x: 660, y: 392 },
  { name: "电网管理平台", zone: "IV区", center: "guizhou", x: 654, y: 500 },
  { name: "南网在线", zone: "互联网", center: "guizhou", x: 576, y: 520 },
];

function toneColor(load, alerts) {
  if (alerts > 0 || load >= 85) return "#d9435f";
  if (load >= 70) return "#de8b1e";
  return "#19946b";
}

function tripleLine(p1, p2, active) {
  const dx = p2.x - p1.x, dy = p2.y - p1.y;
  const len = Math.hypot(dx, dy) || 1;
  const nx = -dy / len, ny = dx / len;
  const cls = active ? "topo-backbone active" : "topo-backbone";
  return [-5, 0, 5].map(offset =>
    `<line class="${cls}" x1="${(p1.x + nx * offset).toFixed(1)}" y1="${(p1.y + ny * offset).toFixed(1)}" x2="${(p2.x + nx * offset).toFixed(1)}" y2="${(p2.y + ny * offset).toFixed(1)}"/>`
  ).join("");
}

export function renderTopologySvg(topo, selectedCenter, zoneFilter, bizFilter) {
  const centerMap = Object.fromEntries(topo.centers.map(c => [c.id, c]));
  const bizMap = Object.fromEntries(topo.businesses.map(b => [b.name, b]));
  const activeDispatch = topo.dispatches?.[0]?.status === "completed" ? topo.dispatches[0] : null;
  const parts = [];

  // 1. Inter-center triangular backbone trunks
  for (const link of topo.links) {
    const p1 = CENTER_POS[link.source_id], p2 = CENTER_POS[link.target_id];
    if (!p1 || !p2) continue;
    const isHot = activeDispatch && (
      (activeDispatch.source_center === link.source_id && activeDispatch.target_center === link.target_id) ||
      (activeDispatch.source_center === link.target_id && activeDispatch.target_center === link.source_id)
    );
    parts.push(tripleLine(p1, p2, isHot));
    const mx = (p1.x + p2.x) / 2, my = (p1.y + p2.y) / 2;
    const labelY = link.source_id === "jidi" && link.target_id === "guizhou" ? my + 16 : my - 6;
    parts.push(`<g class="topo-link-tag">
      <rect x="${mx - 44}" y="${labelY - 10}" width="88" height="19" rx="9.5"/>
      <text x="${mx}" y="${labelY + 3}">${link.rtt_ms}ms · ${Math.round(link.utilization)}%</text>
    </g>`);
  }

  // 2. Zone hubs + provincial leaf nodes
  for (const hub of ZONE_HUBS) {
    const dimmed = (zoneFilter && hub.zone !== zoneFilter) ||
      (bizFilter && bizMap[bizFilter] && bizMap[bizFilter].security_zone !== hub.zone && hub.zone !== "互联网");
    const style = ZONE_STYLE[hub.zone];
    const cp = CENTER_POS[hub.center];
    const leaves = topo.provinces?.[hub.zone] || [];
    const opacity = dimmed ? "0.2" : "1";

    parts.push(`<g opacity="${opacity}">`);
    parts.push(`<line x1="${cp.x}" y1="${cp.y}" x2="${hub.x}" y2="${hub.y}" stroke="${style.color}" stroke-width="2" stroke-opacity=".75"/>`);

    // Leaf lines & circles
    const count = leaves.length;
    leaves.forEach((leaf, idx) => {
      const t = count <= 1 ? 0.5 : idx / (count - 1);
      const deg = hub.angleStart + (hub.angleEnd - hub.angleStart) * t;
      const rad = deg * Math.PI / 180;
      const lx = Math.max(18, Math.min(982, hub.x + Math.cos(rad) * hub.r));
      const ly = Math.max(18, Math.min(722, hub.y + Math.sin(rad) * hub.r));
      parts.push(`<line x1="${hub.x}" y1="${hub.y}" x2="${lx.toFixed(1)}" y2="${ly.toFixed(1)}" stroke="${style.color}" stroke-width="1" stroke-opacity=".42"/>`);
      parts.push(`<circle cx="${lx.toFixed(1)}" cy="${ly.toFixed(1)}" r="10.5" fill="${style.color}"/>`);
      parts.push(`<text class="topo-leaf-text" x="${lx.toFixed(1)}" y="${(ly + 3).toFixed(1)}">${e(leaf.length > 3 ? leaf.slice(0, 3) : leaf)}</text>`);
    });

    // Zone hub circle
    parts.push(`<circle cx="${hub.x}" cy="${hub.y}" r="20" fill="${style.color}" stroke="#fff" stroke-width="2.5"/>`);
    parts.push(`<text class="topo-zone-text" x="${hub.x}" y="${hub.y + 4}">${e(hub.zone)}</text>`);
    parts.push(`</g>`);
  }

  // 3. Core business system pins
  for (const pin of BIZ_PINS) {
    const biz = bizMap[pin.name];
    const weight = biz?.allocations?.[pin.center];
    const dimmed = (bizFilter && pin.name !== bizFilter) || (zoneFilter && pin.zone !== zoneFilter);
    const active = bizFilter === pin.name;
    const label = weight !== undefined ? `${pin.name} ${Math.round(weight)}%` : pin.name;
    const width = Math.max(66, label.length * 8.6 + 14);
    parts.push(`<g class="topo-biz ${active ? "selected" : ""}" data-topo-business="${e(pin.name)}" opacity="${dimmed ? ".2" : "1"}" role="button" tabindex="0">
      <rect x="${(pin.x - width / 2).toFixed(1)}" y="${pin.y - 11}" width="${width.toFixed(1)}" height="22" rx="11"/>
      <text x="${pin.x}" y="${pin.y + 3.5}">${e(label)}</text>
    </g>`);
  }

  // 4. Three Core Centers (棠下 / 基地 / 贵州)
  for (const [id, pos] of Object.entries(CENTER_POS)) {
    const c = centerMap[id];
    if (!c) continue;
    const ring = toneColor(c.composite_load, c.active_alerts);
    const isSel = selectedCenter === id;
    const sigBadge = c.grid_signal === "peak_shaving"
      ? { text: "削峰", bg: "#fff0db", fg: "#ad5d07" }
      : c.grid_signal === "valley_filling"
        ? { text: "填谷", bg: "#e5f8ef", fg: "#117a57" }
        : null;
    parts.push(`<g class="topo-center ${isSel ? "selected" : ""}" data-topo-center="${e(id)}" role="button" tabindex="0" aria-label="${e(c.name)}">
      ${isSel ? `<circle cx="${pos.x}" cy="${pos.y}" r="42" fill="#674bf020" stroke="#674bf0" stroke-width="2" stroke-dasharray="4 3"/>` : ""}
      <circle cx="${pos.x}" cy="${pos.y}" r="34" fill="#fff" stroke="${ring}" stroke-width="4"/>
      <text class="topo-center-name" x="${pos.x}" y="${pos.y - 5}">${e(c.short_name)}</text>
      <text class="topo-center-load" x="${pos.x}" y="${pos.y + 11}" fill="${ring}">${c.composite_load}%</text>
      <text class="topo-center-sub" x="${pos.x}" y="${pos.y + 23}">绿电 ${Math.round(c.green_ratio)}%</text>
      ${sigBadge ? `<rect x="${pos.x + 18}" y="${pos.y - 36}" width="32" height="16" rx="8" fill="${sigBadge.bg}" stroke="${sigBadge.fg}" stroke-width=".8"/>
        <text class="topo-sig-text" x="${pos.x + 34}" y="${pos.y - 25}" fill="${sigBadge.fg}">${sigBadge.text}</text>` : ""}
    </g>`);
  }

  return `<svg class="topo-svg" viewBox="0 0 1000 740" role="img" aria-label="南方电网 3+1+X 分布式多元算力网络拓扑图">${parts.join("")}</svg>`;
}
