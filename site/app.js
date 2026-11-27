// Project Clock: static site. Reads data/projects.json + data/meta.json (built by pipeline/04_build.py).
// All source-derived text is inserted with textContent (via h()), never innerHTML.

const DAY = 86400000;
const BLOCKER_LABEL = {
  planning_consent: "Planning consent",
  ministerial_decision: "Ministerial decision",
  legal_challenge: "Legal challenge",
  grid_connection: "Grid connection",
  funding_spending_review: "Funding / spending review",
  delivery_contractor: "Delivery / contractor",
  policy_political: "Policy / political",
  left_portfolio_or_cancelled: "Left portfolio / cancelled",
  unknown: "Unknown",
};
const SOURCE_LABEL = { pins: "Planning register", gmpp: "Major Projects Portfolio", repd: "Renewables database", tec: "Grid queue" };
const DOMAIN = [Date.UTC(2012, 0, 1), Date.UTC(2053, 0, 1)];
const PAGE = 150;

let PROJECTS = [];
let META = {};
// The list is always live, late infrastructure projects, most days late first.
const state = { q: "", source: "", blocker: "", limit: PAGE };
const timers = new Set();

// ------------------------------------------------------------------ helpers
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.setAttribute("style", v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const SVGNS = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}, text) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, v);
  if (text != null) el.textContent = text;
  return el;
}
const ms = (iso) => (iso ? Date.parse(iso + "T00:00:00Z") : null);
const fmtDate = (iso) => iso ? new Date(ms(iso)).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) : "–";
const fmtMonth = (iso) => iso ? new Date(ms(iso)).toLocaleDateString("en-GB", { month: "short", year: "numeric", timeZone: "UTC" }) : "–";
const fmtInt = (n) => Math.floor(n).toLocaleString("en-GB");
const pad = (n) => String(Math.floor(n)).padStart(2, "0");
function fmtYears(days) {
  const y = days / 365.25;
  if (y >= 1) return `${y.toFixed(1)} yrs`;
  return `${Math.round(days)} days`;
}
function hms(fracDay) {
  const t = fracDay * 86400;
  return `${pad(t / 3600)}:${pad((t % 3600) / 60)}:${pad(t % 60)}`;
}
const blockerKey = (p) => (p.blocker && BLOCKER_LABEL[p.blocker] ? p.blocker : "none");
const blockerName = (p) => (p.blocker ? BLOCKER_LABEL[p.blocker] || p.blocker : "No delay recorded");
const colorVar = (p) => `var(--b-${blockerKey(p)})`;

/** Delay right now, in days. Running clocks keep growing after the snapshot date. */
function delayNow(p, now = Date.now()) {
  if (p.delay_days == null) return null;
  if (!p.delay_running) return p.delay_days;
  // Running clock: time since the promised date, never less than what the snapshot recorded.
  return Math.max(p.delay_days, (now - ms(p.baseline_date)) / DAY);
}
/** Where the red bar ends: today for a running clock, else the forecast date. */
function barEnd(p, now = Date.now()) {
  if (p.delay_running) return now;
  if (p.forecast_date) return ms(p.forecast_date);
  return null;
}

function chip(text, k, cls = "") {
  return h("span", { class: `chip ${cls}`, style: k ? `--k:${k}` : null }, k ? h("span", { class: "key" }) : null, text);
}
function blockerChip(p) { return chip(blockerName(p), colorVar(p)); }

// ------------------------------------------------------------------ tooltip
const tip = () => document.getElementById("tooltip");
/** Fill the tooltip, skipping empty parts (DOM append() would print "null"). */
function setTip(...parts) { const t = tip(); t.replaceChildren(...parts.filter(Boolean)); t.hidden = false; return t; }
function showTip(evt, p) {
  const d = delayNow(p);
  setTip(
    h("div", { class: "v" }, d == null
      ? (p.time_in_stage_days != null ? `${fmtInt(p.time_in_stage_days)} days in stage` : "No promised date")
      : d > 0 ? `${fmtInt(d)} days late` : "On time so far"),
    d == null && p.time_in_stage_days != null ? h("div", { class: "r" }, `${p.status_label} since ${fmtDate(p.stage_start)}. No promised date, so no delay figure.`) : null,
    h("div", { class: "n" }, p.name),
    p.baseline_date ? h("div", { class: "r" }, `Promised: ${fmtDate(p.baseline_date)}`) : null,
    p.baseline_label ? h("div", { class: "r" }, `(${p.baseline_label})`) : null,
    d == null ? null : h("div", { class: "r" }, p.delay_running ? "Still waiting" : `Forecast: ${fmtDate(p.forecast_date)}`),
    h("div", { class: "r", style: `--k:${colorVar(p)}` }, h("i"), blockerName(p)),
  );
  moveTip(evt);
}
function moveTip(evt) {
  const t = tip();
  if (t.hidden) return;
  let x, y;
  if (evt.clientX != null && evt.type !== "focus") { x = evt.clientX + 14; y = evt.clientY + 14; }
  else { const r = evt.currentTarget.getBoundingClientRect(); x = r.left + r.width * 0.5; y = r.bottom + 6; }
  const w = t.offsetWidth, hgt = t.offsetHeight;
  if (x + w > innerWidth - 8) x = innerWidth - w - 8;
  if (y + hgt > innerHeight - 8) y = y - hgt - 28;
  t.style.left = `${Math.max(8, x)}px`;
  t.style.top = `${Math.max(8, y)}px`;
}
function hideTip() { tip().hidden = true; }

// ------------------------------------------------------------------ data
async function load() {
  const [p, m] = await Promise.all([
    fetch("data/projects.json").then((r) => r.json()),
    fetch("data/meta.json").then((r) => r.json()),
  ]);
  PROJECTS = p;
  META = m;
  document.getElementById("build-info").textContent =
    `Data snapshots: planning register ${fmtDate(m.snapshots.pins)}; Major Projects report as at ${fmtDate(m.snapshots.gmpp)}. Built ${fmtDate(m.built_at.slice(0, 10))}.`;
}


function filtered() {
  const q = state.q.trim().toLowerCase();
  return PROJECTS.filter((p) => {
    if (!p.infrastructure || !p.live || !(delayNow(p) > 0)) return false;
    if (state.source && p.source !== state.source) return false;
    if (state.blocker && (p.blocker || "") !== state.blocker) return false;
    if (q && !(`${p.name} ${p.owner || ""} ${p.source_ref}`.toLowerCase().includes(q))) return false;
    return true;
  }).sort((a, b) => delayNow(b) - delayNow(a));
}

// ------------------------------------------------------------------ home
/** Grid connection dates that moved between register editions: shown as their own figure,
 *  because one queue reform re-dated hundreds at once and would swamp the headline. */
const isGridSlip = (p) => p.source === "tec" && !p.delay_running;
function heroSet() {
  return PROJECTS.filter((p) => p.live && p.infrastructure && delayNow(p) > 0 && !isGridSlip(p));
}
function gridSlipSet() {
  return PROJECTS.filter((p) => p.live && isGridSlip(p) && delayNow(p) > 0);
}

function renderHome(main) {
  const set = heroSet();
  const running = set.filter((p) => p.delay_running && delayNow(p) > 0);
  const byType = {};
  for (const p of set) byType[p.baseline_type] = (byType[p.baseline_type] || 0) + 1;

  const figure = h("p", { class: "figure", "aria-live": "off" });
  const ticker = h("p", { class: "ticker" });
  const tickHero = () => {
    const now = Date.now();
    const total = set.reduce((a, p) => a + delayNow(p, now), 0);
    figure.replaceChildren(fmtInt(total), h("span", { class: "unit" }, "days late"));
    const t = (total % 1) * 86400;
    ticker.textContent = running.length
      ? `and ${pad(t / 3600)}h ${pad((t % 3600) / 60)}m ${pad(t % 60)}s · ${running.length} clock${running.length > 1 ? "s" : ""} still running, adding ${running.length} second${running.length > 1 ? "s" : ""} every second`
      : "";
  };
  tickHero();
  const timer = setInterval(tickHero, 1000);
  timers.add(timer);

  const bySource = {};
  for (const p of set) bySource[p.source] = (bySource[p.source] || 0) + 1;
  const tecPast = set.filter((p) => p.source === "tec" && p.delay_running).length;
  const grid = gridSlipSet();
  const gridDays = grid.reduce((a, p) => a + p.delay_days, 0);
  const gridMedian = grid.length ? [...grid].map((p) => p.delay_days).sort((a, b) => a - b)[Math.floor(grid.length / 2)] : 0;
  const parts = [
    bySource.gmpp ? `${bySource.gmpp} are slips in the government's own forecast end dates (Major Projects report, as at ${fmtDate(META.snapshots.gmpp)})` : null,
    tecPast ? `${tecPast} are grid connections past their contracted date and not yet built` : null,
    bySource.pins ? `${bySource.pins} are planning decisions or applications past a statutory or published date` : null,
  ].filter(Boolean);
  main.append(
    h("section", { class: "hero", "aria-labelledby": "hero-label" },
      h("p", { class: "eyebrow", id: "hero-label" }, "Combined delay across live UK infrastructure projects, measured against dates that were promised"),
      figure, ticker,
      h("p", { class: "sub" },
        h("strong", {}, `${set.length} projects`), " are behind a promised date. ",
        `${parts.join("; ")}. `,
        "These are different kinds of lateness added together. ",
        h("a", { href: "#/about" }, "How delay is measured"), "."),
      grid.length ? h("div", { class: "side-stat" },
        h("p", { class: "side-figure" }, fmtInt(gridDays), h("span", { class: "unit" }, "days")),
        h("p", { class: "sub" },
          h("strong", {}, `Counted separately: ${fmtInt(grid.length)} grid connections`),
          ` have had their contracted connection date pushed back since ${fmtMonth(META.snapshots.tec_first)} (median ${fmtYears(gridMedian)}), across archived editions of the NESO connection register. Much of this came from the 2025 connection queue reform, which re-dated hundreds of projects at once.`)) : null,
    ),
  );

  // Worst ten
  const worst = [...set].sort((a, b) => delayNow(b) - delayNow(a)).slice(0, 10);
  const list = h("ol", { class: "worst" });
  worst.forEach((p, i) => {
    const clock = h("div", { class: "clock" });
    const tickCard = () => {
      const d = delayNow(p);
      clock.replaceChildren(fmtInt(d), h("small", {}, " days late"));
      if (p.delay_running) clock.append(h("span", { class: "tick" }, `+ ${hms(d % 1)} still running`));
    };
    tickCard();
    if (p.delay_running) timers.add(setInterval(tickCard, 1000));
    list.append(h("li", {},
      h("a", { class: "card", href: `#/project/${encodeURIComponent(p.id)}` },
        h("span", { class: "rank" }, `#${i + 1}`),
        h("span", { class: "name" }, p.name),
        clock,
        h("span", { class: "promise" },
          `Promised ${fmtMonth(p.baseline_date)} → `,
          p.delay_running ? "still waiting" : `now ${fmtMonth(p.forecast_date)}`),
        h("span", { class: "meta" }, chip(SOURCE_LABEL[p.source]), blockerChip(p),
          p.delay_running ? chip("Clock running", null, "running") : null),
      )));
  });
  main.append(
    h("h2", {}, "The ten furthest behind"),
    h("p", { class: "section-note" }, "Running clocks tick from the last snapshot. Major Projects slips are fixed at the size last published."),
    list,
  );

  // Main view
  const wrap = h("section", { "aria-labelledby": "tl-title" });
  main.append(
    h("h2", { id: "tl-title" }, "Every late project"),
    h("p", { class: "section-note" }, "Each bar runs from the promised date to the current forecast, or to today if it is still waiting. Its colour is what is holding the project back."),
    wrap,
  );
  renderBrowser(wrap);
}

function renderBrowser(wrap) {
  const search = h("input", { type: "search", placeholder: "Search by name, owner or reference", value: state.q, "aria-label": "Search projects" });
  search.addEventListener("input", () => { state.q = search.value; state.limit = PAGE; drawBody(); });
  const sel = (key, opts, all) => h("select", {
    "aria-label": all,
    onchange: (e) => { state[key] = e.target.value; state.limit = PAGE; drawBody(); },
  }, h("option", { value: "" }, all), ...opts.map(([v, label]) => h("option", { value: v, selected: v === state[key] }, label)));

  const filters = h("div", { class: "filters" },
    search,
    sel("source", Object.entries(SOURCE_LABEL), "All sources"),
    sel("blocker", META.blockers.map((b) => [b, BLOCKER_LABEL[b]]), "All blockers"),
  );
  const count = h("p", { class: "count", "aria-live": "polite" });
  const body = h("div");
  wrap.replaceChildren(filters, count, body);

  function drawBody() {
    const rows = filtered();
    count.textContent = `${rows.length.toLocaleString("en-GB")} project${rows.length === 1 ? "" : "s"}`;
    body.replaceChildren(timeline(rows));
    if (rows.length > state.limit) {
      body.append(h("button", { class: "more", type: "button", onclick: () => { state.limit += PAGE; drawBody(); } },
        `Show ${Math.min(PAGE, rows.length - state.limit)} more`));
    }
    requestAnimationFrame(drawTracks);
  }
  drawBody();
}

// ------------------------------------------------------------------ timeline
let trackRows = [];
function timeline(rows) {
  trackRows = [];
  const axis = h("div", { class: "tl-axis" });
  const root = h("div", { class: "timeline" },
    h("div", { class: "tl-head" }, h("div", { class: "lbl" }, "Project"), axis));
  for (const p of rows.slice(0, state.limit)) {
    const track = h("div", { class: "tl-track" });
    const d = delayNow(p);
    const sub = h("div", { class: "tl-sub", style: `--k:${colorVar(p)}` },
      h("span", { class: "key" }), blockerName(p));
    const row = h("a", {
      class: "tl-row", href: `#/project/${encodeURIComponent(p.id)}`,
      "aria-label": `${p.name}: ${fmtInt(d)} days late; ${blockerName(p)}`,
    }, h("div", { class: "tl-label" }, h("div", { class: "tl-name" }, p.name), sub), track);
    row.addEventListener("pointermove", (e) => (tip().hidden ? showTip(e, p) : moveTip(e)));
    row.addEventListener("pointerleave", hideTip);
    row.addEventListener("focus", (e) => showTip(e, p));
    row.addEventListener("blur", hideTip);
    trackRows.push([track, p]);
    root.append(row);
  }
  trackRows.axis = axis;
  return root;
}

function drawTracks() {
  if (!trackRows.length) return;
  const W = trackRows[0][0].clientWidth;
  if (!W) return;
  const PADL = 8, PADR = 46;
  const x = (t) => PADL + ((Math.min(Math.max(t, DOMAIN[0]), DOMAIN[1]) - DOMAIN[0]) / (DOMAIN[1] - DOMAIN[0])) * (W - PADL - PADR);
  const now = Date.now();
  const ticks = [];
  for (let y = 2015; y <= 2050; y += 5) ticks.push(Date.UTC(y, 0, 1));

  // axis
  const ax = s("svg", { "aria-hidden": "true" });
  for (const t of ticks) ax.append(s("text", { x: x(t), y: 19, "text-anchor": "middle" }, new Date(t).getUTCFullYear()));
  ax.append(s("text", { x: x(now), y: 9, "text-anchor": "middle", fill: "var(--late)", style: "fill:var(--late)" }, "today"));
  trackRows.axis.replaceChildren(ax);

  for (const [track, p] of trackRows) {
    const H = track.clientHeight || 40, cy = H / 2;
    const svg = s("svg", { "aria-hidden": "true" });
    for (const t of ticks) svg.append(s("line", { class: "gridline", x1: x(t), x2: x(t), y1: 0, y2: H }));
    svg.append(s("line", { class: "todayline", x1: x(now), x2: x(now), y1: 0, y2: H }));
    const b = ms(p.baseline_date), e = barEnd(p, now), d = delayNow(p, now);
    const x0 = x(b), x1 = Math.max(x(e), x0 + 4);
    svg.append(s("rect", { class: "bar", x: x0, y: cy - 4, width: x1 - x0, height: 8, fill: colorVar(p), style: `fill:${colorVar(p)}` }));
    svg.append(s("text", { class: "value-label", x: x1 + 5, y: cy + 4 }, e > DOMAIN[1] ? `→ ${new Date(e).getUTCFullYear()}` : fmtYears(d)));
    if (b < DOMAIN[0]) svg.append(s("text", { class: "value-label", x: PADL, y: cy - 9 }, `← ${new Date(b).getUTCFullYear()}`));
    track.replaceChildren(svg);
  }
}

// ------------------------------------------------------------------ project page
async function renderProject(main, id) {
  const lean = PROJECTS.find((p) => p.id === id);
  if (!lean) { main.append(h("p", {}, "Project not found. ", h("a", { href: "#/" }, "Back to all projects"))); return; }
  const p = await fetch(`data/${lean.detail_file}`).then((r) => r.json());
  const det = p.detail || {};
  document.title = `${p.name}: Project Clock`;

  const d = delayNow(p);
  const lateFact = h("div", { class: "v late" });
  const tick = () => {
    const dn = delayNow(p);
    lateFact.replaceChildren(dn == null ? "–" : dn > 0 ? `${fmtInt(dn)} days` : "On time");
    if (p.delay_running && dn > 0) lateFact.append(h("div", { class: "s" }, `+ ${hms(dn % 1)} still running`));
  };
  tick();
  if (p.delay_running) timers.add(setInterval(tick, 1000));

  const fact = (k, v, sub, el) => h("div", { class: "fact" }, h("div", { class: "k" }, k), el || h("div", { class: "v" }, v), sub ? h("div", { class: "s" }, sub) : null);
  const facts = h("div", { class: "facts" },
    fact("Late against promised date", null, p.baseline_label || "No promised date in source", lateFact),
    fact("Promised", fmtDate(p.baseline_date), p.baseline_type === "statutory_deadline" ? "Set by law" : p.baseline_type ? "As published" : null),
    p.source === "repd" ? null : fact(p.delay_running ? "Status" : "Current forecast", p.delay_running ? "Still waiting" : fmtDate(p.forecast_date),
      p.source === "gmpp" ? `From the ${fmtMonth(p.delay_asof)} report` : `Register checked ${fmtDate(p.delay_asof)}`),
    p.time_in_stage_days != null ? fact("Time in current stage", `${fmtInt(p.time_in_stage_days)} days`, p.status_label) : null,
    p.capacity_mw != null ? fact("Capacity", `${fmtInt(p.capacity_mw)} MW`, p.subsector) : null,
    p.cost_m != null ? fact("Whole-life cost", `£${p.cost_m >= 1000 ? (p.cost_m / 1000).toFixed(1) + "bn" : fmtInt(p.cost_m) + "m"}`, "Latest published") : null,
    det.dca ? fact("Delivery confidence", det.dca, "Latest assessment") : null,
  );

  main.append(
    h("p", { class: "crumbs" }, h("a", { href: "#/" }, "← All projects")),
    h("div", { class: "p-head" },
      h("h1", {}, p.name),
      h("div", { class: "meta" }, chip(SOURCE_LABEL[p.source]), chip(p.sector_label), chip(p.status_label), blockerChip(p),
        p.delay_running ? chip("Clock running", null, "running") : null)),
    facts,
  );

  // Date history
  main.append(h("h2", {}, { pins: "Statutory stages", repd: "Planning and construction dates", tec: "Grid connection stages" }[p.source] || "How the promised date has moved"));
  if (p.source === "pins") main.append(stageChart(p));
  else if (p.source === "repd") main.append(repdPanel(p));
  else if (p.source === "tec") main.append(tecPanel(p));
  else main.append(historyChart(p));

  // Blocker + evidence
  main.append(h("h2", {}, "What is holding it back"));
  const ev = h("div", { class: "panel", style: `--k:${colorVar(p)}` }, h("p", {}, blockerChip(p)));
  if (p.blocker_evidence) {
    ev.append(h("blockquote", { class: "evidence" }, p.blocker_evidence,
      h("footer", {}, p.blocker_evidence_url ? "Quoted from " : p.blocker_evidence_source ? `Quoted from the department's ${p.blocker_evidence_source.toLowerCase()}, ${fmtMonth(p.blocker_evidence_date)} edition` : "Derived from source fields",
        p.blocker_evidence_url ? h("a", { href: p.blocker_evidence_url, rel: "noopener" }, new URL(p.blocker_evidence_url).hostname + new URL(p.blocker_evidence_url).pathname) : null,
        p.blocker_evidence_date ? `, update of ${p.blocker_evidence_date}` : "")));
  } else {
    ev.append(h("p", { class: "section-note" }, p.blocker === "unknown"
      ? "No evidence yet. Narrative text for this project has not been classified."
      : "No delay recorded, so no blocker."));
  }
  if (det.blocker_review) ev.append(h("p", { class: "section-note" }, det.blocker_review.by_hand
    ? `Classified from the department's narrative (${det.blocker_review.confidence} confidence) and reviewed by hand.`
    : `Classified from the department's narrative by a language model and confirmed by a second, independent model review. Not yet checked by a person.`));
  if (det.blocker_rule_based) ev.append(h("p", { class: "section-note" }, `Rule-based tag before hand review: ${BLOCKER_LABEL[det.blocker_rule_based.blocker] || det.blocker_rule_based.blocker}.`));
  if (p.status_evidence) {
    ev.append(h("p", {}, h("strong", {}, `Status: ${p.status_label}`)),
      h("blockquote", { class: "evidence" }, p.status_evidence.quote,
        h("footer", {}, "Quoted from ", h("a", { href: p.status_evidence.evidence_url, rel: "noopener" }, "project updates"),
          p.status_evidence.date ? `, update of ${p.status_evidence.date}` : "")));
  }
  main.append(ev);

  // Baseline notes (GMPP)
  if (p.source === "gmpp") {
    const bl = h("div", { class: "panel" });
    const bs = det.baseline_source || {};
    bl.append(h("p", {}, bs.type === "schedule_narrative"
      ? `The promised date comes from a schedule narrative in the ${fmtMonth(bs.edition)} edition:`
      : bs.edition ? `The promised date is the earliest end date published in any edition, first seen in the ${fmtMonth(bs.edition)} edition.` : "No end date has been published."));
    if (bs.quote) bl.append(h("blockquote", { class: "evidence" }, bs.quote));
    if (det.baseline_reset) {
      bl.append(h("p", {}, `The end date was redefined in the ${fmtMonth(det.baseline_reset.edition)} edition, so earlier dates are not counted as the promise:`),
        h("blockquote", { class: "evidence" }, det.baseline_reset.quote));
    }
    if (det.narrative_slips?.length) {
      bl.append(h("p", {}, "Date changes stated in the department's own narrative:"));
      for (const sl of det.narrative_slips) {
        bl.append(h("blockquote", { class: "evidence" }, sl.quote, h("footer", {}, `${fmtMonth(sl.edition)} edition: ${fmtDate(sl.from)} → ${fmtDate(sl.to)}`)));
      }
    }
    if (det.schedule_narrative_latest) {
      bl.append(h("details", {}, h("summary", {}, "Latest schedule narrative"), h("p", {}, det.schedule_narrative_latest)));
    }
    main.append(h("h2", {}, "Where the promised date comes from"), bl);
  }

  // Sources
  const src = h("ul", {},
    h("li", {}, h("a", { href: p.source_url, rel: "noopener" }, {
      pins: "Project page (Planning Inspectorate)", gmpp: "Major projects data collection (GOV.UK)",
      repd: "Renewable Energy Planning Database (GOV.UK)", tec: "TEC register (NESO data portal)",
    }[p.source])),
    det.source_file ? h("li", {}, "Archived file: ", h("code", {}, det.source_file)) : null,
    det.source_ids?.length ? h("li", {}, `Source IDs: ${det.source_ids.join(", ")}`) : null,
    p.source === "pins" ? h("li", {}, `Reference ${p.source_ref}${p.owner ? `, applicant ${p.owner}` : ""}`) : null,
    p.source === "repd" ? h("li", {}, `REPD reference ${p.source_ref}${p.owner ? `, operator ${p.owner}` : ""}; ${det.edition || ""} extract`) : null,
    p.source === "tec" ? h("li", {}, `TEC project ID ${p.source_ref}${p.owner ? `, customer ${p.owner}` : ""}`) : null,
    det.department ? h("li", {}, `Department: ${det.department}; in ${det.editions} edition${det.editions > 1 ? "s" : ""} (${fmtMonth(det.first_edition)} to ${fmtMonth(det.last_edition)})`) : null,
  );
  main.append(h("h2", {}, "Sources"), src);
  if (p.flags?.length) main.append(h("p", { class: "flags" }, "Data notes: ", p.flags.map((f) => f.replaceAll("_", " ")).join("; ")));
}

function historyChart(p) {
  const pts = p.history.filter((x) => x.snapshot_date && x.forecast_date).map((x) => ({ ...x, t: ms(x.snapshot_date), v: ms(x.forecast_date) }));
  const panel = h("div", { class: "panel" });
  if (!pts.length) { panel.append(h("p", {}, "No end dates published.")); return panel; }
  const box = h("div", { class: "chart-box" });
  panel.append(h("p", { class: "section-note" }, "Each point is one annual report: the end date it gave (vertical) against when the report was published (horizontal). The dashed line is the promised date."), box);

  const draw = () => {
    const W = box.clientWidth, H = box.clientHeight;
    if (!W) return;
    const L = 70, R = 20, T = 14, B = 28;
    const bt = ms(p.baseline_date);
    const tMin = Math.min(...pts.map((q) => q.t)) - 120 * DAY, tMax = Math.max(...pts.map((q) => q.t)) + 120 * DAY;
    const vs = pts.map((q) => q.v).concat(bt ? [bt] : []);
    let vMin = Math.min(...vs), vMax = Math.max(...vs);
    const padV = Math.max((vMax - vMin) * 0.12, 180 * DAY);
    vMin -= padV; vMax += padV;
    const X = (t) => L + ((t - tMin) / (tMax - tMin)) * (W - L - R);
    const Y = (v) => T + (1 - (v - vMin) / (vMax - vMin)) * (H - T - B);
    const svg = s("svg", { role: "img", "aria-label": `End date in each report for ${p.name}` });
    const y0 = new Date(vMin).getUTCFullYear(), y1 = new Date(vMax).getUTCFullYear();
    const stepY = Math.max(1, Math.ceil((y1 - y0) / 6));
    for (let y = y0 + 1; y <= y1; y += stepY) {
      const v = Date.UTC(y, 0, 1);
      svg.append(s("line", { class: "gridline", x1: L, x2: W - R, y1: Y(v), y2: Y(v) }), s("text", { x: L - 8, y: Y(v) + 4, "text-anchor": "end" }, y));
    }
    const ty0 = new Date(tMin).getUTCFullYear(), ty1 = new Date(tMax).getUTCFullYear();
    const stepT = Math.max(1, Math.ceil((ty1 - ty0) / 7));
    for (let y = ty0 + 1; y <= ty1; y += stepT) {
      svg.append(s("text", { x: X(Date.UTC(y, 0, 1)), y: H - 8, "text-anchor": "middle" }, y));
    }
    if (bt) {
      svg.append(s("line", { class: "baseline-ref", x1: L, x2: W - R, y1: Y(bt), y2: Y(bt) }),
        s("text", { class: "lbl", x: L + 4, y: Y(bt) - 6 }, `Promised: ${fmtMonth(p.baseline_date)}`));
    }
    let dpath = `M${X(pts[0].t)},${Y(pts[0].v)}`;
    for (let i = 1; i < pts.length; i++) dpath += ` H${X(pts[i].t)} V${Y(pts[i].v)}`;
    svg.append(s("path", { class: "series", d: dpath }));
    const cross = s("line", { class: "crosshair", y1: T, y2: H - B, visibility: "hidden" });
    svg.append(cross);
    for (const q of pts) svg.append(s("circle", { class: "pt", cx: X(q.t), cy: Y(q.v), r: 5 }));
    const last = pts[pts.length - 1];
    svg.append(s("text", { class: "lbl", x: Math.min(X(last.t) + 8, W - R - 70), y: Y(last.v) - 9 }, fmtMonth(last.forecast_date)));
    // hover: nearest report
    const hit = s("rect", { x: L, y: T, width: W - L - R, height: H - T - B, fill: "transparent" });
    hit.addEventListener("pointermove", (e) => {
      const r = svg.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const q = pts.reduce((a, b) => (Math.abs(X(b.t) - mx) < Math.abs(X(a.t) - mx) ? b : a));
      cross.setAttribute("x1", X(q.t)); cross.setAttribute("x2", X(q.t)); cross.setAttribute("visibility", "visible");
      setTip(
        h("div", { class: "v" }, fmtDate(q.forecast_date)),
        h("div", { class: "n" }, `End date in the ${fmtMonth(q.snapshot_date)} report`),
        q.note ? h("div", { class: "r" }, q.note) : null,
        bt ? h("div", { class: "r" }, q.v > bt ? `${fmtInt((q.v - bt) / DAY)} days after the promised date` : "On the promised date") : null);
      moveTip(e);
    });
    hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
    svg.append(hit);
    box.replaceChildren(svg);
  };
  requestAnimationFrame(draw);
  new ResizeObserver(draw).observe(box);

  // table view of the same data
  const tbl = h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Report"), h("th", {}, "End date given"), h("th", {}, "Note"))));
  const tb = h("tbody");
  for (const x of p.history) {
    tb.append(h("tr", {}, h("td", {}, x.snapshot_date ? fmtMonth(x.snapshot_date) : "Later editions"),
      h("td", {}, x.forecast_date ? fmtDate(x.forecast_date) : "–"), h("td", {}, x.note || (x.dca ? `Delivery confidence: ${x.dca}` : ""))));
  }
  tbl.append(tb);
  panel.append(h("details", {}, h("summary", {}, "Table of every report"), h("div", { class: "table-wrap" }, tbl)));
  return panel;
}

function kvTable(rows) {
  const tb = h("tbody");
  for (const [k, v] of rows) if (v != null && v !== "") tb.append(h("tr", {}, h("th", { scope: "row" }, k), h("td", {}, v)));
  return h("div", { class: "table-wrap" }, h("table", {}, tb));
}

function repdPanel(p) {
  const det = p.detail || {};
  const panel = h("div", { class: "panel" });
  panel.append(h("p", { class: "section-note" }, "The Renewable Energy Planning Database records no promised dates, so this project has no delay figure. It shows how long the project has been in its current stage."));
  const dates = Object.entries(det.dates || {}).filter(([, v]) => v).sort((a, b) => a[1].localeCompare(b[1]));
  panel.append(kvTable([
    ["Current stage", `${p.status_label} (${det.status_detail || ""})`],
    ["In this stage since", p.stage_start ? `${fmtDate(p.stage_start)} (${det.stage_start_field})` : "Unknown"],
    ["Time in stage", p.time_in_stage_days != null ? `${fmtInt(p.time_in_stage_days)} days` : null],
    ["Planning authority", det.planning_authority],
    ["Planning reference", det.planning_reference],
    ["Location", [det.county, det.country].filter(Boolean).join(", ")],
    ...dates.map(([k, v]) => [k, fmtDate(v)]),
  ]));
  if (det.tec_match) {
    const m = det.tec_match;
    panel.append(h("h3", {}, "Grid connection (matched in the NESO TEC register)"),
      kvTable([
        ["TEC project", `${m.tec_name} (${m.tec_customer || "customer not given"})`],
        ["Connection site", m.tec_site],
        ["Contracted from", fmtDate(m.tec_first_connection)],
        ["TEC status", m.tec_status],
        ["Match confidence", `${m.confidence}: matched by name, technology, region and capacity`],
      ]),
      h("p", {}, h("a", { href: `#/project/${encodeURIComponent("tec:" + m.tec_project_id)}` }, "Open the grid queue entry")));
  }
  return panel;
}

function tecPanel(p) {
  const det = p.detail || {};
  const panel = h("div", { class: "panel" });
  panel.append(h("p", { class: "section-note" }, det.editions_seen > 1
    ? "Each stage adds capacity from its own contracted date. Delay is how far the first unbuilt stage's date has moved across archived registers."
    : "Only one edition of the register is archived so far, so no movement can be measured yet. Older editions are being backfilled from the Wayback Machine."));
  const tbl = h("table", {}, h("thead", {}, h("tr", {}, ...["Stage", "MW change", "Total MW", "Contracted from", "Earliest archived date", "Status"].map((c) => h("th", {}, c)))));
  const tb = h("tbody");
  for (const st of det.stages || []) {
    tb.append(h("tr", {}, h("td", {}, st.stage), h("td", { class: "num" }, st.mw_change ?? "–"), h("td", { class: "num" }, st.mw_cumulative ?? "–"),
      h("td", {}, fmtDate(st.effective_from)), h("td", {}, fmtDate(st.baseline_effective_from)), h("td", {}, st.row_status || "–")));
  }
  tbl.append(tb);
  panel.append(kvTable([["Connection site", det.connection_site], ["Transmission owner", det.host_to], ["Plant type", det.plant_type],
    ["Agreement", det.agreement_type], ["Gate", det.gate]]), h("div", { class: "table-wrap" }, tbl));
  return panel;
}

function stageChart(p) {
  const stages = (p.detail?.stages || []);
  const panel = h("div", { class: "panel" });
  if (!stages.length) {
    panel.append(h("p", {}, p.detail?.anticipated_submission
      ? `Not yet submitted. Applicant's anticipated submission period: “${p.detail.anticipated_submission}”.`
      : "No statutory stages started yet."));
    return panel;
  }
  const LABEL = { acceptance: "Acceptance (28 days)", examination: "Examination (6 months)", recommendation: "Recommendation (3 months)", decision: "Decision (3 months)" };
  const tbl = h("table", {}, h("thead", {}, h("tr", {}, ...["Stage", "Started", "Statutory deadline", "Completed", "Days over"].map((c, i) => h("th", { class: i === 4 ? "num" : null }, c)))));
  const tb = h("tbody");
  for (const st of stages) {
    tb.append(h("tr", {},
      h("td", {}, LABEL[st.stage] || st.stage),
      h("td", {}, fmtDate(st.start)),
      h("td", {}, fmtDate(st.deadline)),
      h("td", {}, st.end ? fmtDate(st.end) : st.state === "running" ? "Still waiting" : st.state === "withdrawn" ? "Withdrawn" : "–"),
      h("td", { class: "num" }, st.overrun_days ? fmtInt(st.overrun_days) : "0")));
  }
  tbl.append(tb);
  panel.append(h("p", { class: "section-note" }, "Each stage of a Development Consent Order application has a legal time limit. Days over are measured against the default limit; lawful extensions are not yet included."),
    h("div", { class: "table-wrap" }, tbl));
  if (p.detail?.total_overrun_days) panel.append(h("p", {}, `Total across stages: ${fmtInt(p.detail.total_overrun_days)} days over statutory limits.`));
  return panel;
}

// ------------------------------------------------------------------ about
function renderAbout(main) {
  // Static text written by us (no source data), so innerHTML is safe here.
  const el = h("div", { class: "prose" });
  el.innerHTML = `
  <h1>About Project Clock</h1>
  <p>Project Clock tracks UK infrastructure projects that are late against a date someone promised, and records what is holding them back. It uses public data only and archives every download, because most sources only show the current state.</p>
  <div class="warn-box"><strong>Delay means different things in different sources.</strong> A planning decision three months past its legal deadline and a rail programme whose forecast end date has moved by ten years are both counted as "days late". The headline number adds these together. Every figure on the site says which kind of promised date it is measured against.</div>

  <h2>What counts as a promised date</h2>
  <table>
    <thead><tr><th>Source</th><th>Promised date (baseline)</th><th>Delay</th></tr></thead>
    <tbody>
      <tr><td>Planning register</td><td><strong>Statutory deadline</strong> for the current stage: 28 days to accept an application, 6 months of examination, 3 months to write the recommendation, 3 months for the minister's decision.</td><td>Days past the deadline. Keeps growing (a <em>running clock</em>) until the stage completes.</td></tr>
      <tr><td>Planning register, pre-application</td><td>The applicant's own <strong>published submission period</strong>, when it has passed.</td><td>Days since the end of that period.</td></tr>
      <tr><td>Grid connection queue (NESO TEC register)</td><td>The <strong>contracted connection date</strong>, or the earliest date in any archived edition of the register.</td><td>Days a passed connection date has gone unmet (a running clock), or how far the date has moved between editions. Only one edition is archived so far, so movement shows from the next update.</td></tr>
      <tr><td>Renewable Energy Planning Database</td><td><strong>None.</strong> The database records what has happened, not what was promised.</td><td>No delay figure. Shown as <em>time in stage</em>: days since the project entered its current stage (application submitted, consented, under construction). Projects of 50 MW and over.</td></tr>
      <tr><td>Major Projects Portfolio</td><td>The <strong>earliest end date published</strong> in any annual edition (2012 to 2026), or an earlier end date quoted in the department's schedule narrative ("changed from X to Y").</td><td>Latest published end date minus the promised date. Fixed at the size last published; it does not tick.</td></tr>
    </tbody>
  </table>
  <p>No baseline is ever invented. A project with no promised date in its source is shown as such and has no delay.</p>

  <h2>Caveats</h2>
  <ul>
    <li><strong>Extensions:</strong> the Secretary of State can lawfully extend a planning decision deadline. Extensions are not in the register's data, so an extended decision still counts as late against the default deadline.</li>
    <li><strong>Redefined end dates:</strong> some Major Projects end dates change meaning, for example from the end of one phase to the end of the whole programme. Where the department's narrative says so, the promised date is taken only from that edition on, and the quote is shown on the project page. These are reviewed by hand.</li>
    <li><strong>Withheld dates:</strong> some end dates are withheld under the Freedom of Information Act. The last published date is used and the project is flagged.</li>
    <li><strong>Ranges:</strong> where a range is given (low, mid, high), the mid date is used.</li>
    <li><strong>Gaps:</strong> no Major Projects data was published for September 2020. Department files before 2019 have no project IDs, so projects are linked across years by name, with a hand-reviewed crosswalk for close calls.</li>
    <li><strong>Left portfolio:</strong> projects that leave the Major Projects Portfolio stay in the archive. Leaving the portfolio can mean finished, cancelled or simply reclassified.</li>
  </ul>

  <h2>What is holding it back</h2>
  <p>Each delay gets one blocker from a fixed list: planning consent, ministerial decision, legal challenge, grid connection, funding / spending review, delivery / contractor, policy / political, left portfolio / cancelled, or unknown. Every tag carries the source field or quoted sentence it came from. Planning tags come from rules (which stage is overdue) and from hand-reviewed quotes, such as High Court orders quashing a decision. Major Projects narratives are classified into the same list with a verbatim quote. Each classification is checked by a second, independent model review before it is published; the project page says whether a person has also checked it. Where the department's text gives no reason, the blocker is "Unknown".</p>

  <h2>Grid connections</h2>
  <p>Renewables projects are matched to the grid connection queue by name, technology, region and capacity, because the two sources share no ID. Only high-confidence matches are used. A consented project waiting for construction whose contracted grid connection is more than a year away is tagged <em>grid connection</em>, and the register entry is quoted as evidence. Grid queue dates may lag reality: a passed date can mean the register has not been updated.</p>

  <h2>Sources</h2>
  <ul>
    <li><a href="https://national-infrastructure-consenting.planninginspectorate.gov.uk/">Planning Inspectorate: national infrastructure projects</a> (England and Wales), with project update pages for quoted evidence.</li>
    <li><a href="https://www.gov.uk/government/collections/major-projects-data">Government Major Projects Portfolio data</a>, published by NISTA (formerly the IPA): every edition from 2012 to 2026.</li>
    <li><a href="https://www.gov.uk/government/publications/renewable-energy-planning-database-quarterly-extract">Renewable Energy Planning Database</a> (DESNZ, quarterly).</li>
    <li><a href="https://www.neso.energy/data-portal/transmission-entry-capacity-tec-register">NESO Transmission Entry Capacity register</a>, archived on every update.</li>
    <li><a href="https://www.planning.data.gov.uk/dataset/infrastructure-project">planning.data.gov.uk infrastructure-project</a>, used to cross-check locations.</li>
  </ul>
`;
  main.append(el);
}

// ------------------------------------------------------------------ router
async function route() {
  for (const t of timers) clearInterval(t);
  timers.clear();
  hideTip();
  trackRows = [];
  const main = document.getElementById("main");
  main.replaceChildren();
  const hash = location.hash || "#/";
  document.querySelectorAll("nav a").forEach((a) => a.removeAttribute("aria-current"));
  document.title = "Project Clock: how late is UK infrastructure?";
  if (hash.startsWith("#/project/")) {
    await renderProject(main, decodeURIComponent(hash.slice("#/project/".length)));
  } else if (hash === "#/about") {
    document.querySelector('[data-nav="about"]').setAttribute("aria-current", "page");
    renderAbout(main);
  } else {
    document.querySelector('[data-nav="home"]').setAttribute("aria-current", "page");
    renderHome(main);
  }
  if (hash !== "#/" && hash !== "") scrollTo(0, 0);
}

let resizeTimer;
addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(drawTracks, 120); });
addEventListener("hashchange", route);
load().then(route).catch((e) => {
  document.getElementById("main").replaceChildren(h("p", {}, "Could not load project data. ", String(e)));
});
