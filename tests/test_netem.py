"""The relay's real-network mode, with `tc` mocked out (these run anywhere, no Linux needed)."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hftsim import relay


class NetemTests(unittest.TestCase):
    def run_tc(self, delay, jitter, loss, rc=0):
        with patch.object(relay.subprocess, "run", return_value=SimpleNamespace(returncode=rc, stderr="bad")) as run:
            relay.Netem("eth1").apply(delay, jitter, loss)
        return run.call_args[0][0]

    def test_command(self):
        self.assertEqual(self.run_tc(40, 15, 0.001)[6:],
                         ["netem", "delay", "40ms", "15ms", "distribution", "normal", "loss", "0.1%"])

    def test_no_distribution_without_jitter(self):
        # tc rejects "distribution" when there is no jitter; that used to crash the relay
        self.assertEqual(self.run_tc(120, 0, 0)[6:], ["netem", "delay", "120ms", "loss", "0%"])

    def test_tc_failure_is_refused_not_fatal(self):
        r = relay.Relay.__new__(relay.Relay)
        r.delay_ms, r.jitter_ms, r.drop = 40.0, 15.0, 0.0
        r.netem, r.ctl = Mock(), Mock()
        r.netem.apply.side_effect = RuntimeError("tc failed: nope")
        r.on_cmd({"id": 1, "cmd": "link", "args": {"delay_ms": 5}})
        r.ctl.done.assert_called_once()
        self.assertEqual(r.ctl.done.call_args.kwargs, {"applied": False})


if __name__ == "__main__":
    unittest.main()
