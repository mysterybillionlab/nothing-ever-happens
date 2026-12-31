# Nothing Ever Happens Polymarket Bot

Focused async Python bot for Polymarket that buys No on standalone non-sports yes/no markets.

*FOR ENTERTAINMENT ONLY. PROVIDED AS IS, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED. USE AT YOUR OWN RISK. THE AUTHORS ARE NOT LIABLE FOR ANY CLAIMS, LOSSES, OR DAMAGES.*

![Dashboard screenshot](docs/dashboard.jpg)

- `bot/`: runtime, exchange clients, dashboard, recovery, and the `nothing_happens` strategy
- `scripts/`: operational helpers for deployed instances and local inspection
- `tests/`: focused unit and regression coverage

## Runtime

The bot scans standalone markets, looks for NO entries below a configured price cap, tracks open positions, exposes a dashboard, and persists live recovery state when order transmission is enabled.

The runtime is `nothing_happens`.

## Safety Model

Real order transmission requires all three environment variables:

- `BOT_MODE=live`
- `LIVE_TRADING_ENABLED=true`
- `DRY_RUN=false`

If any of those are missing, the bot uses `PaperExchangeClient`.

Additional live-mode requirements:

- `PRIVATE_KEY`
- `FUNDER_ADDRESS` for signature types `1` and `2`
- `DATABASE_URL`
- `POLYGON_RPC_URL` for proxy-wallet approvals and redemption

## Paper Trading (no credentials, no money)

Paper mode is the default. It trades against Polymarket's **real public order books**: each BUY walks
the real asks up to `max_entry_price`, pays the taker fee advertised by Gamma for that market, and is
rejected when the book is too thin. Cash, positions and settled trades are stored in
`paper_state.json`, so a restart never forgets a position or buys the same market twice. Resolved
markets are settled automatically (`shares x final price` goes back to cash).

```bash
python -m bot.main                       # run (leave it running for weeks)
python scripts/paper_report.py           # win rate, ROI per trade + bootstrap CI, open positions
python scripts/paper_report.py --csv trades.csv
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `PAPER_STATE_PATH` | `paper_state.json` | state file (delete it to start a fresh run) |
| `PAPER_INITIAL_BALANCE` | `1000` | starting paper cash in USD |
| `PAPER_FEE_RATE` | unset | unset = use each market's Gamma `feeSchedule`; `0` = no fees |
| `PAPER_SETTLE_INTERVAL_SEC` | `900` | how often resolved markets are settled |
| `PAPER_REAL_BOOKS` | `1` | `0` = old fake exchange (fixed 0.50 ask, never settles) |

Modelling assumptions: fills are instantaneous at the book's current asks (no latency, no price move
between decision and fill), the fee is `rate * (p * (1 - p)) ** exponent` per share, and no market
impact on later fills. Wait for a few dozen *settled* trades before drawing any conclusion: the
report prints a confidence interval once there are 10.

`min_market_volume` (config, default `10000` in `config.example.json`) filters micro-markets
server-side during discovery; set it to `0` to scan everything.

### Read this first: what the bot buys when you switch it on

The "first price" backtests assume the bot sees each market as soon as it first qualifies. A bot that has just
been started buys what is already there, including markets whose NO has collapsed because the outcome is nearly
settled. Simulated as a bot switched on on the 1st of each month from Jan 2025 to Sep 2026 (standalone universe,
3.5c above the recorded price plus a 5% fee model, 95% intervals resampling events; `backtest/`):

| bought at switch-on | trades | return per trade |
| --- | --- | --- |
| everything in the band (what the bot does by default) | 279 | **-14.0%** (-30% to +4%) |
| NO under 0.15 | 68 | -87% (-100% to -60%) |
| NO 0.15 - 0.45 | 121 | +8% (-20% to +38%) |
| NO 0.45 - 0.65 | 90 | +12% (-8% to +32%) |
| everything, with `min_entry_price = 0.15` | 211 | +10% (-10% to +30%) |

For comparison, the same costs at the first qualifying price give +7.7% (-3% to +19%), and buying at the first
real fill of $20 or more gives +8.0% (-3% to +19%, `backtest/07_report_real_fills.py`). 14 of the 21 start dates
ended negative. A floor of 0.15 would have avoided the worst group, but that threshold was picked after seeing
these results and its interval still includes zero. Over a long run only the first purchases are of this kind;
markets created afterwards are bought as they qualify.

### Optional entry floor (`min_entry_price`)

`min_entry_price` (env `PM_NH_MIN_ENTRY_PRICE`, default `0` = off, the original behaviour) skips a
market whenever its best NO ask is below the floor. The cap `max_entry_price` is unchanged, so the
bot trades the band `[min_entry_price, max_entry_price]`. It must be `>= 0` and below
`max_entry_price`. Because the floor applies to the best ask, a fill can never average below it.

Status: **not recommended, kept off.** A first backtest (156 trades) suggested the cheapest entries
(NO under 0.20) were the worst bucket, but that came from only 15 trades. An extended backtest on
692 resolved markets (Jan 2025 - Nov 2026, `backtest/`) did not confirm it: a 0.20 floor changes the
mean return per trade by -1.7% (95% CI -14% to +8%), i.e. no detectable effect, and cheap entries are
not reliably worse than the rest. **That is for entries at the first qualifying price only**: cheap NOs
bought when the bot is switched on did very badly (see above). The option remains for experiments.

To compare with and without the floor on live books, run two paper bots side by side with separate
state and ledger files, then read each report:

```bash
# A: original behaviour (no floor)
PAPER_STATE_PATH=paper_a.json TRADE_LEDGER_PATH=trades_a.jsonl python -m bot.main
# B: floor at 0.20
PM_NH_MIN_ENTRY_PRICE=0.20 PAPER_STATE_PATH=paper_b.json TRADE_LEDGER_PATH=trades_b.jsonl python -m bot.main

python scripts/paper_report.py --state paper_a.json
python scripts/paper_report.py --state paper_b.json
```

Both runs see the same markets at the same time, so the difference between them is the floor alone.
Do not set `DASHBOARD_PORT` on both (they would fight over the port).

### Optional segment: sports futures (`sports_futures`, paper mode only)

> **Correction, 2026-12-31: the backtested gain of this segment is not real. Leave it off.** The figures below
> buy at *recorded* prices, and the price history records the midpoint of an empty book (often 0.50) as a price.
> Checked against the trade tape (`backtest/07_report_real_fills.py`): of the entries made within two days of a
> market's creation, 84% were in markets where nobody had traded yet, and only 10% had a real fill at that price
> or better within 24 hours. Buying at the first real fill of $20 or more instead turns **+27.4%** (+21% to +33%)
> into **-1.0%** (-8% to +6%, 400 trades), and -0.6% (-10% to +8%) once the market has already traded 10,000
> shares. The price band, the market-age effect and the comparison with other segments below rest on the same
> recorded prices; they are kept for the record only.

The original bot skips sports, crypto, finance and every market that shares an event with another
market. `sports_futures` (env `PM_NH_SPORTS_FUTURES`, default `off`) additionally trades **sports
futures and awards** ("will X win the title / the MVP / the Heisman"), which live in multi-market
events by nature:

| value | markets admitted |
| --- | --- |
| `off` | the original universe only |
| `negrisk` | + multi-candidate (mutually exclusive) sports-futures markets |
| `all` | + every other sports future (single yes/no questions) |

A sports future is a market that is not a single game or a series market (`sportsMarketType`,
`gameStartTime`, `seriesSlug`), does not match a crypto or finance keyword, and either carries a
sports fee type or mentions a sports keyword. The fee type is only ever used to *include* a market:
Gamma stamps today's season futures with `sports_fees_v3`, older ones have none. The entry rule (best
NO ask <= `max_entry_price`, hold to resolution) is unchanged.

Backtest on resolved markets, Jan 2025 - Nov 2026, run with the bot's own classifier (`backtest/`,
results in `backtest/results/`), buying 3.5c above the recorded price, taker fee `0.05 * p * (1 - p)`,
95% intervals resampling whole events:

| subset | trades | return per trade |
| --- | --- | --- |
| multi-candidate (`negrisk` mode) | 865 | **+19.3%** (+12% to +26%) |
| of which with today's sports fee type (all 2026) | 509 | +16.9% (+7% to +25%) |
| of which older markets without it | 356 | +22.8% (+13% to +32%) |
| single yes/no futures (what `all` adds) | 435 | +0.9% (-13% to +16%) |

So the gain sits in the multi-candidate markets. Within them it sits in one price band:

| NO entry price | trades | NO won | return per trade |
| --- | --- | --- | --- |
| 0.45 - 0.65 | 755 | 74% (57% paid) | **+27.7%** (+21% to +34%) |
| below 0.45 | 110 | 20% | negative in both groups: -34% (-69% to -1%) on today's kind (70 trades), -45% (-78% to -8%) on older ones (40 trades) |

The 0.45-0.65 band is positive in both independent groups (today's kind +25.1%, older +31.4%), in both
years (2025 +30.2%, 2026 +26.8%), and returns +20.4% (+14% to +26%) when the fill is 7c worse than the
recorded price. Cheaper entries are favourites of the market that the NO side rarely beats. That is why
`sports_futures_min_entry_price` (env `PM_NH_SPORTS_FUTURES_MIN_ENTRY_PRICE`) defaults to **0.45**: it is
a floor on the best NO ask that applies to sports-future markets only (0 disables it, the global
`min_entry_price` still applies if it is higher). The 0.45 threshold was chosen after seeing the same
data, so treat it as the band where the result replicated, not as a tuned optimum.

Inside the band, markets above $300k of volume returned +16% (-4% to +34%, 92 trades) against +29% under
that volume (663 trades): smaller, and not distinguishable from zero. Single yes/no futures (what `all`
adds) showed no measurable edge. `negrisk` is therefore the mode to try; `all` adds markets with no
measured edge.

**When the rule buys matters.** The backtest buys at the first price in the band. In the band, buying
within two days of a market's creation returned **+35.9%** (430 trades, +29% to +43%); buying later
returned +16.9% (325 trades, +6% to +27%), and on today's kind of market alone +14.4% (168 trades, -3% to
+31%). Entering at fixed moments before the end instead, the returns were +26.6% at 90 days (49 trades,
0% to +48%), +15.0% at 60 days, -0.6% at 30 days, +6.5% at 14 days and -13.5% at 7 days (49-84 trades
each, intervals 35 to 48 points wide); for today's kind of market alone they were -2% at 90 days, -10% at
60 days, -26% at 30 days (58 trades, -47% to -6%) and about 0% at 14 and 7 days. So the evidence points to
newly created markets, not to a number of days before the end, and a bot that buys whatever is in the band
today buys mostly older markets: expect less than the headline figures.

**Optional time filter** (`sports_futures_min_days_to_end`, env `PM_NH_SPORTS_FUTURES_MIN_DAYS_TO_END`,
default 0 = off): keep only sports futures that end in more than N days. It was added from an earlier,
smaller version of the timing check, and **the regenerated data does not support it** for today's kind of
market (see above). It is kept, off by default, as an experiment; do not read it as evidence-backed.
Market age at entry is what the data points to, see the next option.

**Optional market-age filter** (`sports_futures_max_age_days`, env `PM_NH_SPORTS_FUTURES_MAX_AGE_DAYS`,
default 0 = off): keep only sports futures created within the last N days (Gamma's `startDate`, else
`createdAt`; a market with no creation date is never bought). This was the lead the recorded prices pointed to;
it did not survive the check against real fills, see the correction above
(buying within two days of creation returned +35.9%, later +16.9%), and it is a **hypothesis to test in
paper mode**: the age effect was found after looking at the data. Things to know:

- A market that new has almost no volume, so the normal scan (which uses `min_market_volume`) cannot see
  it. With this option on, the bot runs an extra scan of markets created in the window, with no volume
  floor. On 2026-12-17 that took about 4.5 minutes for `2` days and about 8 minutes for `7` days, against
  about 30 seconds for the normal scan, on every market refresh (`market_refresh_interval_sec`, 600 s by
  default). Use 1 or 2, or lengthen the refresh interval.
- The backtest only covered markets that ended up with at least $10k of volume, and the markets this scan
  finds are mostly tiny (a few dollars of volume at the time). The bot's own checks (best ask in the band,
  enough book depth for the order) decide whether one is bought; the backtest does not cover thin ones.
- It only applies to sports futures; the original universe is untouched.

To test it, run two paper bots side by side with separate state files, one without the filter and one with
`2` (PowerShell, from the project folder, one tab each):

```powershell
$env:PM_NH_SPORTS_FUTURES = 'negrisk'; $env:PAPER_STATE_PATH = 'paper_fut_a.json'; $env:TRADE_LEDGER_PATH = 'trades_fut_a.jsonl'; python -m bot.main
$env:PM_NH_SPORTS_FUTURES = 'negrisk'; $env:PM_NH_SPORTS_FUTURES_MAX_AGE_DAYS = '2'; $env:PAPER_STATE_PATH = 'paper_fut_b.json'; $env:TRADE_LEDGER_PATH = 'trades_fut_b.jsonl'; python -m bot.main
```

Read each with `python scripts/paper_report.py --state paper_fut_a.json`; its "By market type" split
separates the multi-candidate trades (the futures) from the single-outcome ones (the original universe,
which both bots also trade). Futures stay open until their season ends, which is weeks to months away: in
the first days the trial shows what the bot buys (how many, at what fill against the ask, how old the
markets are), not whether it makes money.

Read this before using it:

- Six segments were compared with the bot's own universe and this one stood out; one standing out by
  luck is not unlikely. The other segments moved a lot between two random samples of the same data
  (multi-market events: +7% in a first sample, +17% in this one), which shows how noisy a few hundred
  trades are. The replication on today's kind of market reduces the risk without removing it.
- Markets are selected by their **final** volume (>= $10k), which is only known after the fact; a market
  that has just been created has none. Set `min_market_volume` to 0 if you want the bot to see new
  markets; how that selection affects the backtest is unknown.
- Keyword matching is by substring, so a few non-sports markets get in ("Mohammad" contains "mma",
  "multiple" contains "ipl"). The same noise is in the backtested markets, so the figures above include it.
- Prices come from price history, not from historical order books. `backtest/spread_probe.py` reads the
  live books: at the last run the best NO ask of neg-risk sports futures in the entry zone was a median
  1.0c (mean 1.4c, 13 books) above the midpoint; too few books of the bot's own universe were in the zone to
  say. An earlier manual read of 23 of those gave a median of 3.5c. Assume 2-5c.
- Positions stay open until the end of the season, and many can open at once (use `max_new_positions`
  to cap them). Several candidates of the same event can be bought, and they are correlated.
- Edges that get published tend to shrink.
- **Paper only.** Multi-candidate markets settle through the neg-risk contracts, and live order
  placement and redemption have not been tested for them. The bot refuses to start with live orders
  while `sports_futures` is not `off`.

Run it next to a bot without the segment, with separate state files, to see its real effect:

```bash
PM_NH_SPORTS_FUTURES=negrisk PAPER_STATE_PATH=paper_futures.json TRADE_LEDGER_PATH=trades_futures.jsonl python -m bot.main
python scripts/paper_report.py --state paper_futures.json   # also splits results by market type
```

## Polymarket API changes handled here

* `GET /positions` on the Data API (v1) is retired (HTTP 410). Positions now come from
  `/v2/positions` (cursor paging, snake_case records), mapped back to the legacy shape in
  `bot/data_api.py`. The `redeemable` filter is applied client-side because the API ignores it.
* Gamma rejects `offset > 2000` (HTTP 422). Market discovery now walks end-date windows and splits any
  window that hits the cap (`bot/standalone_markets.py`).
* Event siblings that fail the candidate filters now still evict an earlier standalone candidate.

**Live mode is not validated against the current exchange.** Only the Data API v2 position/redeem
discovery was migrated; order placement (`py-clob-client==0.34.6`) and on-chain redemption were not
exercised and may need the unified SDK. Do not enable live mode with real funds without testing it.

## Setup

```bash
pip install -r requirements.txt
cp config.example.json config.json
cp .env.example .env
```

`config.json` is intentionally local and ignored by git.

## Configuration

The runtime reads:

- `config.json` for non-secret runtime settings
- `.env` for secrets and runtime flags

The runtime config lives under `strategies.nothing_happens`. See [config.example.json](config.example.json) and [.env.example](.env.example).

You can point the runtime at a different config file with `CONFIG_PATH=/path/to/config.json`.

## Running Locally

```bash
python -m bot.main
```

The dashboard binds `$PORT` or `DASHBOARD_PORT` when one is set.

## Heroku Workflow

The shell helpers use either an explicit app name argument or `HEROKU_APP_NAME`.

```bash
export HEROKU_APP_NAME=<your-app>
./alive.sh
./logs.sh
./live_enabled.sh
./live_disabled.sh
./kill.sh
```

Generic deployment flow:

```bash
heroku config:set BOT_MODE=live DRY_RUN=false LIVE_TRADING_ENABLED=true -a "$HEROKU_APP_NAME"
heroku config:set PRIVATE_KEY=<key> FUNDER_ADDRESS=<addr> POLYGON_RPC_URL=<url> DATABASE_URL=<url> -a "$HEROKU_APP_NAME"
git push heroku <branch>:main
heroku ps:scale web=1 worker=0 -a "$HEROKU_APP_NAME"
```

Only run the `web` dyno. The `worker` entry exists only to fail fast if it is started accidentally.

## Tests

```bash
python -m pytest -q
```

## Included Scripts

| Script | Purpose |
| --- | --- |
| `scripts/db_stats.py` | Inspect live database table counts and recent activity |
| `scripts/export_db.py` | Export live tables from `DATABASE_URL` or a Heroku app |
| `scripts/wallet_history.py` | Pull positions, trades, and balances for the configured wallet |
| `scripts/parse_logs.py` | Convert Heroku JSON logs into readable terminal or HTML output |
| `backtest/` | Reproduces every backtest figure of this README from public endpoints, see `backtest/README.md` |

## Repository Hygiene

Local config, ledgers, exports, reports, and deployment artifacts are ignored by default.
