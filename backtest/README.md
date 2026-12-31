# Backtest

Scripts that reproduce the backtest figures quoted in the main README. They read **public endpoints only**
(Gamma, the data API, the CLOB order-book endpoint): no credentials, no wallet, no orders.

Same rule as the bot: buy NO when its best ask is <= 0.65 and hold to resolution, equal dollars per trade.
Market filters and segment labels come from the bot's own code (`bot/standalone_markets.py`), so what is
backtested is what the bot would select.

## Run it

Needs the repository's `requirements.txt`; run from the repository root.

```bash
python backtest/01_fetch_resolved.py    # ~10 min: every resolved binary market with volume >= $10k, labelled by segment
python backtest/02_check_events.py      # a few min: exact "single-market event" check for the bot's universe
python backtest/03_fetch_history.py     # ~7 min: NO-token price history (resumable; --limit N for a quick test)
python backtest/04_report_standalone.py # the bot's universe: costs, months, volume, entry floor, what a fresh start buys
python backtest/05_report_segments.py   # the other segments, sports futures, price bands, timing, market age
python backtest/06_fetch_trades.py      # ~5 min: the trade tape of every market the rule buys (about 1,600)
python backtest/07_report_real_fills.py # the same rule at real fills, and with the volume known at entry
python backtest/spread_probe.py         # live order books: how far above the midpoint is the best NO ask?
```

Downloads go to `backtest/data/` (about 40 MB, git-ignored; set `BACKTEST_DATA` to move it). The date range
defaults to 2025-01-01 .. 2026-12-01 (`--start`, `--end` on step 1), so a rerun gives the same markets.
`backtest/results/` holds the output of one full run (2026-12-17).

| file | role |
| --- | --- |
| `common.py` | HTTP helpers, the bot's classifiers, the entry simulation, bootstrap intervals |
| `01_fetch_resolved.py` | downloads resolved markets, labels each one: `standalone`/`multi` (the bot's universe if its event has a single market), `negrisk`, `finance`, `crypto`, `game_series`, `updown`, `sports_future` |
| `02_check_events.py` | looks each candidate's event up in Gamma to confirm it has a single market |
| `03_fetch_history.py` | NO-token price history over the last 90 days of each market |
| `04_report_standalone.py`, `05_report_segments.py` | the tables |
| `06_fetch_trades.py`, `07_report_real_fills.py` | check of the two weakest assumptions: recorded prices and final volume |
| `spread_probe.py` | live order-book check of the cost assumption |

## How the numbers are built

- **Entry:** the first recorded price p with p + cost <= 0.65. The cost above the recorded price is an
  assumption (1 to 7 cents in the reports) because history gives prices, not order books. Some rows add a
  taker fee of `0.05 * p * (1 - p)` per share.
- **Intervals:** 95% bootstrap. Rows about a segment resample whole events (markets of one event move
  together); the bot-universe table resamples single trades, with one line resampling whole months.
- **Samples:** the bot's universe and sports futures are used whole where price history exists
  (futures: up to 1,800 with a sports fee type and 1,500 without); the other segments are seeded random
  samples of a few hundred markets each, so their rows are noisy.

## Limits to keep in mind

- Markets are selected by their **final** volume (>= $10k), which is only known after the fact.
- Prices are from price history (hourly where available, 4-hour buckets otherwise), not historical books. **In a
  market nobody has traded yet, the recorded price is the midpoint of an empty book**, often 0.50. This is what
  produced the sports-futures gain in report 05; report 07 shows it disappears at real fills.
- Report 07 only sees asks that somebody took. An ask that stood unfilled at a good price is invisible to it.
- An "entry floor" row drops the trades paid below it; it does not look for a later entry.
- The "switched on on the 1st of each month" table buys the last price recorded in the two days before the start;
  the same market can be bought at several starts.
- Many tests were run on the same data (several segments, price bands, entry dates). A result that stands
  out is not an out-of-sample result, and the price band and entry-age findings were found after the fact.
- Segment labels reflect how Gamma flags markets today: sports futures are stamped with a sports fee type
  only recently, which is why `sports_future` includes markets with or without the stamp.
