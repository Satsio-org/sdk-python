"""Follow the key's order updates in one market and its balance changes,
reconnecting whenever a stream ends. The key needs read.

    SATSIO_KEY=... SATSIO_SECRET=... python examples/streams.py --symbol BTC_USDT

Place or cancel an order on the website to see events. Ctrl-C to stop.
"""

import argparse
import threading
import time
from collections.abc import Callable
from typing import TypeVar

import satsio
from _setup import client, log

T = TypeVar("T")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="BTC_USDT", help="market whose orders to follow")
    symbol = ap.parse_args().symbol

    c = client()
    c.sync_time()

    def order(o: satsio.Order) -> None:
        log.info("order %d %s %s: %s of %s filled", o.order_id, o.side, o.status, o.filled_amount, o.amount)

    def orders_resync() -> None:  # after (re)connecting, read what may have changed while away
        log.info("orders: %d open", c.open_orders(symbol=symbol).total_count)

    def balance(b: satsio.BalanceUpdate) -> None:
        log.info("balance %s: available %s, frozen %s", b.asset, b.available, b.frozen)

    def balances_resync() -> None:
        log.info("balances: %d assets", len(c.balances()))

    # Daemon threads end with the program, so Ctrl-C needs no cleanup.
    for args in [
        ("orders", lambda: c.stream_orders(symbol), order, orders_resync),
        ("balances", c.stream_balances, balance, balances_resync),
    ]:
        threading.Thread(target=follow, args=args, daemon=True).start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def follow(name: str, open_: Callable[[], satsio.Stream[T]], handle: Callable[[T], None],
           resync: Callable[[], None]) -> None:
    """Keep one stream open. The server ends streams on restarts and within
    30 s of the key changing, so ending is normal: wait a little (longer
    after each failure) and open it again."""
    backoff = 1.0
    while True:
        try:
            with open_() as s:
                log.info("%s: connected", name)
                backoff = 1.0
                resync()
                for ev in s:
                    handle(ev)
        except satsio.SatsioError as e:
            log.info("%s: %s; retrying in %.0fs", name, e, backoff)
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    main()
