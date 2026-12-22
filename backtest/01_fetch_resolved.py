"""Step 1: download every resolved binary market (volume >= $10k) and label it with the bot's own classifiers.

    python backtest/01_fetch_resolved.py [--start 2025-01-01] [--end 2026-12-01]

Keeps every market of the bot's universe ('plain') and of the sports-futures segment, and a seeded random sample
of the other segments (capped, they are only used for comparison). Takes about 10 minutes for the full range.
Writes backtest/data/pool.json.
"""

import argparse
import json
import random
from collections import Counter

from common import DATA, KEEP, classify, parse_day, sm, stream_resolved  # noqa: F401

CAPS = {"game_series": 3000, "crypto": 2500, "updown": 1500, "negrisk": 3500}  # other segments are kept whole


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2025-01-01")
    parser.add_argument("--end", default="2026-12-01")
    parser.add_argument("--out", default=str(DATA / "pool.json"))
    args = parser.parse_args()

    rnd = random.Random(11)
    seen_ids: set[str] = set()
    event_counts: Counter = Counter()
    kept: dict[str, list[dict]] = {}
    seen_per_segment: Counter = Counter()
    universe: Counter = Counter()

    for day, batch in stream_resolved(parse_day(args.start), parse_day(args.end)):
        for market in batch:
            if market["id"] in seen_ids:
                continue
            seen_ids.add(market["id"])
            slug = sm._get_event_slug(market)
            if slug:
                event_counts[slug] += 1
            if not sm._is_binary_yes_no(market) or sm._has_excluded_title_phrase(market):
                continue
            try:
                prices = [float(x) for x in sm._load_json_list(market.get("outcomePrices"))]
            except (TypeError, ValueError):
                continue
            if prices not in ([1.0, 0.0], [0.0, 1.0]):  # only cleanly resolved markets
                continue
            yes_token, no_token = sm._parse_token_pair(market)
            if not yes_token or not no_token:
                continue
            outcomes = [str(o).strip().lower() for o in sm._load_json_list(market["outcomes"])]
            segment = classify(market)
            universe[segment] += 1
            record = {
                "id": market["id"], "q": (market.get("question") or "")[:140], "slug": market.get("slug"),
                "endDate": market["endDate"], "startDate": market.get("startDate"), "createdAt": market.get("createdAt"),
                "closedTime": market.get("closedTime"), "volumeNum": market.get("volumeNum"), "no_token": no_token,
                "yes_won": prices[outcomes.index("yes")] == 1.0, "event_slug": slug,
                "negRisk": bool(market.get("negRisk")), "feeType": market.get("feeType"),
                "stamped": sm._has_sports_fee_type(market), "seg": segment,
            }
            bucket = kept.setdefault(segment, [])
            seen_per_segment[segment] += 1
            cap = CAPS.get(segment)
            if cap is None or len(bucket) < cap:
                bucket.append(record)
            else:  # reservoir sampling keeps a uniform sample of everything seen
                j = rnd.randrange(seen_per_segment[segment])
                if j < cap:
                    bucket[j] = record
        if day.day == 1:
            print(f"{day.date()}  markets seen {len(seen_ids)}  segments {dict(universe)}", flush=True)

    # 'plain' markets whose event has other resolved markets are 'multi'; the rest need the exact check of step 2.
    recs = []
    for segment, rows in kept.items():
        for record in rows:
            if segment == "plain":
                siblings = event_counts.get(record["event_slug"], 0) if record["event_slug"] else 0
                record["seg"] = "multi" if siblings > 1 else "standalone"
            recs.append(record)
    payload = {"range": [args.start, args.end], "universe": dict(universe), "recs": recs}
    with open(args.out, "w") as handle:
        json.dump(payload, handle)
    print("saved", len(recs), "records;", "segments:", dict(Counter(r["seg"] for r in recs)), flush=True)


if __name__ == "__main__":
    main()
