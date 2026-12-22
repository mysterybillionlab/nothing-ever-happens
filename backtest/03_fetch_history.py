"""Step 3: NO-token price history for the markets the reports use.

    python backtest/03_fetch_history.py [--limit N]

Every market of the bot's universe, every sports future up to the sample sizes below, and a seeded sample of
the other segments. Resumable: markets already in backtest/data/hist.jsonl are skipped. Takes about 15 minutes.
"""

import argparse
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from common import DATA, UTC, load_pool, parse_ts, price_history

SAMPLE = {"multi": 450, "negrisk": 450, "finance": 350, "crypto": 450, "game_series": 450, "updown": 150}
FUTURES_STAMPED, FUTURES_TEXT = 1800, 1500  # sports futures with / without a sports fee type
FIRST, LAST = datetime(2025, 1, 15, tzinfo=UTC).timestamp(), datetime(2026, 11, 30, tzinfo=UTC).timestamp()


def select(recs: list[dict]) -> list[dict]:
    rnd = random.Random(5)
    by_group: dict[str, list[dict]] = {}
    for record in recs:
        end = parse_ts(record["endDate"])
        if not (FIRST <= end <= LAST):
            continue
        if record["seg"] == "standalone" and record.get("n_event_markets") != 1:
            continue
        group = record["seg"]
        if group == "sports_future":
            group = "futures_stamped" if record["stamped"] else "futures_text"
        by_group.setdefault(group, []).append(record)
    wanted = {**SAMPLE, "futures_stamped": FUTURES_STAMPED, "futures_text": FUTURES_TEXT}
    chosen: list[dict] = []
    for group, rows in by_group.items():
        rnd.shuffle(rows)
        chosen += rows[: wanted.get(group, len(rows))]  # standalone: all of them
    return chosen


def fetch_one(record: dict, now: float) -> dict:
    end = parse_ts(record["endDate"])
    start = parse_ts(record["startDate"]) or parse_ts(record["createdAt"])
    closed = parse_ts(record.get("closedTime")) or end
    first, last = max(start, end - 90 * 86400), min(end, closed)
    if last <= first:
        return {"id": record["id"], "pts": [], "skip": "empty_window"}
    points, failed = price_history(record["no_token"], first, last, now)
    return {"id": record["id"], "pts": points, "failed": failed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0, help="fetch at most this many markets (smoke test)")
    args = parser.parse_args()

    path = DATA / "hist.jsonl"
    done: set[str] = set()
    if path.exists():
        with open(path) as handle:
            done = {json.loads(line)["id"] for line in handle}
    todo = [r for r in select(load_pool()["recs"]) if r["id"] not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(todo)} markets to fetch ({len(done)} already stored)", flush=True)
    now, started = time.time(), time.time()
    with open(path, "a") as handle, ThreadPoolExecutor(8) as executor:
        for i, result in enumerate(executor.map(lambda r: fetch_one(r, now), todo)):
            handle.write(json.dumps(result) + "\n")
            if i % 200 == 0:
                handle.flush()
                print(f"history {i}/{len(todo)}  {time.time() - started:.0f}s", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
