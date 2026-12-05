---
name: trader-verdict
description: >-
  Evidence Briefing. Weighs everything a swing trader looks at before a
  decision and says where it agrees and where it fights, ending in a lean
  (bullish, bearish or mixed) with a confidence level, never a bare buy or
  sell. Layers: technicals (trend, momentum, RSI stretch, volume, measured
  and tested against the stock's own past), fundamentals (revenue, net income
  and margin growth from SEC filings via trader-analyst), company news
  (trader-news plus web search), geopolitics and macro (read from the news
  and judged for that stock's exposure) and the expected range from
  trader-predict. Judged layers are labeled as opinions that cannot be
  backtested. Confidence is capped by the evidence. Use when the user says
  "should I buy", "is it the right time to sell", "what is the outlook on
  TSLA", "consider the news and fundamentals", "give me the full picture",
  "bull or bear case", "does geopolitics matter for this stock", or before
  /trader-entry on a swing trade.
argument-hint: "[TICKER] [--horizon 10]"
---

# trader-verdict

Nobody can say when to buy or sell. News, wars, rates and earnings are priced
in by people with faster feeds than any free tool has. What this skill does is
put the evidence in one place, score each part separately, show the conflicts
and check the one part that can be checked. The answer is a lean and how far
to trust it. It never places or suggests an order, and most people who trade
lose money.

`${CLAUDE_SKILL_DIR}` below is this skill's folder. It needs `trader-predict`
(the range) next to it, and uses `trader-analyst` and `trader-news` when asked.

```bash
python3 "${CLAUDE_SKILL_DIR}/verdict.py" TSLA                              # technicals + range only
python3 "${CLAUDE_SKILL_DIR}/verdict.py" TSLA --sec \
    --judge "news:bearish:probe opened into the CEO" \
    --judge "geopolitics:neutral:tariffs hit autos, TSLA builds in the US" \
    --risk "earnings Jan 28, inside the window"
python3 "${CLAUDE_SKILL_DIR}/verdict.py" TSLA --fundamentals facts.json --write
```

## How to run it, in this order

1. **Ticker and horizon.** Ask if missing. Default 10 sessions (a swing).
2. **Fundamentals.** SEC needs a name and email in its User-Agent. Ask the
   user what to use, or whether `SEC_USER_AGENT` is already set. Never use
   an address from their account or from memory. Then `--sec`, or
   `python3 trader-analyst/facts.py TICKER --json > facts.json` and pass
   `--fundamentals`. No contact given: skip the layer and say so.
3. **Company news.** Run `python3 trader-news/news.py --tickers TICKER --hours 72`
   and read it. Open the stories that matter: a headline is a lead, not a fact.
   Judge it: `--judge "news:bullish|bearish|neutral:one plain sentence"`.
4. **Geopolitics and macro.** Use web search for what is moving markets this
   week (wars, sanctions, tariffs, rate decisions, oil, the dollar). Then
   decide, for THIS company only, how exposed it is: supply chain, where it
   sells, what it costs it to make. Most world events do not touch most
   stocks, and "neutral, no clear exposure" is a normal and honest answer.
   Pass `--judge "geopolitics:LEAN:why"`. Cite the source in the sentence.
5. **Upcoming events.** Search for the next earnings date and any scheduled
   event inside the horizon. Pass each as `--risk "..."`. An earnings report
   inside the window makes every range too narrow.
6. **Run the tool**, show its output as printed, then explain it in plain words.

## Reading the result

- **Lean** is the weighted score of the layers: technicals 0.30,
  fundamentals 0.25, news 0.25, geopolitics 0.10, other layers 0.10. Layers
  you did not give are left out, not guessed.
- **Confidence** is capped by the evidence. High needs four layers, none
  against the lean, and technicals that have actually worked on this stock.
  Mixed is always low. Say so when it is low, and do not dress it up.
- **The technicals check** is the honest part: it asks whether bullish days
  were followed by better returns than bearish days on this stock, using
  overlapping windows corrected for. On the six stocks tried (TSLA, AAPL, KO,
  NVDA, MSFT, JPM, daily bars, 10 sessions) it found NO edge: every
  t-statistic was zero or negative. Report whatever it finds for the stock in
  front of you. If it says no edge, tell the user the technical layer is
  describing the chart, not forecasting it.
- **Judged layers are opinions.** Label them that way every time. They cannot
  be backtested, and a confident story about the news is not evidence that
  the price will follow it.

## Rules

- Never say "buy" or "sell" as an instruction. Say "the evidence leans
  bullish, confidence low" and why.
- Show the case against the lean, always.
- Never invent a layer. If news or geopolitics was not read, it is not used.
- Do not let a vivid story outvote the measured layers: judge the news by how
  it changes the company's earnings or risk, not by how loud it is.
- It does not place orders. Sizing is `/trader-budget`, the checks are
  `/trader-risk`, and only `/trader-broker` can lead to an order, and only
  after the user types yes.
- Say each time: not financial advice, the free data is unofficial and can
  lag, and the past has not promised the future.

## Failure notes

- `could not reach ...`: the network policy blocks the host. Yahoo (charts,
  news feed) and SEC need to be allowed. `--offline FILE` reads a saved chart.
- `fundamentals not scored: ...`: SEC refused or no contact was set.
- Fewer than 260 daily bars (new listings): refused rather than guessed.
- Banks and insurers report revenue differently, so their fundamentals layer
  can be blank.

Next: `/trader-entry` to time it, `/trader-exit` for the stop and target,
`/trader-timemachine` for the odds of the trade itself.
