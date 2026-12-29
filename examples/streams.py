"""Keep live copies of the key's open orders and spot balances, reconnecting
whenever a stream ends. The key needs read.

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
    ap.add_argument("--symbol", default="", help="market whose orders to follow; default every market")
    symbol = ap.parse_args().symbol

    c = client()
    c.sync_time()

    # A snapshot replaces everything we have, so nothing is missed after a
    # reconnect. An update replaces one entry; a repeated one does no harm.
    orders: dict[int, satsio.Order] = {}
    balances: dict[str, satsio.SpotBalance] = {}

    def on_orders(ev: satsio.StreamEvent[satsio.Order]) -> None:
        if ev.is_snapshot:
            orders.clear()
        for o in ev.items:
            if o.status in (satsio.STATUS_FILLED, satsio.STATUS_CANCELED):
                orders.pop(o.order_id, None)
            else:
                orders[o.order_id] = o
            log.info("order %d %s %s: %s of %s filled", o.order_id, o.side, o.status, o.filled_amount, o.amount)
        log.info("orders: %d open", len(orders))

    def on_balances(ev: satsio.StreamEvent[satsio.SpotBalance]) -> None:
        if ev.is_snapshot:
            balances.clear()
        for b in ev.items:
            balances[b.asset] = b
        if ev.is_snapshot:
            log.info("balances: %d assets", len(balances))
        else:
            for b in ev.items:
                log.info("balance %s: available %s, frozen %s", b.asset, b.spot.available, b.spot.frozen)

    # Daemon threads end with the program, so Ctrl-C needs no cleanup.
    for args in [
        ("orders", lambda: c.stream_orders(symbol), on_orders),
        ("balances", c.stream_balances, on_balances),
    ]:
        threading.Thread(target=follow, args=args, daemon=True).start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def follow(name: str, open_: Callable[[], satsio.Stream[T]], handle: Callable[[T], None]) -> None:
    """Keep one stream open. The server ends streams on restarts, when the
    client falls behind and when the key loses access, so ending is normal:
    wait a little (longer after each failure) and open it again."""
    backoff = 1.0
    while True:
        try:
            with open_() as s:
                log.info("%s: connected", name)
                backoff = 1.0
                for ev in s:
                    handle(ev)
        except satsio.SatsioError as e:
            log.info("%s: %s; retrying in %.0fs", name, e, backoff)
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    main()
