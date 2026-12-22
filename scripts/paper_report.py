#!/usr/bin/env python3
"""Summarise a paper-trading run from paper_state.json (no network, no credentials).

Usage:
  python scripts/paper_report.py [--state paper_state.json] [--csv closed_trades.csv]

Open positions are valued at the last stored midpoint (updated by the running bot); positions that
have not been marked yet fall back to their cost.
"""

import argparse
import csv
import json
import math
import statistics
from datetime import datetime, timezone


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _bootstrap_ci(values: list[float], n: int = 4000) -> tuple[float, float]:
    import random

    rnd = random.Random(1)
    means = sorted(statistics.fmean(rnd.choices(values, k=len(values))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default="paper_state.json")
    parser.add_argument("--csv", default=None, help="write closed trades to this CSV file")
    args = parser.parse_args()

    with open(args.state) as handle:
        state = json.load(handle)

    start = float(state["initial_balance"])
    cash = float(state["cash"])
    positions = list(state["positions"].values())
    closed = list(state["closed"])

    open_cost = sum(p["cost"] for p in positions)
    open_value = sum(p["shares"] * (p.get("last_mark") or p["cost"] / p["shares"]) for p in positions)
    realized = sum(t["pnl"] for t in closed)
    equity = cash + open_value
    age_days = (datetime.now(timezone.utc).timestamp() - state["created_at"]) / 86400

    print(f"Run started {_fmt_ts(state['created_at'])} ({age_days:.1f} days ago)")
    print(f"Starting balance        ${start:,.2f}")
    print(f"Cash                    ${cash:,.2f}")
    print(f"Open positions          {len(positions)}  (cost ${open_cost:,.2f}, marked ${open_value:,.2f})")
    print(f"Equity (cash + marks)   ${equity:,.2f}  ({equity / start - 1:+.1%} vs start)")
    print(f"Realised P&L            ${realized:+,.2f} on {len(closed)} settled trades")

    if closed:
        wins = [t for t in closed if t["won"]]
        rois = [t["roi"] for t in closed]
        fees = sum(t["fees"] for t in closed)
        print()
        print(f"Win rate (NO won)       {len(wins) / len(closed):.1%}  ({len(wins)}/{len(closed)})")
        print(f"Avg entry price         {statistics.fmean(t['avg_price'] for t in closed):.3f}")
        print(f"Mean ROI per trade      {statistics.fmean(rois):+.1%}")
        if len(closed) >= 10:
            lo, hi = _bootstrap_ci(rois)
            print(f"  95% bootstrap CI      {lo:+.1%} .. {hi:+.1%}")
        else:
            print("  (fewer than 10 settled trades: no meaningful confidence interval yet)")
        print(f"Median holding time     {statistics.median(t['hold_days'] for t in closed):.1f} days")
        print(f"Fees paid               ${fees:,.2f}")

        print("\nBy entry price (avg fill):")
        buckets = [(0.0, 0.2), (0.2, 0.35), (0.35, 0.5), (0.5, 0.66)]
        for lo_b, hi_b in buckets:
            rows = [t for t in closed if lo_b <= t["avg_price"] < hi_b]
            if rows:
                win_rate = sum(t["won"] for t in rows) / len(rows)
                print(
                    f"  {lo_b:.2f}-{hi_b:.2f}  n={len(rows):3d}  win={win_rate:5.1%}  "
                    f"mean ROI={statistics.fmean(t['roi'] for t in rows):+7.1%}  pnl=${sum(t['pnl'] for t in rows):+,.2f}"
                )

        if any(t.get("neg_risk") for t in closed):
            print("\nBy market type (multi-candidate = neg-risk markets, e.g. sports futures):")
            for label, flag in (("single-outcome", False), ("multi-candidate", True)):
                rows = [t for t in closed if bool(t.get("neg_risk")) == flag]
                if rows:
                    print(
                        f"  {label:<16} n={len(rows):3d}  win={sum(t['won'] for t in rows) / len(rows):5.1%}  "
                        f"mean ROI={statistics.fmean(t['roi'] for t in rows):+7.1%}  pnl=${sum(t['pnl'] for t in rows):+,.2f}"
                    )

    if positions:
        print("\nOpen positions (largest first):")
        for p in sorted(positions, key=lambda p: -p["cost"])[:15]:
            mark = p.get("last_mark")
            print(
                f"  {p['slug'][:52]:<52} cost ${p['cost']:6.2f}  avg {p['notional'] / p['shares']:.3f}"
                f"  mark {('%.3f' % mark) if mark else ' n/a '}  ends {p['end_date'][:10]}"
            )

    if args.csv and closed:
        with open(args.csv, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(closed[0].keys()))
            writer.writeheader()
            writer.writerows(closed)
        print(f"\nWrote {len(closed)} closed trades to {args.csv}")

    if math.isnan(equity):
        raise SystemExit("state file looks corrupted")


if __name__ == "__main__":
    main()
