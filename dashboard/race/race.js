"use strict";
// Plays back races recorded by hftsim/race.py. Every time is in ms since BTC jumped.
//
// The fast bot is done in half a millisecond and the slow one needs a hundred, so no single speed or
// scale shows both. The playback starts zoomed in on the first millisecond and keeps zooming out: the
// "now" line stays put while everything that already happened gets squeezed towards the start.

const $ = id => document.getElementById(id);
const TAPE = document.documentElement.dataset.races;     // only in the demo: a file of recorded races to play
const FAST = "hft_latarb", SLOW = "retail_arb";
const COINS = ["BNBUSDT", "ETHUSDT", "SOLUSDT"];
const C = {line: "#fff", soft: "rgba(255,255,255,.84)", rule: "rgba(255,255,255,.38)", fast: "#ffd60a", slow: "#160b08", track: "#b8402a"};
const FONT = getComputedStyle(document.body).fontFamily;
const PLACES = [[0, "same building"], [35, "New York to London"], [80, "London to Singapore"], [125, "London to Sydney"], [250, "satellite link"]];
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

let races = [], race = null, status = null, tape = null;
let film = null;                        // {marks, len, end, started} while playing
let shown = 0, scrub = null;            // time on screen; time under the pointer once the race is over
let restUntil = 0, held = false, waiting = null;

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

const sides = w => w < 700 ? [14, 48] : [170, 116];         // room left and right of the plot
function draw(t, axis) {
  const [g, w, h] = fit($("stage"));
  const narrow = w < 700, [left, right] = sides(w);
  const laneH = narrow ? 92 : Math.min(104, h * 0.21), lanesTop = h - 2 * laneH - 26, chartH = lanesTop - 14;
  const x = v => left + (w - left - right) * v / axis;
  g.strokeStyle = C.line; g.lineWidth = 3;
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

  lane(g, FAST, C.fast, "1", "Fast bot", "same building", lanesTop, laneH, {t, x, left, narrow, w, right});
  const far = race.each_way != null ? `about ${Math.round(race.each_way)} ms away` : "far away";
  lane(g, SLOW, C.slow, "2", "Slow bot", far, lanesTop + laneH, laneH, {t, x, left, narrow, w, right});

  // the trades, on the price they got
  for (const [bot, color] of [[FAST, C.fast], [SLOW, C.slow]])
    for (const r of runs(race, bot))
      if (r.filled && r.at != null && r.at <= t && r.fill_bp != null) dot(g, x(r.at), y(r.fill_bp), 6.5, color);
}

function lane(g, bot, color, bib, name, where, top, height, {t, x, left, narrow, w, right}) {
  const mid = top + (narrow ? height * 0.62 : height / 2), rs = runs(race, bot);
  if (!narrow) {
    text(g, bib, 6, mid, {size: 58, weight: 700, color});
    text(g, name, 48, mid - 11, {size: 19, weight: 700});
    text(g, where, 48, mid + 11, {size: 14, color: C.soft});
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
    edge = Math.max(edge, labels + text(g, short(s) + (r.filled ? "" : " missed"), labels, my, {size: 14, halo: true}) + 16);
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
function headline(s) { if ($("headline").textContent !== s) $("headline").textContent = s; }

function table(r) {
  const cell = (tr, s, cls) => { const td = document.createElement("td"); td.textContent = s; td.className = cls; tr.append(td); };
  const body = $("rows"); body.replaceChildren();
  for (const s of COINS) {
    const tr = document.createElement("tr"), c = r.coins[s];
    cell(tr, short(s), "");
    cell(tr, c && c.caught_ms != null ? `${Math.round(c.caught_ms)} ms` : "it didn\u2019t", "r");
    for (const b of [FAST, SLOW]) {
      const x = r.bots[b][s];
      cell(tr, x && x.at != null ? `${ms(x.at)} ms` : "\u2013", "r g");
      cell(tr, !x ? "no order" : !x.filled ? "missed" : x.net == null ? "still open" : money(x.net), "r");
    }
    body.append(tr);
  }
  const tr = document.createElement("tr"); tr.className = "sum";
  cell(tr, "Total", ""); cell(tr, "", "");
  for (const b of [FAST, SLOW]) { cell(tr, "", "g"); cell(tr, money(total(r, b)), "r"); }
  body.append(tr);
  $("raceno").textContent = `Race ${r.n}: BTC ${moved(r)}`;
}

// ---------------------------------------------------------------- every order so far
let spots = [];
function strip() {
  const [g, w, h] = fit($("strip"));
  const left = 46, right = 12, bottom = h - 24, row = bottom / 3;
  const far = Math.max(450, ...races.flatMap(r => runs(r, SLOW).map(x => x.at || 0)));
  const top = Math.ceil(far / 100) * 100, x = v => left + (w - left - right) * v / top;
  const step = top > 600 || w < 480 ? 200 : 100;
  for (let v = 0; v <= top; v += step) text(g, v ? `${v}` : "0 ms", x(v), h - 9, {size: 14, color: C.soft, align: v === top ? "right" : "center"});
  spots = [];
  COINS.forEach((s, i) => {
    const y = row * (i + 0.5);
    text(g, short(s), 0, y, {size: 17, weight: 600});
    g.strokeStyle = C.rule; g.lineWidth = 1; g.beginPath(); g.moveTo(left, y); g.lineTo(w - right, y); g.stroke();
    const caught = races.map(r => r.coins[s] && r.coins[s].caught_ms).filter(v => v != null).sort((a, b) => a - b);
    if (caught.length) {
      const m = x(caught[caught.length >> 1]);
      g.strokeStyle = C.line; g.lineWidth = 3; g.beginPath(); g.moveTo(m, y - row * 0.4); g.lineTo(m, y + row * 0.4); g.stroke();
    }
    for (const r of races) for (const [bot, color] of [[SLOW, C.slow], [FAST, C.fast]]) {
      const o = r.bots[bot][s];
      if (!o || o.at == null) continue;
      const py = y + ((r.n * 7) % 5 - 2) * row * 0.12;         // spread out so dots don't hide each other
      dot(g, x(o.at), py, 5.5, color, o.filled > 0);
      spots.push({x: x(o.at), y: py, r, s, o, bot});
    }
  });
  const n = races.reduce((a, r) => a + runs(r, FAST).length + runs(r, SLOW).length, 0);
  const every = TAPE ? "Every recorded order at this distance" : "Every order so far";
  $("striphead").textContent = n ? `${every} (${n} in ${races.length} races)` : every;
}
const nearest = e => {
  const b = $("strip").getBoundingClientRect(), px = e.clientX - b.left, py = e.clientY - b.top;
  let best = null, d = 18;
  for (const p of spots) { const q = Math.hypot(p.x - px, p.y - py); if (q < d) { d = q; best = p; } }
  return best;
};
$("strip").addEventListener("pointermove", e => {
  const p = nearest(e), tip = $("tip");
  tip.hidden = !p; $("strip").style.cursor = p ? "pointer" : "";
  if (!p) return;
  tip.textContent = `${p.bot === FAST ? "Fast bot" : "Slow bot"}, ${short(p.s)}: in at ${ms(p.o.at)} ms, ${!p.o.filled ? "missed" : p.o.net == null ? "still open" : "made " + money(p.o.net)}\nClick to watch race ${p.r.n}`;
  tip.style.left = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8) + "px"; tip.style.top = e.clientY + 16 + "px";
});
$("strip").addEventListener("pointerleave", () => { $("tip").hidden = true; });
$("strip").addEventListener("click", e => { const p = nearest(e); if (p) { hold(true); play(p.r); lookUp(); } });

// ---------------------------------------------------------------- running the show
function play(r) {
  race = r; scrub = null; drawn = ""; film = {...plan(r), started: performance.now()};
  $("replay").disabled = false;
  headline(`BTC ${moved(r)}. Who gets there first?`);
  table(r);
  if (calm) finish();
}
function finish() {
  shown = film.end; film = {...film, over: true}; restUntil = performance.now() + 7000;
  headline(verdict(race)); $("slowed").textContent = matchMedia("(hover: none)").matches ? "drag across the chart to rewind" : "point at the chart to rewind";
}
function next() {
  const last = races[races.length - 1];
  if (!last) return;
  if (tape) return play(races[(races.indexOf(race) + 1) % races.length]);     // round and round
  if (race && last.n <= race.n) return;
  play(last);
}
function hold(on) { held = on; $("live").checked = !on; }

let drawn = "";                         // skip identical frames: this machine is busy trading

function frame(now) {
  if (film && !film.over) {
    const s = (now - film.started) / 1000;
    shown = timeAt(film, s);
    const rate = (timeAt(film, s + 0.05) - shown) / 50;          // market ms per real ms
    $("slowed").textContent = rate > 0 ? `slowed down ${Number((1 / rate).toPrecision(2)).toLocaleString("en-US")} times` : "\u00a0";
    if (s >= film.len) finish();
  } else if (!held && now > restUntil && scrub == null && !waiting) next();
  const t = scrub ?? shown;
  const axis = !film ? 1 : film.over ? film.end : Math.min(film.end, t / NOW_AT);
  const key = [t, axis, race && race.n, $("stage").clientWidth, $("stage").clientHeight, devicePixelRatio].join();
  if (key !== drawn) { drawn = key; draw(t, axis); }
  $("clock").textContent = `${ms(t)} ms`;
  requestAnimationFrame(frame);
}
$("stage").addEventListener("pointermove", e => {
  if (!film || !film.over) return;
  const w = $("stage").clientWidth, [left, right] = sides(w);
  scrub = Math.max(0, Math.min(1, (e.clientX - $("stage").getBoundingClientRect().left - left) / (w - left - right))) * film.end;
});
$("stage").addEventListener("pointerleave", () => { scrub = null; });

// ---------------------------------------------------------------- controls
async function post(path, body) {
  const r = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error(r.status);
}
function done() { waiting = null; $("jump").disabled = false; $("jump").textContent = "Make BTC jump"; }
$("jump").addEventListener("click", async () => {
  if (TAPE) { next(); return lookUp(); }
  $("jump").disabled = true; $("jump").textContent = "BTC is jumping\u2026";
  waiting = {after: races.length ? races[races.length - 1].n : 0, until: performance.now() + 9000};
  hold(false);
  try { await post("/jump", {}); } catch { done(); }
});
$("replay").addEventListener("click", () => { if (race) { play(race); lookUp(); } });
$("live").addEventListener("change", () => hold(!$("live").checked));

const slider = $("distance");
let touched = 0;                        // don't let live status move the slider under the user's hand
function far(v) {
  const place = TAPE && v ? ", " + nearestPlace(v)[1] : "";
  $("far").textContent = v === 0 ? "next to the exchange" : `${v} ms each way${place}`;
}
const nearestPlace = v => PLACES.reduce((a, b) => Math.abs(b[0] - v) < Math.abs(a[0] - v) ? b : a);
slider.addEventListener("input", () => {
  if (TAPE) { choose(nearestPlace(+slider.value)[0]); return lookUp(); }       // only these distances were recorded
  touched = performance.now(); far(+slider.value);
});
slider.addEventListener("change", () => {
  if (TAPE) return;
  touched = performance.now(); post("/distance", {ms: +slider.value}).catch(() => { touched = 0; });
});
for (const [v, name] of PLACES) {
  const b = document.createElement("button");
  b.textContent = name; b.style.left = v / 2.5 + "%"; b.type = "button";
  b.addEventListener("click", () => { slider.value = v; slider.dispatchEvent(new Event("input")); slider.dispatchEvent(new Event("change")); });
  $("places").append(b);
}

function onStatus(s) {
  status = s;
  if (s.orders_ms != null && performance.now() - touched > 3000) {
    const v = Math.round(((s.prices_ms ?? s.orders_ms) + s.orders_ms) / 2);
    slider.value = v; far(v);
  }
  const bots = Object.values(s.bots), pnl = b => s.bots[b] && s.bots[b].pnl;
  const trouble = !s.ready ? `No data from: ${s.down.join(", ")}. Is the simulation running?` : s.paused ? "The price feed is paused." :
    bots.some(b => !b.up) ? "One of the bots is stopped, so races can\u2019t be compared." : "";
  $("totals").textContent = trouble || `Since the start the fast bot has ${money(pnl(FAST) || 0)} and the slow bot ${money(pnl(SLOW) || 0)}, after fees.`;
  if (!race && trouble) headline(trouble);
  else if (!race) headline("Waiting for BTC to jump");
  if (waiting && performance.now() > waiting.until) done();
}
function connect() {
  const es = new EventSource("/stream");
  es.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === "hello") {
      if (race && !m.races.some(r => r.t0 === race.t0)) { race = null; film = null; }   // the server restarted
      races = m.races; strip(); onStatus(m.status.bots ? m.status : {ready: false, down: ["everything"], bots: {}});
    } else if (m.type === "race") {
      races.push(m.race); if (races.length > 150) races.shift();
      strip();
      if (waiting && m.race.n > waiting.after) { done(); play(m.race); }
    } else onStatus(m);
  };
  es.onerror = () => { $("totals").textContent = "Lost the connection to the race server, trying again."; };
}

// ---------------------------------------------------------------- the demo: recorded races, no server
function lookUp() {                     // on a phone the controls are below the track: scroll back to the action
  if (TAPE) $("stage").scrollIntoView({block: "nearest", behavior: calm ? "auto" : "smooth"});
}
async function openTape() {
  try {
    const answer = await fetch(TAPE);
    if (!answer.ok) throw new Error(answer.status);
    tape = await answer.json();
  } catch { headline("The recorded races didn\u2019t load. Try reloading the page."); return; }
  choose(125);
}
function choose(distance) {
  slider.value = distance;
  const d = tape && tape.distances.find(d => d.ms === distance);
  if (!d || d.races === races) return;
  races = d.races; far(distance); strip(); next();
  const made = bot => money(races.reduce((sum, r) => sum + total(r, bot), 0));
  $("totals").textContent = `Over these ${races.length} races the fast bot made ${made(FAST)} and the slow bot ${made(SLOW)}, after fees.`;
  const day = new Date(tape.recorded + "T12:00").toLocaleDateString("en-GB", {day: "numeric", month: "long", year: "numeric"});
  $("recorded").textContent = `Recorded from the running system on ${day}: ${races.length} races in a row at each distance, not picked by hand.` +
    (d.left_out ? ` ${d.left_out} more at this distance were left out, because BTC jumped again before the coins had followed or neither bot traded.` : "");
}
if (TAPE) slider.addEventListener("keydown", e => {        // one press, one place (a normal step would snap back)
  const step = {ArrowRight: 1, ArrowUp: 1, PageUp: 1, ArrowLeft: -1, ArrowDown: -1, PageDown: -1}[e.key];
  if (!step) return;
  e.preventDefault();
  const to = PLACES[PLACES.indexOf(nearestPlace(+slider.value)) + step];
  if (to) { choose(to[0]); lookUp(); }
});

addEventListener("resize", strip);
const redraw = () => { drawn = ""; strip(); };
document.fonts.ready.then(redraw);
document.fonts.addEventListener("loadingdone", redraw);
if (TAPE) openTape(); else connect();
requestAnimationFrame(frame);
