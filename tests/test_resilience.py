"""What happens when a machine of the distributed system goes away and comes back.

Each test reproduces a failure found by killing components of a running system:
  * exchange restarts      -> agents used to stay paused forever
  * agent restarts holding positions -> must flatten, then trade again (not stay stopped)
  * feed restarts          -> sequence numbers start again from 1; gap counting must follow
  * exchange unreachable   -> sending must not block the agent (it has to keep reading market data)
plus the health check's verdicts and the two-laptop roles of run.py.
"""
import argparse
import unittest
from unittest.mock import Mock, patch

import zmq

import run
from hftsim import config, health
from hftsim.agents.base import Agent

BTC = config.LEADER


class AgentReconnectTests(unittest.TestCase):
    def agent(self):
        with patch.object(Agent, "_send"):
            a = Agent()
        self.addCleanup(a.ctx.destroy, linger=0)
        for sock in (a.oe, a.md, a.ctl.sock):
            self.addCleanup(sock.close, linger=0)
        a._send = Mock(return_value=True)
        a.quotes = {s: dict(mid=100, a=101, b=99) for s in config.SYMBOLS}
        return a

    def test_exchange_restart_does_not_pause_agent(self):
        a = self.agent()
        a.synced = True
        a._on_report({"t": "LOGIN_REQUIRED"})
        self.assertFalse(a.synced)
        self.assertFalse(a.paused)                          # pausing is the operator's decision
        self.assertEqual(a._send.call_args[0][0]["t"], "LOGIN")
        a._on_report({"t": "SYNC", "session": a.session, "pos": {}, "open": {}})
        self.assertTrue(a.synced)
        self.assertFalse(a.paused or a.flattening)          # trading again

    def test_restart_with_inherited_position_flattens_then_resumes(self):
        a = self.agent()
        a._on_report({"t": "SYNC", "session": a.session, "pos": {BTC: 2.0},
                      "open": {"old-1": {"s": BTC, "side": "B", "px": 99.0, "qty": 1.0}}})
        self.assertTrue(a.synced)
        self.assertTrue(a.flattening)
        self.assertFalse(a.paused)
        self.assertEqual(a._send.call_args_list[-1][0][0], {"t": "CXLALL"})
        a._on_report({"t": "CXLD", "cid": "old-1", "leaves": 1.0})
        a.reconcile_flatten(1.0)                             # sends the closing sell
        close = next(c for c, o in a.open.items())
        self.assertEqual(a.open[close]["side"], "S")
        a._on_report({"t": "FILL", "cid": close, "s": BTC, "side": "S", "qty": 2.0, "px": 100.0, "leaves": 0, "liq": "T"})
        a.reconcile_flatten(2.0)
        self.assertFalse(a.flattening)                       # flat -> normal trading

    def test_sync_for_old_session_is_ignored(self):
        a = self.agent()
        a._on_report({"t": "SYNC", "session": "someone-else", "pos": {BTC: 5.0}, "open": {}})
        self.assertFalse(a.synced)

    def test_feed_restart_resets_gap_tracking(self):
        a = self.agent()
        md = lambda seq: a._on_md(f"Q.{BTC}", {"k": "Q", "s": BTC, "b": 99.0, "a": 101.0, "seq": seq, "tf": 0})
        for seq in (100, 101, 102):
            md(seq)
        md(1)                       # feed restarted
        md(2)
        md(4)                       # one lost after the restart
        self.assertEqual(a.md_gaps, 1)

    def test_send_never_blocks_when_exchange_is_down(self):
        a = self.agent()
        del a._send                                          # back to the real method
        a.oe = Mock()
        a.oe.send.side_effect = zmq.Again()
        self.assertIsNone(a.order(BTC, "B", 1.0, 99.0))
        self.assertEqual(a.open, {})                         # an order that never left isn't open
        self.assertEqual(a.cnt["send_dropped"], 1)
        self.assertEqual(a.oe.send.call_args[0][1], zmq.NOBLOCK)


class HealthVerdictTests(unittest.TestCase):
    def tel(self, n_orders, **agent):
        a = dict(connected=True, killed=False, n_orders=n_orders, n_fills=0, hb_t=10**9,
                 ctl={"paused": False}, view={BTC: [99, 101, 50.0, 0.3]})
        a.update(agent)
        return {"t": 10**9, "exchange": {"msgs_in": n_orders, "halted": False, "resting": 0},
                "feed": {"last_seq": 1}, "agents": {"hft_mm": a}}

    def run_check(self, t0, t1, ticks=10):
        feed = health.Stream()
        for i in range(ticks):
            feed.tick({"seq": i + 1, "tf": 0}, 300_000)
        with patch.object(health, "collect", return_value=({"feed": feed, "relay": feed}, t0, t1, 10)):
            return health.check(1.0, ("feed", "exchange"), ["hft_mm"])

    def test_all_ok(self):
        ok, rows = self.run_check(self.tel(0), self.tel(50))
        self.assertTrue(ok, rows)

    def test_paused_agent_fails(self):
        ok, rows = self.run_check(self.tel(0), self.tel(0, ctl={"paused": True}))
        self.assertFalse(ok)
        self.assertIn("paused", rows[-1])

    def test_stale_market_data_fails(self):
        ok, rows = self.run_check(self.tel(0), self.tel(50, view={BTC: [99, 101, 9000.0, 0.3]}))
        self.assertFalse(ok)
        self.assertIn("stale", rows[-1])

    def test_no_ticks_fails(self):
        ok, _ = self.run_check(self.tel(0), self.tel(50), ticks=0)
        self.assertFalse(ok)

    def test_exchange_down_fails(self):
        ok, _ = self.run_check(None, None)
        self.assertFalse(ok)


class RoleTests(unittest.TestCase):
    def args(self, **kw):
        d = dict(role="all", key=None, colo=None, clients=None)
        d.update(kw)
        return argparse.Namespace(**d)

    def test_colo_listens_on_lan_with_a_key(self):
        with patch.dict("os.environ", {}, clear=False):
            env = run.role_env(self.args(role="colo"))
        self.assertEqual(env["HFT_BIND"], "0.0.0.0")
        self.assertEqual(len(env["HFT_CONTROL_KEY"]), 32)

    def test_clients_point_at_colo(self):
        env = run.role_env(self.args(role="clients", colo="10.0.0.5", key="k"))
        self.assertEqual((env["HFT_FEED_HOST"], env["HFT_EXCH_HOST"], env["HFT_CTRL_HOST"]), ("10.0.0.5",) * 3)
        self.assertEqual(env["HFT_RELAY_HOST"], "127.0.0.1")

    def test_clients_without_key_or_colo_refuse(self):
        with patch.dict("os.environ", {"HFT_CONTROL_KEY": ""}):
            with self.assertRaises(SystemExit):
                run.role_env(self.args(role="clients", colo="10.0.0.5"))
            with self.assertRaises(SystemExit):
                run.role_env(self.args(role="clients", key="k"))

    def test_roles_cover_every_component_once(self):
        comps = run.components(1.0)
        self.assertEqual(sorted(run.COLO + run.CLIENTS), sorted(comps))


if __name__ == "__main__":
    unittest.main()
