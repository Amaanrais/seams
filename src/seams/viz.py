"""A standalone HTML map of the join graph: collections, references, hazards and join recipes.

No dependencies and no network: the data and the script are inlined in one file.
"""

from __future__ import annotations

import json
from itertools import permutations
from pathlib import Path
from typing import Any

from seams.models import Hazard, Reference
from seams.pipeline import pipeline_notes, render_pipeline
from seams.store import list_hazards, list_references, read_recipes, read_scan_header

DEMO_PAIR = ("orders", "feedback")


def _on_reference(h: Hazard, r: Reference) -> bool:
    return h.reference_id == r.id or (
        h.path is not None and h.collection == r.source_collection and h.path == r.source_path)


def map_data(store: Path) -> dict[str, Any]:
    """Everything the map shows, as plain JSON-ready data."""
    head = read_scan_header(store)
    refs = sorted(list_references(store), key=lambda r: r.id)
    hazards = list_hazards(store)

    on_refs: set[str] = set()
    references = []
    for r in refs:
        ids = [h.id for h in hazards if _on_reference(h, r)]
        on_refs.update(ids)
        references.append({
            "id": r.id, "from": r.source_collection, "to": r.target_collection,
            "field": r.source_path, "target_key": r.target_key, "confidence": r.confidence,
            "class": r.cls, "overlap": r.overlap, "cardinality": r.cardinality, "hazards": ids,
        })

    names = [c.name for c in head.collections]
    collections = [{
        "name": c.name, "doc_count": c.doc_count, "sampled": c.sampled,
        "hazards": [h.id for h in hazards if h.collection == c.name and h.id not in on_refs],
    } for c in head.collections]

    recipes: dict[str, Any] = {}
    for a, b in permutations(names, 2):
        search = read_recipes(store, a, b)
        if not search.paths:
            continue
        recipes[f"{a}|{b}"] = {"ambiguous": search.ambiguous, "paths": [{
            "refs": [s.reference_id for s in p.steps],
            "nodes": [p.start] + [s.to_collection for s in p.steps],
            "cost": p.cost, "meaning": p.meaning, "rows": p.est_rows_per_start,
            "hazards": sorted({t for s in p.steps for t in s.hazards}),
            "steps": [{"from": s.from_collection, "to": s.to_collection, "local": s.local_field,
                       "foreign": s.foreign_field, "meaning": s.meaning, "hazards": s.hazards}
                      for s in p.steps],
            "pipeline": render_pipeline(p, hazards),
            "notes": pipeline_notes(p, hazards),
        } for p in search.paths]}

    return {
        "source": head.source, "scanned_at": head.scanned_at, "sample_size": head.sample_size,
        "collections": collections, "references": references,
        "hazards": {h.id: {"type": h.type, "severity": h.severity, "collection": h.collection,
                           "path": h.path, "count": h.count, "ratio": h.ratio,
                           "guidance": h.guidance, "aliases": h.aliases} for h in hazards},
        "recipes": recipes,
        "default_pair": list(DEMO_PAIR) if set(DEMO_PAIR) <= set(names) else None,
    }


def render_html(store: Path) -> str:
    """The map as one self-contained HTML page."""
    data = json.dumps(map_data(store), sort_keys=True).replace("</", "<\\/")
    return _PAGE.replace("/*DATA*/null", data)


_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Seams join map</title>
<style>
:root { --ink:#1d2433; --muted:#6b7385; --line:#c9ced8; --bg:#f7f6f2; --card:#fff;
        --red:#d33f49; --orange:#e08a1e; --yellow:#c9a227; --blue:#3a6ea5; }
* { box-sizing: border-box; }
body { margin:0; font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; color:var(--ink); background:var(--bg); }
header { padding:16px 24px 8px; display:flex; gap:24px; align-items:baseline; flex-wrap:wrap; }
h1 { font-size:20px; margin:0; }
.sub { color:var(--muted); }
.chips { display:flex; gap:8px; flex-wrap:wrap; }
.chip { background:var(--card); border:1px solid var(--line); border-radius:999px; padding:2px 10px; font-size:12px; }
main { display:grid; grid-template-columns:minmax(0,1fr) 380px; gap:16px; padding:8px 24px 24px; height:calc(100vh - 64px); }
#stage { background:var(--card); border:1px solid var(--line); border-radius:10px; position:relative; overflow:hidden; }
svg { width:100%; height:100%; display:block; user-select:none; }
aside { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; overflow:auto; }
aside h2 { font-size:15px; margin:0 0 8px; }
aside h3 { font-size:13px; margin:16px 0 6px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }
select, button { font:inherit; padding:4px 6px; border:1px solid var(--line); border-radius:6px; background:#fff; color:var(--ink); }
button { cursor:pointer; }
.row { display:flex; gap:6px; align-items:center; flex-wrap:wrap; }
pre { background:#f3f4f7; border-radius:6px; padding:10px; font-size:11.5px; overflow:auto; max-height:320px; }
.cand { border:1px solid var(--line); border-radius:8px; padding:6px 10px; margin:6px 0; cursor:pointer; font-size:13px; }
.cand.on { border-color:var(--blue); box-shadow:0 0 0 2px #3a6ea533; }
.tag { display:inline-block; font-size:11px; border-radius:4px; padding:0 6px; margin-right:4px; color:#fff; }
.t-MIXED_TYPE { background:var(--red); } .t-ORPHAN { background:var(--orange); }
.t-NAMING_DRIFT, .t-ARRAY_INDEX { background:#7a5fb0; } .t-UNREFERENCED, .t-LOW_CONFIDENCE { background:#8a93a6; }
.hz { border-left:3px solid var(--line); padding:2px 0 2px 8px; margin:6px 0; }
.hz.high { border-color:var(--red); } .hz.medium { border-color:var(--orange); }
.warn { background:#fff6e5; border:1px solid #f0d49a; border-radius:6px; padding:6px 8px; font-size:12.5px; }
.legend { position:absolute; left:12px; bottom:10px; background:#ffffffe6; border:1px solid var(--line); border-radius:8px; padding:6px 10px; font-size:12px; }
.legend span { display:inline-flex; align-items:center; gap:5px; margin-right:12px; }
.legend i { display:inline-block; width:22px; height:0; border-top:3px solid; }
.node circle { fill:#fff; stroke:var(--ink); stroke-width:1.5; cursor:grab; }
.node.hazard circle { stroke:var(--red); stroke-width:3; }
.node text { font-size:12px; font-weight:600; pointer-events:none; paint-order:stroke; stroke:#fff; stroke-width:4px; }
.edge path { fill:none; stroke-width:2; cursor:pointer; }
.edge text { font-size:11px; fill:#4a5263; paint-order:stroke; stroke:#fff; stroke-width:3px; cursor:pointer; }
.edge.weak path { stroke-dasharray:5 4; }
.dim { opacity:.15; }
.hot path { stroke-width:4.5; } .hot text { font-weight:700; fill:var(--ink); }
.hot circle { stroke:var(--blue); stroke-width:3.5; }
.sel path { stroke-width:4.5; } .sel circle { stroke-width:3.5; }
</style>
</head>
<body>
<header>
  <h1>Seams join map</h1>
  <div class="sub" id="sub"></div>
  <div class="chips" id="chips"></div>
</header>
<main>
  <div id="stage">
    <svg id="svg" viewBox="0 0 1000 680" preserveAspectRatio="xMidYMid meet"></svg>
    <div class="legend">
      <span><i style="border-color:#8a93a6"></i>reference</span>
      <span><i style="border-color:var(--red)"></i>mixed id types</span>
      <span><i style="border-color:var(--orange)"></i>orphans</span>
      <span><i style="border-color:#8a93a6;border-top-style:dashed"></i>weak</span>
      <span>red ring: collection hazard</span>
    </div>
  </div>
  <aside>
    <h2>Find a join</h2>
    <div class="row">
      <select id="from"></select> &rarr; <select id="to"></select>
      <button id="swap" title="Swap">&#8646;</button>
      <button id="clear">Clear</button>
    </div>
    <div id="panel"></div>
  </aside>
</main>
<script>
const DATA = /*DATA*/null;
const NS = "http://www.w3.org/2000/svg";
const COLORS = { MIXED_TYPE: "#d33f49", ORPHAN: "#e08a1e", LOW_CONFIDENCE: "#c9a227", none: "#8a93a6" };
const W = 1000, H = 680;
const byName = Object.fromEntries(DATA.collections.map(c => [c.name, c]));
const refById = Object.fromEntries(DATA.references.map(r => [r.id, r]));

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  for (const k of kids) e.append(k);
  return e;
}
function sv(tag, attrs) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  return e;
}
const pct = x => (100 * x).toFixed(1) + "%";
function edgeColor(r) {
  const types = r.hazards.map(id => DATA.hazards[id].type);
  for (const t of ["MIXED_TYPE", "ORPHAN", "LOW_CONFIDENCE"]) if (types.includes(t)) return COLORS[t];
  return COLORS.none;
}

// Header
document.getElementById("sub").textContent =
  `${DATA.source} · scanned ${DATA.scanned_at} · sample ${DATA.sample_size} docs per collection`;
const nHaz = Object.keys(DATA.hazards).length;
for (const t of [`${DATA.collections.length} collections`, `${DATA.references.length} references`, `${nHaz} hazards`])
  document.getElementById("chips").append(el("span", { class: "chip" }, t));

// Deterministic force layout
const nodes = DATA.collections.map((c, i) => {
  const a = 2 * Math.PI * i / DATA.collections.length;
  return { name: c.name, x: W / 2 + 240 * Math.cos(a), y: H / 2 + 240 * Math.sin(a) };
});
const pos = Object.fromEntries(nodes.map(n => [n.name, n]));
const maxDocs = Math.max(...DATA.collections.map(c => c.doc_count), 1);
const radius = name => 16 + 14 * Math.sqrt(byName[name].doc_count / maxDocs);
(function layout() {
  const iters = 600;
  for (let it = 0; it < iters; it++) {
    const temp = 40 * (1 - it / iters) + 1;
    const f = Object.fromEntries(nodes.map(n => [n.name, [0, 0]]));
    for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
      const a = nodes[i], b = nodes[j];
      let dx = a.x - b.x, dy = a.y - b.y, d = Math.hypot(dx, dy) || 1;
      const rep = 90000 / (d * d);
      f[a.name][0] += rep * dx / d; f[a.name][1] += rep * dy / d;
      f[b.name][0] -= rep * dx / d; f[b.name][1] -= rep * dy / d;
    }
    for (const r of DATA.references) {
      const a = pos[r.from], b = pos[r.to];
      let dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1;
      const att = (d - 190) * 0.06;
      f[a.name][0] += att * dx / d; f[a.name][1] += att * dy / d;
      f[b.name][0] -= att * dx / d; f[b.name][1] -= att * dy / d;
    }
    for (const n of nodes) {
      f[n.name][0] += (W / 2 - n.x) * 0.02; f[n.name][1] += (H / 2 - n.y) * 0.02;
      const [fx, fy] = f[n.name], m = Math.hypot(fx, fy) || 1, s = Math.min(m, temp) / m;
      n.x += fx * s; n.y += fy * s;
    }
  }
  const xs = nodes.map(n => n.x), ys = nodes.map(n => n.y), pad = 70;
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const k = Math.min((W - 2 * pad) / ((x1 - x0) || 1), (H - 2 * pad) / ((y1 - y0) || 1));
  for (const n of nodes) {
    n.x = pad + (n.x - x0) * k + (W - 2 * pad - (x1 - x0) * k) / 2;
    n.y = pad + (n.y - y0) * k + (H - 2 * pad - (y1 - y0) * k) / 2;
  }
})();

// SVG
const svg = document.getElementById("svg");
const defs = sv("defs");
for (const [key, color] of Object.entries(COLORS)) {
  const m = sv("marker", { id: "arrow-" + key, viewBox: "0 0 10 10", refX: 9, refY: 5,
                           markerWidth: 11, markerHeight: 11, markerUnits: "userSpaceOnUse", orient: "auto-start-reverse" });
  m.append(sv("path", { d: "M0,0 L10,5 L0,10 z", fill: color }));
  defs.append(m);
}
svg.append(defs);
const edgeLayer = sv("g"), nodeLayer = sv("g");
svg.append(edgeLayer, nodeLayer);

const edgeEls = {}, nodeEls = {};
for (const r of DATA.references) {
  const color = edgeColor(r);
  const key = Object.keys(COLORS).find(k => COLORS[k] === color);
  const g = sv("g", { class: "edge" + (r.class === "weak" ? " weak" : "") });
  const path = sv("path", { stroke: color, "marker-end": `url(#arrow-${key})` });
  const label = sv("text", { "text-anchor": "middle" });
  label.textContent = `${r.field} ${r.confidence.toFixed(2)}`;
  const title = sv("title");
  title.textContent = `${r.from}.${r.field} → ${r.to}.${r.target_key}`;
  g.append(path, label, title);
  g.addEventListener("click", ev => { ev.stopPropagation(); showReference(r); });
  edgeLayer.append(g);
  edgeEls[r.id] = { g, path, label };
}
for (const n of nodes) {
  const c = byName[n.name];
  const g = sv("g", { class: "node" + (c.hazards.length ? " hazard" : "") });
  const circle = sv("circle", { r: radius(n.name) });
  const text = sv("text", { "text-anchor": "middle" });
  text.textContent = n.name;
  g.append(circle, text);
  nodeLayer.append(g);
  nodeEls[n.name] = { g, circle, text };
  let drag = null;
  g.addEventListener("pointerdown", ev => {
    const p = svg.createSVGPoint(); p.x = ev.clientX; p.y = ev.clientY;
    const q = p.matrixTransform(svg.getScreenCTM().inverse());
    drag = { dx: n.x - q.x, dy: n.y - q.y, moved: false };
    g.setPointerCapture(ev.pointerId);
  });
  g.addEventListener("pointermove", ev => {
    if (!drag) return;
    const p = svg.createSVGPoint(); p.x = ev.clientX; p.y = ev.clientY;
    const q = p.matrixTransform(svg.getScreenCTM().inverse());
    n.x = q.x + drag.dx; n.y = q.y + drag.dy; drag.moved = true;
    draw();
  });
  let moved = false;
  g.addEventListener("pointerup", () => { moved = !!(drag && drag.moved); drag = null; });
  g.addEventListener("click", ev => { ev.stopPropagation(); if (!moved) showCollection(n.name); });
}
svg.addEventListener("click", () => clearHighlight());

function draw() {
  for (const r of DATA.references) {
    const a = pos[r.from], b = pos[r.to], e = edgeEls[r.id];
    const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1;
    const cx = (a.x + b.x) / 2 - dy / d * 24, cy = (a.y + b.y) / 2 + dx / d * 24;
    const u = (px, py, qx, qy) => { const l = Math.hypot(qx - px, qy - py) || 1; return [(qx - px) / l, (qy - py) / l]; };
    const [sx, sy] = u(a.x, a.y, cx, cy), [tx, ty] = u(b.x, b.y, cx, cy);
    const ra = radius(r.from), rb = radius(r.to) + 3;
    const p0 = [a.x + sx * ra, a.y + sy * ra], p2 = [b.x + tx * rb, b.y + ty * rb];
    e.path.setAttribute("d", `M${p0[0]},${p0[1]} Q${cx},${cy} ${p2[0]},${p2[1]}`);
    e.label.setAttribute("x", 0.25 * p0[0] + 0.5 * cx + 0.25 * p2[0]);
    e.label.setAttribute("y", 0.25 * p0[1] + 0.5 * cy + 0.25 * p2[1] - 4);
  }
  for (const n of nodes) {
    const e = nodeEls[n.name];
    e.circle.setAttribute("cx", n.x); e.circle.setAttribute("cy", n.y);
    e.text.setAttribute("x", n.x); e.text.setAttribute("y", n.y + radius(n.name) + 15);
  }
}
draw();

// Highlighting
function clearHighlight() {
  for (const e of Object.values(edgeEls)) e.g.classList.remove("dim", "hot", "sel");
  for (const e of Object.values(nodeEls)) e.g.classList.remove("dim", "hot", "sel");
}
function highlight(refIds, names, cls) {
  clearHighlight();
  for (const [id, e] of Object.entries(edgeEls)) e.g.classList.add(refIds.includes(id) ? cls : "dim");
  for (const [name, e] of Object.entries(nodeEls)) e.g.classList.add(names.includes(name) ? cls : "dim");
}

// Panel
const panel = document.getElementById("panel");
function hazardBlock(id) {
  const h = DATA.hazards[id];
  const where = h.path ? `${h.collection}.${h.path}` : h.collection;
  const stats = h.count ? ` · ${h.count} docs, ${pct(h.ratio)}` : "";
  const aliases = h.aliases && h.aliases.length ? ` · names: ${h.aliases.join(", ")}` : "";
  return el("div", { class: "hz " + h.severity },
    el("span", { class: "tag t-" + h.type }, h.type), `${where}${stats}${aliases}`,
    el("div", { class: "sub" }, h.guidance));
}
function showCollection(name) {
  const c = byName[name];
  const out = DATA.references.filter(r => r.from === name), inn = DATA.references.filter(r => r.to === name);
  highlight([...out, ...inn].map(r => r.id), [name, ...out.map(r => r.to), ...inn.map(r => r.from)], "sel");
  const own = DATA.references.filter(r => r.from === name).flatMap(r => r.hazards);
  panel.replaceChildren(
    el("h3", {}, "Collection"), el("h2", {}, name),
    el("div", { class: "sub" }, `${c.doc_count} documents, ${c.sampled} sampled`),
    el("h3", {}, "Points to"),
    ...(out.length ? out.map(r => el("div", {}, `${r.field} → ${r.to} (${r.confidence.toFixed(2)})`)) : [el("div", { class: "sub" }, "nothing")]),
    el("h3", {}, "Pointed at by"),
    ...(inn.length ? inn.map(r => el("div", {}, `${r.from}.${r.field} (${r.confidence.toFixed(2)})`)) : [el("div", { class: "sub" }, "nothing")]),
    el("h3", {}, "Hazards"),
    ...([...c.hazards, ...own].length ? [...c.hazards, ...own].map(hazardBlock) : [el("div", { class: "sub" }, "none")]));
}
function showReference(r) {
  highlight([r.id], [r.from, r.to], "sel");
  panel.replaceChildren(
    el("h3", {}, "Reference"), el("h2", {}, `${r.from}.${r.field} → ${r.to}.${r.target_key}`),
    el("div", {}, `confidence ${r.confidence.toFixed(2)} (${r.class}) · ${pct(r.overlap)} of values resolve · ${r.cardinality}`),
    el("h3", {}, "Hazards"),
    ...(r.hazards.length ? r.hazards.map(hazardBlock) : [el("div", { class: "sub" }, "none")]));
}

const fromSel = document.getElementById("from"), toSel = document.getElementById("to");
for (const s of [fromSel, toSel]) for (const c of DATA.collections) s.append(el("option", { value: c.name }, c.name));
function showJoin(pick) {
  const a = fromSel.value, b = toSel.value, rec = DATA.recipes[`${a}|${b}`];
  if (a === b || !rec) {
    clearHighlight();
    panel.replaceChildren(el("p", { class: "sub" }, a === b ? "Pick two different collections." : `No join route from ${a} to ${b}.`));
    return;
  }
  const kids = [];
  if (rec.ambiguous) kids.push(el("p", { class: "warn" },
    `${rec.paths.length} candidate routes, at least two of about the same cost. They return different rows: read each meaning and pick the one that matches your question.`));
  const cards = rec.paths.map((p, i) => {
    const card = el("div", { class: "cand" },
      el("div", {}, el("b", {}, `${i + 1}. `), p.nodes.join(" → ")),
      el("div", { class: "sub" }, `${p.nodes.length - 1} hops · cost ${p.cost.toFixed(2)} · ~${p.rows.toFixed(1)} rows each${!rec.ambiguous && i === 0 ? " · recommended" : ""}`),
      el("div", {}, ...p.hazards.map(t => el("span", { class: "tag t-" + t }, t))),
      el("div", { class: "sub" }, p.meaning.split(" (")[0]));
    card.addEventListener("click", () => select(i));
    return card;
  });
  const detail = el("div");
  kids.push(...cards, detail);
  panel.replaceChildren(...kids);
  function select(i) {
    const p = rec.paths[i];
    cards.forEach((c, j) => c.classList.toggle("on", j === i));
    highlight(p.refs, p.nodes, "hot");
    detail.replaceChildren(
      el("h3", {}, "What this route returns"),
      el("div", {}, p.meaning.split(" Route:")[0]),
      el("h3", {}, "Steps"),
      ...p.steps.map(s => el("div", {}, `${s.from}.${s.local} = ${s.to}.${s.foreign}`,
        ...s.hazards.map(t => el("span", { class: "tag t-" + t, style: "margin-left:6px" }, t)))),
      el("h3", {}, "Pipeline"), el("div", { class: "sub" }, `db.${a}.aggregate(...)`),
      el("pre", {}, JSON.stringify(p.pipeline, null, 2)),
      ...p.notes.map(n => el("p", { class: "warn" }, n)));
  }
  let start = pick ?? 0;
  if (pick === undefined && rec.ambiguous) {
    const narrow = rec.paths.findIndex(p => p.meaning.includes("narrow"));
    if (narrow >= 0) start = narrow;
  }
  select(start);
}
fromSel.addEventListener("change", () => showJoin());
toSel.addEventListener("change", () => showJoin());
document.getElementById("swap").addEventListener("click", () => {
  [fromSel.value, toSel.value] = [toSel.value, fromSel.value]; showJoin();
});
document.getElementById("clear").addEventListener("click", () => {
  clearHighlight(); panel.replaceChildren(el("p", { class: "sub" }, "Click a collection or an arrow, or pick two collections above."));
});
if (DATA.default_pair) {
  [fromSel.value, toSel.value] = DATA.default_pair; showJoin();
} else {
  panel.replaceChildren(el("p", { class: "sub" }, "Click a collection or an arrow, or pick two collections above."));
}
</script>
</body>
</html>
"""
