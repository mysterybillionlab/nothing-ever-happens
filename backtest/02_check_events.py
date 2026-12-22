"""Step 2: exact "single-market event" check for the bot's universe.

    python backtest/02_check_events.py

The bot only trades a market when its event has no other market. Step 1 can only count siblings among the
markets it downloaded, so each remaining candidate's event is looked up in Gamma and its market count stored
in ``n_event_markets`` (a market without an event counts as 1; None if the lookup failed).
Writes backtest/data/pool.json in place.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor

from common import DATA, GAMMA, get_json


def count_markets(slug: str):
    try:
        events = get_json(GAMMA + "/events", {"slug": slug})
    except RuntimeError:
        return slug, None
    return slug, len(events[0].get("markets") or []) if events else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", default=str(DATA / "pool.json"))
    args = parser.parse_args()

    pool = json.load(open(args.pool))
    standalone = [r for r in pool["recs"] if r["seg"] == "standalone"]
    slugs = sorted({r["event_slug"] for r in standalone if r["event_slug"]})
    print(f"{len(standalone)} candidates, {len(slugs)} events to look up", flush=True)
    counts: dict[str, int | None] = {}
    with ThreadPoolExecutor(6) as executor:
        for i, (slug, n) in enumerate(executor.map(count_markets, slugs)):
            counts[slug] = n
            if i % 200 == 0:
                print(f"events {i}/{len(slugs)}", flush=True)
    for record in standalone:
        record["n_event_markets"] = counts.get(record["event_slug"]) if record["event_slug"] else 1
    with open(args.pool, "w") as handle:
        json.dump(pool, handle)
    exact = sum(1 for r in standalone if r["n_event_markets"] == 1)
    print(f"single-market events: {exact} of {len(standalone)}; lookups that failed: "
          f"{sum(1 for r in standalone if r['n_event_markets'] is None)}", flush=True)


if __name__ == "__main__":
    main()
