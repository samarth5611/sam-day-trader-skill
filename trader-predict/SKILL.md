---
name: trader-predict
description: >-
  Range Forecaster. Estimates where a stock's close, high and low are likely
  to land over the next session and the next 5 sessions, as a RANGE with
  stated odds, never a single price. Reads about 5 years of free Yahoo daily
  bars, measures today's volatility (recent days count more), takes the shape
  of the tails from the stock's own history, and prints the close range, the
  ceiling the high should stay under and the floor the low should stay above.
  Then proves itself: a walk-forward backtest re-makes the same forecast on
  every past day using only what was known that day and reports how often the
  real close landed inside, next to a plain bell-curve range, and says
  calibrated, too narrow or too wide. Centred on today's close and nothing is placed.
  Use when the user says "predict TSLA", "where will it close", "how far can
  it move", "what is the range for tomorrow", "expected move", "how wide
  should my stop be", "forecast this week", or before /trader-exit to sanity
  check a stop and a target.
argument-hint: "[TICKER] [--horizons 1 5] [--level 80]"
---

# trader-predict

Nobody can tell you what a stock will do. What a tool can do honestly is say
how far it usually moves and how sure it is. This skill gives a range and the
odds that the real price lands in it, then checks itself against the stock's
own past so you can see whether those odds have been telling the truth. A
forecast here is a guide to size and spacing, not a signal to buy or sell.
Most people who day trade lose money, and a tidy range does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/predict.py" forecast TSLA                 # next session and next 5, 80 % range
python3 "${CLAUDE_SKILL_DIR}/predict.py" forecast TSLA --level 90 --horizons 1,3,5
python3 "${CLAUDE_SKILL_DIR}/predict.py" forecast TSLA --write         # -> trader/predict.json (or --out FILE)
python3 "${CLAUDE_SKILL_DIR}/predict.py" backtest TSLA                 # only the walk-forward check
python3 "${CLAUDE_SKILL_DIR}/predict.py" forecast --offline chart.json # a saved Yahoo daily chart
```

Standard library Python, no keys, one Yahoo request per ticker.

## What it does

1. Fetches about 5 years of daily bars.
2. Volatility now: an exponentially weighted average of squared daily log
   returns (decay 0.94). Recent days count more than old ones.
3. For every past day, measures where the close, the highest high and the
   lowest low of the next h sessions landed, in units of the volatility known
   that day. That pool carries the stock's own fat tails.
4. Forecast = last close x exp(volatility now x a quantile of the pool). The
   close range is the middle `level` % of the pool. The ceiling and the floor
   are the one-sided quantiles the high and the low have stayed inside.
5. The pool carries the stock's own past trend, so its median close is moved
   back to zero. The median of every range is today's close, not tilted up
   for a stock that has rallied or down for one that has sold off.

## How to run it

1. Ask for the ticker if the user did not give one. Default horizons 1 and 5,
   level 80.
2. Run `forecast`. Show the numbers as the tool printed them.
3. Read the check line aloud. This is the part that matters:
   - **Calibrated** (hit within the printed tolerance of the target, 3 points
     or more; wider for longer horizons because their windows overlap and
     there are fewer independent tests): the range has been
     honest on this stock. Use it.
   - **Too narrow**: real prices left the range more often than promised.
     Say so, and widen any stop or target set from it.
   - **Too wide**: real moves were smaller than the range. It is safe but
     loose.
4. Explain it in plain words: "an 80 % range means about 8 days in 10 it
   lands inside, and about 2 in 10 it does not."
5. Offer the next step, never take it: the ceiling and floor can sanity
   check a stop and a target from `/trader-exit`, and `/trader-timemachine`
   replays the day itself.

## Reading the output

Sample run on made-up (synthetic) prices, to show the layout:

```
Next 5 sessions (80% range)
  Close lands between  $121.36 and $129.44   (-3.3% to +3.2%)
  High stays under     $130.49   (+4.0%)
  Low stays above      $120.13   (-4.2%)
  Check on 750 past days (about 150 independent): Calibrated: the real close landed inside 81% of the time (target 80%, give or take 7 points).
    ceiling held 90%, floor held 92% (target 90% each); a bell-curve range hit 78%
```

- The close range is where the day ends. 1 day in 10 ends above it and 1 in
  10 below it at the 80 % level.
- The ceiling and the floor include the whole day's swings, so they are
  wider than the close range.
- A stop tighter than the normal daily wobble is likely to be hit by noise.

## Rules

- A range, never "TSLA will close at 372". If the user asks for one number,
  give the range and say why.
- Always show the check line. A forecast without its backtest is a guess.
- It knows nothing about earnings dates, halts or headlines. Before relying
  on a range, run `/trader-news` and `/trader-analyst`: an earnings report
  inside the window makes every range here too narrow.
- Daily bars only: it says nothing about the next 5 minutes.
- Never place or suggest an order. Sizing is `/trader-budget`, and only
  `/trader-broker` can lead to an order, and only after the user types yes.
- Say it each time: this is not financial advice, and the free Yahoo data is
  unofficial and can lag.

## Failure notes

- `could not reach query2.finance.yahoo.com`: the network blocks Yahoo. Use
  `--offline FILE` with a saved chart, or try again later.
- `only N usable daily bars`: new listings do not have enough history. The
  tool refuses rather than guess.
- Splits and dividends are already adjusted in Yahoo's close, but a stock
  that changed its business can have an old past that no longer fits.

Next: `/trader-exit` for the stop and target, `/trader-timemachine` for the
odds of the trade itself.
