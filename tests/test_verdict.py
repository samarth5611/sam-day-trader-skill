import io
import json
import math
import os
import random
import subprocess
import sys
import unittest
from contextlib import redirect_stdout

from _load import load, FIX
from test_predict import synthetic_chart

verdict = load("trader-verdict", "verdict")


def chart_with_volume(n=900, seed=11, drift=0.0, sym="SYNT"):
    """SYNTHETIC daily bars with volume (made up, not market data)."""
    rnd = random.Random(seed)
    price, stamps, hi, lo, cl, vol = 100.0, [], [], [], [], []
    for i in range(n):
        prev = price
        price = prev * math.exp(rnd.gauss(drift, 0.012))
        stamps.append(1_600_000_000 + i * 86400)
        hi.append(max(prev, price) * 1.004)
        lo.append(min(prev, price) * 0.996)
        cl.append(price)
        vol.append(1_000_000 * (1 + abs(rnd.gauss(0, 0.3))))
    return json.dumps({"chart": {"result": [{"meta": {"symbol": sym}, "timestamp": stamps,
                       "indicators": {"quote": [{"high": hi, "low": lo, "close": cl, "volume": vol}]}}]}})


class Verdict(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sym, cls.bars = verdict.parse_bars(chart_with_volume())
        cls.up = verdict.parse_bars(chart_with_volume(drift=0.002, sym="UP"))[1]

    def args(self, *extra):
        return verdict.build_parser().parse_args(["X"] + list(extra))

    def test_parse_keeps_volume_and_skips_bad_bars(self):
        obj = json.loads(chart_with_volume(n=30))
        q = obj["chart"]["result"][0]["indicators"]["quote"][0]
        q["close"][2] = None
        sym, bars = verdict.parse_bars(json.dumps(obj))
        self.assertEqual(len(bars), 29)
        self.assertGreater(bars[0][4], 0)
        with self.assertRaises(SystemExit):
            verdict.parse_bars("{}")

    def test_signals_are_within_range_and_start_after_warmup(self):
        sigs = verdict.technical_signals(self.bars)
        self.assertIsNone(sigs[verdict.WARMUP - 1])
        for s in sigs[verdict.WARMUP:]:
            self.assertTrue(-1 <= s["score"] <= 1)
            for k in ("trend", "momentum", "stretch", "volume"):
                self.assertIn(s[k], (-1, 0, 1))

    def test_signal_for_a_day_never_uses_later_days(self):
        full = verdict.technical_signals(self.bars)
        for t in (300, 500, 800):
            cut = verdict.technical_signals(self.bars[:t + 1])
            self.assertEqual(full[t], cut[t], "day %d" % t)

    def test_rising_series_reads_bullish_trend(self):
        sigs = verdict.technical_signals(self.up)
        self.assertEqual(sigs[-1]["trend"], 1)

    def test_rsi_bounds(self):
        closes = [b[3] for b in self.bars]
        for r in verdict.rsi_series(closes):
            if r is not None:
                self.assertTrue(0 <= r <= 100)
        self.assertEqual(verdict.rsi_series([float(i) for i in range(1, 40)])[-1], 100.0)

    def test_edge_test_on_noise_finds_no_edge(self):
        sigs = verdict.technical_signals(self.bars)
        e = verdict.edge_test(self.bars, sigs, 10)
        self.assertIsNotNone(e["t"])
        self.assertLess(abs(e["t"]), 3.0)  # a random walk has nothing to find

    def test_judge_parsing(self):
        self.assertEqual(verdict.parse_judge("news:Bearish:CEO: probe"), ("news", "bearish", "CEO: probe"))
        for bad in ("news", "news:bearish", "news:up:why", ":bullish:why"):
            with self.assertRaises(SystemExit):
                verdict.parse_judge(bad)

    def test_combine_weights_and_lean(self):
        L = lambda s, w: {"score": s, "weight": w, "measured": True}
        r = verdict.combine({"a": L(1, 0.3), "b": L(1, 0.25), "c": L(-1, 0.1)})
        self.assertEqual(r["lean"], "bullish")
        r = verdict.combine({"a": L(1, 0.3), "b": L(-1, 0.3)})
        self.assertEqual(r["lean"], "mixed")
        r = verdict.combine({"a": L(-1, 0.3), "b": L(-0.5, 0.25)})
        self.assertEqual(r["lean"], "bearish")

    def test_confidence_is_never_higher_than_the_evidence(self):
        L = lambda s, w: {"score": s, "weight": w}
        four = {"a": L(1, .3), "b": L(1, .25), "c": L(1, .25), "d": L(1, .1)}
        strong = {"t": 2.5}
        res = verdict.combine(four)
        self.assertEqual(verdict.confidence(res, four, strong), "high")
        self.assertEqual(verdict.confidence(res, four, {"t": 0.4}), "medium")  # no edge: never high
        self.assertEqual(verdict.confidence(res, four, None), "medium")
        three = {"a": L(1, .3), "b": L(1, .25), "c": L(-1, .1)}
        self.assertEqual(verdict.confidence(verdict.combine(three), three, strong), "medium")
        split = {"a": L(1, .3), "b": L(-1, .25), "c": L(1, .25)}
        self.assertEqual(verdict.confidence(verdict.combine(split), split, strong), "low")
        mixed = {"a": L(1, .3), "b": L(-1, .3)}
        self.assertEqual(verdict.confidence(verdict.combine(mixed), mixed, strong), "low")

    def test_fundamentals_scoring_from_the_analyst_fixture(self):
        # real SEC fixture data: AAPL grew revenue and income and widened its margin
        src = os.path.join(FIX, "trader-analyst")
        done = subprocess.run([sys.executable, os.path.join(os.path.dirname(FIX), "..", "trader-analyst", "facts.py"),
                               "AAPL", "--offline", src, "--json", "--user-agent", "Test Runner test@example.org"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        f = verdict.fundamentals_layer(json.loads(done.stdout), 300.0)
        self.assertEqual(f["score"], 1.0)
        self.assertIn("revenue growth", f["parts"])
        self.assertGreater(f["info"]["pe_ttm"], 0)

    def test_fundamentals_empty_is_none(self):
        self.assertIsNone(verdict.fundamentals_layer([{"result": {"rows": []}}]))

    def test_build_and_render_end_to_end(self):
        a = self.args("--judge", "news:bearish:probe opened", "--judge", "geopolitics:neutral:no exposure",
                      "--risk", "earnings in the window")
        b = verdict.build("SYNT", self.bars, a)
        self.assertEqual(set(b["layers"]), {"technicals", "news", "geopolitics"})
        text = verdict.render(b)
        for want in ("LEAN:", "CONFIDENCE:", "JUDGED, cannot be backtested", "Have the technicals worked",
                     "Expected range", "earnings in the window", "Nothing was placed", "Not financial advice"):
            self.assertIn(want, text)
        self.assertIn("fundamentals not scored", text)

    def test_missing_layers_are_reported_not_invented(self):
        b = verdict.build("SYNT", self.bars, self.args())
        self.assertEqual(list(b["layers"]), ["technicals"])
        self.assertEqual(b["result"]["confidence"], "low")
        self.assertTrue(any("news not judged" in n for n in b["notes"]))

    def test_cli_json_and_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            chart = os.path.join(d, "c.json")
            with open(chart, "w") as fh:
                fh.write(chart_with_volume())
            out = os.path.join(d, "v.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = verdict.main(["--offline", chart, "--json", "--write", "--out", out,
                                   "--judge", "news:bullish:test"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["symbol"], "SYNT")
            self.assertIn("news", data["layers"])
            with open(out) as fh:
                self.assertEqual(json.load(fh)["symbol"], "SYNT")

    def test_short_history_and_bad_args_are_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            chart = os.path.join(d, "c.json")
            with open(chart, "w") as fh:
                fh.write(chart_with_volume(n=120))
            with self.assertRaises(SystemExit):
                verdict.main(["--offline", chart])
        for bad in (["X", "--horizon", "0"], ["X", "--level", "10"], ["X", "--out", "f.json"]):
            with self.assertRaises(SystemExit):
                verdict.main(bad)


if __name__ == "__main__":
    unittest.main()
