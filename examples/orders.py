"""Trade: place a post-only limit buy far below the market, read it back,
cancel it, then page through order history and fills. The key needs read and
trade.

    SATSIO_KEY=... SATSIO_SECRET=... python examples/orders.py --symbol BTC_USDT --yes

It uses real funds: the order is sized at the market's minimum and priced at
half the best bid, so it should rest in the book until cancelled. Try it on a
test environment first. Without --yes it only reads.
"""

import argparse
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TypeVar

import satsio
from _setup import client, log, resting_buy

T = TypeVar("T")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="BTC_USDT", help="market to trade")
    ap.add_argument("--yes", action="store_true", help="place and cancel a real order")
    args = ap.parse_args()
    symbol = args.symbol

    c = client()
    c.sync_time()

    if args.yes:
        place_read_cancel(c, symbol)

    # Open orders, first page.
    open_ = retry(lambda: c.open_orders(symbol=symbol))
    log.info("%d open orders in %s", open_.total_count, symbol)

    # Orders from the last 24 h (open and closed), every page. History calls
    # have their own, lower rate limit, so retry is used on each.
    since = datetime.now(timezone.utc) - timedelta(days=1)
    page = 1
    while True:
        p = retry(lambda: c.order_history(symbol=symbol, start=since, page=page, limit=100))
        for o in p.items:
            log.info("history %d %s %s %s: %s of %s filled", o.order_id, o.side, o.type, o.status, o.filled_amount, o.amount)
        if page >= p.total_pages:
            break
        page += 1

    # Fills from the last 7 days, first page.
    trades = retry(lambda: c.my_trades(symbol=symbol, start=datetime.now(timezone.utc) - timedelta(days=7)))
    for t in trades.items:
        log.info("fill %d (order %d) %s %s at %s, fee %s", t.trade_id, t.order_id, t.side, t.filled_amount, t.price, t.fee)


def place_read_cancel(c: satsio.Client, symbol: str) -> None:
    m = c.market(symbol)
    if not m.is_active:
        raise SystemExit(f"{symbol} is disabled; new orders are refused")
    book = c.depth(symbol, 1)
    if not book.bids:
        raise SystemExit("no bids to price the order from")
    price, amount = resting_buy(m, book.bids[0].price)

    # Not retried: the API has no client order ID yet, so a resend after a
    # timeout could place a second order. Check open_orders instead.
    o = c.place_order(symbol, satsio.BUY, satsio.LIMIT, amount, price,
                      post_only=True)  # refused rather than trade at once
    log.info("placed %d: buy %s at %s, status %s", o.order_id, o.amount, o.price, o.status)

    got = c.order(symbol, o.order_id)
    log.info("read back %d: %s, filled %s", got.order_id, got.status, got.filled_amount)

    cancelled = c.cancel_order(symbol, o.order_id)
    log.info("cancel %d: %s", cancelled.order_id, cancelled.status)

    # To clear a market, or everything:
    #   n = c.cancel_open_orders(symbol)
    #   n = c.cancel_all_orders()


def retry(call: Callable[[], T]) -> T:
    """Run a read call again while it is rate limited, waiting as long as the
    server asks. Use it only for calls that are safe to repeat."""
    for attempt in range(1, 4):
        try:
            return call()
        except satsio.APIError as e:
            if attempt == 3 or not satsio.is_rate_limited(e):
                raise
            wait = max(e.retry_after or 0, 1)
            log.info("rate limited, waiting %ss", wait)
            time.sleep(wait)
    raise AssertionError("unreachable")


if __name__ == "__main__":
    main()
