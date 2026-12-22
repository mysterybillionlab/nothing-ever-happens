"""Live check of the cost assumption: how far above the midpoint is the NO ask on the markets the bot would trade?

    python backtest/spread_probe.py

Reads the public order books of the markets the bot discovers right now (its universe plus every sports
future) whose NO midpoint is in the entry zone, and prints the best ask and the volume-weighted price of a $20
buy relative to the midpoint. The result depends on the moment you run it.
"""

import asyncio
import statistics
from concurrent.futures import ThreadPoolExecutor

import aiohttp

from common import MIN_VOLUME, get_json, sm

CLOB = "https://clob.polymarket.com"
ZONE = (0.35, 0.65)
ORDER_USD = 20.0


def read_book(market):
    book = get_json(CLOB + "/book", {"token_id": market.no_token_id}, retries=4)
    if not book:
        return None
    asks = sorted((float(x["price"]), float(x["size"])) for x in book.get("asks", []))
    bids = sorted(((float(x["price"]), float(x["size"])) for x in book.get("bids", [])), reverse=True)
    if not asks or not bids:
        return None
    spent = shares = 0.0
    for price, size in asks:
        take = min(size * price, ORDER_USD - spent)
        spent += take
        shares += take / price
        if spent >= ORDER_USD - 1e-9:
            break
    return {
        "market": market, "ask": asks[0][0], "bid": bids[0][0], "mid": (asks[0][0] + bids[0][0]) / 2,
        "vwap": spent / shares if spent >= ORDER_USD - 1e-6 else None,
    }


def summarise(label: str, books: list[dict]) -> None:
    if len(books) < 5:
        print(f"{label}: only {len(books)} books, too few")
        return
    ask_gap = [b["ask"] - b["mid"] for b in books]
    fill_gap = [b["vwap"] - b["mid"] for b in books if b["vwap"] is not None]
    p90 = lambda xs: sorted(xs)[min(len(xs) - 1, int(0.9 * len(xs)))]
    print(f"{label}: n={len(books)} | ask minus mid: median {statistics.median(ask_gap) * 100:.1f}c "
          f"mean {statistics.mean(ask_gap) * 100:.1f}c p90 {p90(ask_gap) * 100:.1f}c | "
          f"${ORDER_USD:.0f} fill minus mid: median {statistics.median(fill_gap) * 100:.1f}c "
          f"mean {statistics.mean(fill_gap) * 100:.1f}c | ${ORDER_USD:.0f} fillable in {len(fill_gap)}/{len(books)}")


async def main() -> None:
    async with aiohttp.ClientSession() as session:
        markets = await sm.fetch_candidate_markets(session, windowed=True, min_volume=MIN_VOLUME, sports_futures="all")
    print(f"markets discovered: {len(markets)} ({sum(m.segment == 'sports_future' for m in markets)} sports futures)")
    with ThreadPoolExecutor(8) as pool:
        books = [b for b in pool.map(read_book, markets) if b]
    zone = [b for b in books if ZONE[0] <= b["mid"] <= ZONE[1]]
    print(f"books read: {len(books)} | NO midpoint in the entry zone {ZONE}: {len(zone)}")
    summarise("bot universe", [b for b in zone if b["market"].segment == "standalone"])
    summarise("sports futures, neg-risk", [b for b in zone if b["market"].segment == "sports_future" and b["market"].neg_risk])
    summarise("sports futures, other", [b for b in zone if b["market"].segment == "sports_future" and not b["market"].neg_risk])


if __name__ == "__main__":
    asyncio.run(main())
