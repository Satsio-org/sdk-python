"""Keep a live copy of a market's order book from the depth stream and print
the best prices as they change. Needs no API key.

    python examples/orderbook.py --symbol BTC_USDT --limit 10 --book

Settings come from the environment; see _setup.py.

Ctrl-C to stop.
"""

import argparse
import time

import satsio
from _setup import client, log


def print_book(ob: satsio.OrderBook, every_level: bool) -> None:
    if not ob.bids or not ob.asks:
        log.info("%s: %d bids, %d asks (one side empty)", ob.symbol, len(ob.bids), len(ob.asks))
    else:
        bid, ask = ob.bids[0], ob.asks[0]
        spread = ask.price - bid.price
        mid = (ask.price + bid.price) / 2
        log.info("%s: bid %s × %s | ask %s × %s | spread %s (%s%%)", ob.symbol, bid.price, bid.amount,
                 ask.price, ask.amount, spread, round(spread / mid * 100, 3))
    if every_level:
        for lvl in reversed(ob.asks):  # highest ask at the top
            print(f"  ask {lvl.price:>14}  {lvl.amount}")
        print("  ----")
        for lvl in ob.bids:
            print(f"  bid {lvl.price:>14}  {lvl.amount}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="BTC_USDT", help="market to follow")
    ap.add_argument("--limit", type=int, default=10, help="levels per side: 5, 10, 20, 50, 100 or 500")
    ap.add_argument("--book", action="store_true", help="print every level on each update, not just the best prices")
    args = ap.parse_args()

    c = client()
    book = None
    backoff = 1.0
    try:
        while True:
            try:
                with c.stream_depth(args.symbol, args.limit) as s:
                    backoff = 1.0
                    # Every event is the whole book, so there is nothing to merge
                    # and nothing to resync after a reconnect: the first event is
                    # the current book. Its sequence may be lower than before.
                    for book in s:
                        print_book(book, args.book)
                log.info("stream ended; reconnecting")
            except satsio.SatsioError as e:
                log.info("stream: %s; retrying in %.0fs", e, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
    except KeyboardInterrupt:
        pass
    if book and book.bids and book.asks:
        log.info("last book: bid %s, ask %s", book.bids[0].price, book.asks[0].price)


if __name__ == "__main__":
    main()
