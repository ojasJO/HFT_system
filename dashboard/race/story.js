"use strict";
// The online story: the slow bot moves further away at every stop, with recorded races at each one
// (races.json, made by hftsim/demo.py). The races themselves are drawn by race.js, like on the live page.

const STOPS = [
  [0, "In the same building", "Both bots hear about the jump within a few milliseconds. The slow one still takes the ordinary route in, so it usually lands just behind."],
  [35, "New York to London", "The news and the order each need about 35 ms. No coin has followed BTC yet when the slow order lands, so most of the old prices are still there."],
  [80, "London to Singapore", "Now the round trip takes longer than BNB waits. By the time the slow order lands, BNB has moved."],
  [125, "London to Sydney", "ETH is slipping away too. SOL, the last coin to follow, is the only one left to catch."],
  [250, "Over a satellite", "There and back takes half a second. Every coin has moved before the order arrives."],
];
const players = [];

function stop([distance, title, why], races) {
  const part = $("stop").content.cloneNode(true), get = q => part.querySelector(q);
  const now = get(".now"), box = get(".race");
  get("h2").textContent = distance ? `${title}, ${distance}\u00a0ms\u00a0away` : title;
  get(".gap").style.setProperty("--far", distance / 250);
  get(".why").textContent = why;
  const [got, sent] = trades(races);
  get(".score").innerHTML = `<b>${got} of ${sent} trades</b>That is what the slow bot got over all ${races.length} races here. ` +
    `It made ${made(races, SLOW)}, the fast bot ${made(races, FAST)}.`;
  let i = 0;
  const player = new Player(get("canvas"), get(".clock"), get(".slowed"), race => { now.textContent = verdict(race); });
  player.start = () => {
    now.textContent = `BTC ${moved(races[i])}. Who still gets the old price?`;
    player.play(races[i]);
    box.scrollIntoView({block: "nearest", behavior: calm ? "auto" : "smooth"});
  };
  get(".again").addEventListener("click", player.start);
  get(".other").addEventListener("click", () => { i = (i + 1) % races.length; player.start(); });
  players.push(player);
  $("stops").append(part);
}
const trades = races => {
  const orders = races.flatMap(r => runs(r, SLOW));
  return [orders.filter(o => o.filled).length, orders.length];
};
const made = (races, bot) => money(races.reduce((sum, r) => sum + total(r, bot), 0));

function summary(tape) {
  for (const {ms: distance, races} of tape.distances) {
    const [got, sent] = trades(races), tr = $("rows").insertRow();
    tr.insertCell().textContent = distance ? `${distance} ms away` : "Same building";
    tr.insertCell().innerHTML = `<i class="bar" style="width:${got / sent * 60}%"></i>${got} of ${sent}`;
    for (const bot of [SLOW, FAST]) { const td = tr.insertCell(); td.className = "r"; td.textContent = made(races, bot); }
  }
  const all = tape.distances.flatMap(d => d.races), left = tape.distances.reduce((n, d) => n + d.left_out, 0);
  const stalled = all.filter(r => first(r, FAST, "at") > 20).length;
  const day = new Date(tape.recorded + "T12:00").toLocaleDateString("en-GB", {day: "numeric", month: "long", year: "numeric"});
  $("how").textContent = `Recorded from the running system on ${day}: ${tape.distances[0].races.length} races in a row at each stop, not picked by hand. ` +
    `${left} more were left out because BTC jumped again before the coins had followed, or neither bot traded.` +
    (stalled ? ` In ${stalled} of the ${all.length} races the computer stalled for a moment; the page says so when they play.` : "");
}

function frame(now) {
  for (const p of players) if (p.visible) p.frame(now);
  requestAnimationFrame(frame);
}
async function open() {
  let tape;
  try {
    const answer = await fetch("races.json");
    if (!answer.ok) throw new Error(answer.status);
    tape = await answer.json();
  } catch { $("recorded").textContent = "The recorded races didn\u2019t load. Try reloading the page."; return; }
  for (const s of STOPS) stop(s, tape.distances.find(d => d.ms === s[0]).races);
  summary(tape);
  // a race starts the first time most of it is on screen
  const watch = new IntersectionObserver(seen => seen.forEach(e => {
    const p = players.find(p => p.canvas === e.target);
    p.visible = e.isIntersecting;
    if (e.intersectionRatio >= 0.7 && !p.race) p.start();
  }), {threshold: [0, 0.7]});
  players.forEach(p => watch.observe(p.canvas));
  document.fonts.addEventListener("loadingdone", () => players.forEach(p => { p.drawn = ""; }));
  requestAnimationFrame(frame);
}
open();
