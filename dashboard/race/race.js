"use strict";
// Plays back races recorded by hftsim/race.py. Every time is in ms since BTC jumped.
// Shared by the live page (live.js) and the online story (story.js).
//
// The fast bot is done in half a millisecond and the slow one needs a hundred, so no single speed or
// scale shows both. The playback starts zoomed in on the first millisecond and keeps zooming out: the
// "now" line stays put while everything that already happened gets squeezed towards the start.

const $ = id => document.getElementById(id);
const FAST = "hft_latarb", SLOW = "retail_arb";
const COINS = ["BNBUSDT", "ETHUSDT", "SOLUSDT"];
const css = name => getComputedStyle(document.documentElement).getPropertyValue("--" + name).trim();
const C = {line: css("line"), soft: css("soft"), rule: css("rule"), fast: css("fast"), slow: css("slow"), track: css("track"),
           lanes: +css("lanes"), room: +css("room"), bibs: css("bibs") === "yes"};           // the look belongs to the stylesheet
const FONT = getComputedStyle(document.body).fontFamily;
const NOW_AT = 0.72;                    // where the now line sits while zooming out
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;

const short = s => s.replace("USDT", "");
const runs = (race, bot) => COINS.map(s => race.bots[bot][s]).filter(Boolean);
const total = (race, bot) => runs(race, bot).reduce((a, r) => a + (r.net || 0), 0);
const money = v => (v < 0 ? "\u2212$" : "$") + (Math.abs(v) < 100 ? Math.abs(v).toFixed(2) : Math.round(Math.abs(v)).toLocaleString("en-US"));
const pct = bp => (bp < 0 ? "\u2212" : "+") + Math.abs(bp / 100).toFixed(2) + "%";
const moved = r => `${r.jump_bp > 0 ? "jumps" : "drops"} ${Math.abs(r.jump_bp / 100).toFixed(2)}%`;
const ms = t => t < 10 ? t.toFixed(2) : t.toFixed(t < 100 ? 1 : 0);
const first = (race, bot, key) => Math.min(...runs(race, bot).map(r => r[key]).filter(v => v != null));

// ---------------------------------------------------------------- playback time
function plan(r) {
  // [seconds into the film, ms since the jump]: linger where something happens, hurry in between
  const saw1 = first(r, FAST, "saw"), in1 = first(r, FAST, "at"), saw2 = first(r, SLOW, "saw");
  const last = Math.max(0, ...runs(r, SLOW).map(x => x.at || 0));
  const end = Math.max(600, last * 1.15);
  const marks = [[0, 0.04]];
  const add = (dt, t) => { const [s, p] = marks[marks.length - 1]; if (isFinite(t) && t > p * 1.05) marks.push([s + dt, t]); };
  add(1.0, saw1 * 0.7);
  add(3.0, Math.max(in1, saw1) * 1.7);
  add(2.2, saw2 * 0.75);
  add(5.5, end);
  return {marks, end, len: marks[marks.length - 1][0]};
}
function timeAt(f, s) {
  if (s <= 0) return f.marks[0][1];
  for (let i = 1; i < f.marks.length; i++) {
    const [s0, t0] = f.marks[i - 1], [s1, t1] = f.marks[i];
    if (s <= s1) return t0 * Math.pow(t1 / t0, (s - s0) / (s1 - s0));
  }
  return f.end;
}

// ---------------------------------------------------------------- drawing
function fit(canvas) {
  const w = canvas.clientWidth, h = canvas.clientHeight, d = devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * d) || canvas.height !== Math.round(h * d)) {
    canvas.width = Math.round(w * d); canvas.height = Math.round(h * d);
  }
  const g = canvas.getContext("2d");
  g.setTransform(d, 0, 0, d, 0, 0);
  g.clearRect(0, 0, w, h);
  return [g, w, h];
}
function text(g, s, x, y, {size = 16, weight = 400, color = C.line, align = "left", halo = false} = {}) {
  g.font = `${weight} ${size}px ${FONT}`; g.textAlign = align; g.textBaseline = "middle";
  if (halo) { g.strokeStyle = C.track; g.lineWidth = 9; g.lineJoin = "round"; g.strokeText(s, x, y); }
  g.fillStyle = color; g.fillText(s, x, y);
  return g.measureText(s).width;
}
function dot(g, x, y, r, color, filled = true) {
  g.beginPath(); g.arc(x, y, r, 0, 7);
  if (filled) { g.fillStyle = color; g.fill(); g.strokeStyle = C.track; g.lineWidth = 2; g.stroke(); }
  else { g.fillStyle = C.track; g.fill(); g.strokeStyle = color; g.lineWidth = 2.5; g.stroke(); }
}
function niceStep(span) {
  const p = Math.pow(10, Math.floor(Math.log10(span / 5)));
  return [1, 2, 5, 10].map(k => k * p).find(s => span / s <= 6);
}

const sides = w => w < 700 ? [14, 48] : [170, C.room];         // room left and right of the plot
function draw(canvas, race, t, axis) {
  const [g, w, h] = fit(canvas);
  const narrow = w < 700, [left, right] = sides(w);
  const laneH = narrow ? 92 : Math.min(104, h * 0.21), lanesTop = h - 2 * laneH - 26, chartH = lanesTop - 14;
  const x = v => left + (w - left - right) * v / axis;
  g.strokeStyle = C.line; g.lineWidth = C.lanes;
  for (let i = 0; i < 3; i++) { g.beginPath(); g.moveTo(0, lanesTop + i * laneH); g.lineTo(w, lanesTop + i * laneH); g.stroke(); }

  // time axis
  const step = niceStep(axis) * (narrow ? 2 : 1);
  for (let v = 0; v <= axis * 1.0001; v += step) {
    g.strokeStyle = C.rule; g.lineWidth = 1;
    g.beginPath(); g.moveTo(x(v), 0); g.lineTo(x(v), lanesTop); g.stroke();
    const s = String(+v.toPrecision(4));
    text(g, v === 0 ? (narrow ? "0" : "BTC jumps") : s + " ms", x(v), h - 10, {size: 14, color: C.soft, align: v === 0 && narrow ? "left" : "center"});
  }
  if (!race) return;

  // prices, as steps, up to now
  const lines = [["BTC", race.leader], ...COINS.map(s => [short(s), race.coins[s] && race.coins[s].path])].filter(l => l[1]);
  const all = lines.flatMap(l => l[1].map(p => p[1]));
  const lo = Math.min(0, ...all), hi = Math.max(0, ...all), pad = (hi - lo) * 0.12 + 0.5;
  const y = bp => 8 + (chartH - 8) * (hi + pad - bp) / (hi - lo + 2 * pad);
  const at = (path, v) => { let bp = 0; for (const p of path) { if (p[0] > v) break; bp = p[1]; } return bp; };
  g.strokeStyle = C.rule; g.lineWidth = 1; g.beginPath(); g.moveTo(narrow ? 0 : left - 60, y(0)); g.lineTo(w - right, y(0)); g.stroke();
  if (!narrow) text(g, "price before", left - 66, y(0), {size: 14, color: C.soft, align: "right"});
  const tips = [];
  for (const [name, path] of lines.slice().reverse()) {
    const btc = name === "BTC";
    let bp = at(path, -0.001);
    g.beginPath(); g.moveTo(narrow ? 0 : left - 60, y(btc ? 0 : bp));
    if (btc) { g.lineTo(x(0), y(0)); bp = at(path, 0); g.lineTo(x(0), y(bp)); }
    for (const [pt, v] of path) {
      if (pt <= 0) continue;
      if (pt > t) break;
      g.lineTo(x(pt), y(bp)); g.lineTo(x(pt), y(v)); bp = v;
    }
    g.lineTo(x(t), y(bp));
    g.strokeStyle = C.line; g.lineWidth = btc ? 4.5 : 2; g.lineJoin = "miter"; g.stroke();
    tips.push({name, y: y(bp), btc});
  }
  // names ride at the end of the lines, pushed apart where they would overlap
  tips.sort((a, b) => a.y - b.y);
  for (let i = 1; i < tips.length; i++) tips[i].y = Math.max(tips[i].y, tips[i - 1].y + 18);
  const over = tips.length ? tips[tips.length - 1].y - (chartH - 4) : 0;
  if (over > 0) tips.forEach(p => { p.y -= over; });
  // where each coin closes the gap: from here on the old price is gone
  for (const s of COINS) {
    const c = race.coins[s];
    if (narrow || !c || c.caught_ms == null || c.caught_ms > t || x(c.caught_ms) - x(0) < 60) continue;
    text(g, `${short(s)} follows`, x(c.caught_ms) + 7, y(c.to / 2), {size: 15, halo: true});
  }
  for (const p of tips) text(g, p.btc && !narrow ? `BTC ${pct(at(race.leader, t))}` : p.name, x(t) + 8, p.y, {size: p.btc ? 19 : 16, weight: p.btc ? 700 : 400, halo: true});

  // now
  g.strokeStyle = C.line; g.lineWidth = 1; g.beginPath(); g.moveTo(x(t), 0); g.lineTo(x(t), h - 24); g.stroke();

  lane(g, race, FAST, C.fast, "1", "Fast bot", "same building", lanesTop, laneH, {t, x, left, narrow, w, right});
  const far = race.each_way != null ? `about ${Math.round(race.each_way)} ms away` : "far away";
  lane(g, race, SLOW, C.slow, "2", "Slow bot", far, lanesTop + laneH, laneH, {t, x, left, narrow, w, right});

  // the trades, on the price they got
  for (const [bot, color] of [[FAST, C.fast], [SLOW, C.slow]])
    for (const r of runs(race, bot))
      if (r.filled && r.at != null && r.at <= t && r.fill_bp != null) dot(g, x(r.at), y(r.fill_bp), 6.5, color);
}

function lane(g, race, bot, color, bib, name, where, top, height, {t, x, left, narrow, w, right}) {
  const mid = top + (narrow ? height * 0.62 : height / 2), rs = runs(race, bot);
  if (!narrow) {
    if (C.bibs) text(g, bib, 6, mid, {size: 58, weight: 700, color});
    text(g, name, C.bibs ? 48 : 0, mid - 11, {size: 19, weight: 700});
    text(g, where, C.bibs ? 48 : 0, mid + 11, {size: 14, color: C.soft});
  }
  if (!rs.length) { text(g, (narrow ? name + " " : "") + "sat this one out", left + 12, mid, {color: C.soft}); return; }
  const saw = first(race, bot, "saw"), sent = first(race, bot, "sent"), arrived = rs.filter(r => r.at != null && r.at <= t);
  const lastIn = Math.max(...rs.map(r => r.at || 0)), head = Math.min(t, lastIn || t);
  const seg = (a, b, width, dash) => {
    if (b <= a) return;
    g.setLineDash(dash); g.strokeStyle = color; g.lineWidth = width; g.beginPath(); g.moveTo(x(a), mid); g.lineTo(x(b), mid); g.stroke(); g.setLineDash([]);
  };
  seg(0, Math.min(head, saw), 3, [3, 6]);              // the price is on its way to the bot
  if (head > saw) seg(saw, head, 7, []);               // the bot knows, its orders are going out
  let say = "hasn\u2019t heard yet";
  if (t >= saw) say = "sees the jump";
  if (t >= sent) say = "orders on the way";
  if (arrived.length === rs.length) {
    const got = arrived.filter(r => r.filled).length;
    say = `in at ${ms(first(race, bot, "at"))} ms, ` + (got === rs.length ? (got === 1 ? "got its trade" : `got all ${got}`) : got ? `got ${got} of ${rs.length}` : "too late, got nothing");
  }
  if (arrived.length < rs.length) dot(g, x(head), mid, 9, color);
  // one mark per order; three orders leave together, so stack them
  const marks = COINS.map(s => [s, race.bots[bot][s]]).filter(m => m[1] && m[1].at != null && m[1].at <= t);
  const gap = Math.min(24, height * 0.25), n = COINS.length;
  const labels = Math.max(x(head), ...marks.map(m => x(m[1].at))) + 13;      // names line up, clear of the bar
  let edge = x(head) + 16;
  for (const [s, r] of marks) {
    const my = mid + (COINS.indexOf(s) - (n - 1) / 2) * gap;
    dot(g, x(r.at), my, 6.5, color, r.filled > 0);
    const label = short(s) + (r.filled ? "" : " missed");
    if (labels + 85 > w) text(g, label, x(r.at) - 13, my, {size: 14, halo: true, align: "right"});      // no room on the right
    else edge = Math.max(edge, labels + text(g, label, labels, my, {size: 14, halo: true}) + 16);
  }
  if (narrow) text(g, `${name}: ${say}`, 0, top + 16, {size: 15, weight: 600});
  else if (w - edge > 215) text(g, say, edge, mid, {size: 19, weight: 600, halo: true});
  else text(g, say, x(0) + 10, top + 15, {size: 16, weight: 600, halo: true});
}

// ---------------------------------------------------------------- the words
function verdict(r) {
  const f = total(r, FAST), s = total(r, SLOW), fr = runs(r, FAST), sr = runs(r, SLOW);
  if (!sr.length) return `The slow bot sat this one out. The fast bot made ${money(f)}.`;
  if (!fr.length) return `The fast bot sat this one out. The slow bot made ${money(s)}.`;
  // everything runs on one ordinary computer, and now and then it stalls
  if (first(r, FAST, "at") > 20) return `The computer stalled: even the fast bot needed ${ms(first(r, FAST, "at"))} ms.`;
  const missed = COINS.filter(c => r.bots[SLOW][c] && !r.bots[SLOW][c].filled).map(short);
  const made = v => v < 0 ? `lost ${money(-v)}` : `made ${money(v)}`;
  if (missed.length === sr.length) return `Too late for everything. The fast bot ${made(f)}, the slow bot got nothing.`;
  if (missed.length) return `The slow bot missed ${missed.join(" and ")}. Fast ${made(f)}, slow ${made(s)}.`;
  return s > f ? `Speed didn\u2019t pay this time. Fast ${made(f)}, slow ${made(s)}.` : `Slow, but in time. Fast ${made(f)}, slow ${made(s)}.`;
}

// ---------------------------------------------------------------- one race on one canvas
class Player {
  constructor(canvas, clock, slowed, onOver) {
    Object.assign(this, {canvas, clock, slowed, onOver, race: null});
    this.film = null;                   // {marks, len, end, started} while playing
    this.shown = 0;                     // time on screen
    this.scrub = null;                  // time under the pointer, once the race is over
    this.drawn = "";                    // skip identical frames: the live page shares its machine with the bots
    canvas.addEventListener("pointermove", e => {
      if (!this.film || !this.film.over) return;
      const w = canvas.clientWidth, [left, right] = sides(w);
      this.scrub = Math.max(0, Math.min(1, (e.clientX - canvas.getBoundingClientRect().left - left) / (w - left - right))) * this.film.end;
    });
    canvas.addEventListener("pointerleave", () => { this.scrub = null; });
  }
  play(race) {
    this.race = race; this.scrub = null; this.drawn = "";
    this.film = {...plan(race), started: performance.now()};
    if (calm) this.finish();
  }
  finish() {
    this.shown = this.film.end; this.film.over = true;
    this.slowed.textContent = matchMedia("(hover: none)").matches ? "drag across the chart to rewind" : "point at the chart to rewind";
    this.onOver(this.race);
  }
  frame(now) {
    const film = this.film;
    if (film && !film.over) {
      const s = (now - film.started) / 1000;
      this.shown = timeAt(film, s);
      const rate = (timeAt(film, s + 0.05) - this.shown) / 50;   // market ms per real ms
      this.slowed.textContent = rate > 0 ? `slowed down ${Number((1 / rate).toPrecision(2)).toLocaleString("en-US")} times` : "\u00a0";
      if (s >= film.len) this.finish();
    }
    const t = this.scrub ?? this.shown;
    const axis = !film ? 1 : film.over ? film.end : Math.min(film.end, t / NOW_AT);
    const key = [t, axis, this.canvas.clientWidth, this.canvas.clientHeight, devicePixelRatio].join();
    if (key !== this.drawn) { this.drawn = key; draw(this.canvas, this.race, t, axis); }
    this.clock.textContent = `${ms(t)} ms`;
  }
}
