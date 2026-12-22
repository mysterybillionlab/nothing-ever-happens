"""Report 1: the bot's own universe (standalone markets), the rule 'buy NO at the first price <= 0.65, hold'.

    python backtest/04_report_standalone.py

Cost sensitivity, calibration by entry price, months, volume, the effect of an entry floor, and what a bot
buys at the moment it is switched on.
"""

from collections import defaultdict

from common import (CAP, FEE_RATE, load_history, load_pool, mean, monthly_starts, resample_ci, row, simulate,
                    simulate_starts)


def main() -> None:
    pool = load_pool()
    recs = {r["id"]: r for r in pool["recs"] if r["seg"] == "standalone" and r.get("n_event_markets") == 1}
    hist = load_history()
    everything = lambda market: True
    base = simulate(recs, hist, everything, spread=0.01)
    print(f"range {pool['range'][0]} .. {pool['range'][1]} | standalone candidates (single-market events): {len(recs)}"
          f" | with price history: {sum(1 for i in recs if i in hist)} | trades at +1c: {len(base)}")
    print(f"NO resolves in {mean(not recs[i]['yes_won'] for i in recs if i in hist):.1%} of these markets\n")

    print("=== cost sensitivity: assumed cost above the recorded price (return per trade, trade bootstrap 95%) ===")
    for spread in (0.01, 0.02, 0.035, 0.05):
        for fee in (0.0, FEE_RATE):
            trades = simulate(recs, hist, everything, spread=spread, fee_rate=fee)
            low, high = resample_ci(trades)
            label = f"+{spread * 100:.1f}c" + (f" and {fee:.0%} fee model" if fee else "")
            print(f"  {label:<26} n={len(trades):4d}  {mean(t['roi'] for t in trades):+7.1%}  [{low:+.1%}, {high:+.1%}]")
    cost_case = simulate(recs, hist, everything, spread=0.035, fee_rate=FEE_RATE)
    low, high = resample_ci(cost_case, key="month")
    print(f"  +3.5c and fees, resampling whole months: [{low:+.1%}, {high:+.1%}] ({len({t['month'] for t in cost_case})} months)")

    print("\n=== does NO win more often than its price implies? (+1c) ===")
    for lo, hi in ((0, 0.10), (0.10, 0.20), (0.20, 0.35), (0.35, 0.50), (0.50, CAP + 0.001)):
        rows = [t for t in base if lo <= t["e"] < hi]
        if len(rows) >= 15:
            print(f"  entry {lo:.2f}-{min(hi, CAP):.2f}  n={len(rows):4d}  NO won {mean(t['win'] for t in rows):5.1%} "
                  f"paid {mean(t['e'] for t in rows):5.1%}  return {mean(t['roi'] for t in rows):+7.1%}")

    print("\n=== by month of resolution (+1c) ===")
    by_month = defaultdict(list)
    for trade in base:
        by_month[trade["month"]].append(trade)
    negative = sum(1 for rows in by_month.values() if mean(t["roi"] for t in rows) < 0)
    print(f"  months with a negative return: {negative} of {len(by_month)}")

    print("\n=== by total market volume (+1c) ===")
    for lo, hi in ((10e3, 25e3), (25e3, 100e3), (100e3, 1e12)):
        rows = [t for t in base if lo <= t["vol"] < hi]
        if len(rows) >= 15:
            low, high = resample_ci(rows)
            name = f"{lo / 1e3:.0f}k-" + ("inf" if hi > 1e11 else f"{hi / 1e3:.0f}k")
            print(f"  volume {name:<9} n={len(rows):4d}  {mean(t['roi'] for t in rows):+7.1%}  [{low:+.1%}, {high:+.1%}]")

    print("\n=== entry floor: change in return per trade versus no floor (+1c, paired bootstrap) ===")
    for floor in (0.05, 0.10, 0.15, 0.20, 0.25, 0.30):
        kept = [t["roi"] for t in base if t["e"] >= floor]

        def change(rows, floor=floor):
            kept_rows = [t["roi"] for t in rows if t["e"] >= floor]
            return mean(kept_rows) - mean(t["roi"] for t in rows) if kept_rows else float("nan")

        low, high = resample_ci(base, stat=change)
        print(f"  floor {floor:.2f}: keeps {len(kept):4d} of {len(base)}  change {change(base):+6.1%}  [{low:+.1%}, {high:+.1%}]")

    # The tables above assume the bot sees each market as soon as it qualifies. A bot that is switched on
    # buys what is already there. Last start: 2026-09-01, so that every market ending within 90 days is in the data.
    starts = monthly_starts("2025-01", "2026-09")
    print(f"\n=== bot switched on on the 1st of each month ({len(starts)} starts, intervals resample events) ===")
    for spread, fee in ((0.01, 0.0), (0.035, FEE_RATE), (0.05, FEE_RATE)):
        trades = simulate_starts(recs, hist, starts, spread=spread, fee_rate=fee)
        print(f"  +{spread * 100:.1f}c" + (f" and {fee:.0%} fee model" if fee else ""))
        print("  " + row("all buys", trades))
        for lo, hi, name in ((0, 0.15, "NO under 0.15"), (0.15, 0.45, "0.15 - 0.45"), (0.45, CAP + 0.001, "0.45 - 0.65")):
            print("  " + row("   " + name, [t for t in trades if lo <= t["e"] < hi]))
        print("  " + row("   with a 0.15 floor", [t for t in trades if t["e"] >= 0.15]))
        low, high = resample_ci(trades, key="month")
        by_start = defaultdict(list)
        for trade in trades:
            by_start[trade["month"]].append(trade["roi"])
        negative = sum(1 for rois in by_start.values() if mean(rois) < 0)
        print(f"    resampling whole starts: [{low:+.1%}, {high:+.1%}]; starts with a negative return: {negative} of {len(by_start)}")


if __name__ == "__main__":
    main()
