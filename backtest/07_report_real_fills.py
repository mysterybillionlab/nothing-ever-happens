"""Report 3: does the result survive real fills and the volume known at the moment of entry?

    python backtest/07_report_real_fills.py

The first two reports buy at a recorded price plus an assumed cost, in markets chosen by their FINAL volume. Here:
  recorded     the published rule: first recorded price that fits the cap, +3.5c
  volume       the same, but only once the market has already traded 10,000 shares (known at that moment)
  fills        first fill of $20 or more (the bot's trade size) in which somebody really took NO at 0.65 or less,
               at the price they paid
  both         first such fill after the market has already traded 10,000 shares: no assumed cost, no look-ahead
Every row includes the 5% fee model; intervals resample events.
"""

import json

from common import CAP, DATA, FEE_RATE, load_history, load_pool, mean, parse_ts, row, trade_return

DAY = 86400.0
COST = 0.035
LEVEL = "10000"
# Taker fee rates by Gamma feeType, as advertised at the end of 2026; other stamped types pay 0.01, unstamped none.
OWN_RATE = {"None": 0.0, "zero_fees": 0.0, "sports_fees_v3": 0.05, "tech_fees": 0.05, "general_fees": 0.05,
            "politics_elections_fees": 0.05, "finance_prices_fees": 0.05}


def load_tape() -> dict:
    with open(DATA / "trades.jsonl") as handle:
        return {t["id"]: t for t in map(json.loads, handle)}


def entries(recs, hist, tape, *, real_fills: bool, need_volume: bool, floor: float = 0.0, min_usd: float = 20.0) -> list[dict]:
    out = []
    for market_id, market in recs.items():
        fills = tape.get(market_id)
        if fills is None or not fills["complete"] or market_id not in hist:
            continue
        end = parse_ts(market["endDate"])
        opened = parse_ts(market.get("startDate")) or parse_ts(market.get("createdAt"))
        last = min(end, parse_ts(market.get("closedTime")) or end)
        after = max(opened, end - 90 * DAY)
        if need_volume:
            if LEVEL not in fills["crossed"]:
                continue
            after = max(after, fills["crossed"][LEVEL])
        if real_fills:
            found = next(((t, p) for t, p, size in fills["no_buys"]
                          if after <= t < last and 0 < p <= CAP and p * size >= min_usd), None)
        else:
            points = [p for p in hist[market_id]["pts"] if p[2] != 0]
            found = next(((t, p + COST) for t, p, _ in points if t >= after and p > 0 and p + COST <= CAP), None) if len(points) >= 3 else None
        if found is None or found[1] < floor:
            continue
        when, price = found
        out.append({
            "id": market_id, "e": price, "win": not market["yes_won"], "when": when, "stamped": bool(market.get("stamped")),
            "roi": trade_return(price, not market["yes_won"], FEE_RATE), "cl": market.get("event_slug") or market_id,
            "age_days": (when - opened) / DAY,
        })
    return out


def main() -> None:
    records, hist, tape = load_pool()["recs"], load_history(), load_tape()
    universes = (
        ("bot universe (standalone)", 0.0, {r["id"]: r for r in records if r["seg"] == "standalone" and r.get("n_event_markets") == 1}),
        ("neg-risk sports futures, NO at 0.45-0.65", 0.45, {r["id"]: r for r in records if r["seg"] == "sports_future" and r["negRisk"]}),
    )
    print(f"markets with a trade tape: {len(tape)}; incomplete (too many fills, left out of every row): "
          f"{sum(not t['complete'] for t in tape.values())}")
    rules = (("recorded", False, False), ("volume", False, True), ("fills", True, False), ("both", True, True))
    for name, floor, recs in universes:
        print(f"\n=== {name} ===")
        results = {label: entries(recs, hist, tape, real_fills=r, need_volume=v, floor=floor) for label, r, v in rules}
        for label, trades in results.items():
            print(row(label, trades))
        for label, volume in (("fills", False), ("both", True)):
            print(row(f"  {label}, any fill size", entries(recs, hist, tape, real_fills=True, need_volume=volume, floor=floor, min_usd=0)))
        for label in results:
            own = [{**t, "roi": trade_return(t["e"], t["win"], OWN_RATE.get(str(recs[t["id"]].get("feeType")), 0.01))}
                   for t in results[label]]
            print(row(f"  {label}, each market's own fee", own))
        for label in ("recorded", "fills", "both"):
            for title, test in (("within 2 days of creation", lambda t: t["age_days"] <= 2), ("later", lambda t: t["age_days"] > 2)):
                print(row(f"  {label}: {title}", [t for t in results[label] if test(t)]))
        if floor:
            for title, flag in (("today's kind", True), ("older markets", False)):
                print(row(f"  both: {title}", [t for t in results["both"] if t["stamped"] is flag]))

            # an empty book has a midpoint of 0.50, which the price history records as a price
            half = [t for t in results["recorded"] if abs(t["e"] - COST - 0.50) <= 0.0101]
            print(row("  recorded: price 0.49-0.51", half))
            print(row("  recorded: any other price", [t for t in results["recorded"] if t not in half]))

        # Could the published entries really have been bought?
        print("  published entries, by market age: share with no trade at all yet, and with a real NO fill at that price or better")
        for title, test in (("within 2 days", lambda t: t["age_days"] <= 2), ("later", lambda t: t["age_days"] > 2)):
            group = [t for t in results["recorded"] if test(t)]
            if not group:
                continue
            untraded = mean(tape[t["id"]]["first"] > t["when"] for t in group)

            def filled(trade, hours):
                return any(trade["when"] <= w <= trade["when"] + hours * 3600 and p <= trade["e"] + 1e-9
                           for w, p, _ in tape[trade["id"]]["no_buys"])

            shares = "  ".join(f"{h}h {mean(filled(t, h) for t in group):4.0%}" for h in (4, 24, 72))
            print(f"    {title:<14} n={len(group):4d}  no trade yet {untraded:4.0%} | filled within {shares}")
            for label, flag in (("filled within 24h", True), ("not filled", False)):
                print("  " + row(f"    {title}, {label}", [t for t in group if filled(t, 24) is flag]))


if __name__ == "__main__":
    main()
