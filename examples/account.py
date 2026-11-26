"""Read the key's account: balances, fee rates and rate-limit use. The key
needs the read permission.

    SATSIO_KEY=... SATSIO_SECRET=... python examples/account.py --asset USDT
"""

import argparse

import satsio
from _setup import client, log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asset", default="USDT", help="asset to read on its own")
    asset = ap.parse_args().asset

    c = client()
    c.sync_time()

    # Every asset held in either wallet. Funding holds deposits and
    # withdrawals; spot is what you trade with.
    for b in c.balances():
        log.info("%-6s funding %s | spot available %s, frozen %s (in orders), total %s",
                 b.asset, b.funding.balance, b.spot.available, b.spot.frozen, b.spot.total)

    # One asset. An asset never held is a 404, not a zero balance.
    try:
        b = c.balance(asset)
        log.info("%s spot available %s (asset ID %s)", b.asset, b.spot.available, b.asset_id)
    except satsio.APIError as e:
        if e.status_code != 404:
            raise
        log.info("no %s balance", asset)

    # Fee rates are fractions: 0.001 is 0.1%. Negative means a rebate.
    for f in c.fees():  # no symbol = every market
        log.info("fees %-10s maker %s%%, taker %s%%", f.symbol, f.maker_fee.scaleb(2), f.taker_fee.scaleb(2))

    for lim in c.rate_limits():
        log.info("rate limit %-8s %d of %d used per %d s", lim.name, lim.used, lim.limit, lim.window_seconds)


if __name__ == "__main__":
    main()
