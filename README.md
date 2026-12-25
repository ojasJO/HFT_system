# HFT market simulation

[![tests](https://github.com/ojasJO/HFT_system/actions/workflows/tests.yml/badge.svg)](https://github.com/ojasJO/HFT_system/actions/workflows/tests.yml)

A small but complete electronic market, built to show *why* speed matters and *to whom*. A feed
server replays market data, a relay carries it to remote clients over a WAN link, an exchange matches
orders, and slow **retail** clients compete with colocated **high-frequency** clients (a market
maker, a latency arbitrageur, a pairs trader). Every machine has its own operator console, and the
same code runs as live processes, as Docker containers with real network delay, or as a seeded
backtest for experiments.

Plain Python + ZeroMQ, one process per node.

![the race: a fast and a slow bot chase the same price jump](docs/img/race.gif)

*Two bots, same code, same settings. One sits next to the exchange, the other about as far away as
London is from Sydney. BTC jumps and the other coins follow a moment later: who still gets the old
price? Every time and every dollar was recorded from the running system (`hftsim/race.py`).*

**[Watch the races in your browser](https://ojasjo.github.io/HFT_system/)**: nothing to install, works on a
phone. Scroll down and the slow bot moves further away at every stop, from the same building to a satellite
link, with real recorded races at each one.

**Highlights**
* **Matching engine:** price-time order book of per-level FIFO queues, ~118k orders/s with a p99 of
  32 µs, flat from 1k to 50k resting orders (50-100x the first version, same fills). Checked by
  randomized tests against a reference book in CI.
* **Real network:** in Docker each node is a container; the WAN path is shaped by the kernel with
  `tc netem`, which exposes TCP head-of-line blocking (40 ms setting → 59 ms median).
* **Reproducible experiments:** one seed = one exact run. Latency sweeps show the market maker
  loses ~$580 per 5 min going from 0.1 to 1 ms and turns unprofitable around 20 ms, while the
  latency arb only fades as its latency approaches the 150-400 ms lead-lag it trades
  ([research/RESULTS.md](research/RESULTS.md)).
* **The race** (http://localhost:8512): make BTC jump, drag the slow bot anywhere from the same
  building to a satellite link, and watch which trades it still gets.
* **11 operator consoles**, each looking like the software that machine would actually run.

![market maker engineering console](docs/img/hft_mm.png)
*The market maker's engineering console: latency percentiles and tick-to-trade histogram, order flow,
risk, its quotes against the market on four books, every order's lifecycle, and why it acted.*

```
                      colocated (~0.4 ms)
   data/*.csv  ──►  FEED :5555 ─────────────────────────┬──────────► HFT agents ──┐
   (replayed)        │                                  │            (mm, latarb, │ orders
                     │                                  ▼             statarb)    │ ~0.1 ms
                     │                            EXCHANGE :5557 ◄────────────────┘
                     ▼                            matching engine
                   RELAY :5556  (+40 ms ± jitter,       ▲   │
                     │          0.1 % packet loss)       │   └── TEL/FILL :5558 ──► DASHBOARD
                     ▼                                   │
                retail agents ───────────────────────────┘ orders ~30 ms
                (momo, dips, twap)

   CONSOLES ──► :5560 ctlbus :5561 ──► every node (pause, shock, outage, halt, kill, orders, ...)
```

## Quick start

**One machine** (Windows: or just double-click `start.bat`, which also creates the venv):
```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python run.py
```
That starts every node, opens the race page (port 8512) and one tab per machine (ports
8501-8511), and after ~20 s prints a health check: ticks per second at the feed and after the relay, latency, and for every agent
whether it is connected, running, getting fresh market data and actually trading. Ctrl+C stops it.

**Two laptops** on the same network: the colo laptop runs the data centre, and prints the exact
command for the other one.
```powershell
.venv\Scripts\python run.py --role colo                                  # laptop A
.venv\Scripts\python run.py --role clients --colo <A's ip> --key <key>   # laptop B, as printed by A
```

**Docker**, every node in its own container with real network delay: `docker compose up --build`.

**Is it working?** `python -m hftsim.health` from any machine that can reach the nodes, any time
(exit code 0 = all OK, `--watch` to keep checking). A component that crashes is restarted by
`run.py` (Docker restarts its containers), and the others reconnect to it by themselves.

Other options: `python run.py --help` (`--speed 2` replays twice as fast, `--all-in-one` gives a
single console with a session list, `--only ctlbus feed ui-feed` starts a subset). Logs: `logs/`.

## The components

| file | what it does |
|---|---|
| `hftsim/datagen.py` | Generates a synthetic market (BTC, ETH, SOL, BNB) with structure a fast trader can exploit (see below). Same CSV format as `legacy/data_recorder/rec.py`, so real Binance recordings work too. |
| `hftsim/feed.py` | Replays the CSVs in time order at real speed (or `--speed x`), stamps each message with a global sequence number and a send timestamp `tf`, publishes on :5555. |
| `hftsim/relay.py` | Subscribes to the feed and republishes on :5556 after a delay of 40 ± 15 ms with 0.1 % drops. This is the WAN hop retail clients sit behind. The link is FIFO (jitter bunches messages, never reorders them), so seq gaps = dropped messages. |
| `hftsim/exchange.py` | Order gateway, matching engine, clearing and telemetry (details below). |
| `hftsim/book.py` | One side of the order book: price levels, each a FIFO queue (price-time priority). |
| `hftsim/control.py` | The control bus: how the console sends commands to every node, and how nodes acknowledge them. |
| `hftsim/agents/base.py` | Everything a client needs: market data subscription (feed or relay, depending on tier), order entry over a DEALER socket, order/position tracking from exec reports, heartbeats. |
| `hftsim/agents/retail.py`, `hft.py` | The six strategies. |
| `dashboard/` | The Streamlit ops console (see below). `mock_pub.py` fakes the market for UI work. |
| `run.py` | Starts every component as its own process. |

### The synthetic market
* BTC follows a random walk with occasional jumps. It is the leader.
* Each alt = β · BTC(t − lag) + a mean-reverting (Ornstein–Uhlenbeck) spread. ETH lags by 250 ms,
  SOL by 400 ms, BNB by 150 ms.
  * The **lag** is the latency-arbitrage opportunity: once BTC jumps, you know where ETH is going.
  * The **mean-reverting spread** is the statistical-arbitrage opportunity.
* Quotes are conflated (only sent when the mid moves ≥ 0.25 bp, plus heartbeats), and trades
  arrive as a Poisson process at the bid/ask.

### The exchange
* **Gateway latency.** On LOGIN an agent says whether it is `hft` or `retail`. The exchange delays
  every incoming order and every outgoing report by that tier's one-way latency (0.1 ms vs 30 ms).
  Like TCP, a link never reorders messages, so a cancel can't overtake its own order.
* **Matching.** Each symbol has an internal limit order book with price-time priority. The outside
  market (the replayed feed BBO) is treated as extra liquidity. A marketable order takes whichever
  is better, the internal book or the outside quote. Outside size is used up until the next quote
  arrives. Self-trades are prevented.
* **Outside flow.** When the outside market quotes or trades *through* a resting internal order,
  that order is filled at its own limit price against counterparty `EXT`. This is how stale orders
  get picked off.
* **Clearing.**
  * Cash, positions, taker fee 1 bp, maker rebate 0.2 bp.
  * PnL is marked to the feed mid.
  * A per-symbol position limit is enforced (REJ).
* **Markouts.** For every fill the exchange records where the mid is 100 ms / 1 s / 5 s / 30 s
  later. If the price keeps moving your way after you trade, your flow is *informed* (toxic for
  whoever traded with you). If it moves against you, you were *picked off* (adverse selection).
* **Latency breakdown.** Each order carries three timestamps:
  * `trig`: the feed send time of the tick that caused the order;
  * `rx`: when the agent received that tick;
  * `tx`: when the agent sent the order.

  From these the exchange splits **tick-to-trade** into market-data latency, think time and
  order-path latency.
* **Telemetry.** A full snapshot (`TEL`) every 0.5 s and one `FILL` message per trade, published
  on :5558.

### The agents
| agent | tier | idea | what you should see |
|---|---|---|---|
| `retail_momo` | retail | Sees a move over the last 2 s, chases it with a market order, holds 5–30 s. | Noise flow; pays the spread and fees. |
| `retail_dips` | retail | Rests limit orders 3 bp either side of mid and only refreshes every 8 s. | Gets filled exactly when the market runs through its stale orders: negative short-term markouts. |
| `inst_twap` | retail | Works $200k parent orders in 30 slices over 2 min. Measures implementation shortfall against the arrival price. | Steady flow that the market maker earns spread on. |
| `hft_mm` | hft | Market maker. Quotes inside the outside spread, skews quotes against its inventory, and pulls alt quotes for 0.5 s when BTC jumps (toxicity guard). | Huge order and cancel counts, small positive markout per fill on large volume. |
| `hft_latarb` | hft | When BTC moves ≥ 2 bp in 150 ms, trades the lagging alts with IOC orders, but only if β·move beats spread + fees. Exits on catch-up or after 0.8 s. | The most informed flow: about +6 bp markout at 1 s. |
| `hft_statarb` | hft | Rolling 60 s OLS of log(alt) on log(BTC). Trades the z-score of the spread (in at \|z\| > 2, out at \|z\| < 0.3), hedged with BTC. | Slower, mean-reversion PnL. |

## The console (dashboard)
`dashboard/` is a Streamlit app. Every machine of the network gets its **own console process**
(`HFT_CONSOLE=<node>`, its own port), which shows only that machine's screen, the kind of software it
really runs. `run.py` starts them all and opens each in its own browser tab, so the tabs behave like the
screens of separate computers: they don't share a session, don't slow each other down, and each one
only subscribes to the data that machine can see (the feed box reads its own status, a retail client
reads prices through the relay, the HFT boxes read the exchange). Everything runs on this laptop over
loopback (`127.0.0.1`); see "Running across laptops" to split it for real.

| port | machine | session | looks like | how you control it |
|---|---|---|---|---|
| 8501 | noc | status page | network monitoring page: every service OK / WARNING / CRITICAL with status text, alert history, external commands | - |
| 8502 | colo-a | feedd | ssh + tmux: the feed daemon's console (session, channels, `pub.log`) and an admin shell | type `feedctl pause`, `speed 2`, `rewind`, `gap 20`, `clear` |
| 8504 | colo-a | match01 | Windows desktop app: market watch + depth, gateway sessions, order log (new / execution / state per order), time & sales, risk controls | toolbar (halt, resume, mass cancel), Risk Controls tab (position limit, gateway latency, kill switch) |
| 8505-8507 | colo-a | hft_mm / hft_latarb / hft_statarb | the firm's engineering console: latency percentiles p50..p99.9 + tick-to-trade histogram, order flow counters, risk, strategy internals (quote ladder / lead-lag signal board / pairs z-gauges), order journal with per-stage timings and slippage, decision log | start, stop, flatten, pull orders, KILL, live parameters, manual IOC |
| 8503 | wan-b | relayd | ssh + tmux: `watch` over netem / link stats, forward and drop logs | type `tc qdisc change dev wan0 root netem delay 80ms 5ms loss 1%`, `ip link set wan0 down 5`, `relayctl flush` |
| 8508, 8509 | client-1/2 | retail_momo / retail_dips | broker web app: watchlist (prices as received through the relay), chart, positions, orders, order ticket, trading bot on/off + settings | ticket, cancel, exit all, bot settings |
| 8510 | client-3 | inst_twap | EMS desktop app: parent orders with progress and slippage vs arrival, child orders, market & positions | stop/start algos, algo settings, manual DMA order |
| 8511 | research | market, participants, cost & toxicity, infrastructure | post-trade analysis charts | - |

### The race page
`retail_arb` is `hft_latarb` with one thing changed: its prices come through the relay and its orders
through the slow gateway. `hftsim/race.py` watches both, and when BTC jumps by 6 bp or more it joins
three records of the next moments: the feed's stamps (when each coin moved), each bot's order journal
(when it saw the jump, when it sent) and the exchange's order trace (when the order arrived, what it
got). The page (`dashboard/race/`, plain HTML, CSS and JS) plays that back in slow motion.

The slider moves the slow bot for real, by changing the relay delay and the retail gateway, so all
retail clients move with it. Races where BTC jumps again before the coins have followed are left out.
In two-laptop mode it runs on laptop A, and the slow bot's times are only as good as the clock sync.

The [online demo](https://ojasjo.github.io/HFT_system/) tells the same thing as a story (`story.html`)
and plays recorded races (`races.json`) with the live page's own drawing code (`race.js`): 20 races in a
row at each of five distances, in the order they happened. Nobody picked them: the slow bot earns more in some, and in two the PC stalled for a moment (the page
says so when that happens). The only ones left out are those the live page leaves out too.

To record new ones, start the system without a browser (opening one slows the bots down), then run the
recorder in a second terminal:
```powershell
.venv\Scripts\python run.py --no-browser
.venv\Scripts\python -m hftsim.demo record        # about 17 minutes
```
`python -m hftsim.demo build site` puts the story and the recording into a folder any web server can
serve. On a push that changes the page, `.github/workflows/demo.yml` does that and publishes it.

### What each machine sees

| | |
|:---:|:---:|
| ![noc](docs/img/noc.png) **noc**: monitoring page for every service | ![exchange](docs/img/exchange.png) **match01**: the exchange's market operations app |
| ![feed](docs/img/feed.png) **feedd**: the replay daemon in tmux, with an admin shell | ![relay](docs/img/relay.png) **relayd**: WAN link stats, netem, forward/drop logs |
| ![latency arb](docs/img/hft_latarb.png) **hft_latarb**: lead-lag signal board, captures, order journal | ![stat arb](docs/img/hft_statarb.png) **hft_statarb**: pair z-scores, hedge legs |
| ![retail](docs/img/retail_momo.png) **retail_momo**: a broker web app, prices as they arrive through the relay | ![twap](docs/img/inst_twap.png) **inst_twap**: execution management, parent/child orders, slippage |
| ![research](docs/img/research.png) **research**: post-trade analysis | |

The HFT numbers are measured by the agents themselves (`hftsim/agents/base.py`, `engineering()`):
every order records the feed send time of the event that caused it, when the agent received that
event, when it sent the order and when the first exec report came back.

### How the controls work (control bus)
A broker (`hftsim/ctlbus.py`, a ZMQ subscriber and publisher) sits in the middle so any number of
consoles can steer any node: consoles publish into `:5560` (`HFT_CTRL_PORT`), nodes subscribe on
`:5561` to `CTL.<its name>` and `CTL.ALL` (`hftsim/control.py`). Each command carries a UUID, target, timestamp and arguments. LAN deployments sign
the target and message with the shared operator key. Nodes publish recent receipts in status
updates. The console matches each receipt to its exact command ID and displays the outcome.
Commands without a receipt stay marked as sent.

Code layout:
* `collector.py`: background thread with the ZMQ subscriptions, histories and the alert generator, plus the
  sending end of the control bus and the command log.
* `skins.py`: one look per kind of software (terminal, monitoring page, desktop app, broker web app, engineering console).
* `views_nodes.py`: status page, feed and relay terminals, exchange desktop app.
* `views_clients.py`: broker web app, EMS, HFT engineering console.
* `views_analytics.py`: the four research-desk screens.
* `analytics.py`: pure maths (lead-lag cross-correlation, microprice, P&L attribution, staleness).
* `ui.py`: the look (palette per node type, title bars, panels, key/value tables, log consoles, charts).
* `app.py`: single-node mode (`HFT_CONSOLE`) or the all-in-one session list, and page routing.

## Backtest and results
`hftsim/backtest.py` runs the same exchange and agent code in one process on a **simulated clock**:
sockets become direct calls, every network hop (colocated feed, the relay's delay and jitter, the
exchange's gateway latency) is an event in a time-ordered queue, and the market is generated from the
seed. A run is fully determined by its seed: same fills, same P&L, on any machine (checked in CI,
`tests/test_backtest.py`).

```powershell
.venv\Scripts\python -m hftsim.backtest --seed 3 --minutes 5 --hft-gw-ms 20
```

`research/experiments.py` sweeps latency over 8 paired seeds. Findings, with the full tables and
caveats in **[research/RESULTS.md](research/RESULTS.md)**:

* The **market maker** is the most latency-sensitive participant: going from 0.1 ms to 1 ms costs it
  ~$580 per 5 min (paired, ~5 standard errors) and it loses money from about 20 ms, because its
  stale quotes get picked off (1 s markout +0.17 bps → −0.82 bps at 50 ms).
* The **latency arb** is flat up to ~20 ms, then falls off a cliff as its latency approaches the
  150-400 ms lead-lag it trades (half at 200 ms, ~nothing at 400 ms): speed is worth paying for
  only relative to how fast the signal decays.
* **Retail data delay** up to 250 ms had no measurable effect on retail fills in this model (a null
  result; RESULTS.md explains why and what would change it).

![latency sweeps](research/latency_sweeps.png)

## Matching engine performance
`bench/bench_matching.py` drives the exchange's order handler directly (no sockets, no gateway delay)
with a seeded random flow: passive limit orders, cancels and marketable IOCs, internal liquidity only,
the book held at a fixed number of resting orders. Numbers are per message, on one core of a desktop
(Python 3.11, Windows), 100k messages each:

| resting orders | before: msgs/s | before: p50 / p99 | after: msgs/s | after: p50 / p99 / p99.9 |
|---:|---:|---:|---:|---:|
| 1,000 | 2,333 | 442 / 889 µs | 118,045 | 3.9 / 31 / 56 µs |
| 10,000 | 1,135 | 639 / 2,350 µs | 116,657 | 3.8 / 32 / 56 µs |
| 50,000 | - | - | 120,256 | 3.9 / 34 / 69 µs |

"Before" was one sorted Python list per side, plus two scans per order: the position-limit check
summed the participant's resting orders, and a cancel searched the list. Now (`hftsim/book.py`) each
side is a sorted list of price *levels*, each level a FIFO queue, so adding to a level is O(1), the
best order is O(1), and a cancel just marks the order and skips it later (no search). The resting
quantity the risk check needs is kept as a running total, updated on rest / fill / cancel. Cost no
longer depends on how deep the book is. Both versions produce exactly the same fills on the same
seed (27,424 and 27,206), so the speedup didn't change any matching result.

```powershell
.venv\Scripts\python bench\bench_matching.py --depth 1000 10000 50000 --n 100000
```

## Tests
`python -m unittest discover -s tests` runs on every push (GitHub Actions, Ubuntu + Windows).
`tests/test_book.py` is the randomized part: thousands of random adds / cancels / partial fills
checked step by step against a deliberately simple reference book, and a random multi-participant
order flow through the exchange with these checked after every message: no crossed book between
different participants, positions and cash sum to zero (every trade has two sides), the order index,
the book and the per-participant risk totals all agree, and price-then-time priority holds.

## Running it as separate machines (Docker)
```powershell
docker compose up --build      # 11 containers + the consoles, then open http://localhost:8512
docker compose down
```
Check it with `docker compose exec consoles python -m hftsim.health`. Containers run on UTC; put
`HFT_TZ=Asia/Kolkata` (your zone) in a `.env` file to show local time on the consoles.

Every node is its own container (`docker-compose.yml`), on two networks:

| network | who | |
|---|---|---|
| `colo` 172.31.1.0/24 | feed, exchange, control bus, the three HFT agents | the data centre |
| `wan` 172.31.2.0/24 | retail_momo, retail_dips, inst_twap, retail_arb | the outside world |

The relay and the exchange are on both. Clients get market data only through the relay, and here the
relay doesn't fake the WAN in Python. It forwards at once, and the Linux kernel shapes its `wan`
interface with **`tc netem`** (`hftsim/relay.py`, `--netem-net`; the container gets `NET_ADMIN`).
The `tc qdisc change ...` / `ip link set wan0 down` commands typed on the relay console change that
real qdisc. Everyone reading the relay uses its `relay-wan` name, which only exists on the `wan`
network, so even the consoles container (on both networks) can't take a shortcut past the shaping.

Measured from the consoles container (feed send time to arrival, 2,000 messages):

| link setting | colo path p50 / p99 | wan path p50 / p99 |
|---|---|---|
| netem 40 ms ± 15 ms, 0.1 % loss | 0.29 / 0.65 ms | 59 / 131 ms |
| netem 120 ms, no jitter, no loss | | 120.7 / 121.4 ms |

The first row is the interesting one: the median is well above the 40 ms setting. Jitter reorders
packets, and TCP won't hand over later data until the earlier packets arrive, so a slow packet
holds everything behind it (head-of-line blocking). The 0.1 % loss turns into retransmit timeouts
in the p99, not into missing messages. The Python simulation can't show this; a real link does.
Gateway (order) latency is still simulated by the exchange per tier.

## Running across laptops
`run.py --role colo` / `--role clients` (see Quick start) does all of this for you:

| | laptop A: `--role colo` | laptop B: `--role clients` |
|---|---|---|
| nodes | control bus, feed, exchange, hft_mm, hft_latarb, hft_statarb | relay, retail_momo, retail_dips, inst_twap, retail_arb |
| consoles | the race, noc, feedd, match01, the 3 HFT consoles, research | relayd, the 3 client consoles |
| listens on | 0.0.0.0 (ports 5555, 5557, 5558, 5560, 5561) | 0.0.0.0 (port 5556) |
| connects to | - | feed, exchange and control bus on A; its own relay |

Both sides set `HFT_CONTROL_KEY` to the same key: once nodes listen on a network, every operator
command must be signed with it (HMAC, `hftsim/control.py`), and commands with a wrong key are ignored
(the console shows them as "no reply"). The colo role makes a key and prints it. Allow Python
through the firewall on A for those ports. Consoles themselves only listen on localhost.

Underneath it is just environment variables (`hftsim/config.py`), so any other split works too:
`HFT_BIND` (where servers listen), `HFT_FEED_HOST`, `HFT_RELAY_HOST`, `HFT_EXCH_HOST`,
`HFT_CTRL_HOST` (where to find them), `HFT_CONTROL_KEY`, and `HFT_CONSOLE=<node>` for a console.

Latencies are computed from timestamps taken on different machines, so clocks must agree: sync them
with NTP first (on one machine that is automatic). On Windows + Python 3.11, `time.time_ns()` only
ticks every ~1 ms, so `wire.now_ns()` uses `GetSystemTimePreciseAsFileTime` instead.

### What happens when a machine goes down
Tested by killing each component of a running system (`tests/test_resilience.py` pins the fixes):

| goes down | what the rest do |
|---|---|
| exchange | agents keep reading market data (sending never blocks), log in again when it is back, then trade |
| an agent | on restart it gets its positions and orders back from the exchange, flattens them, then trades |
| feed | everyone keeps running; when it is back, sequence numbers restart from 1 and gap counting follows |
| relay / control bus | ZeroMQ reconnects; retail clients resume, console commands work again |

## Real data
`legacy/data_recorder/rec.py` records live Binance trades and top-of-book quotes into
a fresh `data/capture-*/` directory. A completed recording becomes active through an atomic
`data/active-recording` pointer (needs `python-binance`). The feed and legacy server both read the active capture. Generating synthetic data selects the root CSVs again.
Looping and rewinding rebase each instrument to its previous mid to preserve price continuity.
Reconnected agents recover exchange inventory; if they inherit exposure or orders they flatten first, then trade again.

## Legacy
`legacy/` holds the first version of this project: Tkinter terminals with voting strategies
(latency arb, pairs, Dijkstra / DTW / online-SGD signals). The ideas carried over. That version
had no exchange, so its "trades" were never really executed against anyone.
