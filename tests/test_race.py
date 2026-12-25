"""The race page's recorder: quotes and order records in, a race out."""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from hftsim import race
from hftsim.agents.hft import LatencyArb, RemoteArb
from hftsim.race import FAST, MS, SLOW, Recorder

BTC, ETH, SOL, BNB = "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"
T0 = 10**18


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.r = Recorder()

    def market(self, eth_follows=250, second_jump=False):
        """BTC jumps 10 bp at T0, ETH does the same later; a quote every 10 ms."""
        for ms in range(-100, 900, 10):
            btc = 100.0 if ms < 0 else 100.1
            if second_jump and ms >= 300:
                btc = 99.9
            for sym, px in ((BTC, btc), (ETH, 100.0 if ms < eth_follows else 100.1), (SOL, 100.0), (BNB, 100.0)):
                self.r.on_quote({"s": sym, "tf": T0 + ms * MS, "b": px - 0.01, "a": px + 0.01})

    def tel(self, bot, entry_at_ms, filled=10.0, exit_px=100.09):
        """Telemetry holding one ETH round trip of one bot (bought at 100.01)."""
        saw, sent = T0 + round(0.3 * MS), T0 + round(0.4 * MS)
        jr = [["1", ETH, "B", 10.0, 100.02, "IOC", "entry: exp", sent, 300.0, 100.0, 1.0,
               "FILLED" if filled else "IOC MISS", 100.01 if filled else None, filled, None, "T"]]
        trace = [{"who": bot, "cid": f"{bot}-abc-1", "t": T0 + round(entry_at_ms * MS), "wire_ms": entry_at_ms - 0.4}]
        if filled and exit_px:
            jr.append(["2", ETH, "S", filled, None, "IOC", "close lead-lag position", T0 + 300 * MS, 300.0, 100.0, 1.0,
                       "FILLED", exit_px, filled, None, "T"])
        self.assertEqual(saw, sent - 100_000)
        return {"exchange": {"trace": trace}, "agents": {bot: {"eng": {"journal": jr}}}}

    def test_a_race_from_jump_to_profit(self):
        self.market()
        self.r.on_tel(self.tel(FAST, 0.6))
        self.r.on_tel(self.tel(SLOW, 300, filled=0.0))
        self.assertEqual(self.r.finished(T0 + 1000 * MS), [])           # too early to tell
        [got] = self.r.finished(T0 + 2000 * MS)
        self.assertEqual(got["coins"][ETH]["caught_ms"], 250)
        self.assertIsNone(got["coins"][SOL]["caught_ms"])               # never moved
        fast, slow = got["bots"][FAST][ETH], got["bots"][SLOW][ETH]
        self.assertEqual((fast["saw"], fast["sent"], fast["at"]), (0.3, 0.4, 0.6))
        # bought 10 at 100.01, sold at 100.09, 1 bp fee on both trades
        self.assertAlmostEqual(fast["net"], 0.8 - 2000.9999 * 1e-4 - 0.0001, places=2)
        self.assertEqual((slow["filled"], slow["net"]), (0.0, None))
        self.assertIsNone(got["bots"][FAST][SOL])
        self.assertEqual(self.r.finished(T0 + 3000 * MS), [])           # reported once

    def test_waits_for_open_positions_then_gives_up(self):
        self.market()
        self.r.on_tel(self.tel(FAST, 0.6, exit_px=None))
        self.assertEqual(self.r.finished(T0 + 2000 * MS), [])
        [got] = self.r.finished(T0 + 6000 * MS)
        self.assertIsNone(got["bots"][FAST][ETH]["net"])

    def test_two_jumps_in_one_race_are_not_counted(self):
        self.market(second_jump=True)
        self.r.on_tel(self.tel(FAST, 0.6))
        self.assertEqual(self.r.finished(T0 + 2000 * MS), [])
        self.assertEqual(self.r.skipped, 1)

    def test_small_moves_do_not_start_a_race(self):
        for ms in range(0, 500, 10):
            self.r.on_quote({"s": BTC, "tf": T0 + ms * MS, "b": 100 + ms * 5e-5, "a": 100.02 + ms * 5e-5})
        self.assertEqual(self.r.pending, [])

    def test_restarted_bot_reusing_order_numbers(self):
        self.market()
        old = self.tel(FAST, 0.6)
        for row in old["agents"][FAST]["eng"]["journal"]:
            row[7] -= 60_000 * MS                                       # same numbers, a minute earlier
        old["exchange"]["trace"][0]["t"] -= 60_000 * MS
        self.r.on_tel(old)
        self.r.on_tel(self.tel(FAST, 0.7))
        [got] = self.r.finished(T0 + 2000 * MS)
        self.assertEqual(got["bots"][FAST][ETH]["at"], 0.7)

    def test_both_bots_are_the_same_strategy(self):
        """The comparison is only fair if distance is the one difference."""
        self.assertTrue(issubclass(RemoteArb, LatencyArb))
        own = {k for k in vars(RemoteArb) if not k.startswith("__")}
        self.assertEqual(own, {"name", "kind", "desc"})


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.srv = race.Server()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), race.handler(self.srv))
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def ask(self, path, data=None, **headers):
        url = f"http://127.0.0.1:{self.httpd.server_port}{path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def test_pages_and_refusals(self):
        js = {"Content-Type": "application/json"}
        self.assertEqual([self.ask(p) for p in ("/", "/race.js", "/live.js", "/race.css", "/barlow-400.woff2", "/../run.py")], [200] * 5 + [404])
        self.assertEqual(self.ask("/", Host="evil.example"), 403)                    # another website
        self.assertEqual(self.ask("/jump", b"{}"), 403)                              # a plain form post
        self.assertEqual(self.ask("/distance", b'{"ms": NaN}', **js), 400)
        self.assertTrue(self.srv.commands.empty())
        self.assertEqual(self.ask("/distance", b'{"ms": 9999}', **js), 200)
        self.assertEqual(self.srv.commands.get()[2]["delay_ms"], race.MAX_EACH_WAY_MS)     # clamped
        self.assertEqual(self.srv.commands.get(), ("exchange", "gateway", {"tier": "retail", "ms": 250.0}))

    def test_jumps_alternate_so_prices_stay_put(self):
        self.srv.jump()
        self.srv.feed_stat = {"offset_bp": {BTC: 12.0}}
        self.srv.jump()
        self.assertEqual([self.srv.commands.get()[2]["bp"] for _ in range(2)], [12.0, -12.0])

    def test_new_browser_gets_history(self):
        self.srv.tell({"type": "race", "race": {"n": 1}})
        hello = json.loads(json.dumps(self.srv.join().get_nowait()))
        self.assertEqual([r["n"] for r in hello["races"]], [1])


if __name__ == "__main__":
    unittest.main()
