"""The SDK end to end: market data, balances, a live order stream, and (with
--trade) placing and cancelling an order.

    SATSIO_KEY=... SATSIO_SECRET=... python examples/bot.py --symbol ETH_USDT

With --trade it places a post-only buy at half the best bid, so it rests in
the book without trading, then cancels it. It uses real funds on a live
exchange; try it on a test environment first.
"""

import argparse
import threading
import time

import satsio
from _setup import client, log, resting_buy


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="ETH_USDT", help="market to use")
    ap.add_argument("--trade", action="store_true", help="place and cancel one post-only order")
    args = ap.parse_args()

    c = client()
    # Signed requests must reach the server within 5 s of their timestamp.
    c.sync_time()

    m = c.market(args.symbol)
    book = c.depth(args.symbol, 5)
    log.info("%s: active=%s min_total=%s asks=%d bids=%d", m.symbol, m.is_active, m.min_total, len(book.asks), len(book.bids))

    for b in c.balances():
        log.info("balance %s: spot available %s, funding %s", b.asset, b.spot.available, b.funding.balance)

    # Watch our orders in this market while the rest runs.
    stream = c.stream_orders(args.symbol)
    threading.Thread(target=watch, args=(stream,), daemon=True).start()

    try:
        if args.trade:
            place_and_cancel(c, m, book)
        log.info("watching the order stream; Ctrl-C to stop")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stream.close()


def watch(stream: satsio.Stream[satsio.StreamEvent[satsio.Order]]) -> None:
    try:
        for ev in stream:  # first the open orders, then one order per change
            for o in ev.items:
                log.info("stream: order %d %s, filled %s", o.order_id, o.status, o.filled_amount)
    except satsio.SatsioError as e:
        log.info("stream: %s", e)


def place_and_cancel(c: satsio.Client, m: satsio.Market, book: satsio.OrderBook) -> None:
    if not book.bids:
        raise SystemExit("no bids to price the order from")
    price, amount = resting_buy(m, book.bids[0].price)

    o = c.place_order(m.symbol, satsio.BUY, satsio.LIMIT, amount, price, post_only=True)
    log.info("placed order %d: buy %s at %s", o.order_id, amount, price)

    time.sleep(2)  # let the stream show it
    try:
        c.cancel_order(m.symbol, o.order_id)
    except satsio.APIError as e:
        log.info("cancel refused (code %d): %s", e.code, e.message)
        raise
    log.info("cancelled order %d", o.order_id)


if __name__ == "__main__":
    main()
