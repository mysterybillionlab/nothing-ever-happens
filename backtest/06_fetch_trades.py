"""Step 6: the trade tape of every market the first-price rule buys (bot universe and neg-risk sports futures).

    python backtest/06_fetch_trades.py [--limit N] [--workers N]

Writes data/trades.jsonl (resumable, smallest markets first). Per market: when cumulative volume crossed a few
thresholds, volume per hour, and every fill in which a taker took the NO side at 0.70 or less.

Taking the NO side means buying NO, or selling YES into a bid (a YES bid at q is a NO ask at 1 - q in
Polymarket's shared book). Such a fill proves NO was really for sale at that price at that moment. Volume is
counted in shares, as Gamma's volumeNum does. The endpoint only pages backwards from the newest fill, so a market
that needs more than MAX_PAGES pages is stored with complete = false.
"""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from common import DATA, DATA_API, GAMMA, get_json, load_history, load_pool, simulate

MAX_PAGES = 60
THRESHOLDS = (1_000, 10_000, 100_000)


def condition_ids(market_ids: list[str]) -> dict[str, str]:
    chunks = [market_ids[i : i + 50] for i in range(0, len(market_ids), 50)]

    def one(chunk):
        query = "&".join(f"id={i}" for i in chunk)
        return get_json(f"{GAMMA}/markets?closed=true&limit=100&{query}") or []

    with ThreadPoolExecutor(6) as executor:
        return {str(m["id"]): m["conditionId"] for rows in executor.map(one, chunks) for m in rows}


def summarise(fills: list[tuple], complete: bool, market_id: str) -> dict:
    """``fills``: (timestamp, taker took NO, NO price, shares), any order."""
    fills = sorted(fills)
    total, crossed, hours = 0.0, {}, {}
    for when, _, _, size in fills:
        total += size
        hours[when // 3600] = hours.get(when // 3600, 0.0) + size
        for level in THRESHOLDS:
            if total >= level and level not in crossed:
                crossed[level] = when
    return {
        "id": market_id, "complete": complete, "shares": round(total, 2), "fills": len(fills),
        "first": fills[0][0] if fills else None, "crossed": {str(k): v for k, v in crossed.items()},
        "hours": [[h, round(v, 1)] for h, v in sorted(hours.items())],
        "no_buys": [[when, round(price, 4), round(size, 2)] for when, took_no, price, size in fills if took_no and price <= 0.70],
    }


def fetch_one(market_id: str, condition: str) -> dict:
    fills, cursor = [], None
    for _ in range(MAX_PAGES):
        reply = get_json(DATA_API + "/v2/trades", {"condition": condition, **({"cursor": cursor} if cursor else {"limit": 1000})})
        if not reply:
            break
        for row in reply["data"]:
            is_no = row["outcome_index"] == 1
            took_no = is_no == (row["side"] == "BUY")
            fills.append((row["timestamp"], took_no, row["price"] if is_no else 1 - row["price"], row["size"]))
        cursor = reply["pagination"].get("next_cursor")
        if not cursor:
            return summarise(fills, True, market_id)
    return summarise(fills, False, market_id)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()

    hist = load_history()
    recs = {
        r["id"]: r for r in load_pool()["recs"]
        if (r["seg"] == "standalone" and r.get("n_event_markets") == 1) or (r["seg"] == "sports_future" and r["negRisk"])
    }
    # no added cost gives the widest set of entries; every stricter rule buys a subset of these markets
    wanted = sorted((t["id"] for t in simulate(recs, hist, lambda m: True, spread=0.0)), key=lambda i: recs[i]["volumeNum"])
    path = DATA / "trades.jsonl"
    done = {json.loads(line)["id"] for line in open(path)} if path.exists() else set()
    todo = [i for i in wanted if i not in done][: args.limit or None]
    conditions = condition_ids(todo)
    todo = [i for i in todo if i in conditions]
    print(f"{len(wanted)} markets wanted, {len(done)} stored, {len(todo)} to fetch", flush=True)
    started = time.time()
    with open(path, "a") as handle, ThreadPoolExecutor(args.workers) as executor:
        jobs = [executor.submit(fetch_one, i, conditions[i]) for i in todo]
        for n, job in enumerate(as_completed(jobs), 1):
            handle.write(json.dumps(job.result()) + "\n")
            if n % 100 == 0:
                handle.flush()
                print(f"{n}/{len(todo)}  {time.time() - started:.0f}s", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
