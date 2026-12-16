import asyncio
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from dashboard.analytics import attribution
from dashboard.collector import Collector, ROLES
import run
from hftsim import config, control, wire
from hftsim.agents.base import Agent
from hftsim.agents.hft import LatencyArb, StatArb
from hftsim.agents.retail import InstitutionalTWAP, RetailMomentum
from hftsim.exchange import Acct, Exchange
from hftsim.feed import Feed


BTC = config.LEADER
ALT = "ETHUSDT"


class MatchingTests(unittest.TestCase):
    def setUp(self):
        with patch.object(config, "ORDER_PORT", 0), patch.object(config, "TEL_PORT", 0):
            self.exchange = Exchange()
        self.addCleanup(self.exchange.ctx.destroy, linger=0)
        for sock in (self.exchange.feed, self.exchange.router, self.exchange.tel, self.exchange.ctl.sock):
            self.addCleanup(sock.close, linger=0)
        self.exchange.ext[BTC].update(bid=99, ask=101, mid=100, bsz=1, asz=1)
        self.account = self.exchange.accts["client"] = Acct("client")
        self.exchange.max_pos = 1_000

    def buy(self, cid, qty):
        self.exchange.new_order(self.account, dict(s=BTC, side="B", px=99, qty=qty, cid=cid))

    def test_reserves_unfilled_same_side_quantity(self):
        self.buy("one", 8)
        self.buy("two", 8)
        self.assertEqual(self.account.n_rejects, 1)
        self.assertEqual(len(self.exchange.orders), 1)
        self.exchange.cancel_owner(self.account.name)
        self.buy("replacement", 10)
        self.assertIn(("client", "replacement"), self.exchange.orders)

    def test_quote_size_shared_by_resting_orders_and_next_aggressor(self):
        self.buy("first", 3)
        self.buy("second", 4)
        with patch.object(wire, "pub"):
            self.exchange.on_feed("", dict(s=BTC, k="Q", seq=1, b=98, a=99, bs=1, **{"as": 4}))
            self.exchange.new_order(self.account, dict(s=BTC, side="B", qty=1, cid="ioc"))
        self.assertEqual(self.account.pos[BTC], 4)
        self.assertEqual(self.exchange.orders["client", "second"]["qty"], 3)
        self.assertEqual(self.exchange.ext[BTC]["asz"], 0)

    def test_reducing_over_limit_position(self):
        self.account.pos[BTC] = -20
        self.buy("reduce", 2)
        self.assertEqual(self.account.n_rejects, 0)

    def test_lower_limit_pulls_newest_excess_reservation(self):
        self.buy("first", 4)
        self.buy("second", 5)
        self.exchange.max_pos = 500
        self.exchange.recheck_resting(BTC)
        self.assertEqual(list(self.exchange.orders), [("client", "first")])


class StrategyTests(unittest.TestCase):
    def agent(self, cls):
        # Exercise the production journal, report handling and order construction offline.
        with patch.object(Agent, "_send"):
            agent = cls()
        self.addCleanup(agent.ctx.destroy, linger=0)
        for sock in (agent.oe, agent.md, agent.ctl.sock):
            self.addCleanup(sock.close, linger=0)
        agent.synced = True
        agent._send = Mock()
        agent.quotes = {s: dict(mid=100, a=101, b=99) for s in config.SYMBOLS}
        return agent

    def fill(self, agent, cid, qty, price=100, leaves=0):
        order = agent.open[cid]
        agent._on_report(dict(t="FILL", cid=cid, s=order["s"], side=order["side"],
                              qty=qty, px=price, leaves=leaves, liq="T"))

    def test_tick_rounding(self):
        self.assertEqual(Agent.round_px(None, BTC, 100.06, "S"), 100.1)
        self.assertEqual(Agent.round_px(None, BTC, 100.06, "B"), 100)
        self.assertEqual(Agent.round_px(None, BTC, 100.1, "S"), 100.1)

    def test_flatten_waits_for_pending_reports_then_retries_residual(self):
        a = self.agent(Agent)
        pending = a.market(BTC, "B", 3)
        a.flatten()
        a.reconcile_flatten(1)
        self.assertEqual(list(a.open), [pending])
        self.fill(a, pending, 3)
        a.reconcile_flatten(2)
        close = next(iter(a.open))
        self.fill(a, close, 1, leaves=2)
        a._on_report(dict(t="CXLD", cid=close, leaves=2))
        a.reconcile_flatten(3)
        close = next(iter(a.open))
        self.assertEqual(a.open[close]["qty"], 2)
        self.fill(a, close, 2)
        a.reconcile_flatten(4)
        self.assertFalse(a.flattening)
        self.assertEqual(a.pos[BTC], 0)

    def test_pairs_unwinds_only_the_leg_that_filled(self):
        a = self.agent(StatArb)
        a._trade(ALT, 3, 1)
        alt, hedge = a.open
        self.fill(a, alt, 2, leaves=498)
        a._on_report(dict(t="CXLD", cid=alt))
        a._on_report(dict(t="REJ", cid=hedge))
        a._trade(ALT, 3, 1)
        close, = a.open
        self.assertEqual((a.open[close]["s"], a.open[close]["qty"]), (ALT, 2))
        self.assertEqual(a.round_trips, 0)
        self.fill(a, close, 2)
        a._trade(ALT, 3, 1)
        self.assertFalse(a.legs)
        self.assertEqual(a.pos[ALT], 0)
        self.assertEqual(a.pos[BTC], 0)

    def test_latency_capture_waits_for_confirmed_exit(self):
        a = self.agent(LatencyArb)
        entry = a.market(ALT, "B", 2)
        a.trades[ALT] = dict(side="B", entry=entry, exit=None, t=0, exp_bps=5, mid0=100,
                             entered=0, closed=0, bought=0, sold=0, retry=0)
        self.fill(a, entry, 2, 100)
        a._check_exit(ALT, 1)
        close, = a.open
        self.fill(a, close, 1, 102, leaves=1)
        a._on_report(dict(t="CXLD", cid=close))
        a._check_exit(ALT, 2)
        self.assertFalse(a.captured)
        close, = a.open
        self.fill(a, close, 1, 101)
        a._check_exit(ALT, 3)
        self.assertEqual(list(a.captured), [150])

    def test_momentum_releases_missed_entry(self):
        a = self.agent(RetailMomentum)
        a.trade_prob = 0
        a.exit_at[BTC] = 0
        a.on_timer(1)
        self.assertNotIn(BTC, a.exit_at)

    def test_twap_partial_parent_excludes_manual_order(self):
        a = self.agent(InstitutionalTWAP)
        a.slices = 1
        a.on_timer(0)
        a.on_timer(1)
        child, = a.open
        manual = a.market(BTC, "S", 3)
        self.fill(a, manual, 3, 90)
        self.fill(a, child, 10, leaves=1990)
        a._on_report(dict(t="CXLD", cid=child))
        a.on_timer(2)
        row = a.done_parents[-1]
        self.assertEqual((row["status"], row["filled"], row["avg"]), ("INCOMPLETE", 10, 100))


class ReplayAndControlTests(unittest.TestCase):
    def test_replay_validation_and_continuity(self):
        row = dict(s=BTC, b=99, a=101, bs=1, k="Q", **{"as": 1})
        rows = [(1, "Q." + BTC, row)]
        for invalid, speed, loop in [([], 1, False), (rows, 0, False), (rows, 1, True)]:
            with self.assertRaises(ValueError):
                Feed(invalid, speed, loop)
        rows.append((2, "Q." + BTC, {**row, "b": 109, "a": 111}))
        with patch.object(config, "FEED_PORT", 0):
            f = Feed(rows, 1, True)
        self.addCleanup(f.ctx.destroy, linger=0)
        self.addCleanup(f.sock.close, linger=0)
        self.addCleanup(f.ctl.sock.close, linger=0)
        with patch.object(wire, "pub"):
            f.publish(*rows[-1])
            f.rewind()
            f.publish(*rows[0])
        self.assertAlmostEqual(f.last_px[BTC], 110)

    def test_authentication_covers_command_target_and_freshness(self):
        now = time.time()
        msg = dict(id="123", cmd="pause", args={}, t=now)
        key = b"unit-test-key"
        msg["signature"] = control.signature("CTL.feed", msg, key)
        self.assertTrue(control.valid_command("CTL.feed", msg, key))
        self.assertFalse(control.valid_command("CTL.relay", msg, key))
        with patch.object(time, "time", return_value=now + 60):
            self.assertFalse(control.valid_command("CTL.feed", msg, key))

    def test_attribution_uses_matured_dollars(self):
        result = attribution(dict(markout_pnl={"5s": 2}, volume=1e6, pnl=4, fees=1))
        self.assertEqual(result, dict(edge=2, market=3, fees=-1))

    def test_command_receipts_are_exact_and_relay_counts_trades(self):
        c = Collector.__new__(Collector)
        c.ctl_lock = threading.Lock()
        now = time.time()
        c.ctl_log = [(now - 60, "feed", "speed", {}, "old", "noc"), (now, "feed", "pause", {}, "first", "noc"),
                     (now, "feed", "bad", {}, "second", "noc")]
        c.acks = lambda: {"feed": {"history": [{"id": "second", "status": "refused", "msg": "ignored"}]}}
        # newest first: refused, still waiting, and one nobody answered for a minute
        self.assertEqual([x["status"] for x in c.commands()], ["refused", "sent", "no reply"])
        for role in ("relay", "retail", "all"):
            self.assertTrue({"Q.", "T."}.issubset(ROLES[role]["streams"]["RELAY"]))

    def test_lan_requires_key(self):
        with patch.dict(os.environ, HFT_CONTROL_KEY=""), patch.object(config, "BIND_HOST", "0.0.0.0"):
            with self.assertRaises(ValueError):
                control.control_key()


class StartupTests(unittest.TestCase):
    def test_partial_dataset_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "DATA_DIR", Path(tmp)):
            old = Path(tmp, "trades.csv")
            old.write_bytes(b"previous recording")
            with patch.object(sys, "argv", ["run.py", "--only", "feed"]), patch.object(run.subprocess, "run") as gen:
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    run.main()
                gen.assert_not_called()
            self.assertEqual(old.read_bytes(), b"previous recording")

    def test_startup_interrupt_stops_children_without_generating_data(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "LOG_DIR", Path(tmp)):
            with patch.object(sys, "argv", ["run.py", "--only", "relay"]), patch.object(run, "stop") as stop:
                with patch.object(run.subprocess, "Popen") as spawn, patch.object(run.time, "sleep", side_effect=KeyboardInterrupt):
                    with patch.object(run.subprocess, "run") as gen:
                        spawn.return_value.pid = 123
                        run.main()
                        gen.assert_not_called()
                        stop.assert_called_once_with(spawn.return_value)

    def test_recorder_publishes_only_successful_capture(self):
        client = Mock(close_connection=AsyncMock())
        sdk = SimpleNamespace(AsyncClient=Mock(create=AsyncMock(return_value=client)), BinanceSocketManager=Mock())
        with patch.dict(sys.modules, binance=sdk):
            from legacy.data_recorder import rec
        with tempfile.TemporaryDirectory() as tmp, patch.object(rec, "DATA_DIR", Path(tmp)), patch.object(config, "DATA_DIR", Path(tmp)):
            def write_capture(client, stage):
                market = stage / "market"
                market.mkdir()
                for name in ("quotes.csv", "trades.csv"):
                    (market / name).write_text(name)

            with patch.object(rec, "record_stream", new=AsyncMock(side_effect=write_capture)):
                asyncio.run(rec.main())
            active = config.market_data_dir()
            with patch.object(rec, "record_stream", new=AsyncMock(side_effect=ConnectionError)):
                with self.assertRaises(ConnectionError):
                    asyncio.run(rec.main())
            self.assertEqual(config.market_data_dir(), active)
            self.assertEqual((active / "quotes.csv").read_text(), "quotes.csv")
            self.assertEqual(client.close_connection.await_count, 2)
