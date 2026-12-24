/* IntraCrypto page: live dashboard (paper or Delta testnet), backtest, settings. */
import { $, api, esc } from "./kit.js";
import { bfMorph } from "./morph.js";

const KEY = "intracrypto.prefs";
const P = Object.assign({ tab: "live", both: false, underlying: "BTC", btEntry: {}, btExit: {}, lockOn: false, lockPct: 1, tLockOn: false, tLockPct: 20, slOn: false, slPct: 1, minutes: 0, start: "", end: "", s: {} }, (() => { try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) { return {}; } })());
if (!P.all) { P.all = { BTC: P.s || {} }; P.s = P.all[P.underlying] || {}; }      // older saved settings belonged to BTC
if (typeof P.btEntry === "string") P.btEntry = P.btEntry ? { BTC: P.btEntry } : {};
if (typeof P.btExit === "string") P.btExit = P.btExit ? { BTC: P.btExit } : {};
Object.values(P.all).concat(P.s).forEach((o) => { if (o.rec_target_pct > 0 && o.rec_target_pct < 100) o.rec_target_pct = 100; });
const save = () => { P.all[P.underlying] = P.s; try { localStorage.setItem(KEY, JSON.stringify(P)); } catch (e) { /* not persisted */ } };
let CFG = null, built = false, visible = false, timer = null, btTimer = null, lastLive = "", paperDoc = null, bt = null, cycleDay = "";

const num = (v, d = 2) => (v == null || isNaN(v) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
const pct = (v) => (v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%");
const rs = (v) => (v == null || isNaN(v) ? "—" : (v < 0 ? "-" : "") + "₹" + Math.abs(Math.round(v)).toLocaleString("en-IN"));
const cl = (v) => (v > 0 ? "cm-up" : v < 0 ? "cm-dn" : "");
const hm = (s) => String(s || "").replace("T", " ").slice(11, 19);
function shell() {
  $("dsPanel").innerHTML = `<div class="cm-wrap">
    <div class="cm-note"><b>Paper trading, except when testnet orders are switched on in the Settings tab.</b> Paper runs read Delta Exchange India's public BTC, ETH and XAUT option prices (no login) and simulate the fills. No real-money order is ever sent. Backtest premiums are rebuilt from the coin's price and its trailing 24-hour volatility, so backtest results are indicative.</div>
    <div class="cm-tabs" role="tablist">${[["live", "Live paper"], ["bt", "Backtest"], ["set", "Settings"]].map(([k, l]) => `<button role="tab" data-tab="${k}" class="${P.tab === k ? "on" : ""}">${l}</button>`).join("")}</div>
    <div id="dsLive" class="cm-tab"></div><div id="dsBt" class="cm-tab"></div><div id="dsSet" class="cm-tab"></div></div>`;
  $("dsPanel").querySelector(".cm-tabs").addEventListener("click", (e) => { const b = e.target.closest("[data-tab]"); if (b) tab(b.dataset.tab); });
  buildLive(); buildBt(); buildSet();
}
const COINS = ["BTC", "ETH", "XAUT"];
const EXPIRY_CLOCK = { BTC: "17:30", ETH: "17:30", XAUT: "21:30" };      // each coin's daily expiry (IST)
const coinSettings = (u) => (u === P.underlying ? P.s : (P.all[u] = P.all[u] || {}));
const settingsFor = (u) => ({ ...coinSettings(u), underlying: u, profit_lock_pct: P.lockOn ? P.lockPct : 0, total_lock_pct: P.tLockOn ? P.tLockPct : 0, day_loss_pct: P.slOn ? P.slPct : 0 });
const settings = () => settingsFor(P.underlying);
const both = () => P.both;                                      // run every coin together
const liveNames = () => (both() ? COINS : [P.underlying]);
const bothBox = (id) => `<label title="Run BTC, ETH and XAUT at the same time, each with its own settings"><input id="${id}" type="checkbox" ${P.both ? "checked" : ""}> Run BTC + ETH + XAUT together</label>`;
const opts = (pairs, cur) => pairs.map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(l)}</option>`).join("");
const underSel = (id) => `<label>Coin <select id="${id}">${opts(CFG.underlyings.map((u) => [u.name, u.label]), P.underlying)}</select></label>`;
function switchUnder(u) {                       // each coin keeps its own settings (an ETH lot size must not leak into BTC)
  P.all[P.underlying] = P.s;
  P.underlying = u; P.s = P.all[u] || {}; P.all[u] = P.s;
  save();
}
let dlTimer = null;

const FIELDS = [["entry_time", "Entry time (IST)", "text"], ["exit_time", "Square-off time (IST)", "text"], ["step", "Strike interval (0 = usual for this coin)", 5], ["trigger_steps", "Migrate after N strikes (higher = fewer cycles, lower = more)", 1], ["max_cycles", "Max cycles per day (0 = no limit)", 1],
  ["lots", "Lots per leg (contracts)", 1], ["lot_size", "Lot size (0 = usual / exchange; contract size)", 0.001], ["slippage_points", "Slippage per fill (points)", 0.1], ["iv_multiplier", "Backtest IV = volatility proxy x", 0.05],
  ["sl_buffer_pct", "Candle-close mode: stop-loss buffer (% of capital beyond the limit)", 0.05], ["emergency_mult", "Candle-close mode: emergency stop at this x the stop-loss", 0.1], ["close_hold_sec", "Candle-close mode: first check this many seconds after entry", 5],
  ["intrabar_pct", "Backtest only: test stop-loss and profit locks every this % of spot inside a minute (0 = only at the minute's key prices)", 0.01], ["roll_premium_pct", "Migrate after a move of this % of the straddle premium (0 = off, use N strikes above)", 5],
  ["risk_free_rate", "Risk-free rate", 0.005], ["poll_sec", "Live poll (seconds)", 1],
  ["roll_time", "Expiry roll time (IST)", "text"], ["usd_inr", "USD to INR rate", 0.5], ["fee_pct", "Option fee % of notional", 0.005], ["fee_cap_pct", "Fee cap % of premium", 0.1], ["gst_pct", "GST % on the fee", 1]];
const LOCKS = [["dsLock", "lockOn", "lockPct", "Daily: stop at profit (lock it)", "Profit lock %", 0.05, 100, 1],
  ["dsTLock", "tLockOn", "tLockPct", "Overall: stop at cumulative profit (lock it)", "Cumulative profit %", 0.5, 10000, 20],
  ["dsSL", "slOn", "slPct", "Daily stop loss", "Stop loss %", 0.05, 100, 1]];
const btSettingsFor = (u) => {      // the backtest's own entry and square-off times (blank = the Settings tab value); live paper never reads them
  const o = settingsFor(u), e = (P.btEntry || {})[u], x = (P.btExit || {})[u];
  if (e) o.entry_time = e;
  if (x) o.exit_time = x;
  return o;
};
const btSettings = () => btSettingsFor(P.underlying);
const lockCtl = () => LOCKS.map(([cls, on, pc, label, pl, step, max]) => `<span class="cm-lock"><label><input type="checkbox" class="${cls}On" ${P[on] ? "checked" : ""}> ${label}</label> <label>${pl} <input type="number" class="${cls}Pct" min="0.05" max="${max}" step="${step}" value="${P[pc]}" style="width:80px" ${P[on] ? "" : "disabled"}></label></span>`).join("");
function wireLock(root) {
  LOCKS.forEach(([cls, on, pc, , , , max, dflt]) => {
    root.querySelectorAll("." + cls + "On").forEach((c) => c.onchange = () => { P[on] = c.checked; save(); syncLock(); });
    root.querySelectorAll("." + cls + "Pct").forEach((i) => i.onchange = () => { const v = Number(i.value); P[pc] = v > 0 && v <= max ? v : dflt; save(); syncLock(); });
  });
}
function syncLock() {
  LOCKS.forEach(([cls, on, pc]) => {
    document.querySelectorAll("." + cls + "On").forEach((c) => c.checked = P[on]);
    document.querySelectorAll("." + cls + "Pct").forEach((i) => { i.value = P[pc]; i.disabled = !P[on]; });
  });
}

function tab(k) {
  P.tab = k; save();
  document.querySelectorAll("#dsPanel .cm-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === k));
  document.querySelectorAll("#dsPanel .cm-tab").forEach((d) => { d.hidden = d.id !== { live: "dsLive", bt: "dsBt", set: "dsSet" }[k]; });
  poll();
}

/* ------------------------------------------------------------- first-half stop-loss recovery (BTC / ETH / XAUT) */
const REC_TIMES = [["rec_s1_start", "First session starts (IST)"], ["rec_ref", "Reference time (IST): only shown, no trade happens"], ["rec_s1_exit", "First session closes (IST)"], ["rec_s2_start", "Recovery session starts (IST)"], ["rec_s2_exit", "Recovery session closes (IST)"]];
const recOn = (u) => (coinSettings(u).rec_enabled || "on") === "on";
const recVal = (u, k) => coinSettings(u)[k] ?? CFG.defaults_by[u][k];
function recPlan(u) {
  const v = (k) => recVal(u, k), t = Number(v("rec_target_pct")), extra = Number(v("rec_extra_lots_pct")), day = Number(v("rec_day_loss_pct"));
  return `${u}: the first session runs ${v("rec_s1_start")}${v("rec_s1_start") > v("rec_s1_exit") ? " (the evening before)" : ""} to ${v("rec_s1_exit")} IST with a ${v("rec_sl_pct")}% stop-loss. Only if that is hit, a recovery session runs ${v("rec_s2_start")} to ${v("rec_s2_exit")}${extra > 0 ? ` with ${extra}% more lots` : ""}${t > 0 ? `, and stops once ${t > 100 ? t + "% of " : ""}the loss is earned back` : ""}${day > 0 ? `. The whole day may lose at most ${day}%` : ""}`;
}

function recProblem() {                      // the same order rules the server enforces, shown as soon as a time is changed
  const u = P.underlying;
  if (!recOn(u)) return "";
  const [a, ref, b, c, d] = REC_TIMES.map(([k]) => recVal(u, k)), roll = recVal(u, "roll_time");
  if ([a, ref, b, c, d].some((t) => !/^\d\d:\d\d$/.test(t))) return "Times must look like 09:30.";
  const day = Number(recVal(u, "rec_day_loss_pct")), sl = Number(recVal(u, "rec_sl_pct"));
  if (day > 0 && day <= sl) return `The maximum loss for the whole day must be more than the first session's ${sl}% stop-loss (or 0), otherwise recovery can never trade.`;
  if (a === b || (a > b && a < EXPIRY_CLOCK[u])) return `The first session must start before its square-off, or the evening before (${EXPIRY_CLOCK[u]} or later).`;
  if (a < b ? ref < a || ref > b : ref < a && ref > b) return "The rollover reference time must be inside the first session.";
  if (!(b < c)) return "The recovery session must start after the first session's square-off.";
  if (!(c < d)) return "The recovery session must start before its square-off.";
  return d > roll ? `The recovery square-off must be no later than the ${roll} expiry roll time.` : "";
}

function recSettingsHtml() {
  const D = CFG.defaults_by[P.underlying];
  const val = (k) => Number(P.s[k] ?? D[k]);
  const num_ = (k, label, step) => `<label>${label}<input data-k="${k}" type="number" min="0" step="${step}" value="${esc(P.s[k] ?? "")}" placeholder="${esc(D[k])}"></label>`;
  return `<h4>Recovery after a first-session stop-loss (${esc(P.underlying)})</h4>
    <p class="cm-mute">The first session trades with its own stop-loss. Only if that stop-loss is hit, a second (recovery) session trades later the same day to earn the lost money back. Recovery is not guaranteed: it can also lose.</p>
    <div class="cm-fields">
    <label>Live paper execution<select data-k="execution_mode">${opts([["tick", "Tick: every live quote, real option prices"], ["close", "Candle close: stop-loss / target judged once a minute, with a buffer (real or paper)"], ["candle", "1-minute candle: played exactly like the backtest (paper only)"]], P.s.execution_mode || "tick")}</select></label>
    <label>Recovery session<select data-k="rec_enabled">${opts([["on", "ON"], ["off", "OFF"]], P.s.rec_enabled || "on")}</select></label>
    ${REC_TIMES.map(([k, l]) => `<label>${l}<input data-k="${k}" type="time" value="${esc(P.s[k] ?? D[k])}"></label>`).join("")}
    ${num_("rec_sl_pct", "First session stop-loss (% of capital)", 0.25)}
    <label>When should the recovery session stop?<select data-k="rec_target_pct">${opts([["100", "When the loss is earned back"], ["0", "Only at its closing time"], ["150", "At 1.5 times the loss"], ["200", "At 2 times the loss"]], String(val("rec_target_pct") > 0 ? Math.max(val("rec_target_pct"), 100) : 0))}</select></label>
    <label>Lots in the recovery session<select data-k="rec_extra_lots_pct">${opts([["0", "Same as the first session"], ["25", "25% more than the first session"], ["50", "50% more than the first session"]], String(val("rec_extra_lots_pct")))}</select></label>
    ${num_("rec_day_loss_pct", "Maximum loss for the whole day (% of capital). 0 = no maximum", 0.25)}
    ${num_("rec_capital", "Capital for the first session in ₹. 0 = use the margin the trade needs", 10000)}</div>
    <p class="cm-mute">While this is ON, the session times above are used instead of the entry and square-off times. A first session start at or after the coin's expiry time (17:30 IST for BTC / ETH, 21:30 for XAUT) means the evening before. The "Daily stop loss" on the Live and Backtest tabs applies to the recovery session only. More lots mean a bigger possible loss as well as a bigger possible gain. A fast move can lose a little more than a stop-loss.</p>`;
}

const OUTCOME = { RECOVERED: ["cm-up", "✔ Recovered"], PARTIAL: ["cm-warn", "◐ Partly recovered"], UNRECOVERED: ["cm-dn", "✖ Not recovered"] };
const outcomeHtml = (o) => (o ? `<span class="${OUTCOME[o][0]}">${OUTCOME[o][1]}</span>` : "—");

function noTradeNote(r, running) {           // a finished day without a single trade: say why, and when trading starts again
  if (!r || r.state !== "DAILY_TRADING_COMPLETED" || r.first.cycles || r.second.cycles) return "";
  const window_ = `the first session (${r.s1_start} to ${r.s1_exit} IST) was already over when the run started`;
  const why = { window: window_, manual: "Emergency square-off ended the day before a straddle was opened", overall_lock: "the overall profit lock had already been reached", max_cycles: "the maximum cycles for the day were already used" }[r.no_trade]
    || `usually this means ${window_}`;
  const next = new Date(r.day + "T00:00:00Z");
  if (r.s1_start <= r.s1_exit) next.setUTCDate(next.getUTCDate() + 1);          // an evening-before start falls on the finished day itself
  const at = `${next.toISOString().slice(0, 10)} at ${r.s1_start} IST`;
  const then = r.no_trade === "overall_lock" ? "Turn the overall lock off or raise it to trade again."
    : `The next first session starts ${at}: ${running ? `this run enters then by itself (with "Run for" at 0).` : "press Start to run it."}`;
  return `<p class="cm-warn"><b>No trade for ${esc(r.day)}:</b> ${why}. Start and Restart keep this day closed. ${then} To trade sooner, turn Recovery session OFF on the Settings tab and press Restart.</p>`;
}

function recLive(r, name) {
  if (!r) return "";
  const a = r.first, b = r.second, over = r.state === "DAILY_TRADING_COMPLETED", sl = !!r.sl_hit;
  const s1 = a.open ? (sl ? "Stop-loss: exiting" : "Active") : sl ? "Stopped out" : a.cycles ? "Completed" : over ? "No trade" : "Waiting";
  const s2 = !r.activated ? (over ? "Not activated" : "Inactive") : b.open ? "Active" : over ? "Completed" : "Waiting for " + r.s2_start;
  const sq = (p, at) => (p.open ? "Open" : p.cycles ? "Closed " + esc(hm(p.exit_ts)) : over ? "—" : "Due " + at);
  return `<h4>First-half session (${esc(name)})</h4><div class="cm-kpis">${kpi("Session status", s1)}${kpi("Entry time", a.entry_ts ? esc(hm(a.entry_ts)) : r.s1_start)}${kpi("Rollover time", r.ref_time)}
      ${kpi("Allocated capital", rs(r.allocated))}${kpi(`${r.sl_pct}% stop-loss amount`, rs(r.sl_amount))}${kpi("Current P&L", rs(a.net), cl(a.net))}${r.day_limit_pct > 0 ? kpi(`Day loss limit ${r.day_limit_pct}%`, rs(r.day_limit)) : ""}${kpi("Stop-loss triggered", sl ? "YES " + esc(hm(r.sl_hit.ts)) : "NO", sl ? "cm-dn" : "")}${kpi("Square-off", sq(a, r.s1_exit))}</div>
    <h4>Second-half recovery session</h4><div class="cm-kpis">${kpi("Recovery activation", r.activated ? "ACTIVATED" : s2)}${kpi("Session status", s2)}${kpi("Recovery lots", r.s2_lots + (r.extra_lots_pct > 0 ? " (+" + r.extra_lots_pct + "%)" : ""))}${kpi("Recovery start", b.entry_ts ? esc(hm(b.entry_ts)) : r.s2_start)}
      ${kpi("First-half realized loss", r.activated ? rs(r.first_loss) : "—")}${kpi("Recovery target", r.activated ? rs(r.target) : "—")}${kpi("Recovery P&L", r.activated ? rs(b.net) : "—", cl(b.net))}${kpi("Recovery %", r.recovery_pct == null ? "—" : num(r.recovery_pct, 1) + "%", cl(r.recovery_pct))}
      ${kpi("Result", outcomeHtml(r.outcome))}${kpi("Final square-off", r.activated ? sq(b, r.s2_exit) : "—")}</div>
    <h4>Combined daily performance</h4><div class="cm-kpis">${kpi("First-half net", rs(a.net), cl(a.net))}${kpi("Second-half net", rs(b.net), cl(b.net))}${kpi("Daily net P&L", rs(r.total_net), cl(r.total_net))}
      ${kpi("Trading charges", rs(r.total_charges))}${kpi("Net after charges", rs(r.total_net), cl(r.total_net))}${kpi("State", esc(r.state.replaceAll("_", " ")))}</div>
    <p class="cm-mute">Net figures include charges on closed straddles; an open straddle's P&L is before its charges.</p>`;
}

function recBacktest(R) {
  const list = R.recovery ? [[R.underlying, R.recovery, R.days.filter((d) => d.recovery)]] : Object.entries(R.recovery_by || {}).map(([n, v]) => [n, v.report, v.days]);
  return list.map(([n, p, days]) => {
    const act = days.filter((d) => d.recovery.activated);
    return `<h4>First-half stop-loss recovery (${esc(n)})</h4><div class="cm-kpis">${kpi("Trading days", p.days)}${kpi("First-half stop-losses", p.sl_events)}${kpi("Recovery sessions", p.activated)}
      ${kpi("Recovered days", p.recovered, "cm-up")}${kpi("Partly recovered", p.partial, "cm-warn")}${kpi("Unrecovered days", p.unrecovered, "cm-dn")}${kpi("Recovery success", num(p.success_pct, 1) + "%")}
      ${kpi("Avg first-half loss", rs(p.avg_first_loss), "cm-dn")}${kpi("Avg second-half P&L", rs(p.avg_second), cl(p.avg_second))}${kpi("First-half net", rs(p.first_net), cl(p.first_net))}${kpi("Recovery net", rs(p.second_net), cl(p.second_net))}
      ${kpi("Max drawdown", rs(p.max_dd), "cm-dn")}${kpi("Net after charges", rs(p.net_after_charges), cl(p.net_after_charges))}${kpi("Charges", rs(p.charges))}${kpi("Capital utilization", num(p.capital_utilization, 1) + "%")}</div>
      ${act.length ? `<div class="cm-scroll" style="max-height:300px"><table class="cm-t"><tr><th>Date</th><th>Stop-loss at</th><th>First-half net</th><th>First-half loss</th><th>Second-half net</th><th>Daily net</th><th>Recovery %</th><th>Result</th></tr>
      ${act.slice().reverse().map((d) => { const r = d.recovery; return `<tr data-day="${esc(d.day)}" style="cursor:pointer"><td>${esc(d.day)}</td><td>${esc(hm(r.sl_hit.ts))}</td><td class="${cl(r.first.net)}">${rs(r.first.net)}</td><td>${rs(r.first_loss)}</td><td class="${cl(r.second.net)}">${rs(r.second.net)}</td><td class="${cl(r.total_net)}">${rs(r.total_net)}</td><td class="${cl(r.recovery_pct)}">${r.recovery_pct == null ? "—" : num(r.recovery_pct, 1) + "%"}</td><td>${outcomeHtml(r.outcome)}</td></tr>`; }).join("")}</table></div>` : `<p class="cm-mute">The first-half stop-loss was never hit, so no recovery session ran.</p>`}`;
  }).join("");
}

/* ------------------------------------------------------------- tick by tick
   The open straddle's two legs are read straight from Delta's public price stream and its P&L is recomputed on every tick, with the
   same formula as the runner. Display only: entries, exits and stop-losses are still decided by the runner at its poll interval. */
const WS_URL = { paper: "wss://socket.india.delta.exchange", testnet: "wss://socket-ind.testnet.deltaex.org" };
const WS_CHANNEL = { paper: "l1_orderbook", testnet: "v2/ticker" };      // testnet refuses l1_orderbook
const TICK_MAX_AGE = 10000;                      // an older quote is ignored and the runner's own figure is shown
const ticks = {}, socks = {};
let tickDraw = 0;

function legSymbols(st) {
  if (!st || !st.position || !st.active_strike || !st.expiry || !COINS.includes(st.underlying)) return null;
  const [y, m, d] = String(st.expiry).split("-");
  return ["C", "P"].map((k) => `${k}-${st.underlying}-${st.active_strike}-${d}${m}${y.slice(2)}`);
}

function syncSockets() {
  const want = { paper: new Set(), testnet: new Set() };
  if (visible && P.tab === "live" && paperDoc) {
    liveNames().forEach((n) => { const doc = paperDoc[n]; if (doc && doc.running) (legSymbols(doc.state) || []).forEach((x) => want[doc.state.orders === "testnet" ? "testnet" : "paper"].add(x)); });
  }
  Object.entries(want).forEach(([book, set]) => {
    const symbols = [...set].sort(), key = symbols.join(), have = socks[book];
    if (have && have.key === key && have.ws.readyState <= 1) return;      // already connecting or open for these legs
    if (have) { have.ws.close(); delete socks[book]; }
    if (!key) return;
    const ws = new WebSocket(WS_URL[book]);                               // a dropped connection is reopened by the next 3 s poll
    socks[book] = { key, ws };
    ws.onopen = () => ws.send(JSON.stringify({ type: "subscribe", payload: { channels: [{ name: WS_CHANNEL[book], symbols }] } }));
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data), q = m.quotes || m, bid = Number(q.best_bid), ask = Number(q.best_ask);
      if (m.type !== WS_CHANNEL[book] || !(bid > 0 && ask > 0)) return;
      ticks[book + m.symbol] = { bid, ask, at: Date.now() };
      if (!tickDraw) tickDraw = setTimeout(() => { tickDraw = 0; renderLive(); }, 100);      // at most ten redraws a second
    };
  });
}

function withTicks(doc) {
  const st = doc && doc.state, sym = doc && doc.running ? legSymbols(st) : null;
  if (!sym) return doc;
  const book = st.orders === "testnet" ? "testnet" : "paper", q = sym.map((x) => ticks[book + x]);
  if (q.some((t) => !t || Date.now() - t.at > TICK_MAX_AGE)) return doc;
  const set = st.settings, pos = st.position, slip = Number(set.slippage_points) || 0;
  const open = Math.round(pos.qty * (Number(set.fx) || 1) * (pos.ce_in - (q[0].ask + slip) + pos.pe_in - (q[1].ask + slip)) * 100) / 100;
  const out = { ...st, unrealized: open, net_day: (st.realized || 0) + open, position: { ...pos, live: { CE: q[0], PE: q[1] } } };
  const r = st.recovery;
  if (r) {
    const k = r.second.open ? "second" : "first", leg = { ...r[k], unrealized: open, net: r[k].realized + open };
    const rec = { ...r, [k]: leg };
    rec.total_net = rec.first.net + rec.second.net;
    if (k === "second" && rec.first_loss > 0) rec.recovery_pct = leg.net / rec.first_loss * 100;
    out.recovery = rec;
  }
  return { ...doc, state: out };
}

/* ------------------------------------------------------------- live paper */
function updHelp() {
  const D = CFG.defaults_by[P.underlying], el = $("dsHelp"), hint = $("dsRunHint");
  const rec = liveNames().some(recOn);
  ["dsLEntry", "dsLExit"].forEach((id) => { if ($(id)) $(id).disabled = rec; });
  if (hint) hint.textContent = "(0 = keep running, day after day, until you press Stop)";
  if (el) el.textContent = rec
    ? `Recovery is ON (change it on the Settings tab). ${liveNames().filter(recOn).map(recPlan).join(". ")}. A run started with "Run for" 0 repeats every day until you press Stop, and a restart carries on from the saved state. Stop does not square off; Emergency square-off closes the straddle and ends the day.`
    : `${both() ? "BTC, ETH and XAUT trade" : P.underlying + " trades"} round the clock by default (${D.entry_time} to ${D.exit_time} IST), so Start works at any hour: it sells the straddle at the next price. At ${D.roll_time} IST it rolls into the next day's expiry, and an open straddle is carried past midnight. Stop ends the run without squaring off; use Emergency square-off to close first.`;
}

function buildLive() {
  $("dsLive").innerHTML = `
    <div class="cm-bar">${underSel("dsUnder")}${bothBox("dsBothL")}<label>Entry time (IST)<input id="dsLEntry" type="time" value="${esc(P.s.entry_time || CFG.defaults_by[P.underlying].entry_time)}"></label><label>Square-off time (IST)<input id="dsLExit" type="time" value="${esc(P.s.exit_time || CFG.defaults_by[P.underlying].exit_time)}"></label><span id="dsChips" class="cm-mute"></span><label>Run for <input id="dsMin" type="number" min="0" step="30" value="${P.minutes}" style="width:90px"> minutes <span class="cm-mute" id="dsRunHint"></span></label>${lockCtl()}
      <button id="dsStart" class="cm-btn">Start</button><button id="dsRestart" class="cm-btn">Restart</button><button id="dsStop" class="cm-btn ghost">Stop</button>
      <button id="dsEmerg" class="cm-btn" style="background:var(--sell);border-color:var(--sell)">Emergency square-off</button>
      <button id="dsClear" class="cm-btn ghost">Clear</button>
      <a class="cm-btn ghost" href="/api/paper/cycles?format=csv">Cycles CSV</a><span id="dsMsg" class="cm-mute"></span></div>
    <p class="cm-mute" id="dsHelp"></p>
    <div id="dsLiveOut"></div>`;
  wireLock($("dsLive") || document);
  updHelp();
  const setTime = (key) => (e) => {                // same value as the Settings tab; in "both" mode it goes to both coins
    for (const u of liveNames()) { const o = coinSettings(u), v = e.target.value; if (v && v !== CFG.defaults_by[u][key]) o[key] = v; else delete o[key]; }
    save(); buildSet(); updHelp();
  };
  $("dsLEntry").onchange = setTime("entry_time"); $("dsLExit").onchange = setTime("exit_time");
  if ($("dsBothL")) $("dsBothL").onchange = (e) => { P.both = e.target.checked; save(); lastLive = ""; buildLive(); buildBt(); pollLive(); };
  $("dsMin").onchange = (e) => { P.minutes = Number(e.target.value) || 0; save(); };
  $("dsUnder").onchange = (e) => { switchUnder(e.target.value); lastLive = ""; $("dsLiveOut").innerHTML = ""; buildSet(); buildBt(); updHelp(); pollLive(); };
  const go = (action) => async () => {
    $("dsMsg").textContent = "…";
    const rs_ = await Promise.all(liveNames().map(async (u) => [u, await api("/api/paper", { action, underlying: u, minutes: P.minutes, settings: settingsFor(u) })]));
    $("dsMsg").textContent = rs_.map(([u, r]) => (rs_.length > 1 ? u + ": " : "") + (r.ok ? (r.warning || (action === "stop" ? "Stopped" : action === "emergency" ? "Square-off requested" : action === "clear" ? "Cleared" : "Started")) : r.error)).join(" · ");
    setTimeout(pollLive, 2500);
  };
  $("dsStart").onclick = go("start"); $("dsRestart").onclick = go("restart"); $("dsStop").onclick = go("stop");
  $("dsClear").onclick = () => { if (confirm("Clear ALL IntraCrypto paper trading for " + liveNames().join(" + ") + " (cycles, logs, recovery sessions, saved state)? This cannot be undone. Stop the run first.")) go("clear")().then(() => { lastLive = ""; $("dsLiveOut").innerHTML = ""; paperDoc = {}; pollLive(); }); };
  $("dsEmerg").onclick = () => { if (confirm("Square off the open straddle now and end the run?")) go("emergency")(); };
}

async function pollLive() {
  clearTimeout(timer);
  const docs = {};
  for (const u of liveNames()) { const r = await api("/api/paper?underlying=" + u); if (r.ok) docs[u] = r; }
  if (Object.keys(docs).length) { paperDoc = docs; renderLive(); }
  syncSockets();
  if (visible && P.tab === "live") timer = setTimeout(pollLive, 3000);
}

const kpi = (l, v, c = "") => `<div><small>${l}</small><b class="${c}">${v}</b></div>`;

function renderLive() {
  const names = liveNames(), first = paperDoc[names[0]] || {};
  const ra = first.running_all || {}, on = Object.entries(ra).filter(([, v]) => v).map(([k]) => k);
  const chips = $("dsChips"); if (chips) chips.textContent = on.length ? "Running now: " + on.join(", ") : "";
  const html = names.map((n) => liveOne(withTicks(paperDoc[n]), n)).join("");
  if (html !== lastLive) { lastLive = html; bfMorph($("dsLiveOut"), html); }
}

function liveOne(doc, n) {
  const st = doc && doc.state;
  if (!st) return `<p class="cm-mute">No ${esc(n)} paper run yet. Press Start.</p>`;
  const run = doc.running;
  const col = run ? "cm-buy" : st.status === "ERROR" || st.status === "NO EXPIRY" ? "cm-sell" : "cm-none";
  const pos = st.position;
  const cy = st.cycles || [];
  const leg = (k) => { const l = pos && pos.live ? pos.live[k] : null; return l ? `${num(l.bid)} / ${num(l.ask)}` : "—"; };
  return `
    <div class="cm-card ${col}"><div class="cm-card-h"><b>${esc(st.underlying || n)} · ${run ? "RUNNING" : esc(st.status)}${st.orders === "testnet" ? " · TESTNET ORDERS" : ""}</b><span class="cm-mute">${esc(st.engine || "")} · day ${esc(st.day || "—")} · expiry ${esc(st.expiry || "—")}${st.dte != null ? " (" + st.dte + " DTE)" : ""}${st.ends_at ? " · ends " + esc(st.ends_at.replace("T", " ").slice(0, 16)) + " UTC" : ""} · heartbeat ${esc(hm(st.heartbeat))} UTC</span></div>
      ${st.error ? `<p class="cm-err">${esc(st.error)}</p>` : ""}${(st.alerts || []).length ? `<p class="cm-warn">Alerts: ${esc(st.alerts.slice(-3).join(" · "))}</p>` : ""}
      <div class="cm-kpis">${kpi((st.underlying || n) + " spot", num(st.spot))}${kpi("Active straddle strike", st.active_strike ?? "—")}${kpi("Latest ATM", st.latest_atm ?? "—")}
        ${kpi("Upper migration", st.upper ?? "—")}${kpi("Lower migration", st.lower ?? "—")}${kpi("Cycles completed", st.completed ?? 0)}
        ${kpi("Realized P&L", rs(st.realized), cl(st.realized))}${kpi("Unrealized P&L", rs(st.unrealized), cl(st.unrealized))}${kpi("Net day P&L", rs(st.net_day), cl(st.net_day))}</div></div>
    ${noTradeNote(st.recovery, run)}
    ${recLive(st.recovery, n)}
    <h4>Open position</h4>${pos ? `<table class="cm-t"><tr><th>Leg</th><th>Strike</th><th>Sold at</th><th>Live bid / ask</th><th>Qty</th><th>Since (IST)</th></tr>
      <tr><td>SELL CE</td><td>${st.active_strike}</td><td>${num(pos.ce_in)}</td><td>${leg("CE")}</td><td>${pos.qty}</td><td>${esc(hm(pos.t_in))}</td></tr>
      <tr><td>SELL PE</td><td>${st.active_strike}</td><td>${num(pos.pe_in)}</td><td>${leg("PE")}</td><td>${pos.qty}</td><td>${esc(hm(pos.t_in))}</td></tr></table>` : `<p class="cm-mute">No open straddle.</p>`}
    <h4>Straddle cycles today</h4>${cy.length ? `<div class="cm-scroll"><table class="cm-t"><tr><th>#</th><th>In</th><th>Out</th><th>Strike</th><th>CE in / out</th><th>PE in / out</th><th>Qty</th><th>Capital</th><th>Move</th><th>Gross</th><th>Charges</th><th>Net</th><th>Net %</th><th>Cumulative</th></tr>
      ${cy.map((c) => `<tr><td>${c.seq}</td><td>${esc(hm(c.t_in))}</td><td>${esc(hm(c.t_out))}</td><td>${c.strike}</td><td>${num(c.ce_in)} / ${num(c.ce_out)}</td><td>${num(c.pe_in)} / ${num(c.pe_out)}</td><td>${c.qty}</td><td>${rs(c.capital)}</td><td>${esc(c.move)}</td><td class="${cl(c.gross)}">${rs(c.gross)}</td><td>${rs(c.charges)}</td><td class="${cl(c.net)}">${rs(c.net)}</td><td class="${cl(c.pct)}">${pct(c.pct)}</td><td class="${cl(c.cum)}">${rs(c.cum)}</td></tr>`).join("")}</table></div>` : `<p class="cm-mute">None yet.</p>`}
    <h4>Execution log</h4><pre class="cm-log">${esc((st.log || []).slice().reverse().join("\n"))}</pre>`;
}

/* ------------------------------------------------------------- backtest */
function buildBt() {
  $("dsBt").innerHTML = `
    <div class="cm-bar">${underSel("dsBtUnder")}${bothBox("dsBothB")}<label>From <input id="dsFrom" type="date" value="${esc(P.start)}"></label><label>To <input id="dsTo" type="date" value="${esc(P.end)}"></label><label>Entry time (backtest only)<input id="dsBtEntry" type="time" value="${esc((P.btEntry || {})[P.underlying] || "")}" title="Blank = the entry time on the Settings tab. Live paper always uses the Settings tab."></label><label>Square-off time (backtest only)<input id="dsBtExit" type="time" value="${esc((P.btExit || {})[P.underlying] || "")}" title="Blank = the square-off time on the Settings tab. Live paper always uses the Settings tab."></label>${lockCtl()}
      <button id="dsBtGo" class="cm-btn">Run backtest</button><button id="dsBtStop" class="cm-btn ghost" hidden>Stop</button><button id="dsDl" class="cm-btn ghost">Download minute data</button><span id="dsBtMsg" class="cm-mute"></span></div>
    <p class="cm-mute" id="dsCover"></p>
    <div id="dsBtOut"></div>`;
  coverText();
  wireLock($("dsBt") || document);
  if (liveNames().some(recOn)) ["dsBtEntry", "dsBtExit"].forEach((id) => { $(id).disabled = true; $(id).title = "Set by the recovery sessions on the Settings tab."; });
  $("dsBtUnder").onchange = (e) => { switchUnder(e.target.value); lastLive = ""; buildBt(); buildSet(); updHelp(); const u = $("dsUnder"); if (u) u.value = P.underlying; };
  if ($("dsBothB")) $("dsBothB").onchange = (e) => { P.both = e.target.checked; save(); lastLive = ""; buildBt(); buildLive(); pollLive(); };
  const dl = $("dsDl");
  if (dl) dl.onclick = async () => {
    const r = await api("/api/data/download", { underlying: both() ? "BOTH" : P.underlying });
    if (!r.ok) { $("dsBtMsg").textContent = r.error; return; }
    pollDl();
  };
  const btTime = (key) => (e) => { P[key] = P[key] || {}; for (const u of liveNames()) { if (e.target.value) P[key][u] = e.target.value; else delete P[key][u]; } save(); coverText(); };
  $("dsBtEntry").onchange = btTime("btEntry"); $("dsBtExit").onchange = btTime("btExit");
  $("dsFrom").onchange = (e) => { P.start = e.target.value; save(); };
  $("dsTo").onchange = (e) => { P.end = e.target.value; save(); };
  $("dsBtGo").onclick = async () => {
    const body = both() ? { underlying: "BOTH", settings_by: Object.fromEntries(COINS.map((n) => [n, btSettingsFor(n)])) } : { settings: btSettings() };
    const r = await api("/api/backtest", { start: P.start, end: P.end, ...body });
    if (!r.ok) { $("dsBtMsg").textContent = r.error; return; }
    $("dsBtOut").innerHTML = ""; $("dsBtGo").hidden = true; $("dsBtStop").hidden = false; pollBt();
  };
  $("dsBtStop").onclick = () => api("/api/backtest/cancel", {});
}

function coverText() {
  const C = CFG.coverage, u = P.underlying;
  const c = both() ? (COINS.every((n) => C[n]) ? [COINS.map((n) => C[n][0]).sort().pop(), COINS.map((n) => C[n][1]).sort()[0]] : null) : C[u];      // the days every coin has
  const label = both() ? "BTC + ETH + XAUT" : u;
  const rec = liveNames().filter(recOn);
  const data = c ? `Minute data on file for ${label}: ${c[0]} to ${c[1]}.` : `No minute data on file for ${label}: press Download minute data (public Delta data, no login), then run.`;
  if (rec.length) {
    $("dsCover").textContent = data + ` Blank dates = the last 250 sessions. Recovery module ON. ${rec.map(recPlan).join(". ")}.`;
    return;
  }
  const e = (P.btEntry || {})[u], x = (P.btExit || {})[u], D = CFG.defaults_by[u];
  $("dsCover").textContent = data + " Blank dates = the last 250 sessions. " + ((e || x) ? `This backtest enters at ${e || D.entry_time} IST and squares off at ${x || D.exit_time} IST (its own times; live paper uses the Settings tab). ` : "")
    + `${label} ${both() ? "run" : "runs"} round the clock (00:00 to 23:59 IST every day). Each straddle sits in the daily option that expires at 17:30 IST (XAUT: 21:30 IST); 15 minutes before that it rolls into the next day's expiry, and an open straddle is carried past midnight. Change the entry and square-off times on the Settings tab for a fixed window. The download fetches the last 365 days of public Delta candles.`;
}

async function pollDl() {
  clearTimeout(dlTimer);
  const r = await api("/api/data/status");
  if (!r.ok) return;
  $("dsBtMsg").textContent = r.state === "running" ? r.message : r.state === "error" ? r.error : r.state === "done" ? r.message : "";
  if (r.state === "running") { dlTimer = setTimeout(pollDl, 2000); return; }
  if (r.state === "done" && r.coverage) { CFG.coverage = r.coverage; coverText(); }
}

async function pollBt() {
  clearTimeout(btTimer);
  const r = await api("/api/backtest/status");
  if (!r.ok) return;
  $("dsBtMsg").textContent = r.state === "running" ? `${r.message} · ${r.seconds}s` : r.state === "error" ? r.error : "";
  if (r.state === "running") { btTimer = setTimeout(pollBt, 1200); return; }
  $("dsBtGo").hidden = false; $("dsBtStop").hidden = true;
  if (r.state === "done") { bt = r; cycleDay = ""; $("dsBtOut").innerHTML = btHtml(r.result); wireBt(); }
}

function spark(days) {
  if (!days || days.length < 2) return "";
  const ys = days.map((d) => d.cum), lo = Math.min(0, ...ys), hi = Math.max(0, ...ys), w = 700, h = 90, rng = hi - lo || 1;
  const pts = ys.map((y, i) => `${(i / (ys.length - 1) * w).toFixed(1)},${(h - (y - lo) / rng * (h - 6) - 3).toFixed(1)}`).join(" ");
  const zero = (h - (0 - lo) / rng * (h - 6) - 3).toFixed(1);
  return `<svg class="cm-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="Cumulative net P&L"><line x1="0" x2="${w}" y1="${zero}" y2="${zero}" stroke="currentColor" stroke-opacity=".3" stroke-dasharray="4 4"/><polyline fill="none" stroke="currentColor" stroke-width="1.6" points="${pts}"/></svg>`;
}

/* ------------------------------------------------------------- heat maps */
let heatMode = "net", heatDays = [];
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const heatVal = (d) => (heatMode === "pct" ? d.pct : d.net);
const heatFmt = (v) => (heatMode === "pct" ? pct(v) : rs(v));
const heatTop = (vals) => { const a = vals.map(Math.abs).filter((x) => x > 0).sort((x, y) => x - y); return a.length ? a[Math.min(a.length - 1, Math.floor(a.length * 0.95))] : 0; };
const heatBg = (v, top) => (!v || !top ? "" : `background:color-mix(in srgb, var(${v > 0 ? "--buy" : "--sell"}) ${Math.round(16 + 64 * Math.min(Math.abs(v) / top, 1))}%, transparent)`);

function monthlyHeat(days) {
  const by = {};
  days.forEach((d) => { const y = d.day.slice(0, 4), m = Number(d.day.slice(5, 7)) - 1; const c = ((by[y] = by[y] || {})[m] = by[y][m] || { net: 0, pct: 0 }); c.net += d.net; c.pct += d.pct; });
  const val = (c) => (heatMode === "pct" ? c.pct : c.net);
  const cells = Object.values(by).flatMap((r) => Object.values(r)), top = heatTop(cells.map(val));
  const years = Object.keys(by).sort();
  const tot = (y) => Object.values(by[y]).reduce((a, c) => ({ net: a.net + c.net, pct: a.pct + c.pct }), { net: 0, pct: 0 });
  const cell = (c, i, y) => (c ? `<b style="${heatBg(val(c), top)}" title="${MON[i]} ${y}: ${rs(c.net)} · ${pct(c.pct)}">${heatFmt(val(c))}</b>` : `<b class="off"></b>`);
  return `<div class="cm-hm">${["", ...MON, "Year"].map((h) => `<u>${h}</u>`).join("")}
    ${years.map((y) => `<u>${y}</u>${MON.map((_, i) => cell(by[y][i], i, y)).join("")}<b class="tot ${cl(val(tot(y)))}">${heatFmt(val(tot(y)))}</b>`).join("")}</div>`;
}

function dailyHeat(days) {
  const top = heatTop(days.map(heatVal)), by = {};
  const wkend = days.some((d) => { const w = (new Date(d.day + "T00:00:00Z").getUTCDay() + 6) % 7; return w > 4; });
  days.forEach((d) => (by[d.day.slice(0, 7)] = by[d.day.slice(0, 7)] || []).push(d));
  return Object.keys(by).sort().map((k) => {
    const [y, m] = k.split("-").map(Number), first = new Date(Date.UTC(y, m - 1, 1)), last = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const map = Object.fromEntries(by[k].map((d) => [Number(d.day.slice(8)), d])), lead = (first.getUTCDay() + 6) % 7;     // Monday = 0
    const cells = [], cols = wkend ? 7 : 5;
    for (let i = 0; i < lead && lead < cols; i++) cells.push(`<i class="cm-hc off"></i>`);
    for (let n = 1; n <= last; n++) {
      const wd = (lead + n - 1) % 7;
      if (wd > 4 && !wkend) continue;                                                                             // crypto trades every day
      const d = map[n];
      cells.push(d ? `<i class="cm-hc" data-day="${d.day}" style="${heatBg(heatVal(d), top)}" title="${d.day}: ${rs(d.net)} · ${pct(d.pct)} · ${d.cycles} cycle(s)${d.locked ? " · profit lock" : ""}${d.tlocked ? " · overall lock" : ""}${d.stopped ? " · stop loss" : ""}">${n}</i>` : `<i class="cm-hc off">${n}</i>`);
    }
    const net = by[k].reduce((a, d) => a + d.net, 0);
    return `<div class="cm-hb"><div class="cm-hb-t"><b>${MON[m - 1]} ${y}</b> <span class="${cl(net)}">${rs(net)}</span></div><div class="cm-hb-g" style="grid-template-columns:repeat(${cols},28px)">${(wkend ? ["M", "T", "W", "T", "F", "S", "S"] : ["M", "T", "W", "T", "F"]).map((w) => `<u>${w}</u>`).join("")}${cells.join("")}</div></div>`;
  }).join("");
}

function renderHeat() {
  const a = $("dsHeatM"), b = $("dsHeatD");
  if (a) a.innerHTML = monthlyHeat(heatDays);
  if (b) b.innerHTML = dailyHeat(heatDays);
}

function btHtml(R) {
  const m = R.metrics;
  if (!m.days) return `<p class="cm-err">No sessions traded.</p>`;
  const part = (n, x) => `<tr><td>${n}</td><td>${x.days}</td><td class="${cl(x.net)}">${rs(x.net)}</td><td class="${cl(x.avg)}">${rs(x.avg)}</td><td>${num(x.win_rate, 1)}%</td></tr>`;
  return `<div class="cm-sum">${esc(R.start)} to ${esc(R.end)} · ${R.underlying === "BOTH" ? "BTC + ETH + XAUT together" : esc(R.underlying)} · ${m.days} sessions · ${m.cycles} straddle cycles · ${R.underlying === "BOTH" ? COINS.map((n) => `${n} lot ${R.settings[n].lot_size} × ${R.settings[n].lots}`).join(", ") : `lot ${R.settings.lot_size} × ${R.settings.lots}`}</div>
    <div class="cm-kpis" style="margin:8px 0">${kpi("Total net P&L", rs(m.total_net), cl(m.total_net))}${kpi("Average per day", rs(m.avg_day), cl(m.avg_day))}${kpi("Win rate (days)", num(m.win_rate, 1) + "%")}
      ${kpi("Winning / losing days", `${m.win_days} / ${m.loss_days}`)}${kpi("Max drawdown", rs(m.max_dd), "cm-dn")}${kpi("Max consecutive losing days", m.max_consec_loss)}
      ${kpi("Avg migrations per day", num(m.avg_migrations, 2))}${kpi("Best day", `${esc(m.best.day)} ${rs(m.best.net)}`, "cm-up")}${kpi("Worst day", `${esc(m.worst.day)} ${rs(m.worst.net)}`, "cm-dn")}</div>
    ${spark(R.days)}<div class="cm-mute">Cumulative net P&L by day</div>
    ${recBacktest(R)}
    <div class="cm-hmgrid"><div><h4>Expiry day vs other days</h4><table class="cm-t"><tr><th>Group</th><th>Days</th><th>Net</th><th>Avg / day</th><th>Win rate</th></tr>${part("Expiry day (0 DTE)", m.expiry_day)}${part("Other days", m.other_days)}</table></div>
      <div><h4>Monthly heat map <label class="cm-mute" style="font-weight:400">· show <select id="dsHeatMode"><option value="net" ${heatMode === "net" ? "selected" : ""}>Net ₹</option><option value="pct" ${heatMode === "pct" ? "selected" : ""}>Net % (sum of daily %)</option></select></label></h4><div class="cm-hmwrap" id="dsHeatM"></div></div></div>
    <p class="cm-warn">${esc(R.note)} ${R.skipped.length ? `${R.skipped.length} day(s) skipped for missing entry or square-off bars.` : ""} Data ends ${esc(R.data_end)}.</p>
    <h4>Daily heat map <span class="cm-mute">(one square per session; click a square for its cycles; green = profit, red = loss, deeper = larger)</span></h4><div class="cm-hd" id="dsHeatD"></div>
    <h4>Days <span class="cm-mute">(click a day for its cycles)</span></h4><div class="cm-scroll" style="max-height:340px"><table class="cm-t" id="dsDays"><tr><th>Date</th><th>Expiry</th><th>DTE</th><th>Cycles</th><th>${R.underlying === "BOTH" ? "Net by coin" : "Start → end strike"}</th><th>Capital used</th><th>Gross</th><th>Charges</th><th>Net</th><th>Net %</th><th>Cumulative</th><th>Cum %</th></tr>
      ${R.days.slice().reverse().map((d) => `<tr data-day="${esc(d.day)}" style="cursor:pointer"><td>${esc(d.day)}</td><td>${esc(d.expiry)}</td><td>${d.dte}</td><td>${d.cycles}</td><td>${R.underlying === "BOTH" ? Object.entries(d.coins || {}).map(([k, v]) => `${k} ${rs(v)}`).join(" · ") : `${d.start ?? "—"} → ${d.end ?? "—"}`}</td><td>${rs(d.capital)}</td><td class="${cl(d.gross)}">${rs(d.gross)}</td><td>${rs(d.charges)}</td><td class="${cl(d.net)}">${rs(d.net)}</td><td class="${cl(d.pct)}">${pct(d.pct)}${d.locked ? " 🔒" : ""}${d.tlocked ? " 🔒 overall" : ""}${d.stopped ? " ⛔" : ""}</td><td class="${cl(d.cum)}">${rs(d.cum)}</td><td class="${cl(d.cum_pct)}">${pct(d.cum_pct)}</td></tr>`).join("")}</table></div>
    <div id="dsCycles"></div><p><a class="cm-btn ghost" href="/api/backtest/cycles?format=csv">Download all cycles (CSV)</a></p>`;
}

function wireBt() {
  const t = $("dsBtOut");
  if (!t || !$("dsDays")) return;
  heatDays = (bt && bt.result ? bt.result.days : []) || [];
  renderHeat();
  $("dsHeatMode").onchange = (e) => { heatMode = e.target.value; renderHeat(); };
  t.onclick = async (e) => {
    const tr = e.target.closest("[data-day]");
    if (!tr) return;
    const r = await api("/api/backtest/cycles?day=" + tr.dataset.day);
    if (!r.ok) return;
    const coin = bt && bt.result && bt.result.underlying === "BOTH";
    $("dsCycles").innerHTML = `<h4>Cycles on ${esc(tr.dataset.day)}</h4><div class="cm-scroll"><table class="cm-t"><tr>${coin ? "<th>Coin</th>" : ""}<th>#</th><th>In</th><th>Out</th><th>Strike</th><th>CE in / out</th><th>PE in / out</th><th>Move</th><th>Premium in → out</th><th>Capital</th><th>Gross</th><th>Charges</th><th>Net</th><th>Net %</th></tr>
      ${r.cycles.map((c) => `<tr>${coin ? `<td>${esc(c.underlying)}</td>` : ""}<td>${c.seq}</td><td>${esc(hm(c.t_in))}</td><td>${esc(hm(c.t_out))}</td><td>${c.strike}</td><td>${num(c.ce_in)} / ${num(c.ce_out)}</td><td>${num(c.pe_in)} / ${num(c.pe_out)}</td><td>${esc(c.move)}</td><td>${num(c.prem_in)} → ${num(c.prem_out)}</td><td>${rs(c.capital)}</td><td class="${cl(c.gross)}">${rs(c.gross)}</td><td>${rs(c.charges)}</td><td class="${cl(c.net)}">${rs(c.net)}</td><td class="${cl(c.pct)}">${pct(c.pct)}</td></tr>`).join("")}</table></div>`;
  };
}

/* ------------------------------------------------------------- settings */
function buildSet() {
  const D = CFG.defaults_by[P.underlying];
  $("dsSet").innerHTML = `<p class="cm-mute">Settings for <b>${esc(P.underlying)}</b> (switch the coin on the Live paper or Backtest tab). They apply to the next Start / Restart and to the backtest. Blank = the default shown. Live runs read the listed strikes and expiry from the exchange; the strike interval here is used by the backtest. A new cycle starts when spot moves N strikes from the ACTIVE straddle strike. To change the number of cycles, change N or set a daily maximum.</p>
    <div class="cm-fields">${FIELDS.map(([k, l, st]) => `<label>${esc(l)}<input data-k="${k}" ${st === "text" ? 'type="text"' : `type="number" step="${st}"`} value="${esc(P.s[k] ?? "")}" placeholder="${esc(D[k] ?? CFG.defaults[k])}"></label>`).join("")}<label>Strike already traded today <select data-k="repeat_strike">${opts([["allow", "Sell it again"], ["wait", "Do not repeat: wait for a new strike at ATM"]], P.s.repeat_strike || "allow")}</select></label><label>When max cycles is reached <select data-k="at_max_cycles">${opts([["close", "Close at the next move and stop for the day"], ["hold", "Hold the last straddle, no more migrations"]], P.s.at_max_cycles || "close")}</select></label></div>
    ${recSettingsHtml()}
    <div id="dsReal"></div>
    <p><button id="dsReset" class="cm-btn ghost">Reset to defaults</button> <span id="dsSetMsg" class="cm-mute"></span></p>`;
  $("dsSet").querySelectorAll("[data-k]").forEach((i) => i.onchange = () => {
    if (i.value === "" || i.value === "auto") delete P.s[i.dataset.k]; else P.s[i.dataset.k] = i.type === "number" ? Number(i.value) : i.value;
    save();
    if (i.dataset.k.startsWith("rec_")) { lastLive = ""; buildLive(); buildBt(); }
    else if ($("dsCover")) coverText();
    $("dsSetMsg").textContent = recProblem() || "Saved";
  });
  $("dsReset").onclick = () => { P.s = {}; save(); buildSet(); tab("set"); };
  loadReal();
}

/* ------------------------------------------------------------- Delta Exchange: real-trading settings (saved on the server, not in this browser) */
async function loadReal() {
  const r = await api("/api/real");
  const el = $("dsReal");
  if (!el) return;
  if (!r.ok) { el.innerHTML = `<h4>Delta Exchange: real trading</h4><p class="cm-warn">${esc(r.error)}</p>`; return; }
  renderReal(r);
}

function renderReal(r, note = "") {
  const el = $("dsReal");
  if (!el) return;
  const coin = (c) => {
    const v = r.coins[c] || {}, need = r.missing[c];
    return `<h4>${c} limits</h4><div class="cm-fields" data-coin="${c}">
      <label>Real trading for ${c}<select data-r="enabled">${opts([["off", "OFF"], ["on", "ON"]], v.enabled ? "on" : "off")}</select></label>
      ${Object.entries(r.limits).map(([k, l]) => `<label>${esc(l.label)} *<input data-r="${k}" type="number" min="${l.min}" max="${l.max}" step="any" value="${esc(v[k] ?? "")}" placeholder="required"></label>`).join("")}
      <label>Order type<select data-r="order_type">${opts([["limit", "Limit (price protected)"], ["market", "Market"]], v.order_type || "limit")}</select></label></div>
      <p class="${need.length ? "cm-mute" : "cm-up"}">${need.length ? `Still needed for ${c}: ${esc(need.join(", "))}.` : `${c}: all required settings are in.`}</p>`;
  };
  el.innerHTML = `<h4>Delta Exchange: real trading (BTC / ETH / XAUT)</h4>
    <p class="cm-warn">Real orders are connected on <b>testnet only</b> (demo money). With a coin switched ON and testnet keys saved, Start and Restart send real orders to Delta testnet; with it OFF they trade on paper. Production orders are refused. Fields marked * are required for a coin that is switched on.</p>
    <p class="cm-mute">Orders are immediate-or-cancel. If one leg does not fill, the other is bought back. Stop does not close an open straddle; Emergency square-off does. Testnet trades are kept apart from the paper history: <a href="/api/paper/cycles?format=csv&book=testnet">testnet cycles CSV</a>.</p>
    <p class="cm-mute">${r.keys_set ? `API key saved (ends ${esc(r.key_hint)}), ${esc(r.environment)}: ${esc(r.base_url)}.` : "No API key saved yet."} The keys are kept on this computer only. Delta only accepts trading keys from IP addresses you have allowed on the key.</p>
    <div class="cm-fields">
      <label>Delta environment<select id="dsEnv">${opts([["testnet", "Testnet (demo money)"], ["production", "Production (real money)"]], r.keys_set ? r.environment : "testnet")}</select></label>
      <label>API key<input id="dsKey" type="password" autocomplete="off" placeholder="${r.keys_set ? "saved: leave blank to keep" : "required"}"></label>
      <label>API secret<input id="dsSecret" type="password" autocomplete="new-password" placeholder="${r.keys_set ? "saved: leave blank to keep" : "required"}"></label></div>
    <p><button id="dsKeySave" class="cm-btn ghost">Save API keys</button> <button id="dsKeyTest" class="cm-btn ghost" ${r.keys_set ? "" : "disabled"}>Test connection</button> <span id="dsKeyMsg" class="cm-mute"></span></p>
    ${COINS.map(coin).join("")}
    <p><label><input id="dsAck" type="checkbox" ${r.risk_ack ? "checked" : ""}> I understand that real trading uses my own money, and that selling options can lose more than the amount put in *</label></p>
    <p><button id="dsRealSave" class="cm-btn">Save real-trading settings</button> <span id="dsRealMsg" class="cm-mute">${esc(note)}</span></p>`;
  $("dsKeySave").onclick = async () => {
    const x = await api("/api/real/keys", { api_key: $("dsKey").value, api_secret: $("dsSecret").value, environment: $("dsEnv").value });
    if (!x.ok) { $("dsKeyMsg").textContent = x.error; return; }
    renderReal(x); $("dsKeyMsg").textContent = "Keys saved. Press Test connection.";
  };
  $("dsKeyTest").onclick = async () => {
    $("dsKeyMsg").textContent = "…";
    const x = await api("/api/real/test", {});
    $("dsKeyMsg").textContent = !x.ok ? x.error : "Connected. " + (x.balances.length ? x.balances.map((b) => `${b.asset} ${num(b.available)} available`).join(", ") : "The wallet is empty.");
  };
  $("dsRealSave").onclick = async () => {
    const body = { risk_ack: $("dsAck").checked, coins: {} };
    el.querySelectorAll("[data-coin]").forEach((box) => {
      const c = (body.coins[box.dataset.coin] = {});
      box.querySelectorAll("[data-r]").forEach((i) => { c[i.dataset.r] = i.dataset.r === "enabled" ? i.value === "on" : i.value; });
    });
    const x = await api("/api/real", body);
    if (!x.ok) { $("dsRealMsg").textContent = x.error; return; }
    renderReal(x, "Saved");
  };
}

/* ------------------------------------------------------------- lifecycle */
function poll() { clearTimeout(timer); if (visible && P.tab === "live") pollLive(); else syncSockets(); }
async function start() {
  const c = await api("/api/config");
  if (!c.ok) { $("dsPanel").innerHTML = `<p class="cm-err">${esc(c.error)}</p>`; return; }
  CFG = c; visible = true; shell(); tab(P.tab);
}
start();
