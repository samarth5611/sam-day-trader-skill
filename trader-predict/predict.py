#!/usr/bin/env python3
"""Range forecaster for trader-predict. Standard library only.

Forecasts where a stock's close, high and low are likely to land over the next
1 and 5 sessions, as a RANGE with a stated odds level, then checks that range
against the stock's own past so you can see whether the odds can be trusted.

    python3 predict.py forecast TSLA                    # next session and next 5, 80 % range
    python3 predict.py forecast TSLA --level 90 --horizons 1,3,5
    python3 predict.py forecast TSLA --write            # also save trader/predict.json
    python3 predict.py forecast TSLA --json             # only JSON, for other tools
    python3 predict.py backtest TSLA                    # walk-forward check, no forecast
    python3 predict.py forecast --offline chart.json    # saved Yahoo daily chart, no network

How it works (plain statistics, no black box):
  1. Fetch about 5 years of daily bars (Yahoo v8 chart, range=5y interval=1d).
  2. Volatility now: an exponentially weighted average of squared daily log
     returns (decay 0.94, the RiskMetrics convention). Recent days count more.
  3. Shape of the tails: for every past day t, how far did the close (and the
     highest high, and the lowest low) of the next h sessions land from the
     close at t, measured in units of the volatility known at t? Those
     ratios are the empirical pool. Fat tails come from the stock's own
     history, not from a bell curve.
  4. Forecast = last close x exp(volatility now x pool quantile). The close
     range is the middle `level` % of the pool; the high ceiling and the low
     floor are the one-sided quantiles that the highest high and the lowest
     low stay inside `level`+ % of the time.
  5. The pool carries the stock's own past trend, so its median close is moved
     back to zero: the median of every range is today's close.

The backtest is walk-forward: at every past day it uses ONLY the data known
that day, makes the same forecast, and records whether the real close landed
inside the range. Compare "hit" with "target". Close = calibrated. Far below =
the ranges are too narrow, trust them less. It also scores a plain bell-curve
range so you can see what the empirical pool buys.

It forecasts ranges and odds, not a price you can bank on. Earnings, news and
halts do what the past never did. Not financial advice.

Data: https://query2.finance.yahoo.com/v8/finance/chart/<T>?range=5y&interval=1d
(unofficial and free, can lag; falls back to query1 on 429 or 5xx).
"""

import argparse
import bisect
import datetime
import gzip
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (compatible; trader-predict/1.0)"
LAMBDA = 0.94         # EWMA decay for the volatility
WARM = 21             # returns used to start the EWMA
MIN_POOL = 120        # past samples needed before a forecast is made
MIN_TESTS = 60        # walk-forward points needed to report a coverage
MIN_EFFECTIVE = 30    # and independent-ish ones (tests / horizon)
FLOOR = 1e-4          # smallest daily volatility allowed


# ---------------------------------------------------------------- data

def chart_url(sym, host="query2"):
    return "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=5y&interval=1d" % (
        host, urllib.parse.quote(sym.upper().replace(".", "-")))


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_chart(sym):
    last = None
    for host in ("query2", "query1"):
        for attempt in range(2):
            try:
                return http_get(chart_url(sym, host))
            except urllib.error.HTTPError as e:
                last = "HTTP %s from %s.finance.yahoo.com" % (e.code, host)
                if e.code == 404:
                    raise SystemExit("error: Yahoo has no chart for %s" % sym.upper())
                if e.code in (429,) or e.code >= 500:
                    time.sleep(1 + attempt)
                    continue
                break
            except urllib.error.URLError as e:
                last = "could not reach %s.finance.yahoo.com: %s" % (host, e.reason)
                break
    raise SystemExit("error: %s" % last)


def read_text(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def parse_chart(text):
    """Yahoo chart JSON -> (symbol, bars). A bar is (date, high, low, close)."""
    try:
        obj = json.loads(text)
        res = obj["chart"]["result"][0]
        stamps = res["timestamp"]
        q = res["indicators"]["quote"][0]
        sym = res.get("meta", {}).get("symbol", "?")
        off = res.get("meta", {}).get("gmtoffset", 0) or 0
    except (ValueError, KeyError, IndexError, TypeError):
        raise SystemExit("error: that is not a Yahoo daily chart JSON")
    bars = []
    for i, ts in enumerate(stamps):
        try:
            h, l, c = q["high"][i], q["low"][i], q["close"][i]
        except (IndexError, KeyError):
            continue
        if h is None or l is None or c is None or c <= 0 or l <= 0 or h < l:
            continue
        day = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=ts + off)).strftime("%Y-%m-%d")
        bars.append((day, float(h), float(l), float(c)))
    return sym, bars


# ---------------------------------------------------------------- statistics

def ewma_sigmas(closes):
    """sig[t] = daily volatility using returns up to day t only (None before WARM)."""
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    sig = [None] * len(closes)
    if len(rets) < WARM:
        return sig
    var = sum(r * r for r in rets[:WARM]) / WARM
    sig[WARM] = max(math.sqrt(var), FLOOR)
    for t in range(WARM + 1, len(closes)):
        r = rets[t - 1]
        var = LAMBDA * var + (1 - LAMBDA) * r * r
        sig[t] = max(math.sqrt(var), FLOOR)
    return sig


def sample_at(bars, sig, t, h):
    """Close, highest high and lowest low of the next h sessions, in units of sig[t]."""
    c0 = bars[t][3]
    window = bars[t + 1:t + 1 + h]
    zc = math.log(window[-1][3] / c0) / sig[t]
    zh = math.log(max(b[1] for b in window) / c0) / sig[t]
    zl = math.log(min(b[2] for b in window) / c0) / sig[t]
    return zc, zh, zl


def quantile(sorted_vals, q):
    n = len(sorted_vals)
    return sorted_vals[min(n - 1, max(0, int(q * n)))]


def band(c0, s, pools, level):
    """The forecast numbers from a pool of (zc, zh, zl) sorted lists.

    The pool carries the stock's own past trend (a stock that rallied for years
    has mostly positive closes). The median close is moved back to zero so the
    range is centred on today's close, not tilted by the past.
    """
    lo_q = (1 - level) / 2
    hi_q = 1 - lo_q
    m = quantile(pools[0], 0.5)
    return {
        "close_low": c0 * math.exp(s * (quantile(pools[0], lo_q) - m)),
        "close_high": c0 * math.exp(s * (quantile(pools[0], hi_q) - m)),
        "high_ceiling": c0 * math.exp(s * (quantile(pools[1], hi_q) - m)),
        "low_floor": c0 * math.exp(s * (quantile(pools[2], lo_q) - m)),
    }


def backtest(bars, h, level, record=None):
    """Walk forward over the history: each day uses only what was known that day."""
    closes = [b[3] for b in bars]
    sig = ewma_sigmas(closes)
    n = len(bars)
    z_normal = statistics.NormalDist().inv_cdf(1 - (1 - level) / 2)
    zc_l, zh_l, zl_l = [], [], []
    tests = hit = hit_n = hi_ok = lo_ok = 0
    width = width_n = 0.0
    first = WARM
    for t in range(first, n - h):
        # make the sample for the day whose outcome became known by day t
        s = t - h
        if s >= first:
            zc, zh, zl = sample_at(bars, sig, s, h)
            bisect.insort(zc_l, zc)
            bisect.insort(zh_l, zh)
            bisect.insort(zl_l, zl)
        if len(zc_l) < MIN_POOL:
            continue
        c0 = closes[t]
        f = band(c0, sig[t], (zc_l, zh_l, zl_l), level)
        if record is not None:
            record.append((t, f))
        real = closes[t + h]
        window = bars[t + 1:t + 1 + h]
        tests += 1
        hit += f["close_low"] <= real <= f["close_high"]
        width += (f["close_high"] - f["close_low"]) / c0
        sd = sig[t] * math.sqrt(h)
        nlo, nhi = c0 * math.exp(-z_normal * sd), c0 * math.exp(z_normal * sd)
        hit_n += nlo <= real <= nhi
        width_n += (nhi - nlo) / c0
        # high ceiling and low floor are one-sided: each should hold (1 + level) / 2 of the time
        hi_ok += max(b[1] for b in window) <= f["high_ceiling"]
        lo_ok += min(b[2] for b in window) >= f["low_floor"]
    out = {"horizon": h, "level": level, "tests": tests}
    # h-day windows that start on consecutive days overlap, so about tests / h
    # of them are independent
    eff = tests / float(h)
    out["effective_tests"] = round(eff, 1)
    if tests >= MIN_TESTS and eff >= MIN_EFFECTIVE:
        out["tolerance"] = max(0.03, 2 * math.sqrt(level * (1 - level) / eff))
        out.update({
            "close_hit": hit / tests,
            "normal_hit": hit_n / tests,
            "high_hit": hi_ok / tests,
            "low_hit": lo_ok / tests,
            "avg_width": width / tests,
            "normal_width": width_n / tests,
            "target_close": level,
            "target_side": (1 + level) / 2,
        })
    return out


def forecast(bars, h, level):
    closes = [b[3] for b in bars]
    sig = ewma_sigmas(closes)
    n = len(bars)
    pools = ([], [], [])
    for s in range(WARM, n - h):
        for lst, z in zip(pools, sample_at(bars, sig, s, h)):
            lst.append(z)
    if len(pools[0]) < MIN_POOL:
        raise SystemExit("error: only %d usable days; need at least %d. Use a longer history."
                         % (len(pools[0]) + WARM + h, MIN_POOL + WARM + h))
    for lst in pools:
        lst.sort()
    c0 = closes[-1]
    s = sig[-1]
    f = band(c0, s, pools, level)
    f.update({"horizon": h, "level": level, "last_close": c0, "daily_vol": s})
    return f


# ---------------------------------------------------------------- report

def pct(x, base):
    return "%+.1f%%" % ((x / base - 1) * 100)


def verdict(bt):
    if "close_hit" not in bt:
        return "Too little history to check these ranges (%d tests)." % bt["tests"]
    gap = (bt["close_hit"] - bt["target_close"]) * 100
    if abs(gap) <= bt["tolerance"] * 100:
        return ("Calibrated: the real close landed inside %.0f%% of the time (target %.0f%%, "
                "give or take %.0f points)." % (bt["close_hit"] * 100, bt["target_close"] * 100,
                                                bt["tolerance"] * 100))
    if gap < 0:
        return ("Too narrow: the real close landed inside only %.0f%% of the time (target %.0f%%). "
                "Trust this range less." % (bt["close_hit"] * 100, bt["target_close"] * 100))
    return ("Too wide: the real close landed inside %.0f%% of the time (target %.0f%%). "
            "Real moves are usually smaller than this range." % (
                bt["close_hit"] * 100, bt["target_close"] * 100))


def run_forecast(args):
    if args.json:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = run_forecast_report(args)
        return rc
    return run_forecast_report(args)


def run_forecast_report(args):
    sym, bars = load(args)
    level = args.level / 100.0
    rows = []
    last_day = bars[-1][0]
    sigma = ewma_sigmas([b[3] for b in bars])[-1]
    print("%s  last close $%.2f on %s" % (sym, bars[-1][3], last_day))
    print("Volatility now: %.2f%% a day (about %.0f%% a year), %d daily bars." % (
        sigma * 100, sigma * math.sqrt(252) * 100, len(bars)))
    for h in args.horizons:
        f = forecast(bars, h, level)
        bt = backtest(bars, h, level)
        rows.append({"forecast": f, "backtest": bt})
        c0 = f["last_close"]
        label = "next session" if h == 1 else "next %d sessions" % h
        print("\n%s (%.0f%% range)" % (label.capitalize(), args.level))
        print("  Close lands between  $%.2f and $%.2f   (%s to %s)" % (
            f["close_low"], f["close_high"], pct(f["close_low"], c0), pct(f["close_high"], c0)))
        print("  High stays under     $%.2f   (%s)" % (f["high_ceiling"], pct(f["high_ceiling"], c0)))
        print("  Low stays above      $%.2f   (%s)" % (f["low_floor"], pct(f["low_floor"], c0)))
        print("  Check on %d past days (about %.0f independent): %s" % (
            bt["tests"], bt["effective_tests"], verdict(bt)))
        if "close_hit" in bt:
            print("    ceiling held %.0f%%, floor held %.0f%% (target %.0f%% each); "
                  "a bell-curve range hit %.0f%%" % (
                      bt["high_hit"] * 100, bt["low_hit"] * 100, bt["target_side"] * 100,
                      bt["normal_hit"] * 100))
    print("\nA range, not a prediction: the median is today's close, with the stock's own past "
          "trend taken out. Earnings, news and halts can break any range. Not financial advice.")
    if args.write:
        path = args.out or os.path.join("trader", "predict.json")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"created_by": "trader-predict", "symbol": sym, "as_of": last_day,
                       "level": args.level, "forecasts": rows}, fh, indent=2)
        print("Wrote %s." % path)
    if args.json:
        sys.__stdout__.write(json.dumps({"symbol": sym, "as_of": last_day, "forecasts": rows},
                                        indent=2) + "\n")
    return 0


def run_backtest(args):
    sym, bars = load(args)
    level = args.level / 100.0
    print("%s walk-forward check on %d daily bars, %.0f%% range" % (sym, len(bars), args.level))
    for h in args.horizons:
        bt = backtest(bars, h, level)
        print("  %d session%s: %s" % (h, "" if h == 1 else "s", verdict(bt)))
        if "close_hit" in bt:
            print("    empirical range hit %.0f%% (avg width %.1f%%); bell-curve range hit %.0f%% "
                  "(avg width %.1f%%)" % (bt["close_hit"] * 100, bt["avg_width"] * 100,
                                          bt["normal_hit"] * 100, bt["normal_width"] * 100))
    return 0


def load(args):
    if args.offline:
        sym, bars = parse_chart(read_text(args.offline))
        if args.symbol:
            sym = args.symbol.upper()
    else:
        if not args.symbol:
            raise SystemExit("error: give a ticker, or --offline FILE")
        sym = args.symbol.upper()
        got, bars = parse_chart(fetch_chart(sym))
        sym = got if got != "?" else sym
    if len(bars) < WARM + MIN_POOL + 10:
        raise SystemExit("error: %s has only %d usable daily bars; need about %d" % (
            sym, len(bars), WARM + MIN_POOL + 10))
    return sym, bars


def horizon_list(text):
    try:
        out = [int(x) for x in text.split(",") if x.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("use whole numbers like 1,5")
    if not out:
        raise argparse.ArgumentTypeError("give at least one horizon, like 1,5")
    return out


def build_parser():
    p = argparse.ArgumentParser(description="Range forecaster (trader-predict).")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, helptext in (("forecast", run_forecast, "close, high and low ranges"),
                               ("backtest", run_backtest, "walk-forward check only")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("symbol", nargs="?")
        s.add_argument("--horizons", type=horizon_list, default=[1, 5],
                       help="sessions ahead, comma separated (default 1,5)")
        s.add_argument("--level", type=float, default=80.0,
                       help="odds the close lands inside the range, percent (default 80)")
        s.add_argument("--offline", help="a saved Yahoo daily chart JSON (.json or .json.gz)")
        s.set_defaults(fn=fn)
        if name == "forecast":
            s.add_argument("--write", action="store_true",
                           help="save the result to trader/predict.json (or --out)")
            s.add_argument("--out", help="where --write saves it")
            s.add_argument("--json", action="store_true",
                           help="print only JSON, no report")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not 50 <= args.level <= 99:
        raise SystemExit("error: --level must be between 50 and 99")
    if getattr(args, "out", None) and not args.write:
        raise SystemExit("error: --out only goes with --write")
    if any(h < 1 or h > 20 for h in args.horizons):
        raise SystemExit("error: --horizons must be between 1 and 20 sessions")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
