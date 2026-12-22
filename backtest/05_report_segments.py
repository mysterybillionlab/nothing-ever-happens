"""Report 2: the same rule on the segments the bot excludes, and the sports-futures drill-down.

    python backtest/05_report_segments.py

Every row uses a cost of 3.5c above the recorded price and 95% intervals that resample whole events (markets of
one event move together). Segments other than the bot's universe and sports futures are random samples.
"""

from common import FEE_RATE, load_history, load_pool, mean, resample_ci, row, simulate

BAND = 0.45  # floor of the band in which the sports-futures result was found (see README)


def main() -> None:
    pool = load_pool()
    recs = {r["id"]: r for r in pool["recs"] if r["seg"] != "standalone" or r.get("n_event_markets") == 1}
    hist = load_history()
    spread = 0.035

    def seg(*names):
        return lambda market: market["seg"] in names

    print(f"universe of resolved binary markets by segment: {pool['universe']}\n")
    print("=== segments, +3.5c, no fee ===")
    for label, names in (("bot universe (standalone)", ("standalone",)), ("multi-market events", ("multi",)),
                         ("neg-risk, not sports", ("negrisk",)), ("finance", ("finance",)), ("crypto", ("crypto",)),
                         ("games and series", ("game_series",)), ("sports futures (all)", ("sports_future",))):
        print(row(label, simulate(recs, hist, seg(*names), spread=spread)))

    futures = seg("sports_future")
    print("\n=== sports futures, +3.5c with the fee model ===")
    groups = (
        ("all", futures),
        ("neg-risk (multi-candidate)", lambda m: futures(m) and m["negRisk"]),
        ("  with today's sports fee type", lambda m: futures(m) and m["negRisk"] and m["stamped"]),
        ("  without it (older markets)", lambda m: futures(m) and m["negRisk"] and not m["stamped"]),
        ("single yes/no futures", lambda m: futures(m) and not m["negRisk"]),
    )
    for label, select in groups:
        print(row(label, simulate(recs, hist, select, spread=spread, fee_rate=FEE_RATE)))

    negrisk_futures = lambda m: futures(m) and m["negRisk"]
    print("\n=== neg-risk futures by price paid, +3.5c with fees ===")
    trades = simulate(recs, hist, negrisk_futures, spread=spread, fee_rate=FEE_RATE)
    for lo, hi in ((0, 0.15), (0.15, 0.30), (0.30, BAND), (BAND, 0.66)):
        print(row(f"entry {lo:.2f}-{min(hi, 0.65):.2f}", [t for t in trades if lo <= t["e"] < hi]))
    for label, select in (("today's kind, below the band", lambda m: negrisk_futures(m) and m["stamped"]),
                          ("older markets, below the band", lambda m: negrisk_futures(m) and not m["stamped"])):
        print(row(label, [t for t in simulate(recs, hist, select, spread=spread, fee_rate=FEE_RATE) if t["e"] < BAND]))

    print(f"\n=== neg-risk futures inside the band (paid >= {BAND}), with fees ===")
    for label, select in (("all", negrisk_futures), ("today's kind", lambda m: negrisk_futures(m) and m["stamped"]),
                          ("older markets", lambda m: negrisk_futures(m) and not m["stamped"])):
        print(row(label, simulate(recs, hist, select, spread=spread, fee_rate=FEE_RATE, min_entry=BAND)))
    for extra in (0.05, 0.07):
        print(row(f"all, paying +{extra * 100:.0f}c", simulate(recs, hist, negrisk_futures, spread=extra,
                                                              fee_rate=FEE_RATE, min_entry=BAND)))
    inside = simulate(recs, hist, negrisk_futures, spread=spread, fee_rate=FEE_RATE, min_entry=BAND)
    print(row("volume above $300k", [t for t in inside if t["vol"] >= 300e3]))
    print(row("volume below $300k", [t for t in inside if t["vol"] < 300e3]))

    print(f"\n=== neg-risk futures inside the band, entering a fixed time before the end ===")
    for days in (90, 60, 30, 14, 7):
        trades = simulate(recs, hist, negrisk_futures, spread=spread, fee_rate=FEE_RATE, min_entry=BAND,
                          days_before_end=days)
        print(row(f"{days:3d} days before the end", trades))
    print("today's kind of market only:")
    for days in (90, 60, 30, 14, 7):
        trades = simulate(recs, hist, lambda m: negrisk_futures(m) and m["stamped"], spread=spread,
                          fee_rate=FEE_RATE, min_entry=BAND, days_before_end=days)
        print(row(f"{days:3d} days before the end", trades))

    print("\n=== neg-risk futures inside the band: how old was the market when the rule bought? (first-price rule) ===")
    # a few prices predate the declared start date, hence the very negative lower bound of the first bucket
    ages = ((-10_000, 2, "within 2 days of creation"), (2, 14, "2 to 14 days after creation"),
            (14, 60, "14 to 60 days after creation"), (60, 10_000, "more than 60 days after creation"))
    for low, high, label in ages:
        print(row(label, [t for t in inside if t["age_days"] is not None and low <= t["age_days"] < high]))
    print(row("after the first 2 days (all)", [t for t in inside if t["age_days"] is not None and t["age_days"] >= 2]))
    print("today's kind of market only:")
    today = [t for t in inside if t["stamped"]]
    print(row("within 2 days of creation", [t for t in today if t["age_days"] is not None and t["age_days"] < 2]))
    print(row("after the first 2 days", [t for t in today if t["age_days"] is not None and t["age_days"] >= 2]))

    # stability of the first-price rule for the headline segment
    print("\n=== by year (first-price rule), neg-risk futures inside the band, with fees ===")
    for year in (2025, 2026):
        rows = [t for t in inside if t["year"] == year]
        print(row(f"{year}", rows))


if __name__ == "__main__":
    main()
