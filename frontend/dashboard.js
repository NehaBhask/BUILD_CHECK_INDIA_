"use strict";
const API = "/api";
const LEVELS = ["HIGH", "MEDIUM", "LOW", "CONFLICTING", "MISSING"];
const QUADS = [
  ["Q1_AUTO_VERDICT", "Verdict stands", "Accept; keep in the audit sample."],
  ["Q2_CONFIRM_VERDICT", "Verdict, confirm measurement", "A reviewer checks the value against the drawing."],
  ["Q3_LIGHT_REVIEW", "Quick check", "Reviewer confirms or corrects the flagged value."],
  ["Q4_EXPERT_REVIEW", "Expert review required", "No decision until an expert has looked."],
];
const EDITABLE = ["setbacks.front", "setbacks.rear", "setbacks.left", "setbacks.right", "road.width", "plot.width",
  "plot.depth", "plot.area", "building.width", "building.depth", "building.footprint_area", "building.floor_count",
  "coverage", "far", "building_height_estimated"];

const $ = (s, r = document) => r.querySelector(s);
function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v);
  }
  kids.flat().forEach(c => n.append(c));
  return n;
}
const pct = v => (v == null ? "n/a" : Math.round(v * 100) + "%");
async function get(path, opts) {
  const r = await fetch(API + path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

function renderSummary(s) {
  $("#no-data").hidden = s.submissions > 0;
  const k = $("#kpis"); k.replaceChildren();
  const q = s.risk_quadrants, total = Object.values(q).reduce((a, b) => a + b, 0);
  const items = [
    [s.submissions, "plans analysed"],
    [pct(s.checks.decided_share), "of checks reached PASS or FAIL"],
    [pct(s.checks.uncertain_share), "of checks held back for data or review"],
    [pct(total ? (q.Q1_AUTO_VERDICT || 0) / total : null), "of checks need no human"],
    [s.near_threshold_checks, "checks close to their limit"],
  ];
  items.forEach(([n, label]) => k.append(el("div", { class: "kpi" }, el("b", { text: String(n) }), el("span", { text: label }))));

  const m = $("#matrix"); m.replaceChildren();
  // rows: reliable (Q1,Q2) over unreliable (Q3,Q4); columns: lower risk, higher risk
  [["Q1_AUTO_VERDICT", "Q2_CONFIRM_VERDICT"], ["Q3_LIGHT_REVIEW", "Q4_EXPERT_REVIEW"]].flat().forEach(id => {
    const [, title, action] = QUADS.find(x => x[0] === id);
    m.append(el("div", { class: "quad", "data-q": id },
      el("span", { class: "n", text: String(q[id] || 0) }), el("span", { class: "t", text: title }), el("span", { class: "a", text: action })));
  });

  const tb = $("#conf tbody"); tb.replaceChildren();
  Object.entries(s.field_confidence).sort().forEach(([field, dist]) => {
    const n = Object.values(dist).reduce((a, b) => a + b, 0);
    const bar = el("div", { class: "bar", role: "img", "aria-label": LEVELS.map(l => `${l} ${dist[l] || 0}`).join(", ") });
    LEVELS.forEach(l => { if (dist[l]) { const i = el("i", { class: "lv-" + l }); i.style.width = (100 * dist[l] / n) + "%"; bar.append(i); } });
    tb.append(el("tr", {}, el("td", { class: "chg", text: field }), el("td", {}, bar)));
  });
  $("#legend").replaceChildren(...LEVELS.map(l => el("span", {}, el("i", { class: "lv-" + l }), l.toLowerCase())));

  const fb = $("#fails tbody"); fb.replaceChildren();
  if (!s.top_failed_clauses.length) fb.append(el("tr", {}, el("td", { class: "empty", colspan: "3", text: "No failed checks recorded." })));
  s.top_failed_clauses.forEach(f => fb.append(el("tr", {}, el("td", { text: f.citation || "n/a" }), el("td", { class: "chg", text: f.field || "" }), el("td", { text: String(f.c) }))));
}

async function showTwin(id, btn) {
  document.querySelectorAll(".twin-btn").forEach(b => b.setAttribute("aria-pressed", String(b === btn)));
  const d = $("#twin-detail"); d.replaceChildren(el("p", { class: "empty", text: "Loading…" }));
  let hist;
  try { hist = (await get(`/twins/${encodeURIComponent(id)}`)).versions; }
  catch (e) { d.replaceChildren(el("p", { class: "empty", text: "Could not load this site: " + e.message })); return; }

  const tl = el("div", { class: "timeline" });
  hist.forEach(v => tl.append(el("div", { class: "tl-item" },
    el("b", { text: `Version ${v.version}: ${v.overall_status || "no status"}` }),
    el("small", { text: `${v.trigger.replace("_", " ")}${v.actor ? " by " + v.actor : ""}, ${v.ts}` }),
    el("small", { text: Object.entries(v.rule_counts).map(([k, n]) => `${n} ${k.toLowerCase().replace("_", " ")}`).join(", ") }))));

  const out = el("div", { id: "twin-out" });
  const parts = [el("h2", { text: `Site ${id}` }), tl];

  if (hist.length > 1) {
    const a = el("select", { id: "dfrom" }), b = el("select", { id: "dto" });
    hist.forEach(v => { a.append(el("option", { value: v.version, text: "v" + v.version })); b.append(el("option", { value: v.version, text: "v" + v.version })); });
    a.value = hist[0].version; b.value = hist[hist.length - 1].version;
    const go = el("button", { class: "btn", type: "button", text: "Compare versions" });
    go.onclick = async () => {
      try { renderDiff(out, await get(`/twins/${encodeURIComponent(id)}/diff?from=${a.value}&to=${b.value}`)); }
      catch (e) { out.replaceChildren(el("p", { class: "empty", text: e.message })); }
    };
    parts.push(el("div", { class: "row-ctl" }, el("label", {}, "From", a), el("label", {}, "To", b), go));
  }

  const f = el("select", { id: "wf" }); EDITABLE.forEach(x => f.append(el("option", { value: x, text: x })));
  const val = el("input", { id: "wv", type: "number", step: "any", min: "0", "aria-label": "New value" });
  const run = el("button", { class: "btn", type: "button", text: "Try this change" });
  run.onclick = async () => {
    if (val.value === "") { out.replaceChildren(el("p", { class: "empty", text: "Enter a value to try." })); return; }
    try {
      const r = await get(`/twins/${encodeURIComponent(id)}/whatif`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ updates: { [f.value]: { value: Number(val.value) } } }) });
      renderDiff(out, r.diff, "Not saved. This only shows what the change would do.");
    } catch (e) { out.replaceChildren(el("p", { class: "empty", text: e.message })); }
  };
  parts.push(el("h2", { text: "Try a change before editing the plan" }),
    el("div", { class: "row-ctl" }, el("label", {}, "Field", f), el("label", {}, "New value", val), run),
    out,
    el("p", {}, el("a", { class: "navlink", href: `${API}/twins/${encodeURIComponent(id)}/export.ifc`, text: "Download latest version as IFC" })));
  d.replaceChildren(...parts);
}

function renderDiff(out, d, note) {
  const s = d.summary;
  const kids = [];
  if (note) kids.push(el("p", { class: "scope-note", text: note }));
  kids.push(el("p", { text: `Overall: ${d.overall.from || "none"} to ${d.overall.to || "none"}. ${s.fields_changed} fields and ${s.rules_changed} rule outcomes changed; ${s.became_decidable} became decidable, ${s.pass_to_fail} went from pass to fail.` }));
  if (d.fields.length) {
    const t = el("table", { class: "d" }, el("thead", {}, el("tr", {}, ...["Field", "Before", "After"].map(h => el("th", { text: h })))));
    const tb = el("tbody");
    d.fields.forEach(c => tb.append(el("tr", {}, el("td", { class: "chg", text: c.path }),
      el("td", { class: "chg", text: `${c.from.value ?? "none"} (${c.from.level.toLowerCase()})` }),
      el("td", { class: "chg", text: `${c.to.value ?? "none"} (${c.to.level.toLowerCase()})` }))));
    t.append(tb); kids.push(t);
  }
  out.replaceChildren(...kids);
}

async function init() {
  try { renderSummary(await get("/mis/summary")); }
  catch (e) { $("#kpis").replaceChildren(el("p", { class: "empty", text: "The register is unavailable: " + e.message })); }
  const list = $("#twins");
  try {
    const { twins } = await get("/twins");
    if (!twins.length) list.append(el("p", { class: "empty", text: "No sites yet." }));
    twins.forEach(t => {
      const b = el("button", { class: "twin-btn", type: "button", "aria-pressed": "false" },
        el("span", { class: "chg", text: t.twin_id }), el("span", { text: `${t.versions} version${t.versions > 1 ? "s" : ""}, ${t.latest_status || ""}` }));
      b.onclick = () => showTwin(t.twin_id, b);
      list.append(b);
    });
  } catch (e) { list.append(el("p", { class: "empty", text: "Twins unavailable: " + e.message })); }
}
init();
