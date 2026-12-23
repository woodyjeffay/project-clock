// Project Clock: static site. Reads data/projects.json + data/meta.json (built by pipeline/04_build.py).
// All source-derived text is inserted with textContent (via h()), never innerHTML.

const DAY = 86400000;
const PAGE = 40;
const REASON = {
  planning_consent: "Planning consent",
  ministerial_decision: "Waiting for a minister’s decision",
  legal_challenge: "Legal challenge",
  grid_connection: "Grid connection",
  funding_spending_review: "Funding",
  delivery_contractor: "Delivery problems",
  policy_political: "Change of policy",
  left_portfolio_or_cancelled: "Left the portfolio or cancelled",
};
const DEPARTMENT = {
  CO: "Cabinet Office", DBT: "Business and Trade", DCMS: "Culture, Media and Sport", DEFRA: "Environment, Food and Rural Affairs",
  DESNZ: "Energy Security and Net Zero", DFE: "Education", DFT: "Transport", DHSC: "Health and Social Care",
  DSIT: "Science, Innovation and Technology", DWP: "Work and Pensions", FCDO: "Foreign, Commonwealth and Development Office",
  HMLR: "HM Land Registry", HMRC: "HM Revenue and Customs", HMT: "HM Treasury", HO: "Home Office",
  MHCLG: "Housing, Communities and Local Government", MOD: "Defence", MOJ: "Justice", NCA: "National Crime Agency", VOA: "Valuation Office Agency",
};

let PROJECTS = [];
let META = {};
const state = { view: "all", q: "", limit: PAGE };

// ------------------------------------------------------------------ helpers
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const $ = (id) => document.getElementById(id);
const hidden = (text) => h("span", { class: "hid" }, text);
const ms = (iso) => Date.parse(iso + "T00:00:00Z");
const fmt = (iso, opts) => new Date(ms(iso)).toLocaleDateString("en-GB", { ...opts, timeZone: "UTC" }).replace("Sept ", "Sep ");
const fmtMonth = (iso) => (iso ? fmt(iso, { month: "short", year: "numeric" }) : "–");
const fmtDate = (iso) => (iso ? fmt(iso, { day: "numeric", month: "long", year: "numeric" }) : "–");
const fmtInt = (n) => Math.floor(n).toLocaleString("en-GB");
const capital = (t) => t[0].toUpperCase() + t.slice(1);
function duration(days) {
  if (days >= 365) {
    const y = (days / 365.25).toFixed(1).replace(".0", "");
    return `${y} year${y === "1" ? "" : "s"}`;
  }
  if (days >= 60) return `${Math.round(days / 30.44)} months`;
  return `${days} day${days === 1 ? "" : "s"}`;
}

/** Some sources publish names in capitals. Put those in normal case, leaving acronyms and codes alone. */
const ACRONYMS = new Set(["AUKUS", "BEGA", "BESS", "CENOS", "INTOG", "SIXEP", "UK"]);
const SMALL_WORDS = new Set(["and", "for", "of", "the", "to"]);
function tidyName(name) {
  const text = name.replace(/\s+/g, " ").trim();
  if (text !== text.toUpperCase() || text.length < 8) return text;
  return text.split(" ").map((word, i) => {
    const bare = word.replace(/[^A-Z0-9]/g, "");
    const isCode = /\d/.test(bare) || /^[IVX]+$/.test(bare) || ACRONYMS.has(bare) || !/[AEIOUY]/.test(bare)
      || (/^\(.*\)$/.test(word) && word !== "(FIXED)");
    if (isCode) return word;
    const lower = word.toLowerCase();
    if (i && SMALL_WORDS.has(lower)) return lower;
    return lower.replace(/(^|[-(])([a-z])/g, (_, lead, c) => lead + c.toUpperCase());
  }).join(" ").replace("Transpennine", "TransPennine");
}

/** Whole days late now. A live project still waiting keeps getting later after the snapshot date. */
function daysLate(p, now = Date.now()) {
  if (p.delay_days == null) return null;
  if (!p.delay_running || !p.live) return p.delay_days;
  return Math.max(p.delay_days, Math.floor((now - ms(p.baseline_date)) / DAY));
}
/** Grid connection dates that moved between register editions. Listed on their own, because one
 *  queue reform re-dated hundreds at once and would swamp everything else. */
const isMovedGridDate = (p) => p.source === "tec" && !p.delay_running;
const isListed = (p) => p.live && p.infrastructure && daysLate(p) > 0;
const reason = (p) => REASON[p.blocker] || null;
const projectHref = (id) => `#/project/${encodeURIComponent(id)}`;

const VIEWS = {
  all: {
    tab: "All", has: (p) => !isMovedGridDate(p),
    title: (n) => `${n} UK infrastructure project${n === 1 ? " is" : "s are"} running late`,
    note: () => "Measured against a date that was published for each one.",
  },
  gmpp: {
    tab: "Government projects", has: (p) => p.source === "gmpp",
    title: (n) => `${n} government project${n === 1 ? " now ends" : "s now end"} later than first promised`,
    note: () => `From the Major Projects reports, 2012 to ${fmtMonth(META.snapshots.gmpp)}.`,
  },
  tec: {
    tab: "Grid connections", has: (p) => p.source === "tec" && p.delay_running,
    title: (n) => `${n} project${n === 1 ? " has passed its" : "s have passed their"} grid connection date and ${n === 1 ? "is" : "are"} still waiting`,
    note: () => `From the national grid connection register, dated ${fmtDate(META.snapshots.tec)}. The register can lag behind what has been built.`,
  },
  pins: {
    tab: "Planning", has: (p) => p.source === "pins",
    title: (n) => `${n} planning case${n === 1 ? " is past the date it was" : "s are past the date they were"} due`,
    note: () => `From the Planning Inspectorate register, dated ${fmtDate(META.snapshots.pins)}.`,
  },
  moved: {
    tab: "Moved grid dates", has: isMovedGridDate,
    title: (n) => `${n} grid connection${n === 1 ? " has" : "s have"} been given a later date`,
    note: () => `Changes since ${fmtMonth(META.snapshots.tec_first)}. Counted separately, because the 2025 queue reform moved hundreds of them at once.`,
  },
};

// ------------------------------------------------------------------ data
async function load() {
  const [p, m] = await Promise.all([
    fetch("data/projects.json").then((r) => r.json()),
    fetch("data/meta.json").then((r) => r.json()),
  ]);
  PROJECTS = p;
  for (const project of PROJECTS) project.name = tidyName(project.name);
  META = m;
  $("build-info").textContent = `Planning register ${fmtDate(m.snapshots.pins)}. Grid register ${fmtDate(m.snapshots.tec)}. `
    + `Major Projects report ${fmtDate(m.snapshots.gmpp)}. Renewables database ${fmtDate(m.snapshots.repd)}. Updated ${fmtDate(m.built_at.slice(0, 10))}.`;
}

// ------------------------------------------------------------------ bars
/** Map dates to a percentage across the track, wide enough for every row and today. */
function scale(times) {
  const start = Math.min(...times), end = Math.max(...times);
  return (t) => `${(((t - start) / (end - start || 1)) * 100).toFixed(2)}%`;
}
function track(x, from, to, label, struck) {
  return h("span", { class: struck ? "track" : "track past" },
    h("span", { class: "t", style: `--now:${x(Date.now())};--a:${x(from)};--z:${x(to)}` },
      struck ? h("s", {}, struck) : null, h("span", { class: "bar" }), h("b", {}, label)));
}

// ------------------------------------------------------------------ home
function renderHome(hero, main) {
  const view = VIEWS[state.view];
  const set = PROJECTS.filter((p) => isListed(p) && view.has(p)).sort((a, b) => daysLate(b) - daysLate(a));

  const search = h("input", { id: "q", type: "search", placeholder: "Find a project", autocomplete: "off" });
  search.value = state.q;
  search.addEventListener("input", () => { state.q = search.value; state.limit = PAGE; drawList(); });
  hero.replaceChildren(
    h("h1", {}, view.title(set.length)),
    h("p", { class: "sub" }, view.note()),
    h("div", { class: "tools" },
      h("div", { class: "tabs", role: "group", "aria-label": "Show" }, Object.entries(VIEWS).map(([key, v]) =>
        h("button", {
          type: "button", "data-view": key, "aria-pressed": String(key === state.view),
          onclick: () => {
            state.view = key; state.limit = PAGE;
            renderHome(hero, main);
            hero.querySelector(`[data-view="${key}"]`).focus({ preventScroll: true });
          },
        }, v.tab))),
      h("form", { role: "search", onsubmit: (e) => e.preventDefault() }, h("label", { class: "hid", for: "q" }, "Find a project"), search)),
  );

  const count = h("p", { class: "hid", "aria-live": "polite" });
  const list = h("div");
  main.replaceChildren(count, list);

  function drawList() {
    const q = state.q.trim().toLowerCase();
    const rows = set.filter((p) => !q || `${p.name} ${p.owner || ""} ${DEPARTMENT[p.owner] || ""} ${p.source_ref}`.toLowerCase().includes(q));
    count.textContent = `${rows.length} project${rows.length === 1 ? "" : "s"}`;
    if (!rows.length) {
      list.replaceChildren(h("p", { class: "none" }, q
        ? `No late project here matches “${state.q.trim()}”. Try part of a name, or a company or department.`
        : "Nothing in this group is late at the moment."));
      return;
    }
    const now = Date.now();
    const ends = (p) => (p.delay_running ? now : ms(p.forecast_date));
    const x = scale([now, ...set.flatMap((p) => [ms(p.baseline_date), ends(p)])]);
    list.replaceChildren(
      h("div", { class: "row head", "aria-hidden": "true" },
        h("span", { class: "name" }, "Project"),
        h("span", { class: "track" }, h("span", { class: "t", style: `--now:${x(now)}` }, h("i", {}, "Today"))),
        h("span", { class: "by" }, "Late by")),
      ...rows.slice(0, state.limit).map((p) => {
        const end = p.delay_running ? "still waiting" : fmtMonth(p.forecast_date);
        const late = duration(daysLate(p));
        const why = state.view === "moved" ? null : reason(p);
        return h("a", {
          class: "row", href: projectHref(p.id),
          "aria-label": `${p.name}: promised ${fmtMonth(p.baseline_date)}, ${p.delay_running ? end : `now ${end}`}, ${late} late${why ? `. ${why}` : ""}`,
        },
        h("span", { class: "name" }, p.name, why ? h("small", {}, why) : null),
        track(x, ms(p.baseline_date), ends(p), end, fmtMonth(p.baseline_date)),
        h("span", { class: "by" }, late));
      }),
    );
    if (rows.length > state.limit) {
      list.append(h("button", { id: "more", type: "button", onclick: () => {
        const next = state.limit;
        state.limit = Infinity;
        drawList();
        list.querySelectorAll("a.row")[next].focus({ preventScroll: true });
      } }, `Show all ${rows.length}`));
    }
  }
  drawList();
}

// ------------------------------------------------------------------ project page
/** The big line at the top: the promised date crossed out and what replaced it, or where things stand. */
function headline(p) {
  const late = daysLate(p);
  if (late > 0) {
    const left = !p.live && p.source === "tec";
    const now = p.forecast_date ? fmtMonth(p.forecast_date) : left ? "Left the register" : p.delay_running ? "Still waiting" : p.status_label;
    const after = p.live ? (p.delay_running ? " late and counting" : " late")
      : p.source === "gmpp" ? " late when it left the portfolio"
      : left ? " late when it left the grid register"
      : ` late. ${p.status_label}.`;
    return [
      h("p", { class: "dates" }, h("s", {}, hidden("First promised "), fmtMonth(p.baseline_date)), " ", h("span", {}, now)),
      h("p", { class: "gap" }, duration(late) + after)];
  }
  if (p.baseline_date) {
    return [
      h("p", { class: "dates" }, fmtMonth(p.forecast_date || p.baseline_date)),
      h("p", { class: "gap" }, p.live ? "Not late so far" : `Not late. ${p.source === "tec" ? "No longer on the grid register" : p.status_label}.`)];
  }
  return [
    h("p", { class: "dates words" }, p.status_label),
    h("p", { class: "gap" }, p.time_in_stage_days != null ? `For ${duration(p.time_in_stage_days)}. ` : null,
      "No end date is available, so there’s no delay to measure.")];
}

function table(headings, rows) {
  return h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, headings.map((c) => h("th", { scope: "col" }, c)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, c ?? "–")))))));
}

/** One row per change of date, with runs of reports that gave the same date merged. */
function dateHistory(p) {
  const given = p.history.filter((r) => r.snapshot_date && r.forecast_date);
  const out = [];
  if (given.length > 1 && p.baseline_date) {
    const runs = [];
    for (const r of given) {
      const last = runs.at(-1);
      if (last && last.date === r.forecast_date) last.to = r.snapshot_date;
      else runs.push({ from: r.snapshot_date, to: r.snapshot_date, date: r.forecast_date });
    }
    const moves = runs.length - 1;
    const reports = p.source === "gmpp";
    const when = (iso) => (reports ? iso.slice(0, 4) : fmtMonth(iso));
    const label = ({ from, to }) => {
      const a = when(from), b = when(to);
      if (a === b) return `${a} ${reports ? "report" : "register"}`;
      return `${a} ${reports && b - a === 1 ? "and" : "to"} ${b}${reports ? " reports" : ""}`;
    };
    const base = ms(p.baseline_date);
    const x = scale([Date.now(), base, ...runs.map((r) => ms(r.date))]);
    out.push(h("h2", {}, !moves ? "The date hasn’t moved" : moves === 1 ? "The date has moved once" : moves === 2 ? "The date has moved twice" : `The date has moved ${["three", "four", "five", "six", "seven", "eight", "nine"][moves - 3] || moves} times`),
      ...runs.map((r, i) => {
        const shift = i ? Math.round((ms(r.date) - ms(runs[i - 1].date)) / DAY) : 0;
        // A date earlier than the promise (after a redefinition) is a mark, not a bar of lateness.
        return h("div", { class: "row" }, h("span", { class: "name" }, label(r)),
          track(x, Math.min(base, ms(r.date)) === base ? base : ms(r.date), ms(r.date), fmtMonth(r.date)),
          h("span", { class: "by" }, shift ? `${shift < 0 ? "−" : "+"}${duration(Math.abs(shift))}` : ""));
      }));
  }
  if (p.source === "gmpp" && p.history.length) {
    out.push(h("details", {}, h("summary", {}, "What every report said"),
      table(["Report", "End date given", "Note"], p.history.map((r) => [
        r.snapshot_date ? fmtMonth(r.snapshot_date) : "Later reports", r.forecast_date ? fmtDate(r.forecast_date) : null,
        r.note || (r.dca ? `Delivery confidence: ${r.dca}` : "")]))));
  }
  return out;
}

function planningStages(p) {
  const stages = p.detail?.stages || [];
  if (!stages.length) {
    return [h("h2", {}, "Planning stages"), h("p", {}, p.detail?.anticipated_submission
      ? `Not submitted yet. The applicant expects to submit: ${p.detail.anticipated_submission}.`
      : "No stage with a legal deadline has started yet.")];
  }
  return [
    h("h2", {}, "Each stage against its legal deadline"),
    ...stages.map((st) => {
      const running = st.state === "running";
      const over = running && p.live && st.deadline ? Math.max(st.overrun_days || 0, Math.floor((Date.now() - ms(st.deadline)) / DAY)) : st.overrun_days;
      const end = st.end ? `finished ${fmtDate(st.end)}` : running ? "still waiting" : st.state === "withdrawn" ? "withdrawn" : null;
      return h("div", { class: "row" }, h("span", { class: "name" }, capital(st.stage)),
        h("span", { class: "mid" }, [st.deadline ? `Due ${fmtDate(st.deadline)}` : null, end].filter(Boolean).join(", ") || "No dates recorded"),
        h("span", { class: "by" }, over > 0 ? duration(over) : st.end ? "On time" : ""));
    }),
    h("p", { class: "from" }, "Lawful extensions aren’t in the register, so an extended deadline still counts as late."),
  ];
}

function gridStages(p) {
  const stages = p.detail?.stages || [];
  if (!stages.length) return [];
  return [h("h2", {}, "Grid connection stages"), table(
    ["Stage", "MW added", "Total MW", "Contracted from", "Earliest date seen", "Status"],
    stages.map((st) => [st.stage, st.mw_change, st.mw_cumulative, fmtDate(st.effective_from), fmtDate(st.baseline_effective_from), st.row_status]))];
}

function renewableDates(p) {
  const det = p.detail || {};
  const dates = Object.entries(det.dates || {}).filter(([, v]) => v).sort((a, b) => a[1].localeCompare(b[1]));
  const m = det.tec_match;
  return [
    dates.length ? h("h2", {}, "What has happened so far") : null,
    dates.length ? table(["Step", "Date"], dates.map(([k, v]) => [k, fmtDate(v)])) : null,
    m ? h("h2", {}, "Its grid connection") : null,
    m ? h("p", {}, `Contracted from ${fmtDate(m.tec_first_connection)} at ${m.tec_site}. Matched to `,
      h("a", { href: projectHref(`tec:${m.tec_project_id}`) }, m.tec_name),
      ` in the grid register by name, technology, region and capacity (${m.confidence} confidence).`) : null,
  ].filter(Boolean);
}

function whySection(p) {
  const det = p.detail || {};
  const late = daysLate(p) > 0;
  const why = reason(p);
  const out = [];
  if (why || late) {
    out.push(h("h2", {}, p.blocker === "left_portfolio_or_cancelled" ? "What happened to it"
      : `${late ? "Why it’s late" : "What’s holding it up"}${why ? `: ${why[0].toLowerCase()}${why.slice(1)}` : ""}`));
  }
  if (p.blocker_evidence) {
    const quoted = p.blocker_evidence_url || p.blocker_evidence_source;
    if (quoted) out.push(h("blockquote", {}, `“${p.blocker_evidence}”`));
    else out.push(h("p", {}, p.blocker_evidence));
    out.push(h("p", { class: "from" }, p.blocker_evidence_url
      ? [h("a", { href: p.blocker_evidence_url, rel: "noopener" }, "Project updates"), p.blocker_evidence_date ? `, ${p.blocker_evidence_date}` : null]
      : quoted ? `From the department’s ${p.blocker_evidence_source.toLowerCase()}, ${fmtMonth(p.blocker_evidence_date)} report`
      : "Worked out from the source’s own fields"));
  } else if (late && !why) {
    out.push(h("p", {}, p.source === "gmpp"
      ? (det.blocker_review ? "The department’s report doesn’t give a clear reason." : "No reason recorded yet. The department’s text for this project hasn’t been classified.")
      : `The ${p.source === "pins" ? "planning" : "grid"} register doesn’t give a reason.`));
  }
  if (det.blocker_review) {
    out.push(h("p", { class: "from" }, det.blocker_review.by_hand
      ? `Classified from the department’s text (${det.blocker_review.confidence} confidence) and reviewed by hand.`
      : "Classified from the department’s text by a language model and confirmed by a second, independent model review. Not yet checked by a person."));
  }
  if (p.status_evidence) {
    out.push(h("h2", {}, `Status: ${p.status_label.toLowerCase()}`), h("blockquote", {}, `“${p.status_evidence.quote}”`),
      h("p", { class: "from" }, h("a", { href: p.status_evidence.evidence_url, rel: "noopener" }, "Project updates"),
        p.status_evidence.date ? `, ${p.status_evidence.date}` : null));
  }
  if (p.source === "gmpp") out.push(...promiseSource(det));
  return out;
}

/** Where a Major Projects promised date came from, including any redefinition. */
function promiseSource(det) {
  const bs = det.baseline_source || {};
  const out = [];
  if (bs.edition) {
    out.push(h("h2", {}, "Where the promised date comes from"), h("p", {}, bs.type === "schedule_narrative"
      ? `The department’s own words in the ${fmtMonth(bs.edition)} report:`
      : `The earliest end date counted, first published in the ${fmtMonth(bs.edition)} report.`));
    if (bs.quote) out.push(h("blockquote", {}, `“${bs.quote}”`));
  }
  if (det.baseline_reset) {
    out.push(h("p", {}, `The end date was redefined in the ${fmtMonth(det.baseline_reset.edition)} report, so earlier dates aren’t counted as the promise:`),
      h("blockquote", {}, `“${det.baseline_reset.quote}”`));
  }
  const slips = det.narrative_slips || [];
  if (slips.length) {
    out.push(h("details", {}, h("summary", {}, "Date changes the department described"), slips.map((sl) => [
      h("p", {}, `“${sl.quote}”`), h("p", { class: "from" }, `${fmtMonth(sl.edition)} report: ${fmtDate(sl.from)} to ${fmtDate(sl.to)}`)]).flat()));
  }
  if (det.schedule_narrative_latest) {
    out.push(h("details", {}, h("summary", {}, "What the department says about the schedule"), h("p", { class: "said" }, det.schedule_narrative_latest)));
  }
  return out;
}

function detailsList(p) {
  const det = p.detail || {};
  const src = { pins: "Planning Inspectorate project page", gmpp: "Major Projects data on GOV.UK", repd: "Renewable Energy Planning Database", tec: "Grid connection register (NESO)" }[p.source];
  const confidence = det.dca && (/^(red|amber|green)/i.test(det.dca) ? capital(det.dca.toLowerCase()) : det.dca);
  const rows = [
    ["Status", p.status_label + (det.status_detail && det.status_detail !== p.status_label ? ` (${det.status_detail})` : "")],
    [p.live && daysLate(p) > 0 || !p.forecast_date ? "First promised" : "Promised", p.baseline_date && [fmtDate(p.baseline_date), p.baseline_label ? h("div", { class: "from" }, p.baseline_label) : null]],
    [p.live ? "Now expected" : "Last date given", p.forecast_date && fmtDate(p.forecast_date)],
    ["In this stage since", p.stage_start && fmtDate(p.stage_start)],
    ["Cost", p.cost_m != null && (p.cost_m >= 1000 ? `£${(p.cost_m / 1000).toFixed(1)} billion` : `£${fmtInt(p.cost_m)} million`)],
    ["Capacity", p.capacity_mw != null && `${fmtInt(p.capacity_mw)} MW`],
    ["Type", p.subsector && p.subsector.replaceAll(";", ", ")],
    ["Department", p.source === "gmpp" && (DEPARTMENT[p.owner] || p.owner)],
    ["Company", p.source !== "gmpp" && p.owner],
    ["Delivery confidence", confidence],
    ["Location", det.location || [det.county, det.country].filter(Boolean).join(", ")],
    ["Planning authority", det.planning_authority && [det.planning_authority, det.planning_reference ? ` (${det.planning_reference})` : null]],
    ["Connection site", det.connection_site],
    ["Transmission owner", det.host_to],
    ["Agreement", [det.agreement_type, det.gate && `gate ${det.gate}`].filter(Boolean).join(", ")],
    ["Reference", p.source_ref],
    ["Source", h("a", { href: p.source_url, rel: "noopener" }, src)],
    ["Archived file", det.source_file],
    ["Data notes", p.flags?.length && capital(p.flags.map((f) => f.replaceAll("_", " ")).join("; "))],
  ].filter(([, v]) => v);
  return h("dl", {}, rows.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]).flat());
}

async function renderProject(hero, main, id) {
  const lean = PROJECTS.find((p) => p.id === id);
  const back = h("a", { class: "back", href: "#/" }, "All late projects");
  if (!lean) {
    hero.replaceChildren(back, h("h1", {}, "Project not found"), h("p", { class: "sub" }, "It may have been renamed or removed from its source."));
    return;
  }
  const res = await fetch(`data/${lean.detail_file}`);
  if (!res.ok) throw new Error(`Project file returned ${res.status}`);
  const p = await res.json();
  if (location.hash !== projectHref(id) && decodeURIComponent(location.hash) !== `#/project/${id}`) return; // moved on while loading
  p.name = lean.name;
  document.title = `${p.name}: Project Clock`;
  hero.replaceChildren(back, h("h1", {}, p.name), ...headline(p));
  const body = { pins: planningStages, repd: renewableDates, tec: (q) => [...dateHistory(q), ...gridStages(q)], gmpp: dateHistory }[p.source](p);
  const why = whySection(p);
  const details = h("section", {}, h("h2", {}, "Details"), detailsList(p));
  main.replaceChildren(...body, why.length ? h("div", { class: "two" }, h("section", {}, why), details) : details);
}

// ------------------------------------------------------------------ about
function renderAbout(hero, main) {
  document.title = "How this is measured: Project Clock";
  hero.replaceChildren(h("h1", {}, "How this is measured"),
    h("p", { class: "sub" }, "Project Clock tracks UK infrastructure projects that are late against a date someone promised, and records what is holding them back."));
  // Static text written by us (no source data), so innerHTML is safe here.
  const el = h("div", { class: "prose" });
  el.innerHTML = `
  <p>It uses public data only and archives every download, because most sources only show the current state.</p>
  <p><strong>Delay means different things in different sources.</strong> A planning decision three months past its legal deadline and a rail programme whose forecast end date has moved by ten years both count as late. The site counts late projects but never adds their delays into one total. Every project page says which kind of promised date it is measured against.</p>

  <h2>What counts as a promised date</h2>
  <div class="scroll"><table>
    <thead><tr><th>Source</th><th>Promised date (baseline)</th><th>Delay</th></tr></thead>
    <tbody>
      <tr><td>Planning register</td><td><strong>Statutory deadline</strong> for the current stage: 28 days to accept an application, 6 months of examination, 3 months to write the recommendation, 3 months for the minister's decision.</td><td>Days past the deadline. Keeps growing (a <em>running clock</em>) until the stage completes.</td></tr>
      <tr><td>Planning register, pre-application</td><td>The applicant's own <strong>published submission period</strong>, when it has passed.</td><td>Days since the end of that period.</td></tr>
      <tr><td>Grid connection queue (NESO TEC register)</td><td>The <strong>contracted connection date</strong>, or the earliest date in any archived edition of the register.</td><td>Days a passed connection date has gone unmet (a running clock), or how far the date has moved between editions.</td></tr>
      <tr><td>Renewable Energy Planning Database</td><td><strong>None.</strong> The database records what has happened, not what was promised.</td><td>No delay figure. The project page shows how long it has been in its current stage: the time since the project entered its current stage (application submitted, consented, under construction). Projects of 50 MW and over.</td></tr>
      <tr><td>Major Projects Portfolio</td><td>The <strong>earliest end date published</strong> in any annual edition (2012 to 2026), or an earlier end date quoted in the department's schedule narrative ("changed from X to Y").</td><td>Latest published end date minus the promised date. Fixed at the size last published; it does not tick.</td></tr>
    </tbody>
  </table></div>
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

  <h2>Why a project is late</h2>
  <p>Each delay gets one reason from a fixed list: planning consent, waiting for a minister’s decision, legal challenge, grid connection, funding, delivery problems, change of policy, left the portfolio or cancelled, or unknown. Every tag carries the source field or quoted sentence it came from. Planning tags come from rules (which stage is overdue) and from hand-reviewed quotes, such as High Court orders quashing a decision. Major Projects narratives are classified into the same list with a verbatim quote. Each classification is checked by a second, independent model review before it is published; the project page says whether a person has also checked it. Where the department's text gives no reason, the reason is unknown, and the list shows none.</p>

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
  main.replaceChildren(el);
}

// ------------------------------------------------------------------ router
let homeScroll = 0;
let onHome = false;
async function route() {
  const hash = location.hash || "#/";
  const hero = $("hero"), main = $("main");
  const about = document.querySelector('[data-nav="about"]');
  about.removeAttribute("aria-current");
  document.title = "Project Clock: how late is UK infrastructure?";
  const goingHome = !hash.startsWith("#/project/") && hash !== "#/about";
  if (!goingHome) main.replaceChildren();
  onHome = goingHome;
  try {
    if (hash.startsWith("#/project/")) await renderProject(hero, main, decodeURIComponent(hash.slice("#/project/".length)));
    else if (hash === "#/about") { about.setAttribute("aria-current", "page"); renderAbout(hero, main); }
    else renderHome(hero, main);
  } catch (e) {
    hero.replaceChildren(h("h1", {}, "This page didn’t load"), h("p", { class: "sub" }, "Check your connection and reload the page."));
    main.replaceChildren(h("p", { class: "from" }, String(e)));
  }
  scrollTo(0, goingHome ? homeScroll : 0);
}

// Coming back to the list returns to the same place in it.
addEventListener("scroll", () => { if (onHome) homeScroll = scrollY; }, { passive: true });
document.querySelector(".brand").addEventListener("click", () => {
  Object.assign(state, { view: "all", q: "", limit: PAGE });
  homeScroll = 0;
  if (onHome) route();
});
// The router owns the hash, so the skip link moves focus itself.
document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
addEventListener("hashchange", route);
load().then(route).catch((e) => {
  $("hero").replaceChildren(h("h1", {}, "The project list didn’t load"), h("p", { class: "sub" }, "Check your connection and reload the page."));
  $("main").replaceChildren(h("p", { class: "from" }, String(e)));
});
