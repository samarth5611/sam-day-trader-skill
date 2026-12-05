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
        # changing the LAST bars must not change a forecast made earlier
        cut = len(self.bars) - 40
        a = predict.backtest(self.bars[:cut + 10], 1, 0.8)
        mutated = self.bars[:cut + 10] + [(d, h * 3, l / 3, c * 2) for d, h, l, c in self.bars[cut + 10:]]
        b = predict.backtest(mutated[:cut + 10], 1, 0.8)
        self.assertEqual(a, b)

    def test_short_history_is_refused(self):
        with self.assertRaises(SystemExit):
            predict.forecast(self.bars[:100], 1, 0.8)

    def test_verdict_words(self):
        mk = lambda hit: {"close_hit": hit, "target_close": 0.8, "tests": 500}
        self.assertTrue(predict.verdict(mk(0.79)).startswith("Calibrated"))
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
                rc = predict.main(["forecast", "--offline", chart, "--write", out])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Next session (80% range)", text)
            self.assertIn("Next 5 sessions (80% range)", text)
            self.assertIn("Not financial advice", text)
            with open(out) as fh:
                saved = json.load(fh)
            self.assertEqual(saved["created_by"], "trader-predict")
            self.assertEqual(len(saved["forecasts"]), 2)

    def test_cli_rejects_bad_level(self):
        with self.assertRaises(SystemExit):
            predict.main(["forecast", "X", "--level", "10"])


if __name__ == "__main__":
    unittest.main()
