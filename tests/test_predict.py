import io
import json
import math
import os
import random
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load

predict = load("trader-predict", "predict")


def synthetic_chart(n=900, seed=7, sym="SYNT"):
    """SYNTHETIC daily bars (not real data): random walk with volatility clustering."""
    rnd = random.Random(seed)
    price, vol = 100.0, 0.015
    stamps, hi, lo, cl = [], [], [], []
    t0 = 1_600_000_000
    for i in range(n):
        vol = math.sqrt(0.000004 + 0.90 * vol * vol + 0.08 * (rnd.gauss(0, 1) * vol) ** 2)
        r = rnd.gauss(0, vol)
        prev = price
        price = prev * math.exp(r)
        top = max(prev, price) * (1 + abs(rnd.gauss(0, vol / 2)))
        bot = min(prev, price) * (1 - abs(rnd.gauss(0, vol / 2)))
        stamps.append(t0 + i * 86400)
        hi.append(top)
        lo.append(bot)
        cl.append(price)
    return json.dumps({"chart": {"result": [{
        "meta": {"symbol": sym, "gmtoffset": 0}, "timestamp": stamps,
        "indicators": {"quote": [{"high": hi, "low": lo, "close": cl, "open": cl, "volume": cl}]}}]}})


class Predict(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sym, cls.bars = predict.parse_chart(synthetic_chart())

    def test_parse_skips_bad_bars(self):
        obj = json.loads(synthetic_chart(n=30))
        q = obj["chart"]["result"][0]["indicators"]["quote"][0]
        q["close"][3] = None
        q["high"][5] = q["low"][5] - 1  # high under low
        sym, bars = predict.parse_chart(json.dumps(obj))
        self.assertEqual(sym, "SYNT")
        self.assertEqual(len(bars), 28)

    def test_parse_rejects_garbage(self):
        with self.assertRaises(SystemExit):
            predict.parse_chart("{}")

    def test_forecast_is_ordered_and_brackets_the_close(self):
        f = predict.forecast(self.bars, 1, 0.8)
        c0 = self.bars[-1][3]
        self.assertLess(f["close_low"], c0)
        self.assertGreater(f["close_high"], c0)
        self.assertGreaterEqual(f["high_ceiling"], f["close_high"] * 0.99)
        self.assertLessEqual(f["low_floor"], f["close_low"] * 1.01)

    def test_wider_level_and_longer_horizon_widen_the_range(self):
        def w(h, lv):
            f = predict.forecast(self.bars, h, lv)
            return f["close_high"] - f["close_low"]
        self.assertGreater(w(1, 0.95), w(1, 0.6))
        self.assertGreater(w(5, 0.8), w(1, 0.8))

    def test_same_data_same_answer(self):
        a = predict.forecast(self.bars, 5, 0.8)
        b = predict.forecast(self.bars, 5, 0.8)
        self.assertEqual(a, b)

    def test_walk_forward_is_calibrated_on_clustered_volatility(self):
        for h in (1, 5):
            bt = predict.backtest(self.bars, h, 0.8)
            self.assertGreater(bt["tests"], 500)
            self.assertAlmostEqual(bt["close_hit"], 0.8, delta=0.07, msg="h=%d" % h)
            self.assertAlmostEqual(bt["high_hit"], 0.9, delta=0.07, msg="h=%d" % h)
            self.assertAlmostEqual(bt["low_hit"], 0.9, delta=0.07, msg="h=%d" % h)

    def test_backtest_never_peeks_ahead(self):
        # the forecast the backtest recorded for day t must equal the forecast made from ONLY
        # the bars up to day t. Any lookahead, even one day, makes the two differ.
        h = 5
        rec = []
        predict.backtest(self.bars, h, 0.8, record=rec)
        self.assertGreater(len(rec), 500)
        for t, f in rec[::97]:
            g = predict.forecast(self.bars[:t + 1], h, 0.8)
            for key in ("close_low", "close_high", "high_ceiling", "low_floor"):
                self.assertAlmostEqual(f[key], g[key], places=9, msg="day %d %s" % (t, key))

    def test_range_is_centred_even_when_the_stock_trended_up(self):
        # a steady +0.2 % a day climb: the median close of the range must still be today's close
        rnd = random.Random(3)
        price, stamps, hi, lo, cl = 100.0, [], [], [], []
        for i in range(900):
            prev = price
            price = prev * math.exp(rnd.gauss(0.002, 0.01))
            stamps.append(1_600_000_000 + i * 86400)
            hi.append(max(prev, price) * 1.003)
            lo.append(min(prev, price) * 0.997)
            cl.append(price)
        text = json.dumps({"chart": {"result": [{"meta": {"symbol": "UP"}, "timestamp": stamps,
                           "indicators": {"quote": [{"high": hi, "low": lo, "close": cl}]}}]}})
        bars = predict.parse_chart(text)[1]
        f = predict.forecast(bars, 5, 0.8)
        mid = math.sqrt(f["close_low"] * f["close_high"])
        self.assertAlmostEqual(mid / f["last_close"] - 1, 0.0, delta=0.002)

    def test_overlapping_windows_widen_the_tolerance(self):
        one = predict.backtest(self.bars, 1, 0.8)
        ten = predict.backtest(self.bars, 10, 0.8)
        self.assertLess(ten["effective_tests"], one["effective_tests"])
        self.assertGreater(ten["tolerance"], one["tolerance"])
        self.assertGreaterEqual(one["tolerance"], 0.03)

    def test_short_history_is_refused(self):
        with self.assertRaises(SystemExit):
            predict.forecast(self.bars[:100], 1, 0.8)

    def test_verdict_words(self):
        mk = lambda hit: {"close_hit": hit, "target_close": 0.8, "tests": 500, "tolerance": 0.04}
        self.assertTrue(predict.verdict(mk(0.79)).startswith("Calibrated"))
        self.assertTrue(predict.verdict(mk(0.835)).startswith("Calibrated"))
        self.assertTrue(predict.verdict(mk(0.85)).startswith("Too wide"))
        self.assertTrue(predict.verdict(mk(0.6)).startswith("Too narrow"))
        self.assertTrue(predict.verdict(mk(0.95)).startswith("Too wide"))

    def test_cli_offline_writes_json(self):
        with tempfile.TemporaryDirectory() as d:
            chart = os.path.join(d, "c.json")
            with open(chart, "w") as fh:
                fh.write(synthetic_chart())
            out = os.path.join(d, "predict.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = predict.main(["forecast", "--offline", chart, "--write", "--out", out])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Next session (80% range)", text)
            self.assertIn("Next 5 sessions (80% range)", text)
            self.assertIn("Not financial advice", text)
            with open(out) as fh:
                saved = json.load(fh)
            self.assertEqual(saved["created_by"], "trader-predict")
            self.assertEqual(len(saved["forecasts"]), 2)

    def test_ticker_may_come_after_the_flags(self):
        # the ticker used to be swallowed as the value of --write / --horizons
        args = predict.build_parser().parse_args(["forecast", "--horizons", "1,5", "--write", "TSLA"])
        self.assertEqual(args.symbol, "TSLA")
        self.assertEqual(args.horizons, [1, 5])
        self.assertTrue(args.write)
        self.assertEqual(predict.horizon_list("1,5,10"), [1, 5, 10])
        with self.assertRaises(predict.argparse.ArgumentTypeError):
            predict.horizon_list("a,b")

    def test_json_prints_only_json(self):
        with tempfile.TemporaryDirectory() as d:
            chart = os.path.join(d, "c.json")
            with open(chart, "w") as fh:
                fh.write(synthetic_chart())
            import subprocess
            import sys
            out = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "..",
                                  "trader-predict", "predict.py"), "forecast", "--offline", chart,
                                  "--json"], capture_output=True, text=True, check=True).stdout
            data = json.loads(out)
            self.assertEqual(data["symbol"], "SYNT")
            self.assertEqual(len(data["forecasts"]), 2)

    def test_cli_rejects_bad_level(self):
        with self.assertRaises(SystemExit):
            predict.main(["forecast", "X", "--level", "10"])


if __name__ == "__main__":
    unittest.main()
