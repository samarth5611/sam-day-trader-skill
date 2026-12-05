#!/usr/bin/env python3
"""Evidence briefing for trader-verdict. Standard library only.

Puts the layers a trader weighs side by side, scores each one, and says where
they agree and where they fight. It ends in a LEAN (bullish, bearish or mixed)
and a CONFIDENCE (low, medium, high), never a bare buy or sell, and it tests
the one layer that can be tested against the stock's own history.

    python3 verdict.py TSLA
    python3 verdict.py TSLA --horizon 10 --level 80
    python3 verdict.py TSLA --fundamentals facts.json
    python3 verdict.py TSLA --sec                        # runs trader-analyst (needs SEC_USER_AGENT)
    python3 verdict.py TSLA --judge "news:bearish:probe opened into the CEO" \\
                            --judge "geopolitics:neutral:tariffs hit autos, but TSLA builds in the US" \\
                            --risk "earnings on Jan 28, inside the window"
    python3 verdict.py --offline chart.json --json
    python3 verdict.py TSLA --write                      # -> trader/verdict.json

The layers:
  technicals    MEASURED. Trend (price vs the 50 and 200 day averages), momentum
                over 60 days in units of the stock's own volatility, stretch
                (RSI 14: very high leans against, very low leans for) and volume
                backing the recent move. Each is +1, 0 or -1; the layer is their
                mean. Tested: at every past day the same score is made from only
                that day's data and compared with the next `horizon` sessions.
  fundamentals  MEASURED, not tested. Revenue growth, net income growth and the
                operating margin against a year earlier, from trader-analyst's
                JSON. Valuation is shown but not scored: there is no honest
                baseline for it here.
  news, geopolitics, anything else you name  JUDGED. A person (or Claude, from
                reading the news) passes `--judge NAME:bullish|bearish|neutral:why`.
                These cannot be backtested and the report says so.
  range         The expected move over the horizon from trader-predict. It is
                risk information, it is not scored.

Weights (swing): technicals 0.30, fundamentals 0.25, news 0.25, geopolitics
0.10, any other judged layer 0.10. Layers you did not provide are dropped and
the rest are re-weighted. Score above +0.25 = bullish, below -0.25 = bearish.

Confidence is never higher than the evidence allows:
  high    four or more layers, none against the lean, and the technicals have
          shown a real edge on this stock (t-statistic of 2 or more)
  medium  three or more layers and the layers against the lean carry at most a
          quarter of the weight
  low     everything else, and always when the lean is mixed

Not a signal and not advice. It does not place or suggest an order.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _sibling(folder, name):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.isfile(path):
        raise SystemExit("error: needs the %s skill next to this one (%s)" % (folder, path))
    spec = importlib.util.spec_from_file_location("trader_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


predict = _sibling("trader-predict", "predict")

WEIGHTS = {"technicals": 0.30, "fundamentals": 0.25, "news": 0.25, "geopolitics": 0.10}
OTHER_WEIGHT = 0.10
LEANS = {"bullish": 1.0, "bearish": -1.0, "neutral": 0.0}
LEAN_AT = 0.25
MIN_BARS = 260        # 200 for the long average plus room to test
WARMUP = 200


# ---------------------------------------------------------------- data

def parse_bars(text):
    """Yahoo daily chart JSON -> (symbol, bars). A bar is (date, high, low, close, volume)."""
    try:
        res = json.loads(text)["chart"]["result"][0]
        stamps = res["timestamp"]
        q = res["indicators"]["quote"][0]
        sym = res.get("meta", {}).get("symbol", "?")
        off = res.get("meta", {}).get("gmtoffset", 0) or 0
    except (ValueError, KeyError, IndexError, TypeError):
        raise SystemExit("error: that is not a Yahoo daily chart JSON")
    vols = q.get("volume") or [None] * len(stamps)
    bars = []
    for i, ts in enumerate(stamps):
        try:
            h, l, c = q["high"][i], q["low"][i], q["close"][i]
        except (IndexError, KeyError):
            continue
        if h is None or l is None or c is None or c <= 0 or l <= 0 or h < l:
            continue
        v = vols[i] if i < len(vols) and vols[i] is not None else 0
        day = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=ts + off)).strftime("%Y-%m-%d")
        bars.append((day, float(h), float(l), float(c), float(v)))
    return sym, bars


# ---------------------------------------------------------------- technicals

def rsi_series(closes, n=14):
    """Wilder's RSI for every day; None until n returns exist."""
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1 + ag / al)
    return out


def technical_signals(bars):
    """For every day t: {trend, momentum, stretch, volume, score} from data up to t only."""
    closes = [b[3] for b in bars]
    vols = [b[4] for b in bars]
    n = len(bars)
    pre = [0.0]
    pv = [0.0]
    for c, v in zip(closes, vols):
        pre.append(pre[-1] + c)
        pv.append(pv[-1] + v)

    def sma(t, k):
        return (pre[t + 1] - pre[t + 1 - k]) / k

    def vavg(t, k):
        return (pv[t + 1] - pv[t + 1 - k]) / k

    sig = predict.ewma_sigmas(closes)
    rsi = rsi_series(closes)
    out = [None] * n
    for t in range(WARMUP, n):
        c = closes[t]
        s50, s200 = sma(t, 50), sma(t, 200)
        trend = 1 if (c > s50 and s50 > s200) else -1 if (c < s50 and s50 < s200) else 0
        z = math.log(c / closes[t - 60]) / (sig[t] * math.sqrt(60))
        momentum = 1 if z > 0.5 else -1 if z < -0.5 else 0
        r = rsi[t]
        stretch = -1 if r > 70 else 1 if r < 30 else 0
        volume = 0
        v50 = vavg(t, 50)
        if v50 > 0 and vavg(t, 5) / v50 > 1.3:
            move = math.log(c / closes[t - 5])
            volume = 1 if move > 0 else -1 if move < 0 else 0
        parts = {"trend": trend, "momentum": momentum, "stretch": stretch, "volume": volume}
        parts["score"] = sum(parts.values()) / 4.0
        parts["rsi"] = r
        parts["momentum_z"] = z
        out[t] = parts
    return out


def edge_test(bars, signals, horizon):
    """Did a bullish technical score precede better returns than a bearish one?"""
    closes = [b[3] for b in bars]
    buckets = {"bullish": [], "mixed": [], "bearish": []}
    for t in range(WARMUP, len(bars) - horizon):
        s = signals[t]["score"]
        key = "bullish" if s >= LEAN_AT else "bearish" if s <= -LEAN_AT else "mixed"
        buckets[key].append(math.log(closes[t + horizon] / closes[t]))

    def stats(xs):
        n = len(xs)
        if n < 2:
            return n, 0.0, 0.0
        m = sum(xs) / n
        v = sum((x - m) ** 2 for x in xs) / (n - 1)
        return n, m, v

    nb, mb, vb = stats(buckets["bullish"])
    nr, mr, vr = stats(buckets["bearish"])
    out = {"horizon": horizon,
           "days": {k: len(v) for k, v in buckets.items()},
           "mean_return": {k: (sum(v) / len(v) if v else None) for k, v in buckets.items()}}
    # overlapping windows are not independent: about n / horizon of them are
    eb, er = nb / float(horizon), nr / float(horizon)
    if eb >= 5 and er >= 5:
        se = math.sqrt(vb / eb + vr / er)
        out["edge"] = mb - mr
        out["t"] = (mb - mr) / se if se > 0 else 0.0
    else:
        out["edge"] = None
        out["t"] = None
    return out


# ---------------------------------------------------------------- fundamentals

def fundamentals_layer(data, price=None):
    """Score trader-analyst's JSON (a list of one ticker, or the ticker's dict)."""
    entry = data[0] if isinstance(data, list) else data
    rows = (entry.get("result") or {}).get("rows") or []
    if not rows:
        return None
    r0 = rows[0]
    parts = {}
    rev = r0.get("revenue_yoy")
    if rev is not None:
        parts["revenue growth"] = (1 if rev > 10 else -1 if rev < 0 else 0, "%+.1f%% vs a year earlier" % rev)
    ni = r0.get("net_income_yoy")
    if ni is not None:
        parts["net income growth"] = (1 if ni > 10 else -1 if ni < 0 else 0, "%+.1f%% vs a year earlier" % ni)
    if len(rows) >= 5 and r0.get("operating_margin") is not None and rows[4].get("operating_margin") is not None:
        d = r0["operating_margin"] - rows[4]["operating_margin"]
        parts["operating margin"] = (1 if d > 1 else -1 if d < -1 else 0, "%+.1f points vs a year earlier" % d)
    if not parts:
        return None
    score = sum(v[0] for v in parts.values()) / float(len(parts))
    info = {}
    eps = ((entry.get("result") or {}).get("ttm") or {}).get("eps_diluted")
    if price and eps and eps > 0:
        info["pe_ttm"] = price / eps
    return {"score": score, "parts": parts, "info": info, "quarter": r0.get("fiscal")}


def run_sec(ticker):
    """Run trader-analyst for one ticker; None plus a reason if it cannot."""
    path = os.path.join(os.path.dirname(HERE), "trader-analyst", "facts.py")
    try:
        done = subprocess.run([sys.executable, path, ticker, "--json", "--quarters", "6"],
                              capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "could not run trader-analyst: %s" % e
    if done.returncode != 0:
        return None, (done.stderr or done.stdout).strip().splitlines()[-1][:200]
    try:
        return json.loads(done.stdout), None
    except ValueError:
        return None, "trader-analyst did not return JSON"


# ---------------------------------------------------------------- judged layers

def parse_judge(text):
    """'news:bearish:why' -> (name, lean word, reason)."""
    parts = text.split(":", 2)
    if len(parts) < 3 or not parts[2].strip():
        raise SystemExit("error: --judge needs NAME:bullish|bearish|neutral:reason, got %r" % text)
    name, lean, why = parts[0].strip().lower(), parts[1].strip().lower(), parts[2].strip()
    if lean not in LEANS:
        raise SystemExit("error: lean must be bullish, bearish or neutral, got %r" % lean)
    if not name:
        raise SystemExit("error: --judge needs a layer name")
    return name, lean, why


# ---------------------------------------------------------------- combine

def combine(layers):
    """layers: {name: {"score", "weight", "measured"}} -> lean, score, confidence, why."""
    if not layers:
        return {"lean": "mixed", "score": 0.0, "confidence": "low", "layers": 0}
    total = sum(v["weight"] for v in layers.values())
    score = sum(v["weight"] * v["score"] for v in layers.values()) / total
    lean = "bullish" if score >= LEAN_AT else "bearish" if score <= -LEAN_AT else "mixed"
    return {"lean": lean, "score": score, "layers": len(layers), "total_weight": total}


def confidence(result, layers, edge):
    if result["lean"] == "mixed":
        return "low"
    sign = 1 if result["lean"] == "bullish" else -1
    total = sum(v["weight"] for v in layers.values())
    against = sum(v["weight"] for v in layers.values() if v["score"] * sign < 0)
    solid_edge = bool(edge and edge.get("t") is not None and edge["t"] >= 2)
    if len(layers) >= 4 and against == 0 and solid_edge:
        return "high"
    if len(layers) >= 3 and against / total <= 0.25:
        return "medium"
    return "low"


def lean_word(score):
    return "for" if score >= LEAN_AT else "against" if score <= -LEAN_AT else "neutral"


# ---------------------------------------------------------------- report

def build(sym, bars, args, facts=None, facts_note=None):
    closes = [b[3] for b in bars]
    signals = technical_signals(bars)
    now = signals[-1]
    edge = edge_test(bars, signals, args.horizon)
    layers = {}
    notes = []
    layers["technicals"] = {"score": now["score"], "weight": WEIGHTS["technicals"], "measured": True}
    fund = fundamentals_layer(facts, closes[-1]) if facts else None
    if fund:
        layers["fundamentals"] = {"score": fund["score"], "weight": WEIGHTS["fundamentals"], "measured": True}
    else:
        notes.append("fundamentals not scored" + (": " + facts_note if facts_note else
                     " (give --fundamentals FILE from trader-analyst, or --sec)"))
    judged = {}
    for text in args.judge or []:
        name, lean, why = parse_judge(text)
        judged[name] = {"lean": lean, "why": why}
        layers[name] = {"score": LEANS[lean], "weight": WEIGHTS.get(name, OTHER_WEIGHT), "measured": False}
    for need in ("news", "geopolitics"):
        if need not in judged:
            notes.append("%s not judged (give --judge %s:LEAN:why after reading it)" % (need, need))
    result = combine(layers)
    result["confidence"] = confidence(result, layers, edge)
    rng = predict.forecast([b[:4] for b in bars], args.horizon, args.level / 100.0)
    return {"symbol": sym, "as_of": bars[-1][0], "last_close": closes[-1], "horizon": args.horizon,
            "result": result, "layers": layers, "technicals": now, "edge": edge,
            "fundamentals": fund, "judged": judged, "range": rng, "notes": notes,
            "risks": list(args.risk or [])}


def say(x):
    return {1: "for", -1: "against", 0: "neutral"}[x]


def render(b):
    r = b["result"]
    t = b["technicals"]
    out = []
    out.append("%s  last close $%.2f on %s.  Swing view: the next %d sessions." % (
        b["symbol"], b["last_close"], b["as_of"], b["horizon"]))
    out.append("")
    out.append("LEAN: %s    CONFIDENCE: %s    (score %+.2f from %d layers)" % (
        r["lean"].upper(), r["confidence"].upper(), r["score"], r["layers"]))
    out.append("")
    out.append("Layer          Says      Weight  How it was made")
    out.append("technicals     %-8s  %.2f    measured, tested below" % (lean_word(t["score"]), b["layers"]["technicals"]["weight"]))
    for k in ("trend", "momentum", "stretch", "volume"):
        extra = {"momentum": " (60-day move = %+.1f x its normal swing)" % t["momentum_z"],
                 "stretch": " (RSI %.0f)" % t["rsi"]}.get(k, "")
        out.append("   %-11s %-8s%s" % (k, say(t[k]), extra))
    f = b["fundamentals"]
    if f:
        out.append("fundamentals   %-8s  %.2f    measured from %s filings, not tested" % (
            lean_word(f["score"]), b["layers"]["fundamentals"]["weight"], f.get("quarter") or "SEC"))
        for k, (s, d) in f["parts"].items():
            out.append("   %-17s %-8s (%s)" % (k, say(s), d))
        if f["info"].get("pe_ttm"):
            out.append("   valuation shown, not scored: P/E %.1f on trailing earnings" % f["info"]["pe_ttm"])
    for name, j in b["judged"].items():
        out.append("%-14s %-8s  %.2f    JUDGED, cannot be backtested: %s" % (
            name, lean_word(LEANS[j["lean"]]).replace("neutral", "neutral"), b["layers"][name]["weight"], j["why"]))
    for n in b["notes"]:
        out.append("not used       %s" % n)
    out.append("")
    # conflicts
    sign = 1 if r["lean"] == "bullish" else -1 if r["lean"] == "bearish" else 0
    against = [k for k, v in b["layers"].items() if sign and v["score"] * sign < 0]
    for_ = [k for k, v in b["layers"].items() if sign and v["score"] * sign > 0]
    if sign:
        out.append("Agree with the lean: %s." % (", ".join(for_) or "none"))
        out.append("Against the lean:    %s." % (", ".join(against) or "none"))
    else:
        out.append("The layers cancel out or are neutral: no side has the weight.")
    e = b["edge"]
    out.append("")
    out.append("Have the technicals worked on this stock? Over %d past days:" % sum(e["days"].values()))
    for k in ("bullish", "mixed", "bearish"):
        m = e["mean_return"][k]
        out.append("   %-8s days: %4d, then the next %d sessions averaged %s" % (
            k, e["days"][k], e["horizon"], "%+.2f%%" % (m * 100) if m is not None else "n/a"))
    if e["t"] is None:
        out.append("   Too few days in one group to say.")
    else:
        verdict = ("a real edge on this stock" if e["t"] >= 2 else
                   "the OPPOSITE of the signal (be careful)" if e["t"] <= -2 else
                   "no measurable edge: bullish days did no better than bearish ones")
        out.append("   Bullish minus bearish: %+.2f%% (t = %.1f): %s." % (e["edge"] * 100, e["t"], verdict))
    g = b["range"]
    out.append("")
    out.append("Expected range over %d sessions (%.0f%%): close $%.2f to $%.2f, high under $%.2f, low over $%.2f." % (
        b["horizon"], g["level"] * 100, g["close_low"], g["close_high"], g["high_ceiling"], g["low_floor"]))
    out.append("Use it to size a stop: a stop inside the normal swing is likely to be hit by noise.")
    if b["risks"]:
        out.append("")
        out.append("Risks flagged:")
        out.extend("   - " + x for x in b["risks"])
    out.append("")
    out.append("A lean is a summary of evidence, not a prediction, and the judged layers are opinions. "
               "Nothing was placed. Not financial advice.")
    return "\n".join(out)


def load_chart(args):
    if args.offline:
        text = predict.read_text(args.offline)
        sym, bars = parse_bars(text)
        if args.symbol:
            sym = args.symbol.upper()
    else:
        if not args.symbol:
            raise SystemExit("error: give a ticker, or --offline FILE")
        got, bars = parse_bars(predict.fetch_chart(args.symbol.upper()))
        sym = got if got != "?" else args.symbol.upper()
    if len(bars) < MIN_BARS:
        raise SystemExit("error: %s has only %d daily bars; need at least %d" % (sym, len(bars), MIN_BARS))
    return sym, bars


def build_parser():
    p = argparse.ArgumentParser(description="Evidence briefing (trader-verdict).")
    p.add_argument("symbol", nargs="?")
    p.add_argument("--horizon", type=int, default=10, help="sessions ahead (default 10, a swing)")
    p.add_argument("--level", type=float, default=80.0, help="odds for the range, percent")
    p.add_argument("--offline", help="a saved Yahoo daily chart JSON")
    p.add_argument("--fundamentals", help="trader-analyst facts.py --json output (a file)")
    p.add_argument("--sec", action="store_true", help="run trader-analyst now (needs SEC_USER_AGENT)")
    p.add_argument("--judge", action="append", metavar="NAME:LEAN:WHY",
                   help="a judged layer, e.g. news:bearish:CEO probe opened; repeatable")
    p.add_argument("--risk", action="append", help="a risk to show, e.g. earnings inside the window; repeatable")
    p.add_argument("--write", action="store_true", help="save to trader/verdict.json (or --out)")
    p.add_argument("--out")
    p.add_argument("--json", action="store_true", help="print only JSON")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not 1 <= args.horizon <= 20:
        raise SystemExit("error: --horizon must be between 1 and 20 sessions")
    if not 50 <= args.level <= 99:
        raise SystemExit("error: --level must be between 50 and 99")
    if args.out and not args.write:
        raise SystemExit("error: --out only goes with --write")
    sym, bars = load_chart(args)
    facts, note = None, None
    if args.fundamentals:
        with open(args.fundamentals, encoding="utf-8") as fh:
            facts = json.load(fh)
    elif args.sec:
        facts, note = run_sec(sym)
    b = build(sym, bars, args, facts, note)
    if args.json:
        print(json.dumps(b, indent=2, default=str))
    else:
        print(render(b))
    if args.write:
        path = args.out or os.path.join("trader", "verdict.json")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(b, fh, indent=2, default=str)
        if not args.json:
            print("Wrote %s." % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
