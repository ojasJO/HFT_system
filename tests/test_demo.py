"""The no-install demo: what gets recorded, and that the built page can live under any address."""
import contextlib
import io
import json
import re
import statistics
import tempfile
import unittest
from pathlib import Path

from hftsim import demo


def status(ms, skipped=0, ready=True):
    return {"type": "status", "ready": ready, "prices_ms": ms, "orders_ms": max(ms, 0.01), "skipped": skipped}


def race(n):
    return {"type": "race", "race": {"n": n, "each_way": 80.0}}


class RecordTests(unittest.TestCase):
    def take(self, script, ms=80, count=2):
        """Feed it (second, message) pairs."""
        now = [0]

        def stream():
            for now[0], m in script:
                yield m
        with contextlib.redirect_stdout(io.StringIO()):
            return demo.take(stream(), ms, count, clock=lambda: now[0])

    def test_races_from_before_the_move_are_not_used(self):
        got = self.take([(0, {"type": "hello", "races": [], "status": {}}), (0, status(35)), (1, race(7)),
                         (2, status(80, skipped=3)), (3, race(8)),               # moved, but race 8 may have begun before
                         (9, status(80, skipped=4)), (10, race(9)), (11, status(80, skipped=5)), (12, race(10)),
                         (13, status(80, skipped=6)), (14, race(11))])
        self.assertEqual([r["n"] for r in got["races"]], [1, 2])                 # races 9 and 10, renumbered
        self.assertEqual((got["ms"], got["left_out"]), (80, 2))                  # 6 - 4: only those meanwhile

    def test_same_building_counts_as_zero(self):
        self.assertEqual(len(self.take([(0, status(0)), (7, status(0)), (8, race(1)), (9, status(0))], ms=0, count=1)["races"]), 1)

    def test_a_dead_server_is_an_error_not_a_short_recording(self):
        with self.assertRaises(ConnectionError):
            self.take([(0, status(80)), (7, status(80)), (8, race(1))])


class RecordingTests(unittest.TestCase):
    """The recording in the repo."""

    def setUp(self):
        self.tape = json.loads((demo.WEB / demo.RECORDING).read_text(encoding="utf-8"))

    def test_every_place_on_the_slider_has_its_own_races(self):
        js = (demo.WEB / "race.js").read_text(encoding="utf-8")
        places = [int(ms) for ms in re.findall(r"\[(\d+), \"", re.search(r"const PLACES = .*", js)[0])]
        self.assertEqual(places, demo.DISTANCES)
        self.assertEqual([d["ms"] for d in self.tape["distances"]], places)
        for d in self.tape["distances"]:
            self.assertGreaterEqual(len(d["races"]), 10)
            self.assertEqual([r["n"] for r in d["races"]], list(range(1, len(d["races"]) + 1)))
            # measured where it is filed; single races vary (the link has jitter), but none may be a
            # leftover from the distance before, which was always a shorter one
            measured = [r["each_way"] for r in d["races"] if r["each_way"] is not None]
            self.assertEqual(min(places, key=lambda p: abs(p - statistics.median(measured))), d["ms"])
            before = max((p for p in places if p < d["ms"]), default=None)
            if before is not None:
                self.assertGreater(min(measured), (before + d["ms"]) / 2)

    def test_small_enough_for_a_phone(self):
        self.assertLess((demo.WEB / demo.RECORDING).stat().st_size, 1_000_000)


class BuildTests(unittest.TestCase):
    def test_built_page_only_uses_files_next_to_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            demo.build(site)
            html = (site / "index.html").read_text(encoding="utf-8")
            css = (site / "race.css").read_text(encoding="utf-8")
            files = re.findall(r'(?:src|data-races)="([^"]+)"|<link rel="stylesheet" href="([^"]+)"', html)
            files = [a or b for a, b in files] + re.findall(r'url\(([^)]+)\)', css)
            self.assertIn(demo.RECORDING, files)
            for f in files:
                self.assertFalse(f.startswith("/"), f)              # Pages serves us from /HFT_system/, not /
                self.assertTrue((site / f).is_file(), f)
        self.assertNotIn("data-races", (demo.WEB / "index.html").read_text(encoding="utf-8"))   # the live page stays live


if __name__ == "__main__":
    unittest.main()
