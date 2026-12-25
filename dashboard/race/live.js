"use strict";
// The live page: races arrive from hftsim/race.py as they happen, and the controls steer the real system.

const PLACES = [[0, "same building"], [35, "New York to London"], [80, "London to Singapore"], [125, "London to Sydney"], [250, "satellite link"]];

let races = [], status = null;
let restUntil = 0, held = false, waiting = null;
const stage = new Player($("stage"), $("clock"), $("slowed"), race => {
  restUntil = performance.now() + 7000;
  headline(verdict(race));
});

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
  $("striphead").textContent = n ? `Every order so far (${n} in ${races.length} races)` : "Every order so far";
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
$("strip").addEventListener("click", e => { const p = nearest(e); if (p) { hold(true); play(p.r); } });

// ---------------------------------------------------------------- running the show
function play(r) {
  $("replay").disabled = false;
  headline(`BTC ${moved(r)}. Who gets there first?`);
  table(r);
  stage.play(r);
}
function next() {
  const last = races[races.length - 1];
  if (!last || (stage.race && last.n <= stage.race.n)) return;
  play(last);
}
function hold(on) { held = on; $("live").checked = !on; }
function frame(now) {
  const busy = stage.film && !stage.film.over;
  if (!busy && !held && now > restUntil && stage.scrub == null && !waiting) next();
  stage.frame(now);
  requestAnimationFrame(frame);
}

// ---------------------------------------------------------------- controls
async function post(path, body) {
  const r = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error(r.status);
}
function done() { waiting = null; $("jump").disabled = false; $("jump").textContent = "Make BTC jump"; }
$("jump").addEventListener("click", async () => {
  $("jump").disabled = true; $("jump").textContent = "BTC is jumping\u2026";
  waiting = {after: races.length ? races[races.length - 1].n : 0, until: performance.now() + 9000};
  hold(false);
  try { await post("/jump", {}); } catch { done(); }
});
$("replay").addEventListener("click", () => stage.race && play(stage.race));
$("live").addEventListener("change", () => hold(!$("live").checked));

const slider = $("distance");
let touched = 0;                        // don't let live status move the slider under the user's hand
function far(v) { $("far").textContent = v === 0 ? "next to the exchange" : `${v} ms each way`; }
slider.addEventListener("input", () => { touched = performance.now(); far(+slider.value); });
slider.addEventListener("change", () => { touched = performance.now(); post("/distance", {ms: +slider.value}).catch(() => { touched = 0; }); });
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
  if (!stage.race && trouble) headline(trouble);
  else if (!stage.race) headline("Waiting for BTC to jump");
  if (waiting && performance.now() > waiting.until) done();
}
function connect() {
  const es = new EventSource("/stream");
  es.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === "hello") {
      if (stage.race && !m.races.some(r => r.t0 === stage.race.t0)) stage.race = stage.film = null;   // the server restarted
      races = m.races; strip(); onStatus(m.status.bots ? m.status : {ready: false, down: ["everything"], bots: {}});
    } else if (m.type === "race") {
      races.push(m.race); if (races.length > 150) races.shift();
      strip();
      if (waiting && m.race.n > waiting.after) { done(); play(m.race); }
    } else onStatus(m);
  };
  es.onerror = () => { $("totals").textContent = "Lost the connection to the race server, trying again."; };
}

addEventListener("resize", strip);
const redraw = () => { stage.drawn = ""; strip(); };
document.fonts.ready.then(redraw);
document.fonts.addEventListener("loadingdone", redraw);
connect();
requestAnimationFrame(frame);
