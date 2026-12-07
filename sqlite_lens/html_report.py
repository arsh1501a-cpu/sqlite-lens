"""Zero-CDN offline interactive HTML ERD, schema inspector, and advisor report."""

from __future__ import annotations

import html
import json
from typing import Any

from sqlite_lens.advisor import AdvisorReport
from sqlite_lens.models import DatabaseSchema, TableSchema


def _safe_json_for_html(payload: dict[str, Any]) -> str:
    """Serialize payload to JSON safe for embedding inside HTML <script> tags."""
    raw = json.dumps(payload, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _estimate_card_height(table: TableSchema) -> int:
    """Match client-side SVG card height so layout rows never overlap."""
    shown_cols = min(len(table.columns), 10)
    return 36 + shown_cols * 22 + (20 if len(table.columns) > 10 else 8)


def _compute_table_positions(schema: DatabaseSchema) -> dict[str, tuple[int, int]]:
    """Compute layered left-to-right ERD coordinates based on FK dependency depth."""
    tables = sorted(schema.tables.keys())
    if not tables:
        return {}

    lower_map = {t.lower(): t for t in tables}
    deps: dict[str, set[str]] = {t: set() for t in tables}
    for tname, tbl in schema.tables.items():
        for fk in tbl.foreign_keys:
            target = lower_map.get(fk.to_table.lower())
            if target and target != tname:
                deps[tname].add(target)

    depth: dict[str, int] = {}
    visiting: set[str] = set()

    def get_depth(name: str) -> int:
        if name in depth:
            return depth[name]
        if name in visiting:
            return 0
        visiting.add(name)
        parent_depths = [get_depth(p) + 1 for p in deps[name]]
        visiting.remove(name)
        d = max(parent_depths, default=0)
        depth[name] = d
        return d

    for t in tables:
        get_depth(t)

    layers: dict[int, list[str]] = {}
    for t in tables:
        layers.setdefault(depth[t], []).append(t)

    positions: dict[str, tuple[int, int]] = {}
    col_x_step = 320
    row_gap = 42
    for layer_idx in sorted(layers):
        layer_tables = layers[layer_idx]
        cursor_y = 48
        for tname in layer_tables:
            x = 48 + layer_idx * col_x_step
            positions[tname] = (x, cursor_y)
            cursor_y += _estimate_card_height(schema.tables[tname]) + row_gap

    return positions


def render_html_report(
    schema: DatabaseSchema,
    advisor: AdvisorReport | None = None,
    title: str | None = None,
) -> str:
    """Render a self-contained single-file HTML ERD and database report."""
    page_title = title or f"sqlite-lens — {schema.source}"
    escaped_title = html.escape(page_title)
    positions = _compute_table_positions(schema)

    payload = {
        "title": page_title,
        "schema": schema.to_dict(),
        "positions": {k: {"x": v[0], "y": v[1]} for k, v in positions.items()},
        "advisor": advisor.to_dict() if advisor else None,
    }
    json_blob = _safe_json_for_html(payload)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{escaped_title}</title>
<style>
  :root {{
    --bg: #f6f7f9;
    --surface: #ffffff;
    --surface-alt: #f1f4f8;
    --border: #d8dee6;
    --border-strong: #b8c2d0;
    --ink: #141b29;
    --ink-muted: #526074;
    --accent: #1d4ed8;
    --accent-soft: #eff6ff;
    --pk: #047857;
    --pk-soft: #ecfdf5;
    --warn: #b45309;
    --warn-soft: #fffbeb;
    --crit: #b91c1c;
    --crit-soft: #fef2f2;
    --mono: 'Cascadia Code', 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
    --sans: 'Segoe UI', system-ui, -apple-system, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; height: 100%; background: var(--bg); color: var(--ink); font-family: var(--sans); font-size: 13px; }}
  .app {{ display: grid; grid-template-rows: 52px 1fr; height: 100vh; overflow: hidden; }}
  header {{
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding: 0 18px; background: var(--surface); border-bottom: 1px solid var(--border);
  }}
  .brand {{ display: flex; align-items: center; gap: 10px; font-weight: 600; font-size: 14px; }}
  .brand-mark {{
    width: 24px; height: 24px; border-radius: 5px; background: var(--ink); color: #fff;
    display: grid; place-items: center; font-family: var(--mono); font-size: 11px;
  }}
  .meta-pills {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .pill {{
    padding: 3px 9px; border-radius: 4px; border: 1px solid var(--border);
    background: var(--surface-alt); font-family: var(--mono); font-size: 11px; color: var(--ink-muted);
  }}
  .pill.warn {{ background: var(--warn-soft); border-color: #fcd34d; color: var(--warn); }}
  .pill.ok {{ background: var(--pk-soft); border-color: #6ee7b7; color: var(--pk); }}
  .workspace {{ display: grid; grid-template-columns: 250px 1fr 370px; height: 100%; overflow: hidden; }}
  .sidebar, .inspector {{
    background: var(--surface); overflow-y: auto; display: flex; flex-direction: column;
  }}
  .sidebar {{ border-right: 1px solid var(--border); }}
  .inspector {{ border-left: 1px solid var(--border); }}
  .panel-head {{ padding: 12px 14px; border-bottom: 1px solid var(--border); display: flex; flex-direction: column; gap: 8px; }}
  .search-input {{
    width: 100%; padding: 7px 10px; border: 1px solid var(--border-strong); border-radius: 5px;
    font-family: var(--sans); font-size: 12px; background: var(--surface); color: var(--ink);
  }}
  .search-input:focus {{ outline: 2px solid var(--accent); outline-offset: -1px; }}
  .table-list {{ list-style: none; margin: 0; padding: 6px; }}
  .table-item {{
    display: flex; justify-content: space-between; align-items: center;
    padding: 7px 9px; border-radius: 5px; cursor: pointer; font-family: var(--mono); font-size: 12px;
  }}
  .table-item:hover {{ background: var(--surface-alt); }}
  .table-item.active {{ background: var(--accent-soft); color: var(--accent); font-weight: 600; }}
  .row-badge {{ font-size: 11px; color: var(--ink-muted); }}
  .canvas-wrap {{
    position: relative; overflow: hidden;
    background-color: var(--bg);
    background-image: radial-gradient(#cbd5e1 1px, transparent 1px);
    background-size: 20px 20px;
  }}
  .canvas-toolbar {{
    position: absolute; top: 12px; left: 12px; z-index: 5; display: flex; gap: 6px;
    background: var(--surface); border: 1px solid var(--border); padding: 4px; border-radius: 6px;
  }}
  .btn {{
    padding: 5px 10px; border: 1px solid var(--border); background: var(--surface);
    border-radius: 4px; cursor: pointer; font-size: 12px; color: var(--ink);
  }}
  .btn:hover {{ background: var(--surface-alt); }}
  svg#erd-svg {{ width: 100%; height: 100%; display: block; cursor: grab; }}
  svg#erd-svg:active {{ cursor: grabbing; }}
  .tabs {{ display: flex; border-bottom: 1px solid var(--border); background: var(--surface-alt); }}
  .tab-btn {{
    flex: 1; padding: 10px 8px; border: none; background: transparent; cursor: pointer;
    font-size: 12px; font-weight: 600; color: var(--ink-muted); border-bottom: 2px solid transparent;
  }}
  .tab-btn.active {{ color: var(--accent); border-bottom-color: var(--accent); background: var(--surface); }}
  .tab-body {{ padding: 14px; overflow-y: auto; flex: 1; }}
  .section-title {{ font-size: 12px; font-weight: 700; margin: 14px 0 8px; color: var(--ink); }}
  .section-title:first-child {{ margin-top: 0; }}
  .col-row {{
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 6px 8px; border-bottom: 1px solid var(--border); font-family: var(--mono); font-size: 12px;
  }}
  .tag {{
    display: inline-block; padding: 1px 5px; border-radius: 3px; font-size: 10px;
    font-family: var(--mono); font-weight: 600; margin-left: 4px;
  }}
  .tag-pk {{ background: var(--pk-soft); color: var(--pk); border: 1px solid #a7f3d0; }}
  .tag-fk {{ background: var(--accent-soft); color: var(--accent); border: 1px solid #bfdbfe; }}
  .tag-nn {{ background: var(--surface-alt); color: var(--ink-muted); border: 1px solid var(--border); }}
  pre.sql-box {{
    background: #0f172a; color: #e2e8f0; padding: 10px 12px; border-radius: 6px;
    font-family: var(--mono); font-size: 11px; overflow-x: auto; white-space: pre-wrap; margin: 6px 0;
  }}
  .finding-card {{
    border: 1px solid var(--border); border-left-width: 3px; border-radius: 5px;
    padding: 10px; margin-bottom: 10px; background: var(--surface);
  }}
  .finding-card.WARNING {{ border-left-color: var(--warn); }}
  .finding-card.CRITICAL {{ border-left-color: var(--crit); }}
  .finding-card.INFO {{ border-left-color: var(--accent); }}
  .finding-title {{ font-weight: 600; font-size: 12px; margin-bottom: 4px; }}
  .finding-detail {{ color: var(--ink-muted); font-size: 12px; line-height: 1.45; }}
  .stat-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }}
  .stat-box {{ border: 1px solid var(--border); border-radius: 5px; padding: 9px 10px; background: var(--surface-alt); }}
  .stat-label {{ font-size: 11px; color: var(--ink-muted); }}
  .stat-val {{ font-family: var(--mono); font-size: 14px; font-weight: 600; margin-top: 2px; }}
  @media (max-width: 1024px) {{
    .workspace {{ grid-template-columns: 1fr; grid-template-rows: auto 420px auto; overflow-y: auto; }}
    .app {{ height: auto; overflow: visible; }}
  }}
</style>
</head>
<body>
<div class="app">
  <header>
    <div class="brand">
      <div class="brand-mark">SL</div>
      <span id="hdr-title">sqlite-lens</span>
    </div>
    <div class="meta-pills" id="hdr-pills"></div>
  </header>
  <div class="workspace">
    <aside class="sidebar">
      <div class="panel-head">
        <input type="search" id="table-search" class="search-input" placeholder="Filter tables or columns..." />
      </div>
      <ul class="table-list" id="table-list"></ul>
    </aside>
    <main class="canvas-wrap">
      <div class="canvas-toolbar">
        <button class="btn" id="btn-zoom-in" type="button">Zoom +</button>
        <button class="btn" id="btn-zoom-out" type="button">Zoom -</button>
        <button class="btn" id="btn-fit" type="button">Reset view</button>
      </div>
      <svg id="erd-svg" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#1d4ed8"></path>
          </marker>
        </defs>
        <g id="viewport">
          <g id="edge-layer"></g>
          <g id="node-layer"></g>
        </g>
      </svg>
    </main>
    <aside class="inspector">
      <div class="tabs">
        <button class="tab-btn active" data-tab="schema" type="button">Inspector</button>
        <button class="tab-btn" data-tab="advisor" type="button">Advisor</button>
        <button class="tab-btn" data-tab="health" type="button">Health</button>
      </div>
      <div class="tab-body" id="tab-content"></div>
    </aside>
  </div>
</div>

<script id="lens-data" type="application/json">{json_blob}</script>
<script>
(() => {{
  const data = JSON.parse(document.getElementById("lens-data").textContent);
  const schema = data.schema;
  const advisor = data.advisor;
  const positions = data.positions || {{}};
  const tableNames = Object.keys(schema.tables || {{}}).sort();
  const tableLookup = {{}};
  for (const t of tableNames) tableLookup[t.toLowerCase()] = t;

  let selectedTable = tableNames[0] || null;
  let activeTab = "schema";
  let filterText = "";
  let viewState = {{ x: 0, y: 0, scale: 1 }};

  document.getElementById("hdr-title").textContent = data.title || "sqlite-lens";

  const hdrPills = document.getElementById("hdr-pills");
  function addPill(text, cls) {{
    const span = document.createElement("span");
    span.className = "pill" + (cls ? " " + cls : "");
    span.textContent = text;
    hdrPills.appendChild(span);
  }}
  addPill(tableNames.length + " tables");
  addPill(Object.keys(schema.views || {{}}).length + " views");
  addPill(Object.keys(schema.triggers || {{}}).length + " triggers");
  if (advisor) {{
    const warnCount = (advisor.findings || []).filter(f => f.severity !== "INFO").length;
    addPill(warnCount + " warnings", warnCount > 0 ? "warn" : "ok");
  }}
  addPill("SQLite " + schema.stats.sqlite_version);

  const svg = document.getElementById("erd-svg");
  const viewport = document.getElementById("viewport");
  const edgeLayer = document.getElementById("edge-layer");
  const nodeLayer = document.getElementById("node-layer");
  const tableListEl = document.getElementById("table-list");
  const tabContentEl = document.getElementById("tab-content");

  function applyTransform() {{
    viewport.setAttribute(
      "transform",
      "translate(" + viewState.x + "," + viewState.y + ") scale(" + viewState.scale + ")"
    );
  }}

  function cardDimensions(tbl) {{
    const shownCols = Math.min((tbl.columns || []).length, 10);
    return {{ w: 248, h: 36 + shownCols * 22 + (tbl.columns.length > 10 ? 20 : 8) }};
  }}

  function renderSidebar() {{
    tableListEl.textContent = "";
    const q = filterText.trim().toLowerCase();
    for (const tname of tableNames) {{
      const tbl = schema.tables[tname];
      const matchesTable = tname.toLowerCase().includes(q);
      const matchesCol = (tbl.columns || []).some(c => c.name.toLowerCase().includes(q));
      if (q && !matchesTable && !matchesCol) continue;

      const li = document.createElement("li");
      li.className = "table-item" + (tname === selectedTable ? " active" : "");
      const nameSpan = document.createElement("span");
      nameSpan.textContent = tname;
      const countSpan = document.createElement("span");
      countSpan.className = "row-badge";
      countSpan.textContent = tbl.row_count !== null && tbl.row_count !== undefined ? tbl.row_count + "r" : (tbl.columns.length + "c");
      li.appendChild(nameSpan);
      li.appendChild(countSpan);
      li.addEventListener("click", () => {{
        selectedTable = tname;
        activeTab = "schema";
        syncTabs();
        renderAll();
      }});
      tableListEl.appendChild(li);
    }}
  }}

  function renderEdges() {{
    edgeLayer.textContent = "";
    const svgNS = "http://www.w3.org/2000/svg";
    for (const tname of tableNames) {{
      const tbl = schema.tables[tname];
      const srcPos = positions[tname] || {{ x: 40, y: 40 }};
      const srcDim = cardDimensions(tbl);
      const pairCounts = {{}};

      for (const fk of (tbl.foreign_keys || [])) {{
        const targetName = tableLookup[String(fk.to_table || "").toLowerCase()];
        if (!targetName) continue;
        const dstTbl = schema.tables[targetName];
        const dstPos = positions[targetName] || {{ x: 40, y: 40 }};
        const dstDim = cardDimensions(dstTbl);

        const idx = pairCounts[targetName] || 0;
        pairCounts[targetName] = idx + 1;
        const yOff = idx * 14;
        const isHighlighted = selectedTable === tname || selectedTable === targetName;

        let dPath = "";
        if (tname === targetName) {{
          const sx = srcPos.x + srcDim.w;
          const sy = srcPos.y + 36 + yOff;
          dPath = "M " + sx + " " + sy + " C " + (sx + 60) + " " + (sy - 30) + ", " + (sx + 60) + " " + (sy + 45) + ", " + sx + " " + (sy + 20);
        }} else {{
          const srcCenter = srcPos.x + srcDim.w / 2;
          const dstCenter = dstPos.x + dstDim.w / 2;
          const goRight = dstCenter >= srcCenter;
          const x1 = goRight ? srcPos.x + srcDim.w : srcPos.x;
          const x2 = goRight ? dstPos.x : dstPos.x + dstDim.w;
          const y1 = srcPos.y + 42 + yOff;
          const y2 = dstPos.y + 42 + yOff;
          const dx = Math.max(46, Math.abs(x2 - x1) * 0.45) * (goRight ? 1 : -1);
          dPath = "M " + x1 + " " + y1 + " C " + (x1 + dx) + " " + y1 + ", " + (x2 - dx) + " " + y2 + ", " + x2 + " " + y2;
        }}

        const path = document.createElementNS(svgNS, "path");
        path.setAttribute("d", dPath);
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", isHighlighted ? "#1d4ed8" : "#94a3b8");
        path.setAttribute("stroke-width", isHighlighted ? "2.2" : "1.3");
        path.setAttribute("marker-end", "url(#arrow)");
        edgeLayer.appendChild(path);
      }}
    }}
  }}

  function renderDiagram() {{
    renderEdges();
    nodeLayer.textContent = "";
    const svgNS = "http://www.w3.org/2000/svg";
    const q = filterText.trim().toLowerCase();

    for (const tname of tableNames) {{
      const tbl = schema.tables[tname];
      const pos = positions[tname] || {{ x: 40, y: 40 }};
      const dim = cardDimensions(tbl);
      const isSelected = tname === selectedTable;
      const matches = !q || tname.toLowerCase().includes(q) || (tbl.columns || []).some(c => c.name.toLowerCase().includes(q));

      const g = document.createElementNS(svgNS, "g");
      g.setAttribute("transform", "translate(" + pos.x + "," + pos.y + ")");
      g.setAttribute("opacity", matches ? "1" : "0.28");
      g.style.cursor = "pointer";

      const rect = document.createElementNS(svgNS, "rect");
      rect.setAttribute("width", String(dim.w));
      rect.setAttribute("height", String(dim.h));
      rect.setAttribute("rx", "6");
      rect.setAttribute("fill", "#ffffff");
      rect.setAttribute("stroke", isSelected ? "#1d4ed8" : "#cbd5e1");
      rect.setAttribute("stroke-width", isSelected ? "2" : "1");
      g.appendChild(rect);

      // Header path with rounded top corners only
      const r = 6;
      const w = dim.w;
      const hh = 30;
      const header = document.createElementNS(svgNS, "path");
      header.setAttribute(
        "d",
        "M 0 " + r + " A " + r + " " + r + " 0 0 1 " + r + " 0 L " + (w - r) + " 0 A " + r + " " + r + " 0 0 1 " + w + " " + r + " L " + w + " " + hh + " L 0 " + hh + " Z"
      );
      header.setAttribute("fill", isSelected ? "#1d4ed8" : "#141b29");
      g.appendChild(header);

      const titleText = document.createElementNS(svgNS, "text");
      titleText.setAttribute("x", "10");
      titleText.setAttribute("y", "19");
      titleText.setAttribute("fill", "#ffffff");
      titleText.setAttribute("font-family", "ui-monospace, monospace");
      titleText.setAttribute("font-size", "12");
      titleText.setAttribute("font-weight", "600");
      titleText.textContent = tname.length > 26 ? tname.slice(0, 24) + "…" : tname;
      g.appendChild(titleText);

      const fkCols = new Set();
      for (const fk of (tbl.foreign_keys || [])) {{
        for (const fc of fk.from_cols) fkCols.add(fc);
      }}

      const shown = (tbl.columns || []).slice(0, 10);
      shown.forEach((col, idx) => {{
        const cy = 50 + idx * 22;
        const label = document.createElementNS(svgNS, "text");
        label.setAttribute("x", "10");
        label.setAttribute("y", String(cy));
        label.setAttribute("fill", col.pk > 0 ? "#047857" : (fkCols.has(col.name) ? "#1d4ed8" : "#141b29"));
        label.setAttribute("font-family", "ui-monospace, monospace");
        label.setAttribute("font-size", "11");
        const prefix = col.pk > 0 ? "PK " : (fkCols.has(col.name) ? "FK " : "   ");
        const cname = prefix + col.name;
        label.textContent = cname.length > 21 ? cname.slice(0, 19) + "…" : cname;
        g.appendChild(label);

        const typeTxt = document.createElementNS(svgNS, "text");
        typeTxt.setAttribute("x", String(dim.w - 10));
        typeTxt.setAttribute("y", String(cy));
        typeTxt.setAttribute("text-anchor", "end");
        typeTxt.setAttribute("fill", "#64748b");
        typeTxt.setAttribute("font-family", "ui-monospace, monospace");
        typeTxt.setAttribute("font-size", "10");
        typeTxt.textContent = (col.col_type || "ANY").slice(0, 12);
        g.appendChild(typeTxt);
      }});

      if (tbl.columns.length > 10) {{
        const more = document.createElementNS(svgNS, "text");
        more.setAttribute("x", "10");
        more.setAttribute("y", String(50 + 10 * 22));
        more.setAttribute("fill", "#64748b");
        more.setAttribute("font-size", "10");
        more.textContent = "+ " + (tbl.columns.length - 10) + " more columns";
        g.appendChild(more);
      }}

      g.addEventListener("mousedown", (ev) => {{
        if (ev.button !== 0) return;
        ev.stopPropagation();
        selectedTable = tname;
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origX = pos.x;
        const origY = pos.y;
        let moved = false;

        function onMove(mv) {{
          const dx = (mv.clientX - startX) / viewState.scale;
          const dy = (mv.clientY - startY) / viewState.scale;
          if (!moved && Math.abs(mv.clientX - startX) <= 3 && Math.abs(mv.clientY - startY) <= 3) return;
          moved = true;
          positions[tname] = {{ x: origX + dx, y: origY + dy }};
          g.setAttribute("transform", "translate(" + (origX + dx) + "," + (origY + dy) + ")");
          renderEdges();
        }}
        function onUp() {{
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          if (!moved) {{
            activeTab = "schema";
            syncTabs();
          }}
          renderAll();
        }}
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      }});

      nodeLayer.appendChild(g);
    }}
  }}

  function renderInspectorTab() {{
    tabContentEl.textContent = "";
    if (activeTab === "schema") {{
      if (!selectedTable || !schema.tables[selectedTable]) {{
        const p = document.createElement("p");
        p.textContent = "Select a table from the sidebar or ERD canvas.";
        tabContentEl.appendChild(p);
        return;
      }}
      const tbl = schema.tables[selectedTable];
      const h = document.createElement("div");
      h.className = "section-title";
      h.textContent = tbl.name + (tbl.row_count !== null && tbl.row_count !== undefined ? " (" + tbl.row_count + " rows)" : "");
      tabContentEl.appendChild(h);

      const fkCols = new Set();
      for (const fk of (tbl.foreign_keys || [])) {{
        for (const fc of fk.from_cols) fkCols.add(fc);
      }}

      for (const col of (tbl.columns || [])) {{
        const row = document.createElement("div");
        row.className = "col-row";
        const left = document.createElement("div");
        const nameEl = document.createElement("span");
        nameEl.textContent = col.name;
        left.appendChild(nameEl);
        if (col.pk > 0) {{
          const t = document.createElement("span"); t.className = "tag tag-pk"; t.textContent = "PK"; left.appendChild(t);
        }}
        if (fkCols.has(col.name)) {{
          const t = document.createElement("span"); t.className = "tag tag-fk"; t.textContent = "FK"; left.appendChild(t);
        }}
        if (col.notnull) {{
          const t = document.createElement("span"); t.className = "tag tag-nn"; t.textContent = "NN"; left.appendChild(t);
        }}
        const right = document.createElement("span");
        right.style.color = "#526074";
        right.textContent = col.col_type || "ANY";
        row.appendChild(left);
        row.appendChild(right);
        tabContentEl.appendChild(row);
      }}

      if ((tbl.indexes || []).length > 0) {{
        const ih = document.createElement("div");
        ih.className = "section-title";
        ih.textContent = "Indexes (" + tbl.indexes.length + ")";
        tabContentEl.appendChild(ih);
        for (const idx of tbl.indexes) {{
          const r = document.createElement("div");
          r.className = "col-row";
          const l = document.createElement("span");
          l.textContent = idx.name + (idx.unique ? " [UNIQUE]" : "");
          const cols = document.createElement("span");
          cols.style.color = "#526074";
          cols.textContent = "(" + idx.columns.map(c => c.name).join(", ") + ")";
          r.appendChild(l);
          r.appendChild(cols);
          tabContentEl.appendChild(r);
        }}
      }}

      const dh = document.createElement("div");
      dh.className = "section-title";
      dh.textContent = "DDL";
      tabContentEl.appendChild(dh);
      const pre = document.createElement("pre");
      pre.className = "sql-box";
      pre.textContent = tbl.sql;
      tabContentEl.appendChild(pre);
    }} else if (activeTab === "advisor") {{
      const findings = advisor ? (advisor.findings || []) : [];
      if (findings.length === 0) {{
        const p = document.createElement("p");
        p.textContent = "No schema or query-plan findings reported.";
        tabContentEl.appendChild(p);
      }} else {{
        for (const f of findings) {{
          const card = document.createElement("div");
          card.className = "finding-card " + f.severity;
          const title = document.createElement("div");
          title.className = "finding-title";
          title.textContent = "[" + f.severity + "] " + f.title;
          const detail = document.createElement("div");
          detail.className = "finding-detail";
          detail.textContent = f.detail;
          card.appendChild(title);
          card.appendChild(detail);
          if (f.suggestion_sql) {{
            const pre = document.createElement("pre");
            pre.className = "sql-box";
            pre.textContent = f.suggestion_sql;
            card.appendChild(pre);
          }}
          tabContentEl.appendChild(card);
        }}
      }}
      const qps = advisor ? (advisor.query_plans || []) : [];
      if (qps.length > 0) {{
        const qh = document.createElement("div");
        qh.className = "section-title";
        qh.textContent = "Query Plans (" + qps.length + ")";
        tabContentEl.appendChild(qh);
        for (const qp of qps) {{
          const card = document.createElement("div");
          card.className = "finding-card " + (qp.error || qp.has_full_scan ? "WARNING" : "INFO");
          const pre = document.createElement("pre");
          pre.className = "sql-box";
          pre.textContent = qp.sql;
          card.appendChild(pre);
          if (qp.error) {{
            const err = document.createElement("div");
            err.className = "finding-detail";
            err.textContent = "Error: " + qp.error;
            card.appendChild(err);
          }}
          for (const st of (qp.steps || [])) {{
            const d = document.createElement("div");
            d.className = "finding-detail";
            d.textContent = "• " + st.detail;
            card.appendChild(d);
          }}
          tabContentEl.appendChild(card);
        }}
      }}
    }} else if (activeTab === "health") {{
      const st = schema.stats;
      const grid = document.createElement("div");
      grid.className = "stat-grid";
      const items = [
        ["Page Size", st.page_size + " B"],
        ["Page Count", String(st.page_count)],
        ["Freelist Pages", String(st.freelist_count)],
        ["Journal Mode", st.journal_mode],
        ["Integrity Check", st.integrity_ok ? "OK" : "FAILED"],
        ["File Size", st.file_size_bytes + " B"],
      ];
      for (const [k, v] of items) {{
        const box = document.createElement("div");
        box.className = "stat-box";
        const lbl = document.createElement("div"); lbl.className = "stat-label"; lbl.textContent = k;
        const val = document.createElement("div"); val.className = "stat-val"; val.textContent = v;
        box.appendChild(lbl);
        box.appendChild(val);
        grid.appendChild(box);
      }}
      tabContentEl.appendChild(grid);

      const viewNames = Object.keys(schema.views || {{}}).sort();
      if (viewNames.length > 0) {{
        const vh = document.createElement("div");
        vh.className = "section-title";
        vh.textContent = "Views (" + viewNames.length + ")";
        tabContentEl.appendChild(vh);
        for (const vn of viewNames) {{
          const pre = document.createElement("pre");
          pre.className = "sql-box";
          pre.textContent = schema.views[vn].sql;
          tabContentEl.appendChild(pre);
        }}
      }}

      const trigNames = Object.keys(schema.triggers || {{}}).sort();
      if (trigNames.length > 0) {{
        const th = document.createElement("div");
        th.className = "section-title";
        th.textContent = "Triggers (" + trigNames.length + ")";
        tabContentEl.appendChild(th);
        for (const tn of trigNames) {{
          const pre = document.createElement("pre");
          pre.className = "sql-box";
          pre.textContent = schema.triggers[tn].sql;
          tabContentEl.appendChild(pre);
        }}
      }}
    }}
  }}

  function syncTabs() {{
    document.querySelectorAll(".tab-btn").forEach(btn => {{
      btn.classList.toggle("active", btn.dataset.tab === activeTab);
    }});
  }}

  function renderAll() {{
    renderSidebar();
    renderDiagram();
    renderInspectorTab();
    applyTransform();
  }}

  document.querySelectorAll(".tab-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      activeTab = btn.dataset.tab;
      syncTabs();
      renderInspectorTab();
    }});
  }});

  document.getElementById("table-search").addEventListener("input", (ev) => {{
    filterText = ev.target.value || "";
    renderSidebar();
    renderDiagram();
  }});

  document.getElementById("btn-zoom-in").addEventListener("click", () => {{
    viewState.scale = Math.min(2.5, viewState.scale * 1.15);
    applyTransform();
  }});
  document.getElementById("btn-zoom-out").addEventListener("click", () => {{
    viewState.scale = Math.max(0.35, viewState.scale / 1.15);
    applyTransform();
  }});
  document.getElementById("btn-fit").addEventListener("click", () => {{
    viewState = {{ x: 0, y: 0, scale: 1 }};
    applyTransform();
  }});

  svg.addEventListener("mousedown", (ev) => {{
    if (ev.button !== 0) return;
    const sx = ev.clientX;
    const sy = ev.clientY;
    const ox = viewState.x;
    const oy = viewState.y;
    function onMove(mv) {{
      viewState.x = ox + (mv.clientX - sx);
      viewState.y = oy + (mv.clientY - sy);
      applyTransform();
    }}
    function onUp() {{
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    }}
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }});

  renderAll();
}})();
</script>
</body>
</html>
"""
