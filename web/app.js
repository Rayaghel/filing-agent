/* Filing Agent — single-page UI. Hash routes:
 *   #/                 screener
 *   #/company/FCX      company detail
 *   #/commodity/copper commodity + forecast models
 *   #/learn            glossary
 */
const $ = (sel, el = document) => el.querySelector(sel);
const app = $("#app");
const state = { glossary: {}, screener: null, status: {}, charts: [] };

/* ---------------- utilities ---------------- */
/* Static mode (window.STATIC_DATA_BASE set): read pre-built JSON files instead of the API. */
const STATIC_BASE = window.STATIC_DATA_BASE;
const _staticCache = {};
async function staticApi(path) {
  const get = async (f) => {
    if (!_staticCache[f]) {
      const r = await fetch(STATIC_BASE + f);
      if (!r.ok) throw new Error("No data for this page in the snapshot");
      _staticCache[f] = await r.json();
    }
    return _staticCache[f];
  };
  const [p, q] = path.split("?");
  const parts = p.split("/").filter(Boolean); // ["api", ...]
  if (p === "/api/status") return { llm_configured: false, static: true, refresh: { running: false } };
  if (p === "/api/screener") return get("screener.json");
  if (p === "/api/glossary") return get("glossary.json");
  if (p === "/api/commodities") return get("commodities.json");
  if (p === "/api/backtest") return get("backtest.json");
  if (p === "/api/holdings") throw new Error("Holdings need the live server — this snapshot is read-only");
  if (parts[1] === "company") return get(`companies/${parts[2].toUpperCase()}.json`);
  if (parts[1] === "commodity" && parts[3] === "time-travel") {
    const m = new URLSearchParams(q).get("months_back");
    return (await get(`time-travel/${parts[2]}.json`))[m];
  }
  if (parts[1] === "commodity") return get(`commodities/${parts[2]}.json`);
  throw new Error("Not available in the snapshot");
}

const api = async (path, opts) => {
  if (STATIC_BASE) return staticApi(path);
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function money(v, ccy = "USD", digits = 1) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  const a = Math.abs(v), sign = v < 0 ? "−" : "";
  const sym = ccy === "USD" ? "$" : ccy ? ccy + " " : "";
  if (a >= 1e12) return `${sign}${sym}${(a / 1e12).toFixed(digits)}T`;
  if (a >= 1e9) return `${sign}${sym}${(a / 1e9).toFixed(digits)}B`;
  if (a >= 1e6) return `${sign}${sym}${(a / 1e6).toFixed(0)}M`;
  if (a >= 1e3) return `${sign}${sym}${(a / 1e3).toFixed(0)}K`;
  return `${sign}${sym}${a.toFixed(2)}`;
}
const pct = (v, d = 0) => (v === null || v === undefined || isNaN(v) ? "—" : `${v < 0 ? "−" : ""}${Math.abs(v * 100).toFixed(d)}%`);
const mult = (v, d = 1) => (v === null || v === undefined || isNaN(v) ? "—" : `${v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}×`);
const num = (v, d = 2) => (v === null || v === undefined || isNaN(v) ? "—" : Number(v).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d }));

/** A glossary-aware label: hover shows definition. */
function term(key, label) {
  const g = state.glossary[key];
  const text = label || (g ? g.term : key);
  return g ? `<span class="term" data-term="${key}">${esc(text)}</span>` : esc(text);
}

const FLAG_ICON = { good: "▲", bad: "▼", watch: "●" };
const flagBadge = (f) => `<span class="badge ${f.type}">${FLAG_ICON[f.type] || ""} ${esc(f.text)}</span>`;
const scorePill = (s) => s === null || s === undefined ? `<span class="score">—</span>`
  : `<span class="score ${s >= 65 ? "hi" : s < 35 ? "lo" : ""}">${s}</span>`;

/* ---------------- tooltip ---------------- */
// Mouse: hover shows a tip, moving away hides it. Tap/click: the tip stays open
// with a close button until you press it, tap elsewhere, scroll or press Esc.
const tip = $("#tip");
let tipPinned = false;

function showTip(t, pinned) {
  const g = state.glossary[t.dataset.term];
  if (!g) return;
  tipPinned = pinned;
  tip.innerHTML = `${pinned ? `<button class="tip-close" type="button" aria-label="Close explanation">×</button>` : ""}
    <b>${esc(g.term)}</b>${esc(g.definition)}${g.why ? `<div class="why">${esc(g.why)}</div>` : ""}`;
  tip.classList.add("show");
  tip.classList.toggle("pinned", pinned);
  const r = t.getBoundingClientRect();
  const w = tip.offsetWidth, h = tip.offsetHeight;
  const x = Math.min(window.innerWidth - w - 12, Math.max(12, r.left));
  let y = r.bottom + 8;
  if (y + h > window.innerHeight - 8) y = Math.max(8, r.top - h - 8);
  tip.style.left = x + "px"; tip.style.top = y + "px";
  if (pinned) tip.querySelector(".tip-close").onclick = (e) => { e.stopPropagation(); hideTip(); };
}

function hideTip() {
  tipPinned = false;
  tip.classList.remove("show", "pinned");
}

// Hover only for a real mouse; a finger "hover" on phones would never un-hover.
document.addEventListener("pointerover", (e) => {
  if (e.pointerType !== "mouse") return;
  const t = e.target.closest("[data-term]");
  if (t && !tipPinned) showTip(t, false);
});
document.addEventListener("pointerout", (e) => {
  if (e.pointerType === "mouse" && e.target.closest("[data-term]") && !tipPinned) hideTip();
});

// Capture phase so a tap on a term doesn't also trigger the row or link around it.
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-term]");
  if (t) {
    e.preventDefault();
    e.stopPropagation();
    showTip(t, true);
  } else if (!e.target.closest("#tip")) {
    hideTip();
  }
}, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });
window.addEventListener("scroll", hideTip, { passive: true });

/* ---------------- theme ---------------- */
$("#themeBtn").onclick = () => {
  const cur = document.documentElement.dataset.theme
    || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.documentElement.dataset.theme = cur === "dark" ? "light" : "dark";
  try { localStorage.setItem("theme", document.documentElement.dataset.theme); } catch (_) {}
  route();
};
try { const t = localStorage.getItem("theme"); if (t) document.documentElement.dataset.theme = t; } catch (_) {}

/* ---------------- charts (ECharts, themed from tokens) ---------------- */
function disposeCharts() { state.charts.forEach((c) => c.dispose()); state.charts = []; ttChart = null; }
window.addEventListener("resize", () => state.charts.forEach((c) => c.resize()));

function baseChart(el, option) {
  const c = echarts.init(el, null, { renderer: "svg" });
  const ink2 = css("--text-secondary"), grid = css("--grid"), axis = css("--axis");
  const defaults = {
    textStyle: { fontFamily: css("--font-sans"), color: ink2 },
    grid: { left: 8, right: 16, top: 28, bottom: 8, containLabel: true },
    tooltip: {
      trigger: "axis", backgroundColor: css("--surface-1"), borderColor: css("--border-strong"),
      textStyle: { color: css("--text-primary"), fontSize: 12 }, axisPointer: { lineStyle: { color: axis } },
    },
    legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, textStyle: { color: ink2, fontSize: 12 } },
  };
  const ax = (a) => ({
    axisLine: { lineStyle: { color: axis } }, axisTick: { show: false },
    axisLabel: { color: ink2, fontSize: 11 }, splitLine: { lineStyle: { color: grid } }, ...a,
  });
  option.xAxis = Array.isArray(option.xAxis) ? option.xAxis.map(ax) : ax(option.xAxis || {});
  option.yAxis = Array.isArray(option.yAxis) ? option.yAxis.map(ax) : ax(option.yAxis || {});
  option.yAxis.splitLine = option.yAxis.splitLine || { lineStyle: { color: grid } };
  c.setOption({ ...defaults, ...option, tooltip: { ...defaults.tooltip, ...(option.tooltip || {}) },
    legend: option.legend === false ? { show: false } : { ...defaults.legend, ...(option.legend || {}) } });
  state.charts.push(c);
  return c;
}
const series = (i) => css(`--series-${i}`);
const shortMoney = (v) => {
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(a >= 1e10 ? 0 : 1) + "B";
  if (a >= 1e6) return (v / 1e6).toFixed(0) + "M";
  return v;
};

/* ---------------- router ---------------- */
async function route() {
  disposeCharts();
  hideTip();
  // Accepts "#/company/FCX" and the link-safe "#company-FCX" form.
  const h = (location.hash || "#/").slice(1);
  const m = h.match(/^(company|commodity)-(.+)$/);
  const [, page, arg] = m ? ["", m[1], m[2]] : h === "screener" ? ["", ""]
    : h.includes("/") ? h.split("/") : ["", h];
  document.querySelectorAll("[data-nav]").forEach((a) =>
    a.classList.toggle("active", a.dataset.nav === (page || "screener")));
  try {
    if (page === "company") await renderCompany(arg);
    else if (page === "commodity") await renderCommodity(arg || "copper");
    else if (page === "learn") renderLearn();
    else if (page === "backtest") await renderBacktest();
    else if (page === "holdings") await renderHoldings();
    else if (page === "picks") await renderPicks();
    else await renderScreener();
  } catch (e) {
    app.innerHTML = `<div class="card empty">Couldn't load this page: ${esc(e.message)}</div>`;
  }
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);

$("#search").addEventListener("change", (e) => {
  const v = e.target.value.trim().toUpperCase();
  if (v) location.hash = `#/company/${v}`;
  e.target.value = "";
});

/* ======================================================================
   SCREENER
   ====================================================================== */
const normEv = (r) => r.norm_ebitda_negative ? `<span class="neg" title="Loss-making at long-run prices">n/m</span>` : mult(r.norm_ev_to_ebitda);
const SCREENER_COLS = [
  { key: "quality", label: "Quality", term: "quality", fmt: (r) => scorePill(r.quality) },
  { key: "value", label: "Value", term: "value", fmt: (r) => scorePill(r.value) },
  { key: "ev_to_ebitda", label: "EV/EBITDA now", term: "ev_to_ebitda", fmt: (r) => mult(r.ev_to_ebitda) },
  { key: "norm_ev_to_ebitda", label: "Normalised", term: "normalised", fmt: normEv },
  { key: "fwd_ev_to_ebitda", label: "Forward", term: "forward", fmt: (r) => mult(r.fwd_ev_to_ebitda) },
  { key: "cycle_premium", label: "Cycle", term: "cycle_premium", fmt: (r) => cyclePill(r.cycle_premium) },
  { key: "drawdown_52w", label: "From 52w high", term: "drawdown_52w", fmt: (r) => pct(r.drawdown_52w) },
  { key: "market_cap_usd", label: "Mkt cap", term: "market_cap", fmt: (r) => money(r.market_cap_usd) },
  { key: "ebitda_margin", label: "EBITDA mgn", term: "ebitda_margin", fmt: (r) => pct(r.ebitda_margin) },
  { key: "net_debt_to_ebitda", label: "ND/EBITDA", term: "net_debt_to_ebitda", fmt: (r) => mult(r.net_debt_to_ebitda) },
  { key: "cost_margin", label: "Cost margin", term: "cost_margin", fmt: (r) => pct(r.cost_margin) },
  { key: "cost_quartile", label: "Cost quartile", term: "cost_quartile", fmt: (r) => r.cost_quartile ? `Q${r.cost_quartile}` : "—" },
];
function cyclePill(v) {
  if (v === null || v === undefined) return "—";
  const cls = v > 0.4 ? "bad" : v < 0 ? "good" : "";
  return `<span class="badge ${cls}">${v > 0 ? "+" : ""}${Math.round(v * 100)}%</span>`;
}
let screenerSort = { key: "value", dir: -1 };
let screenerFilter = { commodity: "all", onlyOpp: false };

async function renderScreener() {
  const [scr, comms] = await Promise.all([api("/api/screener"), api("/api/commodities")]);
  state.screener = scr;
  if (!state.status.static && scr.rows.length && !("cost_margin" in scr.rows[0])) {
    // screener built before unit costs existed: merge them in from /api/costs (src/mine_metrics.py)
    const cm = await api("/api/costs").catch(() => null);
    const byT = Object.fromEntries(((cm && cm.rows) || []).map((x) => [x.ticker, x]));
    scr.rows.forEach((r) => { const x = byT[r.ticker] || {}; r.cost_margin = x.cost_margin ?? null; r.cost_quartile = x.cost_quartile ?? null; });
  }
  const commodities = [...new Set(scr.rows.flatMap((r) => r.commodities))];
  const opps = scr.rows.filter((r) => r.opportunity).sort((a, b) => b.score - a.score);
  const cheap = scr.rows.filter((r) => r.value !== null && r.value >= scr.rules.value_min).sort((a, b) => b.value - a.value);
  const prem = scr.rows.map((r) => r.cycle_premium).filter((v) => v !== null && v !== undefined).sort((a, b) => a - b);
  const medPrem = prem.length ? prem[Math.floor(prem.length / 2)] : null;
  const newFilings = scr.rows.filter((r) => r.new_filing);

  app.innerHTML = `
    <section class="row" style="justify-content:space-between">
      <div><h1>Mining fundamentals screener</h1>
        <div class="muted small">${scr.rows.length} companies · SEC XBRL filings (US, Canada, Australia/UK, South Africa) · updated ${new Date(scr.updated).toLocaleString()}</div></div>
      ${state.status.static ? `<span class="badge">Snapshot · read-only</span>` : `<button class="btn" id="refreshBtn">↻ Refresh data</button>`}
    </section>

    <section class="grid grid-4" id="commStrip">
      ${comms.filter((c) => ["copper", "gold", "silver", "aluminum"].includes(c.key)).map((c) => {
        const chg = c.scenarios.base / c.spot - 1;
        return `<a class="stat" href="#/commodity/${c.key}" style="text-decoration:none;color:inherit">
          <div class="stat-label">${c.label} · ${c.unit}</div>
          <div class="stat-value num">${num(c.spot, c.spot > 100 ? 0 : 2)}</div>
          <div class="stat-sub">12-mo base case ${num(c.scenarios.base, c.spot > 100 ? 0 : 2)} (${pct(chg, 1)})</div></a>`;
      }).join("")}
    </section>

    <section class="callout ${opps.length ? "accent" : ""}">
      <b>Market check:</b> ${opps.length} of ${scr.rows.length} companies pass the opportunity rule;
      ${cheap.length} look cheap on value alone. The typical company's commodities are
      <b>${medPrem === null ? "—" : (medPrem > 0 ? "+" : "") + Math.round(medPrem * 100) + "%"}</b> vs long-run prices${medPrem > scr.rules.cycle_warning ? " — a late-cycle reading, so earnings are likely inflated" : ""}.
      In past crashes this count jumped (see the <a href="#/backtest">backtest</a>).
    </section>

    <section class="grid grid-2">
      <div class="card">
        <div class="card-head"><div><h2>Opportunity watch</h2>
          <p class="muted small">${term("quality", "Quality")} ≥ ${scr.rules.quality_min} <i>and</i> ${term("value", "Value")} ≥ ${scr.rules.value_min}: a strong business priced cheaply on long-run and forward earnings.</p></div>
          <span class="badge watch">● ${opps.length} flagged</span></div>
        ${opps.length ? `<div class="stack">${opps.slice(0, 8).map((r) => `
          <a class="row" href="#/company/${r.ticker}" style="justify-content:space-between;color:inherit;text-decoration:none">
            <span class="row" style="gap:8px">${scorePill(r.quality)} ${scorePill(r.value)} <b>${r.ticker}</b> <span class="muted small">${esc(r.name)}</span></span>
            <span class="small num">Normalised ${normEv(r)} · Fwd ${mult(r.fwd_ev_to_ebitda)}</span></a>`).join("")}</div>`
          : `<div class="muted small">Nothing passes both right now. That is what this tool should say when commodity prices are high.</div>`}
        ${cheap.filter((r) => !r.opportunity).length ? `<hr><div class="small muted" style="margin-bottom:6px">Cheap but lower quality (Value ≥ ${scr.rules.value_min}):</div>
          <div class="row">${cheap.filter((r) => !r.opportunity).slice(0, 8).map((r) => `<a class="chip" href="#/company/${r.ticker}">${r.ticker} · V${r.value} Q${r.quality ?? "—"}</a>`).join("")}</div>` : ""}
      </div>
      <div class="card">
        <div class="card-head"><div><h2>How the scores work</h2>
          <p class="muted small">Two separate scores, 0–100. <a href="#/backtest">How did this rule do in the past?</a></p></div></div>
        <div class="small"><b>${term("quality", "Quality")}</b> <span class="muted">· ranked against the other companies</span></div>
        <div class="stack small" style="margin:6px 0 12px">${Object.entries(scr.weights).map(([k, w]) => weightRow(k, w, "--series-1")).join("")}</div>
        <div class="small"><b>${term("value", "Value")}</b> <span class="muted">· absolute: cheap means cheap, even if every peer is expensive</span></div>
        <div class="stack small" style="margin-top:6px">${Object.entries(scr.value_weights).map(([k, w]) => weightRow(k, w, "--series-2")).join("")}</div>
        ${newFilings.length ? `<hr><div class="small"><b>New filings since last refresh:</b> ${newFilings.map((r) => `<a href="#/company/${r.ticker}">${r.ticker}</a>`).join(", ")}</div>` : ""}
      </div>
    </section>

    <section class="card">
      <div class="card-head"><h2>All companies</h2>
        <div class="row">
          <select id="fComm"><option value="all">All commodities</option>${commodities.map((c) =>
            `<option value="${c}" ${screenerFilter.commodity === c ? "selected" : ""}>${c.replace("_", " ")}</option>`).join("")}</select>
          <label class="small row" style="gap:6px"><input type="checkbox" id="fOpp" ${screenerFilter.onlyOpp ? "checked" : ""}> Opportunities only</label>
        </div></div>
      <div class="table-wrap"><table class="data" id="scrTable"></table></div>
      <p class="xs muted" style="margin:12px 0 0">Ratios use trailing-twelve-month figures where quarterly data exists, otherwise the latest fiscal year. Click a row to open the company.</p>
    </section>`;

  fillDatalist(scr.rows);
  $("#fComm").onchange = (e) => { screenerFilter.commodity = e.target.value; drawScreenerTable(); };
  $("#fOpp").onchange = (e) => { screenerFilter.onlyOpp = e.target.checked; drawScreenerTable(); };
  if ($("#refreshBtn")) $("#refreshBtn").onclick = async (e) => {
    e.target.disabled = true; e.target.textContent = "Refreshing… (~1 min)";
    await api("/api/refresh", { method: "POST" });
    const poll = setInterval(async () => {
      const s = await api("/api/status");
      if (!s.refresh.running) { clearInterval(poll); route(); }
    }, 3000);
  };
  drawScreenerTable();
}

function drawScreenerTable() {
  let rows = state.screener.rows.filter((r) =>
    (screenerFilter.commodity === "all" || r.commodities.includes(screenerFilter.commodity)) &&
    (!screenerFilter.onlyOpp || r.opportunity));
  const { key, dir } = screenerSort;
  rows = [...rows].sort((a, b) => {
    const x = a[key], y = b[key];
    if (x === null || x === undefined) return 1;
    if (y === null || y === undefined) return -1;
    return (x - y) * dir;
  });
  $("#scrTable").innerHTML = `
    <thead><tr><th>Company</th>${SCREENER_COLS.map((c) =>
      `<th class="sortable" data-sort="${c.key}">${term(c.term, c.label)}${screenerSort.key === c.key ? (dir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}<th style="text-align:left">Signals</th></tr></thead>
    <tbody>${rows.map((r) => `
      <tr class="clickable" data-t="${r.ticker}">
        <td><b>${r.ticker}</b> <span class="muted">${esc(r.name)}</span>
          <div class="xs muted">${r.country} · ${r.commodities.slice(0, 3).map((c) => c.replace("_", " ")).join(", ") || "—"}</div></td>
        ${SCREENER_COLS.map((c) => `<td>${c.fmt(r)}</td>`).join("")}
        <td style="text-align:left">${r.opportunity ? `<span class="badge watch">● Opportunity</span> ` : ""}${r.new_filing ? `<span class="badge accent">New filing</span> ` : ""}${r.flags.filter((f) => f.type === "bad").slice(0, 1).map(flagBadge).join("")}</td>
      </tr>`).join("")}</tbody>`;
  $("#scrTable").querySelectorAll("th[data-sort]").forEach((th) => th.onclick = () => {
    const k = th.dataset.sort;
    screenerSort = { key: k, dir: screenerSort.key === k ? -screenerSort.dir : -1 };
    drawScreenerTable();
  });
  $("#scrTable").querySelectorAll("tr[data-t]").forEach((tr) => tr.onclick = (e) => {
    if (!e.target.closest(".term")) location.hash = `#/company/${tr.dataset.t}`;
  });
}

function weightRow(k, w, color) {
  return `<div class="row" style="justify-content:space-between"><span>${term(k)}</span>
    <span class="row" style="gap:8px"><span style="display:inline-block;height:6px;border-radius:3px;background:var(${color});width:${w * 300}px"></span>
    <span class="num muted" style="width:32px;text-align:right">${Math.round(w * 100)}%</span></span></div>`;
}

function fillDatalist(rows) {
  $("#tickers").innerHTML = rows.map((r) => `<option value="${r.ticker}">${esc(r.name)}</option>`).join("");
}

/* ======================================================================
   COMPANY
   ====================================================================== */
const STATEMENT = [
  ["Income statement", ["revenue", "cost_of_sales", "gross_profit", "ebitda", "ebit", "dna", "interest_expense", "net_income", "eps_diluted"]],
  ["Cash flow", ["operating_cash_flow", "capex", "free_cash_flow", "dividends_paid"]],
  ["Balance sheet", ["cash", "total_debt", "net_debt", "total_assets", "total_liabilities", "equity", "shares_outstanding"]],
];

async function renderCompany(ticker) {
  const d = await api(`/api/company/${ticker}`);
  const ccy = d.currency, m = d.market, r = d.ratios;
  const scr = state.screener || await api("/api/screener").catch(() => null);
  const srow = scr && scr.rows.find((x) => x.ticker === d.ticker);
  if (scr) fillDatalist(scr.rows);

  app.innerHTML = `
    <section class="row" style="justify-content:space-between;align-items:flex-start">
      <div>
        <div class="xs muted"><a href="#/">Screener</a> / ${d.ticker}</div>
        <h1>${esc(d.name)} <span class="muted" style="font-weight:500">${d.ticker}</span></h1>
        <div class="row small muted" style="margin-top:4px">
          <span>${d.country}</span>·<span>${d.taxonomy === "ifrs-full" ? "IFRS" : "US GAAP"} · reports in ${ccy}</span>·
          ${Object.entries(d.mix).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]).map(([k, v]) => `<a class="chip" href="#/commodity/${k}">${k.replace("_", " ")} ~${Math.round(v * 100)}%</a>`).join(" ")}
        </div>
      </div>
      <div class="row"><span id="heldBadge"></span>${srow ? `<span class="small muted">${term("quality", "Quality")}</span> ${scorePill(srow.quality)}
        <span class="small muted">${term("value", "Value")}</span> ${scorePill(srow.value)}` : ""}
        ${srow && srow.opportunity ? `<span class="badge watch">● Opportunity watch</span>` : ""}</div>
    </section>

    <section class="grid grid-4">
      ${stat("Share price", `${m.currency === "USD" ? "$" : ""}${num(m.price)}`, `52w ${num(m.low_52w)} – ${num(m.high_52w)}`)}
      ${stat(term("drawdown_52w", "From 52w high"), pct(m.drawdown_52w), `10y high drawdown ${pct(m.drawdown_10y)}`)}
      ${stat(term("market_cap", "Market cap"), money(m.market_cap_usd), `${term("ev", "EV")} ${money(m.ev_usd)}`)}
      ${stat(term("ev_to_ebitda"), mult(r.ev_to_ebitda), `${term("pe")} ${mult(r.pe)} · ${term("fcf_yield")} ${pct(r.fcf_yield, 1)}`)}
      ${stat(term("ebitda_margin"), pct(r.ebitda_margin), `${term("net_margin")} ${pct(r.net_margin)}`)}
      ${stat(term("net_debt_to_ebitda"), mult(r.net_debt_to_ebitda), `${term("current_ratio")} ${num(r.current_ratio)}`)}
      ${stat(term("roe"), pct(r.roe), `${term("price_to_book")} ${mult(r.price_to_book)}`)}
      ${stat(term("revenue", "Revenue"), money(d.flows.revenue, ccy), d.flows_basis.split(" (")[0])}
    </section>

    ${d.flags.length ? `<section class="row">${d.flags.map(flagBadge).join("")}</section>` : ""}

    <section class="card" id="reportsCard"><div class="skeleton">Loading reports…</div></section>

    <section class="card" id="backboneCard" hidden></section>
    ${valuationCard(d, ccy)}
    <section class="card" id="impliedCard" hidden></section>
    <section class="card" id="costCard" hidden></section>

    <section class="card" id="chatCard">
      <div class="card-head"><div><h2>Ask about ${esc(d.ticker)}</h2>
        <p class="muted small">Answers use this app's data only: this company's filings and score, plus any other company or commodity it looks up.</p></div>
        <span class="badge">${state.status.static ? "Needs the live server" : "DeepSeek Flash"}</span></div>
      <div class="chat-log" id="chatLog"></div>
      <div class="row" id="chatSuggest" style="margin:8px 0">${[
        srow && srow.score !== null ? `Why is the score ${srow.score}?` : "How is the score calculated?",
        "What are the biggest risks?",
        "Is it cheap compared with peers?",
        `How exposed is it to ${Object.keys(d.mix)[0] ? Object.keys(d.mix).sort((a, b) => d.mix[b] - d.mix[a])[0].replace("_", " ") : "commodity"} prices?`,
        "Any operational problems or repairs coming up?",
        "What did the latest filing say?",
      ].map((q) => `<button class="chip-btn" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>
      <form class="chat-form" id="chatForm">
        <input class="search" id="chatInput" placeholder="Ask a question about ${esc(d.name)}…" autocomplete="off" aria-label="Question">
        <button class="btn primary" id="chatSend">Ask</button>
      </form>
    </section>

    <section class="card">
      <div class="card-head"><div><h2>Financial history</h2>
        <p class="muted small">Every number comes directly from XBRL filed with the SEC. Click any row to chart it; hover a name for its meaning.</p></div>
        <div class="seg" id="freqSeg"><button data-f="annual" class="on">Annual</button><button data-f="quarterly">Quarterly</button></div></div>
      <div class="grid grid-2">
        <div><div class="row" style="justify-content:space-between"><h3 id="chartTitle"></h3><span class="xs muted" id="chartUnit"></span></div>
          <div class="chart" id="histChart"></div></div>
        <div><h3>Margins</h3><div class="chart" id="marginChart"></div></div>
      </div>
      <hr>
      <div class="table-wrap" style="max-height:520px;overflow:auto"><table class="data" id="finTable"></table></div>
      <p class="xs muted" style="margin:10px 0 0">Values in ${ccy}. Quarterly Q4 and cash-flow quarters are derived (FY − Q1..Q3, or differences of year-to-date figures) — see sources below.</p>
    </section>

    <section class="grid grid-2">
      <div class="card">
        <div class="card-head"><div><h2>${term("sensitivity", "Commodity sensitivity")}</h2>
          <p class="muted small">Annual EBITDA impact of a 10% price move, volumes &amp; costs held constant.</p></div></div>
        ${d.sensitivity.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Commodity</th><th>Rev. share</th><th>Δ EBITDA / 10%</th><th>% of EBITDA</th></tr></thead><tbody>
          ${d.sensitivity.map((s) => `<tr><td><a href="#/commodity/${s.commodity}">${s.label}</a></td><td>~${pct(s.revenue_share)}</td><td>${money(s.ebitda_change_per_10pct, ccy)}</td><td>${pct(s.ebitda_change_pct)}</td></tr>`).join("")}
          </tbody></table></div>` : `<div class="muted small">No commodity mix configured for this company.</div>`}
        <p class="xs muted" style="margin:10px 0 0">Revenue mix is approximate (configured in <code>src/universe.py</code>); next step is extracting segment revenue from filings.</p>
      </div>
      <div class="card">
        <div class="card-head"><div><h2>12-month price scenarios</h2>
          <p class="muted small">EBITDA if commodity prices move to each forecast scenario (statistical models — see commodity pages).</p></div></div>
        ${d.scenarios ? `<div class="table-wrap"><table class="data"><thead><tr><th>Scenario</th><th>Revenue</th><th>EBITDA</th><th>Implied EV/EBITDA</th></tr></thead><tbody>
          ${["bear", "base", "bull"].map((k) => `<tr><td>${k[0].toUpperCase() + k.slice(1)}</td><td>${money(d.scenarios[k].revenue, ccy)}</td><td class="${d.scenarios[k].ebitda < 0 ? "neg" : ""}">${money(d.scenarios[k].ebitda, ccy)}</td><td>${mult(d.scenarios[k].ev_to_ebitda)}</td></tr>`).join("")}
          <tr><td class="muted">Current (${d.flows_basis.split(" (")[0]})</td><td>${money(d.flows.revenue, ccy)}</td><td>${money(d.flows.ebitda, ccy)}</td><td>${mult(r.ev_to_ebitda)}</td></tr>
          </tbody></table></div>` : `<div class="muted small">Not enough data (needs revenue, EBITDA and a commodity mix).</div>`}
        ${d.next_period ? `<hr><div class="small"><b>${term("next_period", "Next-period revenue estimate")}</b> · ${d.next_period.next_period}<br>
          <span class="num" style="font-size:var(--text-lg);font-weight:650">${money(d.next_period.estimated_revenue, ccy)}</span>
          <span class="muted">vs ${money(d.next_period.last_revenue, ccy)} in ${d.next_period.last_period} (${pct(d.next_period.price_effect_pct, 1)} price effect)</span></div>` : ""}
      </div>
    </section>

    <section class="grid grid-2">
      <div class="card">
        <div class="card-head"><div><h2>Latest filing — AI read</h2>
          <p class="muted small">The LLM only reads and summarises text; it never produces the numbers above.</p></div>
          ${state.status.static ? "" : `<button class="btn primary" id="llmBtn">${d.llm && !d.llm.error ? "Re-analyse" : "Analyse latest filing"}</button>`}</div>
        <div id="llmBox">${renderLLM(d)}</div>
      </div>
      <div class="card">
        <div class="card-head"><h2>Share price (10y, monthly)</h2></div>
        <div class="chart" id="priceChart"></div>
        <hr>
        <h3 style="margin-bottom:8px">Recent filings</h3>
        <div class="stack small">${(d.filings || []).slice(0, 8).map((f) => `<div class="row" style="justify-content:space-between">
          <span><span class="chip">${f.form}</span> ${f.filed}</span><a href="${f.url}" target="_blank" rel="noopener">Open on SEC ↗</a></div>`).join("") || `<span class="muted">—</span>`}</div>
      </div>
    </section>

    <section class="card">
      <details><summary class="small"><b>Data sources (audit trail)</b> — which XBRL concept each metric came from</summary>
        <div class="table-wrap"><table class="data" style="margin-top:12px"><tbody>${Object.entries(d.sources).map(([k, v]) =>
          `<tr><td>${term(k)}</td><td style="text-align:left;white-space:normal" class="xs muted">${v.length ? v.map(esc).join(", ") : "not filed"}</td></tr>`).join("")}</tbody></table></div>
        <p class="xs muted">Flows basis: ${esc(d.flows_basis)} · Balance sheet: ${esc(d.balance_basis)} · CIK ${d.cik} · FX ${ccy}→USD ${num(d.fx_to_usd, 4)}${d.market.adr_ratio > 1 ? ` · ADR ratio ${d.market.adr_ratio}` : ""}</p>
      </details>
    </section>`;

  /* ---- financial table + charts ---- */
  let freq = "annual", selected = "revenue";
  const drawFin = () => {
    const rows = (freq === "annual" ? d.annual : d.quarterly).filter((x) => Object.keys(x).length > 3);
    const periods = rows.map((x) => x.period).slice(freq === "annual" ? -10 : -12);
    const byP = Object.fromEntries(rows.map((x) => [x.period, x]));
    const fmtCell = (k, v) => k === "eps_diluted" ? num(v) : k === "shares_outstanding" ? (v ? (v / 1e6).toFixed(0) + "M" : "—") : money(v, "", 1);
    $("#finTable").innerHTML = `<thead><tr><th>${ccy}</th>${periods.map((p) => `<th>${freq === "annual" ? "FY" + p : p}</th>`).join("")}</tr></thead><tbody>
      ${STATEMENT.map(([sec, keys]) => `<tr class="section"><td colspan="${periods.length + 1}">${sec}</td></tr>` +
        keys.map((k) => `<tr class="clickable ${k === selected ? "selected" : ""}" data-k="${k}"><td>${term(k)}</td>${periods.map((p) => {
          const v = byP[p] && byP[p][k];
          return `<td class="${v < 0 ? "neg" : ""}">${v === undefined || v === null ? "—" : fmtCell(k, v)}</td>`;
        }).join("")}</tr>`).join("")).join("")}</tbody>`;
    $("#finTable").querySelectorAll("tr[data-k]").forEach((tr) => tr.onclick = () => { selected = tr.dataset.k; drawFin(); });

    disposeCharts();
    drawHistEv(d);
    const vals = periods.map((p) => (byP[p] && byP[p][selected] !== undefined ? byP[p][selected] : null));
    const g = state.glossary[selected];
    $("#chartTitle").textContent = g ? g.term : selected;
    $("#chartUnit").textContent = selected === "eps_diluted" ? `${ccy} per share` : selected === "shares_outstanding" ? "shares" : ccy;
    baseChart($("#histChart"), {
      legend: false,
      tooltip: { valueFormatter: (v) => (v === null ? "—" : selected === "eps_diluted" ? num(v) : money(v, ccy)) },
      xAxis: { type: "category", data: periods.map((p) => (freq === "annual" ? "FY" + p.slice(2) : p.slice(2))) },
      yAxis: { type: "value", axisLabel: { formatter: shortMoney } },
      series: [{ type: "bar", name: g ? g.term : selected, data: vals.map((v) => ({ value: v, itemStyle: { color: v < 0 ? css("--critical") : series(1) } })),
        barMaxWidth: 28, itemStyle: { borderRadius: [4, 4, 0, 0] } }],
    });
    const margin = (k) => periods.map((p) => { const x = byP[p] || {}; return x[k] !== undefined && x.revenue ? +(x[k] / x.revenue * 100).toFixed(1) : null; });
    baseChart($("#marginChart"), {
      tooltip: { valueFormatter: (v) => (v === null ? "—" : v + "%") },
      xAxis: { type: "category", data: periods.map((p) => (freq === "annual" ? "FY" + p.slice(2) : p.slice(2))) },
      yAxis: { type: "value", axisLabel: { formatter: "{value}%" } },
      series: [
        { name: "Gross", type: "line", data: margin("gross_profit"), color: series(1), lineStyle: { width: 2 }, symbolSize: 6, connectNulls: true },
        { name: "EBITDA", type: "line", data: margin("ebitda"), color: series(2), lineStyle: { width: 2 }, symbolSize: 6, connectNulls: true },
        { name: "Net", type: "line", data: margin("net_income"), color: series(3), lineStyle: { width: 2 }, symbolSize: 6, connectNulls: true },
        { name: "FCF", type: "line", data: margin("free_cash_flow"), color: series(7), lineStyle: { width: 2 }, symbolSize: 6, connectNulls: true },
      ],
    });
    const ph = d.price_history;
    baseChart($("#priceChart"), {
      legend: false,
      tooltip: { valueFormatter: (v) => num(v) },
      xAxis: { type: "category", data: ph.dates.map((x) => x.slice(0, 7)) },
      yAxis: { type: "value", scale: true },
      series: [{ type: "line", name: d.ticker, data: ph.close, showSymbol: false, color: series(1), lineStyle: { width: 2 },
        areaStyle: { color: css("--band") } }],
    });
  };
  $("#freqSeg").querySelectorAll("button").forEach((b) => b.onclick = () => {
    freq = b.dataset.f;
    $("#freqSeg").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    drawFin();
  });
  drawFin();

  setupChat(d);
  loadReports(d);
  loadBackbone(d);
  loadImplied(d);
  loadCosts(d);
  if (!state.status.static) api("/api/holdings").then((h) => {
    const mine = h.holdings.filter((x) => x.ticker === d.ticker);
    if (mine.length && $("#heldBadge")) {
      const worst = mine[0], s = STATUS[worst.status];
      $("#heldBadge").innerHTML = `<a class="badge ${s.cls}" href="#/holdings">${s.icon} You hold this · ${s.label}</a>`;
    }
  }).catch(() => {});

  if ($("#llmBtn")) $("#llmBtn").onclick = async (e) => {
    const btn = e.target;
    btn.disabled = true; btn.textContent = "Reading filing… (~30–60s)";
    try {
      const res = await api(`/api/company/${d.ticker}/analyze?force=${d.llm && !d.llm.error ? "true" : "false"}`, { method: "POST" });
      d.llm = res;
      $("#llmBox").innerHTML = renderLLM(d);
      btn.textContent = "Re-analyse";
    } catch (err) {
      $("#llmBox").innerHTML = `<div class="callout">${esc(err.message)}</div>`;
      btn.textContent = "Analyse latest filing";
    }
    btn.disabled = false;
  };
}

function valuationCard(d, ccy) {
  const v = d.valuation;
  if (!v) return "";
  const m = v.multiples || {}, views = v.views || {};
  const row = (name, key, k) => {
    const x = m[k] || {}, ev = x.ev_to_ebitda, e = (views[k] || {}).ebitda;
    return `<tr><td>${term(key, name)}</td><td>${money(e, ccy)}</td>
      <td>${e !== undefined && e !== null && e <= 0 ? `<span class="neg">n/m (loss)</span>` : mult(ev)}</td><td>${pct(x.fcf_yield, 1)}</td></tr>`;
  };
  const decks = Object.values(v.decks || {});
  const dp = (x) => (x > 100 ? 0 : 2);
  const vc = v.value_components || {};
  return `<section class="card">
    <div class="card-head"><div><h2>Valuation through the cycle</h2>
      <p class="muted small">The same business valued on today's earnings, on ${term("long_run_price", "long-run")} commodity prices, and on next-12-month expectations.</p></div>
      ${scorePill(state.screener?.rows.find((r) => r.ticker === d.ticker)?.value)}</div>
    <div class="grid grid-2">
      <div>
        <div class="table-wrap"><table class="data"><thead><tr><th>View</th><th>EBITDA</th><th>EV/EBITDA</th><th>FCF yield</th></tr></thead><tbody>
          ${row("Current (as filed)", "ev_to_ebitda", "current")}
          ${row("Normalised (long-run prices)", "normalised", "normalised")}
          ${row("Forward 12 months", "forward", "forward")}
        </tbody></table></div>
        <div class="table-wrap" style="margin-top:12px"><table class="data"><thead><tr><th>Commodity</th><th>In earnings</th><th>Spot</th><th>Long-run</th><th>Next 12m</th><th>${term("cycle_premium", "Cycle")}</th></tr></thead><tbody>
          ${decks.map((k) => `<tr><td><a href="#/commodity/${k.commodity}">${k.commodity.replace("_", " ")}</a></td>
            <td>${num(v.embedded_prices[k.commodity], dp(k.spot))}</td><td>${num(k.spot, dp(k.spot))}</td><td>${num(k.long_run, dp(k.spot))}</td>
            <td>${num(k.forward_12m, dp(k.spot))}</td><td>${cyclePill(k.cycle_premium)}</td></tr>`).join("")}
        </tbody></table></div>
        ${v.production_change ? `<p class="small" style="margin:10px 0 0"><b>Production guidance:</b> ${pct(v.production_change, 0)} volume change used in the forward view.
          ${v.production_evidence ? `<span class="quote xs" style="display:block;margin-top:4px">“${esc(v.production_evidence)}”</span>` : ""}</p>`
          : `<p class="xs muted" style="margin:10px 0 0">No usable production guidance found in the latest filing, so forward volumes are held flat.</p>`}
      </div>
      <div>
        <div class="small" style="margin-bottom:4px"><b>EV/EBITDA vs own history</b> <span class="muted">(year-ends; dashed = today)</span></div>
        <div class="chart" id="histEvChart" style="height:220px"></div>
        <div class="table-wrap"><table class="data"><thead><tr><th>Value component</th><th>Score</th></tr></thead><tbody>
          ${Object.entries(vc).map(([k, x]) => `<tr><td>${term(k)}</td><td>${x === null || x === undefined ? "—" : Math.round(x)}</td></tr>`).join("")}
        </tbody></table></div>
      </div>
    </div>
    <p class="xs muted" style="margin:10px 0 0">${esc(v.assumptions)}</p>
  </section>`;
}

function drawHistEv(d) {
  const v = d.valuation, el = $("#histEvChart");
  if (!v || !el) return;
  const h = v.own_history || [], cur = (v.multiples?.current || {}).ev_to_ebitda;
  if (!h.length) { el.outerHTML = `<div class="muted small">Not enough history.</div>`; return; }
  baseChart(el, {
    legend: false,
    tooltip: { valueFormatter: (x) => mult(x) },
    xAxis: { type: "category", data: h.map((x) => "FY" + x.year.slice(2)) },
    yAxis: { type: "value", axisLabel: { formatter: "{value}×" } },
    series: [{ type: "bar", name: "EV/EBITDA", data: h.map((x) => +x.ev_to_ebitda.toFixed(1)), color: series(1), barMaxWidth: 24,
      itemStyle: { borderRadius: [4, 4, 0, 0] },
      markLine: cur ? { symbol: "none", silent: true, lineStyle: { type: "dashed", color: css("--text-primary") },
        label: { formatter: "today " + cur.toFixed(1) + "×", color: css("--text-secondary"), position: "insideEndTop" }, data: [{ yAxis: +cur.toFixed(1) }] } : undefined }],
  });
}

/* ---------------- reports & operations timeline ---------------- */
const TIMING = { upcoming: ["accent", "Upcoming"], ongoing: ["watch", "Ongoing"], past: ["", "Past"] };
const ETYPE = { weather: "Weather", maintenance: "Maintenance / repairs", outage: "Outage", labour: "Labour",
  accident: "Accident", permit: "Permit", expansion: "Expansion / ramp-up", closure: "Closure", grade: "Grade / recovery",
  power_water: "Power / water", other: "Other" };

async function loadReports(d) {
  const box = $("#reportsCard");
  if (!box) return;
  if (state.status.static) { box.innerHTML = `<div class="muted small">Reports need the live server.</div>`; return; }
  let r;
  try { r = await api(`/api/company/${d.ticker}/documents`); } catch (e) { box.innerHTML = `<div class="muted small">${esc(e.message)}</div>`; return; }
  const docs = r.documents, tl = r.timeline;
  let filter = "upcoming_ongoing";
  const types = [...new Set(tl.map((e) => e.type))];
  const draw = () => {
    const shown = tl.filter((e) => filter === "all" ? true : filter === "upcoming_ongoing" ? e.timing !== "past" : e.type === filter);
    $("#tlList").innerHTML = shown.length ? shown.slice(0, 40).map((e) => `<div class="tl-item">
      <div class="row" style="justify-content:space-between;gap:8px">
        <span class="row" style="gap:6px"><span class="badge ${TIMING[e.timing][0]}">${TIMING[e.timing][1]}</span>
          <span class="chip">${esc(ETYPE[e.type] || e.type)}</span>${e.site ? `<span class="xs muted">${esc(e.site)}</span>` : ""}</span>
        <a class="xs" href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.form)} · ${e.filed}</a></div>
      <div class="small" style="margin-top:4px"><b>${esc(e.event)}</b>${e.when ? ` <span class="muted">(${esc(e.when)})</span>` : ""}</div>
      ${e.impact ? `<div class="xs muted">Impact: ${esc(e.impact)}</div>` : ""}
      ${e.quote ? `<div class="quote xs" style="margin-top:4px">“${esc(e.quote)}”${e.quote_verified ? "" : ` <span class="badge bad">not found verbatim</span>`}</div>` : ""}
    </div>`).join("") : `<div class="muted small">No events in this view.</div>`;
  };
  box.innerHTML = `
    <div class="card-head"><div><h2>Reports &amp; operations</h2>
      <p class="muted small">${docs.length} filings from the last 12 months are stored and read once by DeepSeek. Every event below quotes the filing it came from.</p></div></div>
    ${docs.length ? `<div class="grid grid-2">
      <div>
        <div class="row" style="justify-content:space-between;margin-bottom:8px"><h3>Operations timeline</h3>
          <select id="tlFilter"><option value="upcoming_ongoing">Upcoming &amp; ongoing</option><option value="all">All events</option>
            ${types.map((t) => `<option value="${esc(t)}">${esc(ETYPE[t] || t)}</option>`).join("")}</select></div>
        <div id="tlList" class="tl-list"></div>
      </div>
      <div>
        <h3>Search the reports</h3>
        <form class="chat-form" id="docSearch" style="margin:8px 0"><input class="search" id="docQ" placeholder="e.g. snow, mill maintenance, guidance, strike" aria-label="Search the reports">
          <button class="btn">Search</button></form>
        <div id="docResults" class="stack small"></div>
        <h3 style="margin-top:16px">Stored filings</h3>
        <div class="stack small">${docs.map((m) => `<div class="row" style="justify-content:space-between;gap:8px">
          <span><span class="chip">${esc(m.form)}</span> ${m.filed} <span class="muted">${esc(m.title.slice(0, 70))}</span></span>
          <span class="xs muted">${m.digested ? (m.n_events ?? 0) + " events" : "not read yet"} · <a href="${esc(m.url)}" target="_blank" rel="noopener">SEC ↗</a></span></div>`).join("")}</div>
        <p class="xs muted" style="margin-top:8px">Ask the chat below anything about these reports; it searches them and cites the filing.</p>
      </div></div>`
      : `<div class="callout small">The report library for ${esc(d.ticker)} hasn't been built yet. It loads in the background after updates and then refreshes daily.</div>`}`;
  if (!docs.length) return;
  $("#tlFilter").onchange = (e) => { filter = e.target.value; draw(); };
  if (!tl.some((e) => e.timing !== "past")) { filter = "all"; $("#tlFilter").value = "all"; }
  draw();
  $("#docSearch").onsubmit = async (e) => {
    e.preventDefault();
    const q = $("#docQ").value.trim();
    if (!q) return;
    $("#docResults").innerHTML = `<span class="muted">Searching…</span>`;
    const res = await api(`/api/company/${d.ticker}/search?q=${encodeURIComponent(q)}&k=6`);
    const words = q.toLowerCase().split(/\W+/).filter((w) => w.length > 2);
    // whole words (plus simple plurals/tenses) only, so "mill" doesn't light up "million"
    const hl = (t) => words.reduce((acc, w) => acc.replace(new RegExp(`\\b(${w}(?:s|es|ed|ing)?)\\b`, "gi"), "<mark>$1</mark>"), esc(t));
    $("#docResults").innerHTML = res.results.length ? res.results.map((x) => `<div class="tl-item">
      <div class="row" style="justify-content:space-between"><span class="xs muted">${esc(x.heading || x.title).slice(0, 80)}</span>
        <a class="xs" href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.form)} · ${x.filed}</a></div>
      <div class="xs">${hl(x.text.slice(0, 520))}${x.text.length > 520 ? "…" : ""}</div></div>`).join("")
      : `<span class="muted">No passages found.</span>`;
  };
}

function stat(label, value, sub) {
  return `<div class="stat"><div class="stat-label">${label}</div><div class="stat-value num">${value}</div>${sub ? `<div class="stat-sub">${sub}</div>` : ""}</div>`;
}

function renderLLM(d) {
  const L = d.llm;
  const latest = d.latest_filing;
  const filingLine = latest ? `<div class="xs muted">Latest periodic filing: ${latest.form} filed ${latest.filed}</div>` : "";
  if (!L) return `${filingLine}<div class="callout" style="margin-top:8px">Not analysed yet. ${state.status.llm_configured ? "Click the button to read the latest filing with the LLM." : "Set <code>DEEPSEEK_API_KEY</code> on the server to enable AI reading of filings."}</div>`;
  if (L.error) return `${filingLine}<div class="callout" style="margin-top:8px">${esc(L.error)}</div>`;
  const s = L.summary || {};
  const list = (title, items) => items && items.length ? `<h3 style="margin-top:12px">${title}</h3><ul class="list small">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  return `
    <div class="xs muted">${esc(L.filing.form)} filed ${esc(L.filing.filed)} · <a href="${L.filing.url}" target="_blank" rel="noopener">source ↗</a> · tone: <b>${esc(s.tone || "—")}</b></div>
    <p style="margin:8px 0 0"><b>${esc(s.headline || "")}</b></p>
    ${list("Key points", s.key_points)}
    ${list("Guidance", s.guidance)}
    ${list("Operational events", s.operational_events)}
    ${list("Unit costs", s.unit_costs)}
    ${s.commodity_outlook && s.commodity_outlook.length ? `<h3 style="margin-top:12px">Commodity outlook (management's view)</h3>
      ${s.commodity_outlook.map((c) => `<div class="small" style="margin:6px 0"><b>${esc(c.commodity)}:</b> ${esc(c.statement)}${c.quote ? `<div class="quote xs">“${esc(c.quote)}”</div>` : ""}</div>`).join("")}` : ""}
    ${list("Risks", s.risks)}`;
}

/* ---------------- company chat ---------------- */
const chatHistory = {}; // ticker -> [{role, content}] (kept while the page is open)

/** Minimal, safe markdown: escapes first, then bold/italic/code, lists, tables, paragraphs. */
function md(text) {
  const inline = (t) => esc(t)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<i>$2</i>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
  const lines = String(text).split("\n");
  let html = "", i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^\s*\|.*\|\s*$/.test(l)) {
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(lines[i++]);
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const body = rows.filter((r) => !/^\s*\|[\s:|-]+\|\s*$/.test(r));
      html += `<div class="table-wrap"><table class="data"><thead><tr>${cells(body[0]).map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>${
        body.slice(1).map((r) => `<tr>${cells(r).map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
      continue;
    }
    if (/^\s*([-*]|\d+\.)\s+/.test(l)) {
      const ordered = /^\s*\d+\./.test(l);
      const items = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*([-*]|\d+\.)\s+/, ""));
      html += `<${ordered ? "ol" : "ul"} class="list">${items.map((x) => `<li>${inline(x)}</li>`).join("")}</${ordered ? "ol" : "ul"}>`;
      continue;
    }
    if (/^#{1,4}\s+/.test(l)) { html += `<h3>${inline(l.replace(/^#+\s+/, ""))}</h3>`; i++; continue; }
    if (l.trim() === "") { i++; continue; }
    const para = [];
    while (i < lines.length && lines[i].trim() !== "" && !/^\s*(\||[-*]\s|\d+\.\s|#)/.test(lines[i])) para.push(lines[i++]);
    if (para.length) html += `<p>${inline(para.join(" "))}</p>`; else i++;
  }
  return html;
}

function setupChat(d) {
  const log = $("#chatLog"), form = $("#chatForm"), input = $("#chatInput");
  const hist = (chatHistory[d.ticker] = chatHistory[d.ticker] || []);
  const draw = (pending) => {
    const src = (m) => m.sources && m.sources.length
      ? `<div class="xs muted" style="margin-top:8px">Looked up: ${m.sources.map((x) => x.tool === "get_company"
          ? `<a href="#/company/${esc(x.arg)}">${esc(x.arg)}</a>`
          : x.tool === "search_filings" ? `searched reports for “${esc(x.arg)}”`
          : `<a href="#/commodity/${esc(x.arg)}">${esc(x.arg)}</a>`).join(", ")}</div>` : "";
    log.innerHTML = hist.map((m) => `<div class="msg ${m.role}">${m.role === "user" ? esc(m.content) : md(m.content) + src(m)}</div>`).join("")
      + (pending ? `<div class="msg assistant muted">Thinking…</div>` : "");
    log.hidden = !hist.length && !pending;
    log.scrollTop = log.scrollHeight;
  };
  draw(false);
  if (state.status.static) {
    input.disabled = true; $("#chatSend").disabled = true;
    input.placeholder = "Chat needs the live server — this snapshot is read-only";
    $("#chatSuggest").hidden = true;
    return;
  }
  const ask = async (q) => {
    q = q.trim();
    if (!q) return;
    hist.push({ role: "user", content: q });
    input.value = ""; $("#chatSend").disabled = true;
    draw(true);
    try {
      const r = await api(`/api/company/${d.ticker}/chat`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ messages: hist }),
      });
      hist.push({ role: "assistant", content: r.reply, sources: r.sources || [] });
    } catch (e) {
      hist.push({ role: "assistant", content: `Couldn't get an answer: ${e.message}` });
    }
    $("#chatSend").disabled = false;
    draw(false);
    input.focus();
  };
  form.onsubmit = (e) => { e.preventDefault(); ask(input.value); };
  $("#chatSuggest").querySelectorAll("[data-q]").forEach((b) => b.onclick = () => ask(b.dataset.q));
}

/* ======================================================================
   COMMODITY
   ====================================================================== */
async function renderCommodity(key) {
  const [d, all] = await Promise.all([api(`/api/commodity/${key}`), api("/api/commodities")]);
  const dp = d.spot > 100 ? 0 : 2;
  const bt = d.backtest;
  const mm = d.models;
  app.innerHTML = `
    <section class="row" style="justify-content:space-between">
      <div><h1>${d.label} <span class="muted" style="font-weight:500">${d.unit}</span></h1>
        <div class="muted small">${esc(d.source)}</div></div>
      <div class="seg">${all.map((c) => `<button class="${c.key === key ? "on" : ""}" onclick="location.hash='#/commodity/${c.key}'">${c.label}</button>`).join("")}</div>
    </section>

    <section class="grid grid-4">
      ${stat("Spot", num(d.spot, dp), d.deck && d.deck.long_run ? `${term("long_run_price", "Long-run")} ${num(d.deck.long_run, dp)} · ${term("cycle_premium", "cycle")} ${cyclePill(d.deck.cycle_premium)}` : "latest")}
      ${stat("Bear (12m)", num(d.scenarios.bear, dp), pct(d.scenarios.bear / d.spot - 1, 0) + " vs spot")}
      ${stat("Base (12m)", num(d.scenarios.base, dp), pct(d.scenarios.base / d.spot - 1, 1) + " vs spot")}
      ${stat("Bull (12m)", num(d.scenarios.bull, dp), pct(d.scenarios.bull / d.spot - 1, 0) + " vs spot")}
    </section>

    <section class="card">
      <div class="card-head"><div><h2>History &amp; 12-month model forecasts</h2>
        <p class="muted small">Shaded band = ARIMA 80% interval. All models are statistical — no LLM involved.</p></div></div>
      <div class="chart tall" id="fcChart"></div>
      <p class="xs muted" style="margin:8px 0 0">${esc(d.scenarios.method)}</p>
      ${d.scenarios.base_models ? `<div class="xs" id="baseModels" style="margin:6px 0 0"><b>In the base case:</b> ${(d.scenarios.base_detail || d.scenarios.base_models.map((m) => ({ model: m }))).map((b) => `${esc((mm[b.model] || {}).label || b.model)}${b.point_12m != null ? ` (${num(b.point_12m, dp)})` : ""}`).join(" · ")}${(d.scenarios.excluded || []).length ? `<br><b>Left out</b> (shown dotted on the chart, not used in the base case or forward valuations): ${d.scenarios.excluded.map((e) => `${esc((mm[e.model] || {}).label || e.model)} — <span class="muted">${esc(e.reason)}</span>`).join("; ")}` : ""}</div>` : ""}
    </section>

    <section class="card" id="ttCard">
      <div class="card-head"><div><h2>${term("time_travel", "Time travel")}</h2>
        <p class="muted small">Go back in time: what did each model forecast then, and what actually happened?</p></div>
        <div class="row">
          <div class="seg" id="ttPresets">${[6, 12, 24, 36, 60, 84].map((m) => `<button data-m="${m}" class="${m === 6 ? "on" : ""}">${m < 12 ? m + "m" : m / 12 + "y"} ago</button>`).join("")}</div>
          <input type="range" id="ttSlider" min="1" max="${ttMaxBack()}" value="6" style="width:160px" aria-label="Months back">
          <span class="small num" id="ttLabel" style="min-width:110px"></span>
        </div></div>
      <div class="grid grid-2">
        <div class="chart tall" id="ttChart"></div>
        <div id="ttResults"><div class="skeleton">Fitting models…</div></div>
      </div>
    </section>

    <section class="grid grid-2">
      <div class="card">
        <div class="card-head"><div><h2>Backtest</h2>
          <p class="muted small">Rolling forecasts over the past ~5 years. Lower ${term("mape", "MAPE")} is better; ${term("hit_rate", "hit rate")} &gt; 50% beats a coin flip.</p></div></div>
        <div class="table-wrap"><table class="data"><thead><tr><th>Model</th><th>3m MAPE</th><th>6m MAPE</th><th>12m MAPE</th><th>12m hit rate</th></tr></thead><tbody>
          ${["random_walk", "arima", "mean_reversion"].map((m) => {
            const best = (h) => Math.min(...["random_walk", "arima", "mean_reversion"].map((x) => bt[x][h].mape ?? 9));
            return `<tr><td>${term(m, mm[m].label)}</td>${["3", "6", "12"].map((h) => `<td style="${bt[m][h].mape === best(h) ? "font-weight:700" : ""}">${pct(bt[m][h].mape, 1)}</td>`).join("")}<td>${bt[m]["12"].direction_hit_rate === null ? "—" : pct(bt[m]["12"].direction_hit_rate)}</td></tr>`;
          }).join("")}
          ${mm.drivers ? (() => { const b = mm.drivers.backtest; return `<tr><td>${term("driver_model", "Driver model")}</td>${["3", "6", "12"].map((h) =>
            `<td>${pct(b.drivers[h].mape, 1)} <span class="xs muted">vs ${pct(b.random_walk[h].mape, 1)}</span></td>`).join("")}<td>${pct(b.drivers["12"].direction_hit_rate)}</td></tr>`; })() : ""}
        </tbody></table></div>
        <p class="xs muted" style="margin:10px 0 0">Bold = best at that horizon. If nothing beats the random walk by much, that's the honest answer: commodity prices are hard to forecast. ${d.anchors ? "Note: the mean-reversion backtest uses today's incentive-price estimate, which flatters it slightly (look-ahead)." : ""}
        ${mm.drivers ? `The driver model is tested on its own dates over the last ~5 years; "vs" shows no-change over those same dates. It ${mm.drivers.use_in_forward ? "<b>beat no-change at 12 months by a clear margin, so it is part of the base case and forward valuations</b>" : "<b>did not clearly beat no-change at 12 months, so it is shown but not used in the base case or valuations</b>"}.` : ""}
        Same rule for every model: ARIMA and mean reversion only enter the base case if their own 12m MAPE above beats no-change by ≥${pct((d.scenarios.gate || {}).min_improvement ?? 0.05, 0)}.</p>
      </div>
      <div class="card">
        <div class="card-head"><h2>Models explained</h2></div>
        <div class="stack small">
          <div><b>${term("random_walk", mm.random_walk.label)}</b> — ${esc(state.glossary.random_walk?.definition || "")}</div>
          <div><b>${term("arima", mm.arima.label)}</b> — 12m point ${num(mm.arima.mean.at(-1), dp)}, 80% band ${num(mm.arima.lo80.at(-1), dp)}–${num(mm.arima.hi80.at(-1), dp)}.</div>
          <div><b>${term("mean_reversion", mm.mean_reversion.label)}</b> — 12m point ${num(mm.mean_reversion.mean.at(-1), dp)}; half-life ${mm.mean_reversion.half_life_months ?? "—"} months.</div>
          <div><b>${term("futures", mm.futures.label)}</b> — ${mm.futures.points.length ? `${mm.futures.points.length} contracts, ${mm.futures.points[0].month} → ${mm.futures.points.at(-1).month} (${num(mm.futures.points[0].price, dp)} → ${num(mm.futures.points.at(-1).price, dp)})` : "not available for this commodity (no free futures data)"}.</div>
          ${d.anchors ? `<hr><div><b>Fundamental anchors</b></div>
            <div>${term("cost_floor", "Cost floor")}: ${num(d.anchors.floor, dp)} — <span class="muted">${esc(d.anchors.floor_label)}</span></div>
            <div>${term("incentive_price", "Incentive price")}: ${num(d.anchors.incentive, dp)} — <span class="muted">${esc(d.anchors.incentive_label)}</span></div>` : ""}
        </div>
      </div>
    </section>
    ${["copper", "gold"].includes(d.key) ? `<section class="card" id="cycleCard"><div class="skeleton">Loading market-cycle indicators…</div></section>` : ""}
    <section class="card" id="impliedTableCard" hidden></section>
    <section class="card" id="costCurveCard" hidden></section>
    ${d.key === "copper" ? `<section class="card" id="supplyCard"><div class="skeleton">Loading supply &amp; demand…</div></section>
    <section class="card" id="smelterCard"><div class="skeleton">Loading smelter satellite index…</div></section>` : ""}
    ${d.drivers && d.drivers.drivers ? `<section class="card" id="trustCard"><div class="skeleton">Loading forecast track record…</div></section>` : ""}
    ${d.drivers && d.drivers.drivers ? driversCards(d, dp) : `<section class="card"><div class="callout">Driver analysis (dollar, rates, China demand) is available for copper and gold so far.</div></section>`}`;

  const histN = 60;
  const hd = d.history.dates.slice(-histN).map((x) => x.slice(0, 7));
  const hv = d.history.close.slice(-histN);
  const months = mm.arima.months;
  const x = [...hd, ...months];
  const pad = (arr) => [...Array(hd.length - 1).fill(null), hv.at(-1), ...arr];
  const fut = Object.fromEntries(mm.futures.points.map((p) => [p.month, p.price]));
  const lo = pad(mm.arima.lo80), hi = pad(mm.arima.hi80);
  const markLines = d.anchors ? [
    { yAxis: d.anchors.floor, name: "Cost floor", label: { formatter: "Cost floor", color: css("--text-secondary"), position: "insideStartTop" } },
    { yAxis: d.anchors.incentive, name: "Incentive", label: { formatter: "Incentive price", color: css("--text-secondary"), position: "insideStartTop" } },
  ] : [];
  const dmName = mm.drivers && !mm.drivers.use_in_forward ? "Driver model (failed backtest, not used)" : "Driver model";
  const inBase = (m) => !d.scenarios.base_models || d.scenarios.base_models.includes(m);
  state.fcChart = baseChart($("#fcChart"), {
    tooltip: { valueFormatter: (v) => (v === null || v === undefined ? "—" : num(v, dp)) },
    xAxis: { type: "category", data: x, boundaryGap: false },
    yAxis: { type: "value", scale: true },
    series: [
      { name: "band-lo", type: "line", data: lo, stack: "band", symbol: "none", lineStyle: { opacity: 0 }, tooltip: { show: false } },
      { name: "band", type: "line", data: hi.map((h, i) => (h === null ? null : h - lo[i])), stack: "band", symbol: "none",
        lineStyle: { opacity: 0 }, areaStyle: { color: css("--band") }, tooltip: { show: false } },
      { name: "History", type: "line", data: [...hv, ...months.map(() => null)], showSymbol: false, color: css("--text-primary"), lineStyle: { width: 2 },
        markLine: { symbol: "none", silent: true, lineStyle: { type: "dashed", color: css("--axis") }, data: markLines } },
      { name: "ARIMA", type: "line", data: pad(mm.arima.mean), showSymbol: false, color: series(1), lineStyle: { width: 2, ...(inBase("arima") ? {} : { type: "dotted", opacity: 0.6 }) } },
      { name: "Mean reversion", type: "line", data: pad(mm.mean_reversion.mean), showSymbol: false, color: series(2), lineStyle: { width: 2, ...(inBase("mean_reversion") ? {} : { type: "dotted", opacity: 0.6 }) } },
      { name: "Random walk", type: "line", data: pad(mm.random_walk.mean), showSymbol: false, color: css("--text-tertiary"), lineStyle: { width: 1.5, type: "dashed" } },
      ...(mm.drivers ? [{ name: dmName, type: "line", data: pad(mm.drivers.mean), showSymbol: false, color: series(7),
        lineStyle: { width: 2, type: mm.drivers.use_in_forward ? "solid" : "dotted", opacity: mm.drivers.use_in_forward ? 1 : 0.6 } }] : []),
      ...(mm.futures.points.length ? [{ name: "Futures", type: "line", data: x.map((m) => fut[m] ?? null), connectNulls: true,
        color: series(3), symbolSize: 8, lineStyle: { width: 2 } }] : []),
    ],
    legend: { data: ["History", "ARIMA", "Mean reversion", "Random walk", ...(mm.futures.points.length ? ["Futures"] : []), ...(mm.drivers ? [dmName] : []), "Your scenario"] },
  });
  setupTimeTravel(key, dp);
  if (d.drivers && d.drivers.drivers) { setupDrivers(d, dp); loadTrust(d, dp); }
  if (d.key === "copper") { loadSupply(); loadSmelters(); }
  loadImpliedTable(key);
  loadCostCurve(key);
  if (["copper", "gold"].includes(key)) loadCycle(key);
}

/* ---------------- reliable & cheap (src/backbone.py) ---------------- */
const PICK_SETTINGS = [["strict", "10-year average"], ["middle", "Halfway"], ["today", "Today's prices"]];
const bbBadge = (bb) => !bb || bb.score === null ? `<span class="badge">—</span>`
  : `<span class="badge ${bb.label === "Strong" ? "good" : bb.label === "Adequate" ? "watch" : "bad"}">${esc(bb.label)} ${bb.score}</span>`;
const pcBadge = (x) => !x || x.score === null || x.score === undefined ? `<span class="badge">—</span>`
  : `<span class="badge ${x.score >= 65 ? "good" : x.score >= 40 ? "watch" : "bad"}">${x.score >= 65 ? "Cheap" : x.score >= 40 ? "Fair" : "Expensive"} ${x.score}</span>`;
const verdictBadge = (v) => `<span class="badge ${{ reliable_cheap: "good", reliable_cheap_if: "watch", cheap_adequate: "watch", reliable_wait: "", cheap_fragile: "bad", pass: "", unknown: "" }[v.key] || ""}">${esc(v.label)}</span>`;
const pcLine = (x) => x && x.ev_to_ebitda !== null && x.ev_to_ebitda !== undefined
  ? `${num(x.ev_to_ebitda, 1)}x EBITDA${x.fcf_yield !== null && x.fcf_yield !== undefined ? ` · FCF yield ${pct(x.fcf_yield, 1)}` : ""}` : esc((x && x.text) || "—");

async function renderPicks() {
  let S;
  try { S = await api("/api/picks"); } catch (e) {
    app.innerHTML = `<div class="card empty">This page needs the live server (it isn't in the read-only snapshot): ${esc(e.message)}</div>`; return;
  }
  const T = S.temperature, B = T.broad_market || {};
  let setting = "strict";
  try { setting = localStorage.getItem("picksSetting") || "strict"; } catch (e) { /* private mode */ }
  app.innerHTML = `
    <section><h1>Reliable &amp; cheap</h1>
      <p class="muted">Companies with a strong backbone, at a price that is cheap on absolute terms — judged with metal prices
      back at <b>normal</b> levels, not just today's. Both scores use fixed standards (not a ranking against peers), so if the whole
      sector is expensive, nothing passes.</p></section>
    <section class="card"><div class="card-head"><div><h2>Market temperature</h2>
      <p class="muted small">Is the market inflated? Judge miners on normal metal prices when metals are far above their long-run averages.</p></div>
      <span class="badge ${T.inflated ? "bad" : "good"}">${esc(T.label)}</span></div>
      <div class="grid grid-4">
        ${Object.entries(T.metals || {}).map(([k, m]) => stat(`${k[0].toUpperCase() + k.slice(1)} vs 10-yr average`, `${m.premium > 0 ? "+" : ""}${pct(m.premium, 0)}`,
          `spot ${num(m.spot, m.spot > 100 ? 0 : 2)} vs ${num(m.long_run, m.long_run > 100 ? 0 : 2)} (inflation-adjusted)`)).join("")}
        ${stat("Cheap at today's prices", `${T.cheap_today} of ${T.n}`, `only ${T.cheap_strict} at long-run prices`)}
      </div>
      <ul class="list small" style="margin-top:10px">${(T.lines || []).map((l) => `<li>${esc(l)}</li>`).join("")}
        ${B.text ? `<li>${esc(B.text)} <span class="muted">(${esc(B.source || "")}, ${esc(B.as_of || "")})</span></li>` : ""}
        ${S.treasury ? `<li>A 10-year US Treasury pays ${pct(S.treasury, 2)} risk-free: a stock's free-cash-flow yield should beat that by a margin.</li>` : ""}</ul>
    </section>
    <section class="card"><div class="card-head"><div><h2>Every company, on fixed standards</h2>
      <p class="muted small">Pick what "normal" metal prices mean. The strict setting (10-year inflation-adjusted average) is the safest test; today's prices flatter everyone near a price peak.</p></div>
      <div class="seg" id="pickSeg">${PICK_SETTINGS.map(([k, l]) => `<button data-k="${k}" class="${k === setting ? "on" : ""}">${l}</button>`).join("")}</div></div>
      <div id="pickTable"></div>
    </section>
    <section class="card"><div class="card-head"><h2>How it works</h2></div>
      <div class="grid grid-2 small">
        <div><b>Backbone</b> (can it be relied on through a bad patch?)<ul class="list">
          <li>Balance sheet (30%): net debt ÷ EBITDA with metals at their 10-year average; net cash scores 100.</li>
          <li>Survives low metal prices (30%): the stricter of the unit-cost margin (AISC/C1 from filings) and the company-wide EBITDA margin, at 10-year-average prices.</li>
          <li>Track record (25%): years of positive free cash flow and profit, last 8 years.</li>
          <li>Share discipline (15%): share-count growth over 5 years (dilution, incl. share-funded takeovers).</li>
          <li><b>Strong</b> = ${S.thresholds.strong_backbone}+ and none of the first three below 35.</li></ul></div>
        <div><b>Price check</b> (cheap on absolute terms?)<ul class="list">
          <li>EV ÷ EBITDA (60%): 6x scores 75, 8x 50, 10x 30, 14x 10.</li>
          <li>Free-cash-flow yield minus the 10-year Treasury yield (40%).</li>
          <li><b>Cheap</b> = ${S.thresholds.cheap}+. <b>Buy below</b> = the share price at which EV ÷ EBITDA would be ${S.thresholds.cheap_multiple}x at the chosen metal prices.</li>
          <li>EBITDA at other metal prices moves in proportion to each metal's share of revenue, with costs held at trailing levels.</li></ul></div>
      </div>
      <p class="xs muted" style="margin-top:8px">This describes value and resilience today; it is not a forecast. Backtest 2017–2026 (45 miners, rebuilt point-in-time each month):
      "reliable &amp; cheap" picks roughly matched owning every miner on average (12-month excess −4% across 45 companies, +3% within the 31 here; neither statistically different from zero),
      but in the 12-month periods when miners as a whole lost money they lost about a third less (−9% vs −14%). Stocks cheap only at today's metal prices did
      better during the 2017–2026 metals boom and fell harder in downturns. So the screen is for resilience, not for beating the market. See the Backtest page. Royalty companies often lack EBITDA in the XBRL data, so they show "not enough data". Figures come from SEC XBRL filings and may lag the latest quarter.</p>
    </section>`;
  const draw = () => {
    const rows = [...S.rows].sort((a, b) => {
      const ka = (a.backbone.strong && (a.price_check[setting].score ?? 0) >= 65 ? 0 : a.backbone.strong ? 1 : (a.price_check[setting].score ?? 0) >= 65 ? 2 : 3);
      const kb = (b.backbone.strong && (b.price_check[setting].score ?? 0) >= 65 ? 0 : b.backbone.strong ? 1 : (b.price_check[setting].score ?? 0) >= 65 ? 2 : 3);
      return ka - kb || (b.price_check[setting].score ?? -1) - (a.price_check[setting].score ?? -1);
    });
    $("#pickTable").innerHTML = `<div class="table-wrap"><table class="data"><thead><tr><th>Company</th><th>Backbone</th><th>Price check</th><th>Valuation at these prices</th><th>Buy below</th><th>Verdict (strict test)</th></tr></thead><tbody>
      ${rows.map((r) => { const x = r.price_check[setting] || {}, bb = r.backbone;
        const both = bb.strong && (x.score ?? 0) >= 65;
        return `<tr${both ? ' class="selected"' : ""}><td style="white-space:normal;min-width:170px"><a href="#/company/${r.ticker}"><b>${esc(r.ticker)}</b></a> ${esc(r.name || "")}<div class="xs muted">${esc(r.main_commodity || "")}${r.cycle_premium !== null && r.cycle_premium !== undefined ? ` · metal ${r.cycle_premium > 0 ? "+" : ""}${pct(r.cycle_premium, 0)} vs 10-yr avg` : ""}</div></td>
          <td style="white-space:normal;min-width:170px">${bbBadge(bb)}${bb.weakest ? `<div class="xs muted">Weakest: ${esc(bb.weakest.label)} — ${esc(bb.weakest.text)}</div>` : ""}${bb.holes && bb.holes.length ? `<div class="xs neg">Hole: ${esc(bb.holes.join(", "))}</div>` : ""}</td>
          <td>${pcBadge(x)}</td>
          <td class="small" style="white-space:normal;min-width:150px">${pcLine(x)}</td>
          <td class="num">${x.buy_below ? `${num(x.buy_below, 2)}<div class="xs muted">price ${num(r.price, 2)} (${x.upside_to_buy_below > 0 ? "+" : ""}${pct(x.upside_to_buy_below, 0)})</div>` : `<span class="muted small">—</span>`}</td>
          <td style="white-space:normal;min-width:180px">${verdictBadge(r.verdict)}<div class="xs muted">${esc(r.verdict.text || "")}</div></td></tr>`; }).join("")}
      </tbody></table></div>
      <p class="xs muted" style="margin-top:6px">Highlighted: strong backbone and cheap at "${esc(S.settings[setting])}". The verdict column always uses the strict test.</p>`;
  };
  draw();
  $("#pickSeg").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    setting = b.dataset.k;
    try { localStorage.setItem("picksSetting", setting); } catch (e) { /* ignore */ }
    $("#pickSeg").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    draw();
  }));
}

async function loadBackbone(d) {
  const box = $("#backboneCard");
  if (!box || state.status.static) return;
  let r;
  try { r = await api(`/api/company/${d.ticker}/backbone`); } catch (e) { return; }
  const bb = r.backbone, pc = r.price_check;
  box.hidden = false;
  box.innerHTML = `
    <div class="card-head"><div><h2>Backbone &amp; price check</h2>
      <p class="muted small">Fixed standards, judged with metal prices back at normal levels — not just today's. <a href="#/picks">Compare all companies →</a></p></div>
      ${verdictBadge(r.verdict)}</div>
    <div class="callout">${esc(r.verdict.text || "")}</div>
    <div class="grid grid-2" style="margin-top:10px">
      <div><div class="row" style="justify-content:space-between"><b>Backbone</b>${bbBadge(bb)}</div>
        <div class="table-wrap"><table class="data"><tbody>
        ${Object.values(bb.components).map((c) => `<tr><td style="white-space:normal">${esc(c.label)} <span class="xs muted">${Math.round(c.weight * 100)}%</span><div class="xs muted">${esc(c.text)}</div></td>
          <td class="num ${c.score !== null && c.score < 35 ? "neg" : ""}">${c.score ?? "—"}</td></tr>`).join("")}
        </tbody></table></div></div>
      <div><b>Price check</b>
        <div class="table-wrap"><table class="data"><thead><tr><th>Metal prices</th><th>Score</th><th>Valuation</th><th>Buy below</th></tr></thead><tbody>
        ${PICK_SETTINGS.map(([k, l]) => { const x = pc[k] || {}; return `<tr><td>${l}</td><td>${pcBadge(x)}</td><td class="small" style="white-space:normal">${pcLine(x)}</td>
          <td class="num">${x.buy_below ? num(x.buy_below, 2) : "—"}</td></tr>`; }).join("")}
        </tbody></table></div>
        <p class="xs muted">Share price now ${num(r.price, 2)}. Buy below = the price at which EV ÷ EBITDA would be 6x with metals at that level.${r.cycle_premium !== null && r.cycle_premium !== undefined ? ` Its main metal is ${r.cycle_premium > 0 ? "+" : ""}${pct(r.cycle_premium, 0)} vs its 10-year average.` : ""}</p></div>
    </div>`;
}

/* ---------------- market cycle: what we can measure ---------------- */
async function loadCycle(key) {
  const box = $("#cycleCard");
  if (!box) return;
  if (state.status.static) { box.hidden = true; return; }
  let C;
  try { C = await api(`/api/cycle/${key}`); } catch (e) {
    box.innerHTML = `<div class="muted small">Cycle indicators aren't built on this server yet (they build with the daily refresh).</div>`; return;
  }
  const ind = C.indicators || [];
  const testCell = (t) => {
    const x = (t || {}).next_6m;
    if (!x || x.rho === null || x.rho === undefined) return "—";
    const sig = x.p !== null && x.p !== undefined && x.p < 0.1;
    return `${sig ? "<b>" : ""}ρ ${num(x.rho, 2)}${sig ? "</b>" : ""} <span class="muted">(p ${num(x.p, 2)})</span>`;
  };
  box.innerHTML = `
    <div class="card-head"><div><h2>Market cycle — what we can measure</h2>
      <p class="muted small">The state of the physical market today, each reading ranked against its own history (percentile: 100 = highest ever seen). These describe; they don't forecast.</p></div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Indicator</th><th>Now</th><th>Percentile</th><th>What it means</th><th>History</th><th title="Spearman rank correlation of the reading with the next 6 months' price change">Predicted next 6m?</th></tr></thead><tbody>
    ${ind.map((i, n) => `<tr><td style="white-space:normal;min-width:170px">${esc(i.name)}<div class="xs muted">${esc(i.source || "")}${i.as_of ? ` · ${esc(i.as_of)}` : ""}</div></td>
      <td style="white-space:normal">${i.status === "unavailable" ? `<span class="badge">unavailable</span>` : esc(i.reading_fmt ?? "—")}${i.status === "stale" ? ` <span class="badge watch">stale</span>` : ""}</td>
      <td>${i.percentile === null || i.percentile === undefined ? "—" : num(i.percentile, 0)}</td>
      <td style="white-space:normal;min-width:260px" class="small">${esc(i.meaning || i.reason || "")}${i.note ? `<div class="xs muted">${esc(i.note)}</div>` : ""}</td>
      <td>${i.spark && i.spark.values && i.spark.values.length > 2 ? `<div class="spark" data-i="${n}" style="height:34px;width:150px"></div>` : "—"}</td>
      <td style="white-space:nowrap">${testCell(i.test)}</td></tr>`).join("")}
    </tbody></table></div>
    ${(C.unavailable || []).length ? `<p class="xs muted" style="margin-top:8px"><b>Not included:</b> ${C.unavailable.map((u) => `${esc(u.name)} — ${esc(u.why)}`).join(" ")}</p>` : ""}
    <p class="xs muted" style="margin-top:6px">${esc(C.footer || "")} Updated ${esc((C.updated || "").slice(0, 10))}.</p>`;
  box.querySelectorAll(".spark").forEach((el) => {
    const s = ind[+el.dataset.i].spark;
    if (!window.echarts || !s) return;
    echarts.init(el).setOption({ animation: false, grid: { left: 0, right: 0, top: 2, bottom: 2 },
      xAxis: { type: "category", show: false, data: s.dates || s.months || [] }, yAxis: { type: "value", show: false, scale: true },
      tooltip: { trigger: "axis", confine: true, valueFormatter: (v) => (v === null || v === undefined ? "—" : num(v, 2)) },
      series: [{ type: "line", data: s.values, showSymbol: false, connectNulls: true, color: series(1), lineStyle: { width: 1.5 } }] });
  });
}

/* ---------------- drivers & scenarios ---------------- */
const fmtDriverChange = (x) => x.change_3m === null || x.change_3m === undefined ? "—"
  : x.change_kind === "pct" ? pct(x.change_3m, 1) : `${x.change_3m > 0 ? "+" : ""}${x.change_3m.toFixed(2)} pts`;

function driversCards(d, dp) {
  const D = d.drivers, att = D.attribution, e12 = att.explain_12m, e3 = att.explain_3m;
  const label = Object.fromEntries(D.drivers.map((x) => [x.driver, x.label]));
  const effect = (v) => v === null || v === undefined ? "—"
    : `<span class="badge ${Math.abs(v) < 0.005 ? "" : v > 0 ? "good" : "bad"}">${Math.abs(v) < 0.005 ? "≈ 0" : (v > 0 ? "▲ " : "▼ ") + pct(Math.abs(v), 1)}</span>`;
  const sliders = D.drivers.map((x) => {
    const isPct = x.change_kind === "pct";
    const [min, max, step] = isPct ? [-30, 30, 1] : x.driver === "vix" ? [-15, 30, 1] : [-2, 2, 0.05];
    return `<label class="slider"><span>${esc(x.label)} <b id="sv-${x.driver}">0${isPct ? "%" : ""}</b></span>
      <input type="range" id="s-${x.driver}" data-driver="${x.driver}" data-pct="${isPct ? 1 : 0}" min="${min}" max="${max}" step="${step}" value="0"></label>`;
  }).join("") + `<label class="slider"><span>${term("other_factors", "Other factors (supply, tariffs, positioning)")} <b id="sv-other">0%</b></span>
      <input type="range" id="s-other" data-driver="other" data-pct="1" min="-30" max="30" step="1" value="0"></label>`;
  return `
  <section class="card">
    <div class="card-head"><div><h2>${term("drivers", "What's driving " + d.label.toLowerCase())}</h2>
      <p class="muted small">Monthly macro data from FRED, as of ${D.as_of}. Effect = how much each driver's last-3-month move pushed the price, using the historical relationship (${term("attribution", "attribution")}, R² ${att.r2.toFixed(2)}).</p></div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Driver</th><th>Latest</th><th>3-month change</th><th>Effect on price</th><th style="text-align:left">Why it matters</th></tr></thead><tbody>
      ${D.drivers.map((x) => `<tr><td>${esc(x.label)}${x.lag_months ? ` <span class="xs muted">(${x.lag_months}m publication lag)</span>` : ""}</td>
        <td>${x.value > 1e6 ? money(x.value) : num(x.value, 2)}${x.unit === "%" ? "%" : ""}</td><td>${fmtDriverChange(x)}</td><td>${effect(x.effect_3m)}</td>
        <td style="text-align:left;white-space:normal;min-width:240px" class="small muted">${esc(x.why)}</td></tr>`).join("")}
    </tbody></table></div>
    <div class="grid grid-2" style="margin-top:16px">
      <div><h3>Why the price moved over 12 months</h3>
        <p class="small muted" style="margin:4px 0 8px">${e12.from} → ${e12.to}: actual ${pct(e12.actual, 1)}. Uses 12-month relationships (R² ${(att.r2_12m ?? att.r2).toFixed(2)}, flattered by overlapping windows). The grey bar is what these drivers don't explain (supply news, positioning, sentiment).</p>
        <div class="chart" id="attrChart" style="height:260px"></div></div>
      <div><h3>Last 3 months</h3>
        <p class="small muted" style="margin:4px 0 8px">${e3.from} → ${e3.to}: actual ${pct(e3.actual, 1)}, of which drivers explain ${pct(e3.actual - e3.unexplained, 1)}.</p>
        <div class="stack small">${Object.entries(e3.contributions).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).map(([k, v]) =>
          `<div class="row" style="justify-content:space-between"><span>${esc(label[k])}</span>${effect(v)}</div>`).join("")}
          <div class="row" style="justify-content:space-between"><span class="muted">Not explained</span><span class="badge">${pct(e3.unexplained, 1)}</span></div></div>
        <p class="xs muted" style="margin-top:12px">${esc(D.notes)}</p></div>
    </div>
  </section>
  <section class="card">
    <div class="card-head"><div><h2>${term("scenario", "Scenario")}: what if the drivers move?</h2>
      <p class="muted small">Set 12-month changes, or pick a preset. The price comes from how ${d.label.toLowerCase()} has actually reacted to 12-month driver moves over the last 10 years, and every exposed company is re-valued with it.
      Sometimes history disagrees with the textbook (for example, gold has not reliably risen with inflation expectations lately); the scenario shows what the data says.</p></div></div>
    <div class="ai-box" id="aiBox">
      <div class="row" style="justify-content:space-between">
        <div><b>Let AI set the scenario from today's news</b>
          <div class="small muted">DeepSeek reads ~70 recent headlines about ${d.label.toLowerCase()}, the dollar, rates and China, sets each slider with a reason and the headlines behind it, and lists any published price forecasts. The price itself still comes from the model.</div></div>
        <button class="btn primary" id="aiBtn"${state.status.static ? " disabled" : ""}>✨ AI pick</button>
      </div>
      <div id="aiOut"></div>
    </div>
    <div class="row" id="presetRow" style="margin-bottom:12px">${Object.keys(D.presets).map((p) => `<button class="chip-btn" data-preset="${esc(p)}">${esc(p)}</button>`).join("")}
      <button class="chip-btn" data-preset="">Reset</button></div>
    <div class="grid grid-2">
      <div class="sliders">${sliders}</div>
      <div><div class="stat"><div class="stat-label">${d.label} in 12 months under this scenario</div>
        <div class="stat-value num" id="scPrice">${num(d.spot, dp)}</div><div class="stat-sub" id="scChange">no change from spot ${num(d.spot, dp)}</div></div>
        <div class="table-wrap" style="margin-top:12px"><table class="data" id="scTable"></table></div>
        <p class="xs muted" id="scNote" style="margin:8px 0 0"></p></div>
    </div>
  </section>`;
}

function setupDrivers(d, dp) {
  const D = d.drivers, att = D.attribution;
  const names = Object.keys(att.explain_12m.contributions);
  const label = Object.fromEntries(D.drivers.map((x) => [x.driver, x.label.replace(/ \(.*\)/, "")]));
  const vals = [...names.map((n) => +(att.explain_12m.contributions[n] * 100).toFixed(1)), +(att.explain_12m.unexplained * 100).toFixed(1)];
  baseChart($("#attrChart"), {
    legend: false, grid: { left: 8, right: 16, top: 8, bottom: 8, containLabel: true },
    tooltip: { trigger: "item", formatter: (p) => `${p.name}: ${p.value > 0 ? "+" : ""}${p.value}%` },
    xAxis: { type: "value", axisLabel: { formatter: "{value}%" } },
    yAxis: { type: "category", data: [...names.map((n) => label[n]), "Not explained"], inverse: true },
    series: [{ type: "bar", data: vals.map((v, i) => ({ value: v, itemStyle: { color: i === vals.length - 1 ? css("--axis") : v >= 0 ? css("--good") : css("--critical"),
      borderRadius: v >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4] } })), barMaxWidth: 18 }],
  });
  if (state.status.static) {
    $("#scNote").textContent = "Scenarios need the live server; this snapshot is read-only.";
  }
  const read = () => Object.fromEntries([...document.querySelectorAll("[data-driver]")].map((s) => {
    const v = +s.value;
    $(`#sv-${s.dataset.driver}`).textContent = `${v > 0 ? "+" : ""}${v}${s.dataset.pct === "1" ? "%" : s.dataset.driver === "vix" ? " pts" : " pp"}`;
    return [s.dataset.driver, s.dataset.pct === "1" ? v / 100 : v];
  }));
  let timer = null;
  const run = () => {
    const changes = read();
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (state.status.static) return;
      try {
        const r = await api("/api/scenario", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ commodity: d.key, changes }) });
        $("#scPrice").textContent = num(r.price, dp);
        markScenario(r.price, dp);
        $("#scChange").textContent = `${pct(r.change, 1)} vs spot ${num(r.spot, dp)}`;
        $("#scTable").innerHTML = `<thead><tr><th>Company</th><th>Share</th><th>EBITDA</th><th>Fwd EV/EBITDA</th><th>Value</th></tr></thead><tbody>
          ${r.companies.slice(0, 10).map((x) => `<tr><td><a href="#/company/${x.ticker}">${x.ticker}</a>${x.opportunity_scenario ? ` <span class="badge watch">●</span>` : ""}</td>
            <td>${pct(x.share)}</td><td class="${x.ebitda_change < 0 ? "neg" : ""}">${x.ebitda_change === null ? "—" : (x.ebitda_change > 0 ? "+" : "") + pct(x.ebitda_change)}</td>
            <td>${mult(x.fwd_ev_now)} → ${mult(x.fwd_ev_scenario)}</td><td>${x.value_now ?? "—"} → <b>${x.value_scenario ?? "—"}</b></td></tr>`).join("")}</tbody>`;
        $("#scNote").textContent = `● = would pass the opportunity rule in this scenario. Only the forward view changes; normalised (long-run) valuation is unaffected by a 12-month scenario.`;
      } catch (e) { $("#scNote").textContent = e.message; }
    }, 250);
  };
  document.querySelectorAll("[data-driver]").forEach((s) => s.oninput = run);
  const setSliders = (changes) => document.querySelectorAll("[data-driver]").forEach((s) => {
    const v = changes[s.dataset.driver] ?? 0;
    s.value = s.dataset.pct === "1" ? Math.round(v * 100) : v;
  });
  const aiRun = async (force) => {
    const btn = $("#aiBtn");
    btn.disabled = true; btn.textContent = "Reading the news… (~20s)";
    try {
      const r = await api(`/api/ai-scenario/${d.key}${force ? "?force=true" : ""}`, { method: "POST" });
      setSliders({ ...Object.fromEntries(Object.entries(r.drivers).map(([k, v]) => [k, v.change])), other: r.other.change });
      run();
      $("#aiOut").innerHTML = aiPanel(r, D, d, dp);
      $("#aiOut").querySelector("[data-refresh]")?.addEventListener("click", () => aiRun(true));
      btn.textContent = "✨ AI pick";
    } catch (e) {
      $("#aiOut").innerHTML = `<div class="callout" style="margin-top:8px">${esc(e.message)}</div>`;
      btn.textContent = "✨ AI pick";
    }
    btn.disabled = false;
  };
  if (!state.status.static) $("#aiBtn").onclick = () => aiRun(false);
  $("#presetRow").querySelectorAll("[data-preset]").forEach((b) => b.onclick = () => {
    const p = D.presets[b.dataset.preset] || {};
    document.querySelectorAll("[data-driver]").forEach((s) => {
      const v = p[s.dataset.driver] ?? 0;
      s.value = s.dataset.pct === "1" ? Math.round(v * 100) : v;
    });
    run();
  });
  run();
}

/* ---------------- copper supply & demand ---------------- */
async function loadSupply() {
  const box = $("#supplyCard");
  if (!box) return;
  let S;
  try { S = await api("/api/supply/copper"); } catch (e) {
    box.innerHTML = `<div class="muted small">Supply data isn't available yet (it loads with the daily refresh).</div>`; return;
  }
  const I = S.icsg || [], last = I[I.length - 1];
  const kt = (v) => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${num(v, 0)} kt`);
  const lmeLast = S.lme.values.at(-1), lmeYear = S.lme.values[Math.max(0, S.lme.values.length - 253)];
  box.innerHTML = `
    <div class="card-head"><div><h2>Supply &amp; demand</h2>
      <p class="muted small">Free data the industry watches: warehouse stocks at the exchanges and the International Copper Study Group's monthly world balance.</p></div></div>
    <div class="grid grid-4" style="margin-bottom:16px">
      ${stat("LME stocks", `${num(lmeLast / 1000, 0)} kt`, `${lmeLast >= lmeYear ? "+" : ""}${pct(lmeLast / lmeYear - 1, 0)} vs a year ago · ${S.lme.dates.at(-1)}`)}
      ${last ? stat("World balance (ICSG)", kt(last.ytd_balance_kt), `Jan–${["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][+last.data_month.slice(5) - 1]} ${last.data_month.slice(0, 4)} · same period last year ${kt(last.prev_year_ytd_balance_kt)}`) : ""}
      ${last ? stat("Mine production", `${last.mine_production_yoy_pct > 0 ? "+" : ""}${last.mine_production_yoy_pct ?? "—"}%`, "year to date vs last year") : ""}
      ${last ? stat("Refined usage", `${last.usage_yoy_pct > 0 ? "+" : ""}${last.usage_yoy_pct ?? "—"}%`, `China ${last.china_usage_yoy_pct ?? "—"}%`) : ""}
    </div>
    <div class="grid grid-2">
      <div><h3>Exchange warehouse stocks (thousand tonnes)</h3><div class="chart" id="stocksChart" style="height:260px"></div></div>
      <div><h3>ICSG monthly releases</h3>
        ${(S.icsg_unread || []).length ? `<p class="small"><span class="badge watch">not up to date</span> Published but not read yet: ${S.icsg_unread.map((r) => `<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.released)}</a>`).join(", ")}. The ICSG figures here are from the previous release; the site tries again every day.</p>` : ""}
        <div class="table-wrap" style="max-height:300px;overflow:auto"><table class="data"><thead><tr><th>Data to</th><th>YTD balance</th><th>Last year</th><th>Single month</th><th>Exchange stocks</th></tr></thead><tbody>
        ${I.slice().reverse().map((r) => `<tr><td><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.data_month)}</a></td>
          <td class="${r.ytd_balance_kt < 0 ? "neg" : ""}">${kt(r.ytd_balance_kt)}</td><td>${kt(r.prev_year_ytd_balance_kt)}</td>
          <td>${kt(r.month_balance_kt)}</td><td>${r.exchange_stocks_t ? num(r.exchange_stocks_t / 1000, 0) + " kt" : "—"}</td></tr>`).join("")}
        </tbody></table></div>
        <p class="xs muted">Positive = surplus (more refined copper produced than used). ${last && last.evidence ? `Latest: “${esc(last.evidence)}”` : ""}</p>
      </div>
    </div>
    <ul class="list xs muted" style="margin-top:8px">${(S.notes || []).map((n) => `<li>${esc(n)}</li>`).join("")}</ul>`;
  const toMonthly = (o) => { const m = {}; o.dates.forEach((d, i) => { m[d.slice(0, 7)] = o.values[i]; }); return m; };
  const L = toMonthly(S.lme), Sh = toMonthly(S.shfe);
  const months = Object.keys(L).filter((m) => m >= "2015-01").sort();
  baseChart($("#stocksChart"), {
    tooltip: { valueFormatter: (v) => (v === null || v === undefined ? "—" : num(v, 0) + " kt") },
    xAxis: { type: "category", data: months }, yAxis: { type: "value", axisLabel: { formatter: "{value}" } },
    series: [
      { name: "LME", type: "line", data: months.map((m) => +(L[m] / 1000).toFixed(1)), showSymbol: false, color: series(1), lineStyle: { width: 2 } },
      { name: "Shanghai (SHFE)", type: "line", data: months.map((m) => (Sh[m] ? +(Sh[m] / 1000).toFixed(1) : null)), showSymbol: false, color: series(2), lineStyle: { width: 2 } },
    ],
  });
}


/* ---------------- mine sites at night (satellite) ---------------- */
async function loadSites(d) {
  const box = $("#sitesCard");
  if (!box || state.status.static) return;
  let r;
  try { r = await api(`/api/company/${d.ticker}/sites`); } catch (e) { return; }
  if (!r.sites || !r.sites.length) return;
  box.hidden = false;
  const badge = (st) => ({ possible_stop: `<span class="badge bad">possible stop</span>`, lower: `<span class="badge watch">lower</span>`,
    normal: `<span class="badge good">normal</span>`, unmeasurable: `<span class="badge">too dark to judge</span>` }[st.status] || `<span class="badge">—</span>`);
  const M = r.sites[0].months;
  box.innerHTML = `
    <div class="card-head"><div><h2>Sites at night, from space <span class="badge">pilot</span></h2>
      <p class="muted small">A working mine lights its pit, plant and camp all night; a stopped one goes dark. NASA's VIIRS satellite measures this every month (~500 m pixels, ~11 km box around each site). 100% = the site's normal for that time of year (same season in the previous 3 years, so snow and summer twilight don't count as slowdowns).</p></div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Site</th><th>Status</th><th>Last 3 months</th><th>vs a year ago</th><th>Night light since 2019</th></tr></thead><tbody>
    ${r.sites.map((s) => `<tr><td>${esc(s.name)}<div class="xs muted">${esc(s.country)} · ${esc(s.kind)}${s.note ? ` · ${esc(s.note)}` : ""}</div></td>
      <td>${badge(s)}<div class="xs muted">${esc(s.why)}</div></td>
      <td>${s.pct_3m.filter((x) => x !== null).length ? num(s.pct_3m.filter((x) => x !== null).at(-1), 0) + "%" : "—"}<div class="xs muted">to ${esc(s.last_month || "—")}</div></td>
      <td class="${(s.yoy_pct ?? 0) < -20 ? "neg" : ""}">${s.yoy_pct === null || s.yoy_pct === undefined ? "—" : (s.yoy_pct > 0 ? "+" : "") + num(s.yoy_pct, 0) + "%"}</td>
      <td><div class="spark" data-site="${esc(s.name)}" style="height:34px;width:180px"></div></td></tr>`).join("")}
    </tbody></table></div>
    <p class="xs muted" style="margin-top:8px">Tested on 5 known events: it caught Cobre Panamá's 2023 shutdown (lights −76%) and the 2022 Las Bambas blockade (−25%), but missed Peñasquito's 2023 strike, Çöpler's 2024 landslide and Grasberg's 2025 mud rush (lights stayed on: camps, plants and rescue work keep burning). So a dark site is worth checking; a lit site doesn't prove full production. Months appear about 4–6 weeks after they end. Source: NASA Black Marble (VNP46A3).</p>`;
  const by = Object.fromEntries(r.sites.map((s) => [s.name, s]));
  box.querySelectorAll(".spark").forEach((el) => {
    const s = by[el.dataset.site];
    if (!s || !window.echarts) return;
    echarts.init(el).setOption({ animation: false, grid: { left: 0, right: 0, top: 2, bottom: 2 },
      xAxis: { type: "category", show: false, data: M }, yAxis: { type: "value", show: false, min: 0 },
      tooltip: { trigger: "axis", confine: true, valueFormatter: (v) => (v === null || v === undefined ? "—" : num(v, 0)) },
      series: [{ type: "line", data: s.raw, showSymbol: false, connectNulls: true, color: series(1), lineStyle: { width: 1.5 }, areaStyle: { opacity: 0.12 } }] });
  });
}

/* ---------------- implied commodity price (src/implied.py) ---------------- */
const impPx = (v, ref) => (v === null || v === undefined ? "—" : "$" + num(v, (ref ?? v) > 100 ? 0 : 2));
const impGap = (v) => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${pct(v, 0)}`);

async function loadImplied(d) {
  const box = $("#impliedCard");
  if (!box || state.status.static) return;
  let r;
  try { r = await api(`/api/company/${d.ticker}/implied`); } catch (e) { return; }
  if (!r || !r.commodity) return;
  box.hidden = false;
  const name = (r.label || r.commodity).toLowerCase();
  const head = `<div class="card-head"><div><h2>What ${esc(name)} price is in the share price?</h2>
    <p class="muted small">The ${esc(name)} price at which ${esc(d.ticker)} would trade at a normal EV/EBITDA, with its other metals at today's prices. A rough model estimate, not a forecast.</p></div>
    <span class="badge">model estimate</span></div>`;
  if (!r.meaningful) {
    box.innerHTML = `${head}<p class="small muted">Not meaningful for this company: ${esc(r.reason)}</p>`;
    return;
  }
  const s = r.spot, row = (label, v, note) => `<tr><td>${label}</td><td>${impPx(v, s)}</td>
    <td>${v && r.implied_price ? impGap(r.implied_price / v - 1) : "—"}</td><td class="xs muted">${note}</td></tr>`;
  const alt = r.alt_own_short;
  box.innerHTML = `${head}
    <p style="margin:0 0 10px"><b>${esc(r.sentence)}</b></p>
    <div class="table-wrap"><table class="data"><thead><tr><th>${esc(r.label)} (${esc(r.unit)})</th><th>Price</th><th>Implied vs this</th><th></th></tr></thead><tbody>
      <tr><td><b>Implied by the share price</b></td><td><b>${impPx(r.implied_price, s)}</b></td><td>—</td>
        <td class="xs muted">at ${mult(r.multiple_used)} EV/EBITDA (today ${mult(r.current_ev_to_ebitda)}); range ${impPx(r.implied_low, s)}–${impPx(r.implied_high, s)} for a multiple 20% higher / lower</td></tr>
      ${row("Spot today", s, "latest price")}
      ${row(term("long_run_price", "10-year average"), r.long_run_price, "inflation-adjusted to today's dollars")}
      ${row("In trailing earnings", r.trailing_price, "average over the 12 months behind the reported EBITDA")}
    </tbody></table></div>
    <p class="small" style="margin:10px 0 0">${esc(r.reading)}</p>
    ${alt ? `<p class="xs muted" style="margin:6px 0 0">Using its own ${alt.years} year-end(s) instead (median ${mult(alt.multiple)}), the answer would be ${impPx(alt.implied_price, s)}.</p>` : ""}
    <p class="xs muted" style="margin:8px 0 0">How: EBITDA moves with the price in proportion to ${esc(name)}'s ~${pct(r.main_share)} share of revenue (costs and volumes fixed at trailing levels); solve for the price where EV ÷ EBITDA equals the chosen multiple. ${(r.caveats || []).map(esc).join(" ")}</p>`;
}

function impliedTestCard(t) {
  const H = t.horizons || {};
  return `<section class="card" id="impliedTestCard"><div class="card-head"><div><h2>Does "the market is pricing in a lower metal price" predict returns?</h2>
    <p class="muted small">Each month, companies were ranked by how far their implied commodity price sat below or above that month's spot (rebuilt point-in-time), and the ranking was compared with what they returned next. A negative correlation would mean "priced for a fall" names did better. Rules "Implied ≥ 20% below / above spot" are in the tables above.</p></div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Horizon</th><th>Period</th><th>Months</th><th>Avg names</th><th>Mean rank correlation</th><th>Months negative</th><th>Naive t-stat</th></tr></thead><tbody>
    ${Object.entries(H).map(([h, x]) => `<tr><td>${h} months</td><td class="xs">${x.series && x.series.length ? `${x.series[0].month} – ${x.series.at(-1).month}` : "—"}</td><td>${x.months}</td><td>${num(x.avg_names, 1)}</td><td>${num(x.mean_ic, 3)}</td>
      <td>${pct(x.share_negative)}</td><td>${num(x.naive_t, 2)}</td></tr>`).join("")}
    </tbody></table></div>
    <p class="xs muted" style="margin:8px 0 0">${esc(t.label)}. Months overlap (a 12-month return starts every month), so the t-stat overstates significance; treat |correlation| below ~0.1 as no signal. The test only starts once enough companies have 4+ year-ends of their own EV/EBITDA history, so it covers a few years and one or two commodity cycles at most — and the sign flipped in some years.</p></section>`;
}

async function loadImpliedTable(key) {
  const box = $("#impliedTableCard");
  if (!box || state.status.static) return;
  let r;
  try { r = await api(`/api/implied?commodity=${encodeURIComponent(key)}`); } catch (e) { return; }
  const rows = (r.rows || []);
  const ok = rows.filter((x) => x.meaningful), nm = rows.filter((x) => !x.meaningful);
  if (!ok.length) return;
  box.hidden = false;
  const s = ok[0].spot;
  box.innerHTML = `<div class="card-head"><div><h2>What the miners are pricing in</h2>
    <p class="muted small">For each company whose main metal is ${esc(key.replace("_", " "))}: the price at which its shares would trade at a normal EV/EBITDA (its own median, or the sector median), other metals at spot. Below spot = the market is pricing in a fall (or doubts the company); above = it needs a rise. Model estimate with wide error bars, not a forecast.</p></div>
    <span class="badge">model estimate</span></div>
    <div class="table-wrap"><table class="data" id="impliedTable"><thead><tr><th>Company</th><th>Implied price</th><th>vs spot ${impPx(s, s)}</th><th>vs 10-year avg</th><th>Range (multiple ±20%)</th><th>Multiple used</th></tr></thead><tbody>
      ${ok.map((x) => `<tr><td><a href="#/company/${x.ticker}">${x.ticker}</a></td><td>${impPx(x.implied_price, s)}</td>
        <td>${impGap(x.implied_vs_spot_pct)}</td><td>${impGap(x.implied_vs_long_run_pct)}</td>
        <td class="xs">${impPx(x.implied_low, s)}–${impPx(x.implied_high, s)}</td>
        <td class="xs">${mult(x.multiple_used)} <span class="muted">${x.multiple_source === "own_history" ? "own history" : "sector median"}</span></td></tr>`).join("")}
    </tbody></table></div>
    ${nm.length ? `<p class="xs muted" style="margin:8px 0 0">Not meaningful: ${nm.map((x) => `${x.ticker} (${esc(x.reason)})`).join("; ")}</p>` : ""}
    <p class="xs muted" style="margin:6px 0 0">${(r.caveats || []).map(esc).join(" ")}</p>`;
}

/* ---------------- unit costs, margin of safety, cost curve (src/mine_metrics.py) ---------------- */
const costPx = (v, unit) => (v === null || v === undefined ? "—"
  : `${v < 0 ? "−" : ""}$${num(Math.abs(v), unit === "USD/lb" || Math.abs(v) < 100 ? 2 : 0)}/${unit === "USD/lb" ? "lb" : "oz"}`);

function drawCostCurve(el, curve, hi) {
  const pts = curve.points, u = curve.unit;
  const top = Math.max(curve.spot || 0, ...pts.map((p) => p.cost)) * 1.08;
  const line = (v, name, type) => (v ? { yAxis: v, name, lineStyle: { type, color: type === "solid" ? series(3) : css("--text-secondary") },
    label: { formatter: `${name} ${costPx(v, u)}`, position: "insideEndTop", color: css("--text-secondary"), fontSize: 11 } } : null);
  baseChart(el, {
    legend: false,
    tooltip: { trigger: "item", formatter: (p) => { const x = pts[p.dataIndex];
      return `<b>${x.ticker}</b><br>${esc(curve.basis)}: ${costPx(x.cost, u)}<br>${esc(x.period || "")}${x.quartile ? `<br>Quartile ${x.quartile}` : ""}`; } },
    xAxis: { type: "category", data: pts.map((p) => p.ticker), axisLabel: { interval: 0, rotate: pts.length > 8 ? 40 : 0 } },
    yAxis: { type: "value", max: Math.ceil(top * 100) / 100, axisLabel: { formatter: (v) => (u === "USD/lb" ? num(v, 2) : num(v, 0)) } },
    series: [{ type: "bar", data: pts.map((p) => ({ value: p.cost, itemStyle: { color: p.ticker === hi ? series(1) : series(2), opacity: hi && p.ticker !== hi ? 0.55 : 1 } })),
      barMaxWidth: 28,
      markLine: { symbol: "none", silent: true, data: [line(curve.spot, "Spot", "solid"), line(curve.long_run, "10y real avg", "dashed")].filter(Boolean) } }],
  });
}

async function loadCosts(d) {
  const box = $("#costCard");
  if (!box || state.status.static) return;
  let r;
  try { r = await api(`/api/company/${d.ticker}/costs`); } catch (e) { return; }
  if (!r || r.status === "not_covered" || r.status === "no_summary") return;
  box.hidden = false;
  const u = r.unit || (r.commodity === "copper" ? "USD/lb" : "USD/oz");
  const head = `<div class="card-head"><div><h2>Costs &amp; margin of safety</h2>
    <p class="muted small">What it costs ${esc(d.ticker)} to produce one unit of ${esc(r.commodity)}, and how far the price can fall before that cost is hit. ${r.streamer ? "<b>Streamer:</b> the cost is the contracted purchase price per ounce, not a mining cost, so it is not ranked." : ""}</p></div>
    <span class="badge">from filing text</span></div>`;
  if (r.cost === null || r.cost === undefined) {
    box.innerHTML = `${head}<p class="small muted">No ${r.commodity === "copper" ? "C1 / net cash cost" : "AISC"} could be read from the latest filing summary${r.reason ? `: ${esc(r.reason)}` : ""}.</p>${costGuidanceHtml(r)}`;
    return;
  }
  const g = r.guidance_cost, rl = r.reserve_life || {};
  const q = r.cost_quartile ? `Q${r.cost_quartile} <span class="xs muted">(${r.cost_rank} of ${r.cost_rank_of})</span>`
    : r.cost_rank ? `${r.cost_rank} of ${r.cost_rank_of}` : "not ranked";
  box.innerHTML = `${head}
    <section class="grid grid-4">
      ${stat(term("aisc", "Unit cost"), costPx(r.cost, u), `${esc(r.basis)} · ${esc(r.period || "")}`)}
      ${stat("Break-even price", costPx(r.breakeven, u), esc(r.breakeven_basis || ""))}
      ${stat(term("margin_of_safety", "Margin at spot"), pct(r.margin_of_safety), `spot ${costPx(r.spot, u)} could fall ${pct(r.margin_of_safety)} before break-even`)}
      ${stat("Margin at long-run price", r.margin_at_long_run === null || r.margin_at_long_run === undefined ? "—" : `<span class="${r.margin_at_long_run < 0 ? "neg" : ""}">${pct(r.margin_at_long_run)}</span>`,
        `${term("long_run_price", "10y real avg")} ${costPx(r.long_run_price, u)}${r.long_run_above_breakeven === false ? " — below break-even" : ""}`)}
      ${stat(term("cost_quartile", "Cost-curve position"), q, r.cost_rank ? `among ${r.cost_rank_of} ${esc(r.commodity)} miners in this app (1 = cheapest)` : esc(((r.curve || {}).excluded || []).find((x) => x.ticker === d.ticker)?.reason || ""))}
      ${stat("Cost guidance", g ? costPx(g.value, u) : "—", g ? `${esc(g.period || "")} midpoint vs ${costPx(r.cost, u)} reported` : "not in the filing summary")}
      ${stat("Reserve life", rl.years ? `${num(rl.years, 1)} yrs` : "—", rl.years ? esc(rl.note) : "not yet extracted — appears after the next filing refresh")}
      ${stat(term("cost_margin", "Cost margin"), pct(r.cost_margin), `(spot − unit cost) ÷ spot`)}
    </section>
    ${r.curve && r.curve.points.length > 1 ? `<div class="chart" id="costCurveCo" style="height:240px;margin-top:12px"></div>` : ""}
    ${costGuidanceHtml(r)}
    <p class="xs muted" style="margin:8px 0 0">Source: “${esc(r.source || "")}”${r.conversion ? ` (${esc(r.conversion)})` : ""}${r.filing && r.filing.url ? ` — <a href="${esc(r.filing.url)}" target="_blank" rel="noopener">${esc(r.filing.form)} filed ${esc(r.filing.filed)}</a>` : ""}.
      ${r.all_in ? ` All-in sustaining: ${costPx(r.all_in.value, u)} (${esc(r.all_in.period)}).` : ""} ${esc(r.note || "")}</p>
    <p class="xs muted" style="margin:4px 0 0"><b>Does a fat cost margin predict returns?</b> ${esc((r.predictive_test || {}).note || "")}</p>`;
  if ($("#costCurveCo")) drawCostCurve($("#costCurveCo"), r.curve, d.ticker);
}

function costGuidanceHtml(r) {
  const G = r.guidance || {}, c = G.current;
  if (!c && !(G.delivered || []).length) return "";
  return `<div class="small" style="margin-top:10px"><b>Production guidance</b>${c ? `: ${c.guided_full_year !== null ? `${num(c.guided_full_year, c.guided_full_year < 100 ? 2 : 0)} ${esc(c.unit || "")} ${esc(c.commodity || "")} for ${esc(c.guided_period || "the year")}` : "no number given"}${c.last_full_year_actual !== null ? ` (last full year: ${num(c.last_full_year_actual, c.last_full_year_actual < 100 ? 2 : 0)})` : ""}${c.cue ? ` · <span class="badge">${esc(c.cue)}</span>` : ""}
      ${c.quote && c.quote !== "not disclosed" ? `<div class="xs muted">“${esc(c.quote)}”</div>` : ""}` : ""}
    ${(G.delivered || []).length ? `<div class="xs">Guided vs actual: ${G.delivered.map((x) => `${x.year}: ${num(x.actual, 0)} vs ${num(x.guided, 0)} guided (${x.delivery >= 0 ? "+" : ""}${pct(x.delivery, 1)})`).join("; ")}</div>`
      : `<div class="xs muted">Guided vs actual: ${esc(G.note || "not enough history yet")}</div>`}</div>`;
}

async function loadCostCurve(key) {
  const box = $("#costCurveCard");
  if (!box || state.status.static || !["gold", "copper", "silver"].includes(key)) return;
  let r;
  try { r = await api("/api/costs"); } catch (e) { return; }
  const c = (r.curves || {})[key];
  if (!c || c.points.length < 2) return;
  box.hidden = false;
  box.innerHTML = `<div class="card-head"><div><h2>Cost curve: the ${esc(key)} miners in this app</h2>
    <p class="muted small">Each bar is a company's ${esc(c.basis)} from its latest filing, cheapest first, against spot and the 10-year inflation-adjusted average price. Companies below the dashed line still make money if ${esc(key)} reverts to its long-run level. This is our ${c.points.length}-company universe, not the global industry curve.</p></div>
    <span class="badge">from filing text</span></div>
    <div class="chart" id="costCurve" style="height:300px"></div>
    <div class="table-wrap" style="margin-top:8px"><table class="data"><thead><tr><th>Company</th><th>${esc(c.basis)}</th><th>Period</th><th>Quartile</th><th>Margin at spot</th><th>At 10y avg</th></tr></thead><tbody>
      ${c.points.map((p) => { const x = r.rows.find((y) => y.ticker === p.ticker) || {};
        return `<tr><td><a href="#/company/${p.ticker}">${p.ticker}</a></td><td>${costPx(p.cost, c.unit)}</td><td class="xs">${esc(p.period || "")}</td>
          <td>${p.quartile ? "Q" + p.quartile : "—"}</td><td>${pct(x.margin_of_safety)}</td><td class="${(x.margin_at_long_run ?? 0) < 0 ? "neg" : ""}">${pct(x.margin_at_long_run)}</td></tr>`; }).join("")}
    </tbody></table></div>
    ${c.excluded.length ? `<p class="xs muted" style="margin:8px 0 0">Not on the curve: ${c.excluded.map((x) => `${x.ticker} (${esc(x.reason)})`).join("; ")}</p>` : ""}
    <p class="xs muted" style="margin:4px 0 0">${key === "copper" ? "Copper uses C1 / net cash cost, which excludes sustaining capex: margins are upper bounds. " : ""}${esc(r.note || "")}</p>`;
  drawCostCurve($("#costCurve"), c, null);
}

/* ---------------- smelter heat from satellites ---------------- */
async function loadSmelters() {
  const box = $("#smelterCard");
  if (!box) return;
  let S;
  try { S = await api("/api/supply/smelters"); } catch (e) {
    box.innerHTML = `<div class="muted small">The smelter satellite index isn't built on this server yet (it builds with the daily refresh).</div>`; return;
  }
  const M = S.months, W = S.world;
  const lastI = W.map((v, i) => (v === null ? -1 : i)).filter((i) => i >= 0).pop();
  const yearAgo = lastI >= 12 ? W[lastI - 12] : null;
  const checks = S.checks || [], passed = checks.filter((c) => c.passed === true).length, tested = checks.filter((c) => c.passed !== null).length;
  const T = S.icsg_test || {}, P = S.price_test || {};
  const badge = (st) => ({ possible_stop: `<span class="badge bad">possible stop</span>`, low: `<span class="badge watch">running low</span>`,
    running: `<span class="badge good">running</span>`, unmeasurable: `<span class="badge">too faint</span>` }[st.status] || `<span class="badge">—</span>`);
  const pctTxt = (v) => (v === null || v === undefined ? "—" : `${num(v, 0)}%`);
  const recent = (st) => { const v = st.pct_3m.filter((x) => x !== null); return v.length ? v[v.length - 1] : null; };
  box.innerHTML = `
    <div class="card-head"><div><h2>Smelter heat from satellites <span class="badge">pilot</span></h2>
      <p class="muted small">Free Sentinel-2 images (European Space Agency) of ${S.sites.length} big copper smelters (${S.sites.filter((x) => x.measurable).length} bright enough to count in the index). Furnaces and molten slag are hot enough to light up the short-wave infrared bands; we count those "hot pixels" in each clear image, month by month.
</p>
      <p class="xs muted">100% = the smelter's own normal level (its busier months since 2019). It's a heat proxy, not tonnes: clouds, 20 m pixels and one look every few days make single months noisy, so lines are 3-month averages.</p></div></div>
    <div class="grid grid-4" style="margin-bottom:16px">
      ${stat("Activity index", pctTxt(W[lastI]), `capacity-weighted · ${M[lastI] || "—"}`)}
      ${stat("vs a year ago", yearAgo ? `${W[lastI] - yearAgo > 0 ? "+" : ""}${num(W[lastI] - yearAgo, 0)} pts` : "—", yearAgo ? `${pctTxt(yearAgo)} in ${M[lastI - 12]}` : "")}
      ${stat("Known events seen", `${passed} of ${tested}`, "closures & start-ups the index should catch")}
      ${stat("Possible stops", `${S.sites.filter((x) => x.status === "possible_stop").length}`, `plus ${S.sites.filter((x) => x.status === "low").length} running low · last 3 months`)}
    </div>
    <div class="callout small" style="margin-bottom:16px"><b>Does it move the copper price?</b> Not detectably.
      Change in the index vs copper's return over the same 3 months: ρ = ${P.same_3m?.rho ?? "—"} (p ${P.same_3m?.p ?? "—"});
      vs the <i>next</i> 3 months: ρ = ${P.next_3m?.rho ?? "—"} (p ${P.next_3m?.p ?? "—"}).
      Against ICSG's world refined-output growth: ρ = ${T.spearman ?? "—"} over ${T.n ?? 0} months.
      None of these is statistically different from zero: the sites tracked are roughly a quarter of world smelting and China is barely covered. Use it to see whether a specific plant is running, not to forecast the price.
      Smelters are <i>supply</i> of refined copper, not consumption: lower smelter activity means less refined metal, which on its own would tend to support the price.</div>
    <div class="grid grid-2">
      <div><h3>Activity, % of normal (3-month average)</h3><div class="chart" id="smeltChart" style="height:280px"></div></div>
      <div><h3>Does it see what really happened?</h3>
        <div class="table-wrap"><table class="data"><thead><tr><th>Smelter</th><th>Event</th><th>Hot pixels before → after</th><th></th></tr></thead><tbody>
        ${checks.map((c) => `<tr><td>${esc(c.smelter)}</td><td class="small">${esc(c.event)}</td>
          <td>${c.before_hot ?? "—"} → ${c.after_hot ?? "—"}</td>
          <td>${c.passed === true ? `<span class="badge good">seen</span>` : c.passed === false ? `<span class="badge bad">missed</span>` : `<span class="badge">info</span>`}</td></tr>`).join("")}
        </tbody></table></div>
        <p class="xs muted">Average hot pixels per clear image in the months before and after. "Seen" = activity fell by more than half (closures) or clearly appeared (start-ups).</p>
      </div>
    </div>
    <h3 style="margin-top:16px">By smelter <span class="xs muted">— tap a row to see the satellite picture</span></h3>
    <div class="table-wrap" style="max-height:380px;overflow:auto"><table class="data"><thead><tr><th>Smelter</th><th>Status</th><th>Owner</th><th>Country</th><th>Capacity</th><th>Latest (3m)</th><th>Trend</th></tr></thead><tbody>
      ${S.sites.slice().sort((a, b) => b.capacity_kt - a.capacity_kt).map((st, i) => `<tr class="site-row" data-site="${esc(st.name)}" style="cursor:pointer"><td>${esc(st.name)}${st.note ? `<div class="xs muted">${esc(st.note)}</div>` : ""}</td>
        <td>${badge(st)}<div class="xs muted">${esc(st.why || "")}${st.last_look ? ` Last clear image ${esc(st.last_look)}.` : ""}</div></td><td class="small">${esc(st.owner)}</td><td>${esc(st.country)}</td>
        <td>${num(st.capacity_kt, 0)} kt</td><td class="${st.measurable && (recent(st) ?? 100) < 50 ? "neg" : ""}">${st.measurable ? pctTxt(recent(st)) : `<span class="xs muted">too faint to measure</span>`}</td>
        <td><div class="spark" data-site="${esc(st.name)}" style="height:28px;width:140px"></div></td></tr>`).join("")}
    </tbody></table></div>
    <div id="siteViewer" style="margin-top:16px"></div>
    <p class="xs muted" style="margin-top:8px">How often: Sentinel-2 passes every ~5 days; the server re-reads the current month every day and keeps the 4 clearest images per month. "% of normal" compares each month with the same calendar month in other years (heat counts are strongly seasonal).
      Status: <b>possible stop</b> = under 15% of normal for 3 months, <b>running low</b> = under 40%.
      Coverage: ${num(S.sites.reduce((a, x) => a + x.capacity_kt, 0) / 1000, 1)} Mt/yr of nominal capacity tracked, ${num(S.sites.filter((x) => x.measurable).reduce((a, x) => a + x.capacity_kt, 0) / 1000, 1)} Mt in the index, out of roughly 23 Mt of world primary smelter output (about a quarter); China, ~half the world, is only represented by Guixi.</p>
    <p class="xs muted" style="margin-top:8px">Imagery: Copernicus Sentinel-2 L2A via Microsoft Planetary Computer. Capacities are approximate. Chinese smelters (about half the world's output) aren't covered yet beyond Guixi.</p>`;
  const countries = Object.keys(S.countries).slice(0, 4);
  baseChart($("#smeltChart"), {
    tooltip: { valueFormatter: (v) => (v === null || v === undefined ? "—" : num(v, 0) + "%") },
    xAxis: { type: "category", data: M }, yAxis: { type: "value", axisLabel: { formatter: "{value}%" } },
    series: [
      { name: "All smelters", type: "line", data: W, showSymbol: false, color: css("--text-primary"), lineStyle: { width: 2.5 } },
      ...countries.map((c, i) => ({ name: c, type: "line", data: S.countries[c], showSymbol: false, color: series(i + 1), lineStyle: { width: 1.5 } })),
    ],
  });
  const byName = Object.fromEntries(S.sites.map((st) => [st.name, st]));
  document.querySelectorAll("#smelterCard .spark").forEach((el) => {
    const st = byName[el.dataset.site];
    if (!st || !window.echarts) return;
    echarts.init(el).setOption({ animation: false, grid: { left: 0, right: 0, top: 2, bottom: 2 },
      xAxis: { type: "category", show: false, data: M }, yAxis: { type: "value", show: false, min: 0, max: 200 },
      series: [{ type: "line", data: st.pct_3m, showSymbol: false, connectNulls: true, color: series(1), lineStyle: { width: 1.5 }, silent: true }] });
  });
  const viewer = $("#siteViewer");
  const show = (name, month) => {
    const url = (m) => `/api/supply/smelters/image?name=${encodeURIComponent(name)}${m ? `&month=${m}` : ""}`;
    viewer.innerHTML = `<div class="card-head"><div><h3>${esc(name)} from space</h3>
      <p class="xs muted">Left: natural colour. Right: short-wave infrared, where furnaces, molten slag and fresh anodes glow. Red = hot pixels; yellow box = the area counted. Pictures take a few seconds the first time.</p></div>
      <div class="row" style="gap:8px;align-items:center"><label class="xs muted">Compare month <input type="month" id="siteMonth" min="2019-01" max="${M[M.length - 1]}" value="${month || ""}"></label>
      <button class="btn" id="siteClose" type="button">×</button></div></div>
      <div class="grid grid-2"><figure style="margin:0"><img src="${url(null)}" alt="Latest clear satellite image of ${esc(name)}" style="width:100%;border-radius:8px" loading="lazy"><figcaption class="xs muted">Latest clear image</figcaption></figure>
      <figure style="margin:0" id="siteCmp">${month ? `<img src="${url(month)}" alt="${esc(name)} in ${month}" style="width:100%;border-radius:8px"><figcaption class="xs muted">Clearest image in ${month}</figcaption>` : `<div class="muted small" style="padding:24px">Pick a month to compare (e.g. before a closure).</div>`}</figure></div>`;
    $("#siteMonth").onchange = (e) => show(name, e.target.value);
    $("#siteClose").onclick = () => { viewer.innerHTML = ""; };
    viewer.querySelectorAll("img").forEach((im) => { im.onerror = () => { im.replaceWith(Object.assign(document.createElement("div"), { className: "muted small", style: "padding:24px", textContent: "No clear image for that period (or imagery service busy)." })); }; });
    viewer.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };
  const ev = { Ventanas: "2022-03", Hayden: "2019-03", "Kennecott (Garfield)": "2022-06", "Manyar (Gresik)": "2023-06" };
  document.querySelectorAll("#smelterCard .site-row").forEach((tr) => { tr.onclick = () => show(tr.dataset.site, ev[tr.dataset.site]); });
}

/** Show the current scenario's 12-month price as a point on the forecast chart. */
function markScenario(price, dp) {
  const c = state.fcChart;
  if (!c || c.isDisposed?.()) return;
  const opt = c.getOption(), x = opt.xAxis[0].data, last = x[x.length - 1];
  const others = opt.series.filter((s) => s.name !== "Your scenario");
  c.setOption({ series: [...others, { name: "Your scenario", type: "scatter", symbolSize: 14, color: css("--accent"),
    data: x.map((m) => (m === last ? +price.toFixed(dp > 0 ? 4 : 0) : null)), z: 10 }] }, { replaceMerge: ["series"] });
}

async function loadTrust(d, dp) {
  const box = $("#trustCard");
  if (!box) return;
  const [bt, sb] = await Promise.all([
    api("/api/ai-backtest").catch(() => null),
    state.status.static ? Promise.resolve(null) : api(`/api/commodity/${d.key}/scoreboard`).catch(() => null),
  ]);
  const B = bt && bt.commodities && bt.commodities[d.key];
  const row = (name, s) => s && s.n ? `<tr><td>${name}</td><td>${s.n}</td><td>${pct(s.mape, 1)}</td><td>${s.direction_hit_rate === null || s.direction_hit_rate === undefined ? "—" : pct(s.direction_hit_rate)}</td></tr>` : "";
  const scoredModels = sb && Object.keys(sb.scores || {}).length;
  box.innerHTML = `
    <div class="card-head"><div><h2>How much to trust each forecast</h2>
      <p class="muted small">The chart's models, the driver model and the AI's news reading can disagree. These two checks show which has actually been right.</p></div></div>
    <div class="grid grid-2">
      <div><h3>1. Replaying the past with the news of the day</h3>
        ${B ? `<p class="small muted" style="margin:4px 0 8px">Every quarter-end since ${B.rows[0]?.as_of.slice(0, 4)}: the AI read the headlines from the 30 days before, set the scenario, and we compared its 12-month price with what happened. Same dates for every row.</p>
          <div class="table-wrap"><table class="data"><thead><tr><th>Forecast</th><th>Dates</th><th>Avg miss</th><th>Direction right</th></tr></thead><tbody>
            ${row("AI pick (news)", B.score.ai_pick)}${row("Driver model", B.score.driver_model)}${row("No change", B.score.no_change)}
          </tbody></table></div>
          <div class="chart" id="aiBtChart" style="height:240px"></div>
          <p class="xs muted">${(bt.caveats || []).map(esc).join(" ")}</p>`
          : `<p class="small muted">The replay hasn't run yet on this server (it runs with the weekly backtest).</p>`}
      </div>
      <div><h3>2. Forward scoreboard (no hindsight possible)</h3>
        ${sb && sb.entries ? `<p class="small muted" style="margin:4px 0 8px">Each day's predictions are saved and checked when the real price arrives. Logging since ${sb.since} (${sb.entries} day${sb.entries > 1 ? "s" : ""}).</p>
          ${scoredModels ? `<div class="table-wrap"><table class="data"><thead><tr><th>Forecast</th><th>Horizon</th><th>Checked</th><th>Avg miss</th><th>Direction</th></tr></thead><tbody>
            ${Object.entries(sb.scores).flatMap(([m, by]) => Object.entries(by).map(([h, s]) => `<tr><td>${esc(sb.labels[m] || m)}</td><td>${h}m</td><td>${s.n}</td><td>${pct(s.mape, 1)}</td><td>${s.direction_hit_rate === null ? "—" : pct(s.direction_hit_rate)}</td></tr>`)).join("")}
            </tbody></table></div>`
          : `<div class="callout small">First scores appear in ${sb.next_check} (3-month check), then 6 and 12 months. Today's logged predictions:</div>
            <div class="table-wrap"><table class="data"><thead><tr><th>Forecast</th><th>3m</th><th>6m</th><th>12m</th></tr></thead><tbody>
            ${Object.entries(sb.latest.predictions).map(([m, p]) => `<tr><td>${esc(sb.labels[m] || m)}</td><td>${num(p[3], dp)}</td><td>${num(p[6], dp)}</td><td>${num(p[12], dp)}</td></tr>`).join("")}
            </tbody></table></div>`}`
          : `<p class="small muted">${state.status.static ? "Available on the live server." : "Logging starts with the next data refresh."}</p>`}
      </div>
    </div>`;
  if (B && $("#aiBtChart")) {
    const xs = B.rows.map((r) => r.as_of.slice(0, 7));
    const ch = (k) => B.rows.map((r) => (r[k] ? +((r[k] / r.spot - 1) * 100).toFixed(1) : null));
    baseChart($("#aiBtChart"), {
      tooltip: { valueFormatter: (v) => (v === null || v === undefined ? "—" : (v > 0 ? "+" : "") + v + "%") },
      xAxis: { type: "category", data: xs }, yAxis: { type: "value", axisLabel: { formatter: "{value}%" } },
      series: [
        { name: "Actual next 12m", type: "bar", data: ch("actual_price"), color: css("--axis"), barMaxWidth: 10 },
        { name: "AI pick", type: "line", data: ch("ai_price"), color: series(2), lineStyle: { width: 2 }, symbolSize: 6 },
        { name: "Driver model", type: "line", data: ch("driver_model_price"), color: series(7), lineStyle: { width: 1.5, type: "dotted" }, symbolSize: 4 },
      ],
    });
  }
}

function aiPanel(r, D, d, dp) {
  const H = Object.fromEntries(r.headlines.map((h) => [h.id, h]));
  const cites = (ids) => ids.length ? `<div class="cites">${ids.slice(0, 4).map((i) => H[i]
    ? `<a href="${esc(H[i].link)}" target="_blank" rel="noopener">${esc(H[i].source)} · ${H[i].date}: ${esc(H[i].title)}</a>` : "").join("")}</div>` : "";
  const fmt = (k, v) => {
    const x = D.drivers.find((y) => y.driver === k);
    if (k === "other" || (x && x.change_kind === "pct")) return `${v > 0 ? "+" : ""}${Math.round(v * 100)}%`;
    return `${v > 0 ? "+" : ""}${v}${k === "vix" ? " pts" : " pp"}`;
  };
  const label = Object.fromEntries(D.drivers.map((x) => [x.driver, x.label]));
  const rows = [...Object.entries(r.drivers), ["other", r.other]];
  const fc = r.published_forecasts;
  const avg = fc.length ? fc.reduce((a, x) => a + x.price, 0) / fc.length : null;
  return `<div class="ai-result">
    <div class="row" style="justify-content:space-between"><span class="small"><b>AI scenario: ${num(r.price, dp)}</b> (${pct(r.change, 1)} vs spot) ·
      confidence <b>${esc(r.confidence)}</b></span>
      <span class="xs muted">${new Date(r.generated).toLocaleString()} · ${r.headlines.length} headlines · <a href="#" data-refresh onclick="return false">re-read latest news</a></span></div>
    <p class="small" style="margin:8px 0">${esc(r.summary)}</p>
    <div class="stack small">${rows.map(([k, v]) => `<div class="ai-row"><div class="row" style="justify-content:space-between">
      <span>${esc(k === "other" ? "Other factors" : label[k] || k)}</span><span class="badge ${v.change === 0 ? "" : "accent"}">${fmt(k, v.change)}</span></div>
      <div class="xs muted">${esc(v.reason)}</div>${cites(v.headline_ids)}</div>`).join("")}</div>
    ${fc.length ? `<h3 style="margin-top:12px">Published forecasts found in the news</h3>
      <div class="table-wrap"><table class="data"><thead><tr><th>Source</th><th>Price</th><th>Horizon</th><th style="text-align:left">Headline</th></tr></thead><tbody>
      ${fc.map((x) => `<tr><td>${esc(x.source)}</td><td>${num(x.price, dp)}</td><td>${esc(x.horizon)}</td>
        <td style="text-align:left;white-space:normal;min-width:220px"><a class="xs" href="${esc(H[x.headline_id].link)}" target="_blank" rel="noopener">${esc(H[x.headline_id].title)}</a></td></tr>`).join("")}
      </tbody></table></div>
      <p class="xs muted">Average of these: ${num(avg, dp)} (${pct(avg / r.spot - 1, 0)} vs spot). Forecasts use different horizons; treat as a range, not a consensus.</p>` : ""}
    <p class="xs muted" style="margin-top:8px">The AI only judges direction and size from the headlines; each slider without a cited headline is forced to zero. The sliders above now hold its picks, so you can adjust them.</p>
  </div>`;
}

/* ---------------- time travel ---------------- */
/** Months between the latest month and January 2019 (how far back time travel goes). */
function ttMaxBack() {
  const now = new Date();
  return (now.getFullYear() - 2019) * 12 + now.getMonth();
}

function ttAiBlock(t) {
  const a = t.models.ai_pick;
  if (a) return `<div class="callout" style="margin-top:10px"><b>What the news said in ${t.as_of}</b> (AI, confidence ${esc(a.confidence || "—")}, ${a.n_headlines} headlines):
    ${esc(a.summary || "")}
    ${(a.headlines || []).length ? `<div class="cites" style="margin-top:6px">${a.headlines.slice(0, 4).map((h) => `<span>${esc(h.source)} · ${h.date}: ${esc(h.title)}</span>`).join("")}</div>` : ""}
    <div class="xs muted" style="margin-top:6px">The AI may partly remember what happened after this date; the forward scoreboard is the test without hindsight.</div></div>`;
  if (t.ai_available && !state.status.static)
    return `<div style="margin-top:10px"><button class="btn" id="ttAiBtn">✨ What did the news say in ${t.as_of}? (AI)</button></div>`;
  return "";
}

let ttTimer = null, ttChart = null;
function setupTimeTravel(key, dp) {
  const slider = $("#ttSlider");
  const go = (m) => {
    slider.value = m;
    $("#ttPresets").querySelectorAll("button").forEach((b) => b.classList.toggle("on", +b.dataset.m === +m));
    clearTimeout(ttTimer);
    ttTimer = setTimeout(() => drawTimeTravel(key, +m, dp), 200);
  };
  slider.oninput = (e) => go(e.target.value);
  $("#ttPresets").querySelectorAll("button").forEach((b) => b.onclick = () => go(b.dataset.m));
  go(6);
}

async function drawTimeTravel(key, monthsBack, dp) {
  $("#ttLabel").textContent = `${monthsBack} months back…`;
  const t = await api(`/api/commodity/${key}/time-travel?months_back=${monthsBack}`);
  if (+$("#ttSlider").value !== monthsBack) return; // a newer request superseded this one
  $("#ttLabel").textContent = `as of ${t.as_of}`;
  const hist = t.history, n = hist.dates.length;
  const x = [...hist.dates, ...t.months];
  const pad = (arr) => [...Array(n - 1).fill(null), t.start_price, ...arr];
  const m = t.models;
  const lo = pad(m.arima.lo80), hi = pad(m.arima.hi80);
  if (ttChart) { ttChart.dispose(); state.charts = state.charts.filter((c) => c !== ttChart); }
  ttChart = baseChart($("#ttChart"), {
    tooltip: { valueFormatter: (v) => (v === null || v === undefined ? "—" : num(v, dp)) },
    xAxis: { type: "category", data: x, boundaryGap: false },
    yAxis: { type: "value", scale: true },
    series: [
      { name: "band-lo", type: "line", data: lo, stack: "band", symbol: "none", lineStyle: { opacity: 0 }, tooltip: { show: false } },
      { name: "band", type: "line", data: hi.map((h, i) => (h === null ? null : h - lo[i])), stack: "band", symbol: "none",
        lineStyle: { opacity: 0 }, areaStyle: { color: css("--band") }, tooltip: { show: false } },
      { name: "Known then", type: "line", data: [...hist.close, ...t.months.map(() => null)], showSymbol: false,
        color: css("--text-primary"), lineStyle: { width: 2 },
        markLine: { symbol: "none", silent: true, lineStyle: { type: "solid", color: css("--axis") },
          label: { formatter: "as of " + t.as_of, color: css("--text-secondary"), position: "insideStartTop" }, data: [{ xAxis: t.as_of }] } },
      { name: "What happened", type: "line", data: [...Array(n - 1).fill(null), t.start_price, ...t.actual],
        color: series(7), lineStyle: { width: 2, type: "dotted" }, symbolSize: 7 },
      { name: "ARIMA", type: "line", data: pad(m.arima.mean), showSymbol: false, color: series(1), lineStyle: { width: 2 } },
      { name: "Mean reversion", type: "line", data: pad(m.mean_reversion.mean), showSymbol: false, color: series(2), lineStyle: { width: 2 } },
      { name: "Random walk", type: "line", data: pad(m.random_walk.mean), showSymbol: false, color: css("--text-tertiary"), lineStyle: { width: 1.5, type: "dashed" } },
      ...(m.drivers ? [{ name: "Driver model", type: "line", data: pad(m.drivers.mean), showSymbol: false, color: series(3), lineStyle: { width: 2 } }] : []),
      ...(m.ai_pick ? [{ name: "AI pick (news then)", type: "line", data: pad(m.ai_pick.mean), showSymbol: false, color: series(2), lineStyle: { width: 2.5, type: "dashed" } }] : []),
    ],
    legend: { type: "scroll", data: ["Known then", "What happened", "ARIMA", "Mean reversion", "Random walk", ...(m.drivers ? ["Driver model"] : []), ...(m.ai_pick ? ["AI pick (news then)"] : [])] },
  });
  const realised = t.actual.length;
  const order = ["random_walk", "arima", "mean_reversion", ...(m.drivers ? ["drivers"] : []), ...(m.ai_pick ? ["ai_pick"] : [])];
  const dir = (s) => s.direction_correct === null ? "—" : s.direction_correct ? `<span class="badge good">▲ right</span>` : `<span class="badge bad">▼ wrong</span>`;
  $("#ttResults").innerHTML = `
    <div class="grid grid-2" style="margin-bottom:12px">
      ${stat("Price then", num(t.start_price, dp), t.as_of)}
      ${stat(`Price ${realised}m later`, num(t.actual.at(-1), dp), pct(t.actual.at(-1) / t.start_price - 1, 1) + " actual move")}
    </div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Model</th><th>Forecast at ${realised}m</th><th>Miss</th><th>Avg miss</th><th>Direction</th></tr></thead><tbody>
      ${order.map((k) => { const s = m[k].score; return `<tr><td>${term(k, m[k].label)}${t.best_model === k ? ` <span class="badge accent">lowest avg miss</span>` : ""}</td>
        <td>${num(m[k].mean[realised - 1], dp)}</td><td class="${s.error_at_last < 0 ? "neg" : ""}">${pct(s.error_at_last, 1)}</td>
        <td>${pct(s.mape, 1)}</td><td>${dir(s)}</td></tr>`; }).join("")}
    </tbody></table></div>
    <p class="small" style="margin:12px 0 4px">Actual price stayed inside the ARIMA 80% band in <b>${pct(t.arima_band_hit_rate)}</b> of months.</p>
    <ul class="list xs muted">${t.caveats.map((c) => `<li>${esc(c)}</li>`).join("")}
      <li>The latest month is month-to-date. One date can be lucky — slide around, and check the backtest table for the average.</li></ul>
    ${ttAiBlock(t)}`;
  const aiBtn = $("#ttAiBtn");
  if (aiBtn) aiBtn.onclick = async () => {
    aiBtn.disabled = true; aiBtn.textContent = "Reading the news from then… (~30s)";
    try {
      await api(`/api/commodity/${key}/time-travel/ai?months_back=${monthsBack}`, { method: "POST" });
      drawTimeTravel(key, monthsBack, dp);
    } catch (e) { aiBtn.textContent = e.message; }
  };
}

/* ======================================================================
   BACKTEST
   ====================================================================== */
async function renderBacktest() {
  const b = await api("/api/backtest");
  const S = b.summary, SC = b.summary_core || null, U = b.universe || null;
  const groups = ["new", "value_only", "quality_only", "legacy", "top5_new", ...["reliable_cheap", "reliable_cheap_mid", "strong_backbone", "cheap_today_only", "implied_cheap", "implied_dear"].filter((g) => S[g]), "universe"];
  const tbl = (h) => `<div class="table-wrap"><table class="data"><thead><tr><th>Rule</th><th>Months with picks</th><th>Avg picks</th>
      <th>Avg return</th><th>Median</th><th>vs all companies</th><th>90% range</th><th>p</th><th>Beat all</th><th title="Average return of the picks over the periods in which all companies together lost money">When all miners fell</th>${SC ? `<th>Screener only (${U ? U.n_core : 31})</th>` : ""}</tr></thead><tbody>
    ${groups.map((g) => { const x = S[g].horizons[h], st = x.stats || {}, sgn = (v) => (v > 0 ? "+" : "") + pct(v, 1);
      const c = SC && SC[g] && SC[g].horizons[h];
      return `<tr${g === "new" ? ' class="selected"' : ""}><td style="white-space:normal;min-width:220px">${esc(S[g].label)}</td>
      <td>${x.months_with_picks}</td><td>${num(x.avg_picks, 1)}</td><td>${pct(x.avg_return, 1)}</td><td>${pct(x.median_return, 1)}</td>
      <td class="${x.avg_excess_vs_universe < 0 ? "neg" : ""}">${g === "universe" ? "—" : sgn(x.avg_excess_vs_universe)}</td>
      <td style="white-space:nowrap">${g === "universe" || st.lo90 == null ? "—" : `${sgn(st.lo90)} to ${sgn(st.hi90)}`}</td>
      <td title="${st.p_range ? `p over the ${h} possible start months: ${st.p_range[0]}–${st.p_range[1]}; ~${st.nonoverlap_n} independent periods` : ""}">${g === "universe" || st.p == null ? "—" : (st.p < 0.05 ? `<b>${num(st.p, 2)}</b>` : num(st.p, 2))}</td>
      <td>${g === "universe" ? "—" : pct(x.beat_universe_rate)}</td>
      <td style="white-space:nowrap" class="${x.down_market && g !== "universe" && x.down_market.picks < x.down_market.all ? "neg" : ""}">${x.down_market ? `<span>${pct(x.down_market.picks, 1)}</span> <span class="muted xs">vs ${pct(x.down_market.all, 1)} (${x.down_market.n})</span>` : "—"}</td>${SC ? `<td>${g === "universe" || !c || c.avg_excess_vs_universe == null ? "—" : `${sgn(c.avg_excess_vs_universe)}${c.stats && c.stats.p != null ? ` <span class="muted">(p ${num(c.stats.p, 2)})</span>` : ""}`}</td>` : ""}</tr>`; }).join("")}
    </tbody></table></div>
    <p class="xs muted" style="margin:8px 0 0">${esc(b.stats_note || "")}${SC ? ` Screener only: the same test scored within the ${U ? U.n_core : 31} screener companies only, as the live screener ranks them.` : ""}</p>`;
  const last = b.months.at(-1) || { new_picks: [] };
  app.innerHTML = `
    <section><h1>${term("backtest", "Strategy backtest")}</h1>
      <p class="muted">Every month from ${b.start} to ${b.end}, the screener was rebuilt using only the filings, prices and commodity data available at that date. Then we measured what each rule's picks returned over the next 6 and 12 months (equal dollars in each pick, dividends included).</p>
      ${U ? `<p class="muted small">Sample: ${U.n_total} miners — the ${U.n_core} in the screener plus ${U.backtest_only.length} other listed miners with SEC filings used only here (${esc(U.backtest_only.join(", "))}). ${esc(U.not_available || "")}</p>` : ""}</section>
    <section class="callout accent"><b>What it says:</b> no screener rule shows a reliable edge in picking stocks — every
      90% range includes zero, and Value's small edge in the 31 screener companies disappears in the wider sample.
      The one consistent pattern: miners whose share price <b>needs the metal to rise ≥20%</b> (implied price) trailed their
      peers by about 20–25% over 12 months in both samples (2022–2026 only, ~4 independent years). The sell rules did no
      better than random selling at the same rate (see the luck check below); they mainly reduce drawdowns.
      <b>Reliable &amp; cheap</b> (strong backbone, cheap at 10-year-average metal prices) roughly matched owning every miner on average,
      but lost about a third less in the periods when miners fell — it buys resilience, not extra return. Stocks cheap only at
      today's prices did better in the 2017–2026 metals boom and worse in the downturns.
      Timing matters most: after the 2020 crash almost every miner doubled within a year. In ${b.end} the opportunity rule flagged
      ${last.new_picks.length ? esc(last.new_picks.join(", ")) : "nothing"}.</section>
    <section class="card"><div class="card-head"><h2>12 months after each month-end</h2></div>${tbl("12")}</section>
    <section class="card"><div class="card-head"><h2>6 months after each month-end</h2></div>${tbl("6")}</section>
    ${b.implied_test && b.implied_test.horizons ? impliedTestCard(b.implied_test) : ""}
    <section class="grid grid-2">
      <div class="card"><div class="card-head"><div><h2>Companies flagged each month</h2><p class="muted small">Opportunity rule (Quality ≥ 60 and Value ≥ 60).</p></div></div><div class="chart" id="btPicks"></div></div>
      <div class="card"><div class="card-head"><div><h2>What all companies returned next</h2><p class="muted small">Equal-weight return over the following 12 months.</p></div></div><div class="chart" id="btUni"></div></div>
    </section>
    ${b.exit_rules ? `<section class="card"><div class="card-head"><div><h2>When to sell</h2>
      <p class="muted small">$1,000 from ${b.exit_rules.start} to ${b.exit_rules.end}: buy every company the opportunity rule flags (equal amounts),
      sell by each rule, put the cash into new flags; cash earns nothing while nothing qualifies.</p></div></div>
      <div class="grid grid-2"><div class="table-wrap"><table class="data"><thead><tr><th>Sell rule</th><th>$1,000 became</th><th>Worst drop</th><th>Sells</th><th>Months in cash</th></tr></thead><tbody>
        ${Object.entries(b.exit_rules.rules).sort((x, y) => y[1].final - x[1].final).map(([k, r]) => `<tr${k === "all_companies" ? ' class="selected"' : ""}>
          <td style="white-space:normal;min-width:200px">${esc(r.label)}</td><td>${money(r.final)}</td><td>${pct(r.worst_drawdown)}</td><td>${r.sells}</td><td>${r.cash_months}</td></tr>`).join("")}
      </tbody></table></div><div class="chart" id="btExits"></div></div>
      ${b.exit_rules.random_test ? `<p class="small" style="margin:10px 0 0"><b>Luck check:</b> ${esc(b.exit_rules.random_test.note)}</p>
      <p class="xs muted" style="margin:4px 0 0">Per rule, share of ${b.exit_rules.random_test.n_random} random rules (same sell rate) that did at least as well:
        ${Object.entries(b.exit_rules.random_test.rules).map(([k, r]) => `${esc(k)} ${pct(r.p_vs_random)}`).join(" · ")}. Under ~5% would suggest the rule's timing adds something; it is not a guarantee.</p>` : ""}
      ${b.exit_rules_core ? `<p class="xs muted" style="margin:4px 0 0">Screener only (${U ? U.n_core : 31} companies): ${Object.entries(b.exit_rules_core.rules).sort((x, y) => y[1].final - x[1].final).map(([k, r]) => `${esc(k)} ${money(r.final)}`).join(" · ")}.</p>` : ""}</section>` : ""}
    <section class="card"><div class="card-head"><h2>Read this before trusting it</h2></div>
      <ul class="list small">${b.caveats.map((c) => `<li>${esc(c)}</li>`).join("")}
      <li>The rule thresholds were set before running this test and were not tuned to its results.</li></ul></section>`;
  const months = b.months.map((m) => m.month);
  baseChart($("#btPicks"), {
    legend: false, xAxis: { type: "category", data: months }, yAxis: { type: "value", minInterval: 1 },
    tooltip: { formatter: (p) => `${p[0].axisValue}: ${p[0].value} flagged<br>${esc((b.months[p[0].dataIndex].new_picks || []).join(", "))}` },
    series: [{ type: "bar", name: "Flagged", data: b.months.map((m) => m.new_picks.length), color: series(2), barMaxWidth: 10, itemStyle: { borderRadius: [3, 3, 0, 0] } }],
  });
  if (b.exit_rules && $("#btExits")) {
    const show = ["flag_lost", "value_40", "hold", "all_companies"];
    const R = b.exit_rules.rules, xs = R.hold.path.map((p) => p.month);
    baseChart($("#btExits"), {
      tooltip: { valueFormatter: (v) => money(v) },
      xAxis: { type: "category", data: xs }, yAxis: { type: "value", axisLabel: { formatter: (v) => "$" + (v / 1000).toFixed(0) + "k" } },
      series: show.map((k, i) => ({ name: R[k].label.replace(" (benchmark)", ""), type: "line", showSymbol: false,
        data: R[k].path.map((p) => p.value), color: k === "all_companies" ? css("--text-tertiary") : series(i + 1),
        lineStyle: { width: 2, type: k === "all_companies" ? "dashed" : "solid" } })),
      legend: { type: "scroll" },
    });
  }
  const uni = Object.fromEntries(S.universe.horizons["12"].series.map((x) => [x.month, +(x.ret * 100).toFixed(1)]));
  baseChart($("#btUni"), {
    legend: false, xAxis: { type: "category", data: months }, yAxis: { type: "value", axisLabel: { formatter: "{value}%" } },
    tooltip: { valueFormatter: (v) => (v === null || v === undefined ? "—" : v + "%") },
    series: [{ type: "bar", name: "Next 12 months", data: months.map((m) => uni[m] ?? null), barMaxWidth: 10,
      itemStyle: { color: (p) => (p.value < 0 ? css("--critical") : series(1)) } }],
  });
}

/* ======================================================================
   HOLDINGS
   ====================================================================== */
const STATUS = {
  sell: { cls: "bad", icon: "▼", label: "Sell signal" },
  review: { cls: "watch", icon: "●", label: "Review" },
  hold: { cls: "good", icon: "▲", label: "Hold" },
};

async function renderHoldings() {
  if (state.status.static) {
    app.innerHTML = `<div class="card empty">Holdings need the live server. Open the app on Render to track your positions.</div>`;
    return;
  }
  const [h, scr] = await Promise.all([api("/api/holdings"), state.screener ? state.screener : api("/api/screener")]);
  state.screener = scr;
  const items = h.holdings;
  const tot = items.reduce((a, x) => ({ cost: a.cost + x.cost, value: a.value + (x.market_value ?? x.cost) }), { cost: 0, value: 0 });
  const today = new Date().toISOString().slice(0, 10);
  app.innerHTML = `
    <section class="row" style="justify-content:space-between"><div><h1>My holdings</h1>
      <div class="muted small">Each position is checked against the sell rules every time this page loads; prices are at most an hour old.</div></div></section>
    ${items.length ? `<section class="grid grid-4">
      ${stat("Positions", items.length, `${items.filter((x) => x.status === "sell").length} sell · ${items.filter((x) => x.status === "review").length} review`)}
      ${stat("Cost", dollars(tot.cost), "")}
      ${stat("Value now", dollars(tot.value), "")}
      ${stat("Gain", `<span class="${tot.value < tot.cost ? "neg" : ""}">${dollars(tot.value - tot.cost)}</span>`, pct(tot.value / tot.cost - 1, 1))}
    </section>` : ""}
    <section class="stack" id="holdList">${items.length ? items.map(holdingCard).join("") : `<div class="card empty">No positions yet. Add one below.</div>`}</section>
    <section class="card"><div class="card-head"><h2>Add a position</h2></div>
      <form class="hold-form" id="holdForm">
        <label>Company<select id="hTicker" required>${scr.rows.slice().sort((a, b) => a.ticker.localeCompare(b.ticker))
          .map((r) => `<option value="${r.ticker}">${r.ticker} · ${esc(r.name)}</option>`).join("")}</select></label>
        <label>Bought on<input type="date" id="hDate" required max="${today}" value="${today}"></label>
        <label>Price per share (USD)<input type="number" id="hPrice" required min="0" step="any" inputmode="decimal"></label>
        <label>Shares<input type="number" id="hShares" required min="0" step="any" inputmode="decimal"></label>
        <label class="wide">Note (optional)<input type="text" id="hNote" maxlength="200" placeholder="Why you bought it"></label>
        <button class="btn primary" id="hAdd">Add position</button>
      </form>
      <div class="xs muted" id="hMsg" style="margin-top:8px"></div>
    </section>
    <section class="card"><div class="card-head"><div><h2>The rules</h2>
      <p class="muted small">Sell rules come from the <a href="#/backtest">backtest</a>; review items need your judgement.</p></div></div>
      <div class="grid grid-3 small">
        <div><span class="badge bad">▼ Sell signal</span><ul class="list">${h.rules.sell.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
        <div><span class="badge watch">● Review</span><ul class="list">${h.rules.review.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
        <div><span class="badge">Warning</span><ul class="list">${h.rules.warning.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      </div></section>`;
  // Prefill price with today's price when a company is chosen.
  const fill = () => { const r = scr.rows.find((x) => x.ticker === $("#hTicker").value); if (r && !$("#hPrice").value) $("#hPrice").placeholder = r.price ? r.price.toFixed(2) : ""; };
  $("#hTicker").onchange = () => { $("#hPrice").value = ""; fill(); };
  fill();
  $("#holdForm").onsubmit = async (e) => {
    e.preventDefault();
    $("#hAdd").disabled = true;
    try {
      await api("/api/holdings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
        ticker: $("#hTicker").value, buy_date: $("#hDate").value, price: +($("#hPrice").value || $("#hPrice").placeholder),
        shares: +$("#hShares").value, note: $("#hNote").value }) });
      route();
    } catch (err) { $("#hMsg").textContent = err.message; $("#hAdd").disabled = false; }
  };
  app.querySelectorAll("[data-del]").forEach((b) => b.onclick = async () => {
    if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "Tap again to remove"; return; }
    await api(`/api/holdings/${b.dataset.del}`, { method: "DELETE" });
    route();
  });
}

/** Exact dollars for portfolio-sized amounts ($1,943), compact only in the millions. */
function dollars(v) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  if (Math.abs(v) >= 1e6) return money(v);
  return `${v < 0 ? "−" : ""}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

function holdingCard(x) {
  const s = STATUS[x.status];
  const reasons = [
    ...x.sell.map((r) => `<li><span class="badge bad">▼ Sell</span> ${esc(r.text)}</li>`),
    ...x.review.map((r) => `<li><span class="badge watch">● Review</span> ${esc(r.text)}${(r.evidence || []).map((q) => `<div class="quote xs">“${esc(q)}”</div>`).join("")}</li>`),
    ...x.warnings.map((r) => `<li><span class="badge">Warning</span> ${esc(r.text)}</li>`),
  ];
  return `<div class="card">
    <div class="card-head">
      <div><h2><a href="#/company/${x.ticker}" style="color:inherit">${esc(x.ticker)}</a> <span class="muted" style="font-weight:500">${esc(x.name)}</span></h2>
        <p class="muted small">${num(x.shares, x.shares % 1 ? 2 : 0)} shares bought ${x.buy_date} at $${num(x.price)}${x.note ? ` · ${esc(x.note)}` : ""}</p></div>
      <span class="badge ${s.cls}" style="font-size:var(--text-sm)">${s.icon} ${s.label}</span></div>
    <div class="row small" style="gap:var(--s-5)">
      <span>Now <b class="num">$${num(x.current_price)}</b></span>
      <span>Value <b class="num">${dollars(x.market_value)}</b></span>
      <span>Gain <b class="num ${x.gain < 0 ? "neg" : ""}">${dollars(x.gain)} (${pct(x.gain_pct, 1)})</b></span>
      <span>${term("quality", "Quality")} ${scorePill(x.quality)} ${term("value", "Value")} ${scorePill(x.value)}</span>
    </div>
    ${reasons.length ? `<ul class="list small" style="margin-top:12px;list-style:none;padding-left:0">${reasons.join("")}</ul>` : `<p class="small muted" style="margin:12px 0 0">No sell or review signals.</p>`}
    <div style="margin-top:12px"><button class="btn" data-del="${x.id}">Remove</button></div>
  </div>`;
}

/* ======================================================================
   LEARN
   ====================================================================== */
function renderLearn() {
  const g = state.glossary;
  const groups = [
    ["Financial statements", ["revenue", "cost_of_sales", "gross_profit", "operating_income", "ebit", "ebitda", "dna", "net_income", "operating_cash_flow", "capex", "free_cash_flow", "cash", "total_debt", "net_debt", "equity"]],
    ["Ratios & valuation", ["gross_margin", "ebitda_margin", "fcf_margin", "roe", "current_ratio", "net_debt_to_ebitda", "pe", "ev_to_ebitda", "fcf_yield", "price_to_book", "drawdown_52w", "score"]],
    ["Commodity forecasting", ["random_walk", "arima", "mean_reversion", "futures", "time_travel", "incentive_price", "cost_floor", "mape", "hit_rate", "sensitivity", "next_period"]],
  ];
  app.innerHTML = `<section><h1>Learn</h1><p class="muted">Every term used in the app, with why it matters for mining companies.</p></section>
    ${groups.map(([title, keys]) => `<section class="card"><div class="card-head"><h2>${title}</h2></div>
      <div class="grid grid-2">${keys.filter((k) => g[k]).map((k) => `<div><b>${esc(g[k].term)}</b><div class="small">${esc(g[k].definition)}</div>${g[k].why ? `<div class="xs muted" style="margin-top:4px">${esc(g[k].why)}</div>` : ""}</div>`).join("")}</div></section>`).join("")}`;
}

/* ---------------- boot ---------------- */
(async () => {
  [state.glossary, state.status] = await Promise.all([api("/api/glossary"), api("/api/status")]);
  route();
})();
