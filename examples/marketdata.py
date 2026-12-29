"""Read public market data. Needs no API key.

    python examples/marketdata.py --symbol BTC_USDT
"""

import argparse
from datetime import datetime, timedelta, timezone

from _setup import client, log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="BTC_USDT", help="market to read")
    symbol = ap.parse_args().symbol

    c = client()  # public calls only: no key needed

    now = c.server_time()
    log.info("server time %s (local clock is %s off)", now, datetime.now(timezone.utc) - now)

    # Every market, including disabled ones.
    for m in c.markets():
        log.info("market %-10s active=%-5s price step 1e-%d, amount step 1e-%d, min amount %s, min total %s",
                 m.symbol, m.is_active, m.price_precision, m.amount_precision, m.min_amount, m.min_total)

    # One market's ticker. Price fields are None until the market trades.
    t = c.ticker(symbol)
    if t.last_price is not None:
        log.info("%s last %s (%s%% in 24h), high %s, low %s, volume %s",
                 t.symbol, t.last_price, t.change_24h, t.high_24h, t.low_24h, t.base_volume_24h)
    else:
        log.info("%s has not traded yet", t.symbol)

    # Every ticker at once, sorted by symbol.
    log.info("%d tickers", len(c.tickers()))

    # Order book: asks lowest first, bids highest first.
    book = c.depth(symbol, 5)
    for a in book.asks:
        log.info("  ask %s × %s", a.price, a.amount)
    for b in book.bids:
        log.info("  bid %s × %s", b.price, b.amount)
    if book.asks and book.bids:
        log.info("spread %s (sequence %d)", book.asks[0].price - book.bids[0].price, book.sequence)

    for tr in c.recent_trades(symbol)[:5]:
        log.info("trade %s %s × %s at %s", tr.side, tr.price, tr.amount, tr.time.strftime("%H:%M:%S"))

    # Hourly candles for the last day.
    end = datetime.now(timezone.utc)
    klines = c.klines(symbol, "60", end - timedelta(days=1), end)
    log.info("%d hourly candles", len(klines))
    if klines:
        k = klines[-1]
        log.info("latest %s: open %s high %s low %s close %s volume %s",
                 k.time.strftime("%Y-%m-%d %H:%M:%S"), k.open, k.high, k.low, k.close, k.volume)


if __name__ == "__main__":
    main()
