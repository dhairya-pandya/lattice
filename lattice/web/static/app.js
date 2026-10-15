(() => {
  const app = document.getElementById("app");
  const org = app.dataset.org;
  const off = new Set((app.dataset.off || "").split(",").filter(Boolean));
  const active = new Set([...document.querySelectorAll(".chip")].map(c => c.dataset.label).filter(l => !off.has(l)));
  const $ = (s, r = document) => r.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  let cy;
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

  document.querySelectorAll(".chip").forEach(c => {
    c.classList.toggle("on", active.has(c.dataset.label));
    c.onclick = () => {
      const l = c.dataset.label;
      active.has(l) ? active.delete(l) : active.add(l);
      c.classList.toggle("on", active.has(l));
      loadGraph();
    };
  });

  document.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
    document.querySelectorAll(".tabs button").forEach(x => x.classList.toggle("on", x === b));
    document.querySelectorAll(".panel").forEach(p => p.classList.toggle("hidden", p.id !== "tab-" + b.dataset.tab));
  });

  const LABELLED = 14;   // always label the N most connected nodes; the rest label on hover
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const colorOf = l => css("--c-" + l) || "#8C96A3";
  const font = "Overpass, system-ui, sans-serif";
  function style() {
    const ink = css("--ink"), surface = css("--surface"), paper = css("--paper");
    const src = e => colorOf(e.source().data("label"));
    return [
      { selector: "node", style: { "background-color": surface, label: "", color: ink, "font-family": font, "font-weight": 600, "font-size": 11,
          "text-valign": "bottom", "text-margin-y": 4, "text-wrap": "ellipsis", "text-max-width": 120, width: "data(size)", height: "data(size)",
          "border-width": 3, "border-color": n => colorOf(n.data("label")), "min-zoomed-font-size": 6,
          "text-background-color": paper, "text-background-opacity": .8, "text-background-padding": 2, "text-background-shape": "roundrectangle" } },
      { selector: "node.big, node.hover, node.hl, node:selected", style: { label: "data(name)" } },
      { selector: "node.hover", style: { "z-index": 100, "border-color": ink } },
      { selector: "edge", style: { width: 2.5, "line-color": src, "curve-style": "bezier", opacity: .55, "line-cap": "round" } },
      { selector: "edge.nbr", style: { opacity: 1, label: "data(rel)", "font-family": font, "font-size": 10, color: ink, "text-background-color": paper,
          "text-background-opacity": .9, "text-background-padding": 2, "text-rotation": "autorotate" } },
      { selector: ".dim", style: { opacity: .12, label: "" } },
      { selector: ".faded", style: { opacity: .12, label: "", events: "no" } },
      { selector: "edge.hl", style: { width: 6, "line-color": src, opacity: 1, label: "data(rel)", "font-family": font, "font-size": 11, "font-weight": 600,
          color: ink, "text-background-color": paper, "text-background-opacity": .95, "text-background-padding": 3, "text-rotation": "autorotate", "z-index": 90 } },
      { selector: "node.hl", style: { "border-width": 4, "border-color": ink, opacity: 1, "z-index": 99 } },
      { selector: "node:selected", style: { "border-width": 4, "border-color": ink } },
    ];
  }

  let hasFcose = false;
  try { if (window.cytoscapeFcose) { cytoscape.use(window.cytoscapeFcose); hasFcose = true; } } catch (_) {}

  function layout() {
    const opts = hasFcose
      ? { name: "fcose", quality: "default", animate: false, randomize: true, nodeRepulsion: 14000, idealEdgeLength: 90,
          edgeElasticity: .35, gravity: .35, gravityRange: 3.8, nodeSeparation: 90, packComponents: true, fit: true, padding: 30 }
      : { name: "cose", animate: false, nodeRepulsion: 9000, idealEdgeLength: 70, gravity: .6, numIter: 800, fit: true, padding: 24 };
    cy.layout(opts).run();
  }

  function labelBig() {
    cy.nodes().removeClass("big");
    cy.nodes().sort((a, b) => b.data("degree") - a.data("degree")).slice(0, LABELLED).addClass("big");
  }

  const focusBtn = $("#focus");
  let focusOn = true, lastHl = null;
  function applyFocus() {
    if (!cy) return;
    cy.elements().removeClass("dim faded");
    if (!lastHl || lastHl.empty()) return;
    const rest = cy.elements().not(lastHl);
    rest.addClass(focusOn ? "faded" : "dim");
    cy.animate({ fit: { eles: lastHl, padding: 70 }, duration: reduced() ? 0 : 400 });
  }
  focusBtn.onclick = () => {
    focusOn = !focusOn;
    focusBtn.classList.toggle("on", focusOn);
    focusBtn.setAttribute("aria-pressed", focusOn);
    applyFocus();
  };

  async function loadGraph() {
    const labels = [...active].join(",");
    const r = await fetch(`/api/orgs/${org}/graph?labels=${encodeURIComponent(labels || "Person")}&limit=400`);
    const g = await r.json();
    const els = [
      ...g.nodes.map(n => ({ data: { ...n, size: 12 + Math.min(Math.sqrt(n.degree) * 5, 34) } })),
      ...g.edges.map(e => ({ data: e })),
    ];
    if (!cy) {
      cy = cytoscape({ container: $("#cy"), elements: els, style: style(), wheelSensitivity: .25, minZoom: .1, maxZoom: 4 });
      cy.on("tap", "node", e => showDetail(e.target.data()));
      cy.on("mouseover", "node", e => { e.target.addClass("hover"); e.target.connectedEdges().addClass("nbr"); });
      cy.on("mouseout", "node", e => { e.target.removeClass("hover"); e.target.connectedEdges().removeClass("nbr"); });
      cy.on("tap", e => { if (e.target === cy) $("#detail").classList.add("hidden"); });
      matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => cy.style(style()));
    } else { cy.elements().remove(); cy.add(els); }
    lastHl = null;
    labelBig();
    layout();
    $("#graphnote").textContent = `${g.nodes.length} of ${g.total} nodes${g.capped ? " (capped, most connected first)" : ""}`;
  }

  async function showDetail(n) {
    const box = $("#detail");
    box.classList.remove("hidden");
    box.innerHTML = `<p class="muted">Loading details.</p>`;
    const d = await (await fetch(`/api/orgs/${org}/node?label=${encodeURIComponent(n.label)}&key=${encodeURIComponent(n.key)}`)).json();
    const props = Object.entries(d.properties).filter(([k]) => !["key", "payload"].includes(k))
      .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(Array.isArray(v) ? v.join(", ") : String(v).slice(0, 300))}</dd>`).join("");
    const edges = d.edges.map(e => `<div class="edge">${e.direction === "out" ? "To" : "From"} <b>${esc(e.rel)}</b> ${esc(e.other.name)}
      <span class="muted">(${esc(e.other.label)})</span>${e.quote ? `<q>${esc(e.quote)}</q>` : ""}
      ${e.source ? `<span class="src">source: ${esc(e.source)}${e.confidence != null ? `, confidence ${e.confidence}` : ""}</span>` : ""}</div>`).join("");
    box.innerHTML = `<button class="x" aria-label="close">×</button><div class="lbl"><span class="bullet" style="--c:${colorOf(d.label)}"></span>${esc(d.label)}</div>
      <h3>${esc(d.name)}</h3><dl>${props}</dl><h4>Relationships (${d.edges.length})</h4>${edges || '<p class="muted">none</p>'}`;
    $(".x", box).onclick = () => box.classList.add("hidden");
  }

  function highlight(paths) {
    if (!cy) return;
    cy.elements().removeClass("hl dim faded");
    lastHl = null;
    if (!paths.length) return;
    const nid = n => `${n.label}|${n.key}`;
    const jit = () => (Math.random() - .5) * 90;
    const add = (n, other) => {   // nodes hidden by the label filter are added next to a visible neighbour
      if (!cy.getElementById(nid(n)).empty()) return;
      const o = cy.getElementById(nid(other)), c = cy.extent();
      const base = !o.empty() ? o.position() : { x: (c.x1 + c.x2) / 2, y: (c.y1 + c.y2) / 2 };
      cy.add({ data: { id: nid(n), label: n.label, key: n.key, name: n.name, size: 16, degree: 1 },
               position: { x: base.x + jit(), y: base.y + jit() } });
    };
    const hl = cy.collection();
    paths.forEach(p => {
      add(p.src, p.dst); add(p.dst, p.src);
      const eid = `${p.src.label}|${p.src.key}|${p.rel}|${p.dst.label}|${p.dst.key}`;
      if (cy.getElementById(eid).empty())
        cy.add({ data: { id: eid, source: nid(p.src), target: nid(p.dst), rel: p.rel } });
      hl.merge(cy.getElementById(eid)).merge(cy.getElementById(nid(p.src))).merge(cy.getElementById(nid(p.dst)));
    });
    hl.addClass("hl");
    lastHl = hl;
    applyFocus();
    if (!reduced()) {   // the one motion moment: draw the route edge by edge
      const es = hl.edges(), step = 600 / Math.max(es.length, 1);
      es.forEach((e, i) => {
        e.style({ width: 1, opacity: .15 });
        e.animate({ style: { width: 6, opacity: 1 } }, { duration: Math.max(step, 120), delay: i * step, complete: () => e.removeStyle("width opacity") });
      });
    }
  }

  document.body.addEventListener("htmx:afterSwap", e => {
    const j = e.detail.target.querySelector("script.hl");
    if (j) { try { highlight(JSON.parse(j.textContent)); } catch (_) {} }
  });
  document.body.addEventListener("ingested", loadGraph);
  $("#reset").onclick = () => { if (cy) { lastHl = null; cy.elements().removeClass("hl dim faded"); layout(); } };
  fetch(`/api/orgs/${org}/stats`).then(r => r.json()).then(st => {
    document.querySelectorAll("[data-count]").forEach(el => { el.textContent = st.nodes[el.dataset.count] ?? 0; });
  }).catch(() => {});
  loadGraph();
})();
