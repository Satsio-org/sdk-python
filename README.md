# Satsio Python SDK

A Python client for the Satsio external trading API (`/api/v1/ext`). It
signs requests for you, decodes replies into typed dataclasses, and reads the
live order, balance and order book streams.

The full API reference is at `https://api.satsio.com/api/v1/ext/docs`.

```bash
pip install satsio
```

Python 3.11 or newer. No dependencies: it uses only the standard library.
Every price, amount and fee is a `decimal.Decimal`, never a `float`.

## Quick start

```python
import os
from decimal import Decimal
import satsio

c = satsio.Client(satsio.DEFAULT_URL,
                  api_key=os.environ["SATSIO_KEY"], api_secret=os.environ["SATSIO_SECRET"])

# Fix any gap between your clock and the server's (see "Signing").
c.sync_time()

book = c.depth("BTC_USDT", 10)

order = c.place_order("BTC_USDT", satsio.BUY, satsio.LIMIT,
                      amount=Decimal("0.01"), price=Decimal("60000"), post_only=True)

c.cancel_order("BTC_USDT", order.order_id)
```

For public market data only, leave out `api_key` and `api_secret`.

Money arguments take a `Decimal`, a `str` or an `int`. A `float` raises
`TypeError`, because `0.1` as a float is not exactly 0.1.

[`examples/`](examples/README.md) has a program you can run for each area:
market data, account, orders, wallet, streams and the order book. There is
also a small bot that uses all of them.

## API keys

Create keys on the website. The secret is shown only once. A key has any of
three permissions:

| Permission | Methods |
|---|---|
| `read` | `balances`, `fees`, `rate_limits`, `order`, `open_orders`, `order_history`, `my_trades`, deposit and withdrawal history, `estimate_withdraw`, `stream_orders`, `stream_balances` |
| `trade` | `place_order`, `cancel_order`, `cancel_open_orders`, `cancel_all_orders` |
| `withdraw` | `withdraw`. Works only for a key that has an IP allowlist. |

Market data (`markets`, `ticker`, `depth`, `recent_trades`, `klines`,
`server_time`, `stream_depth`) needs no key.

## Methods

| Area | Methods |
|---|---|
| Market data | `server_time`, `markets`, `market`, `ticker`, `tickers`, `depth`, `recent_trades`, `klines` |
| Account | `balances`, `balance`, `fees`, `rate_limits` |
| Orders | `place_order`, `cancel_order`, `cancel_open_orders`, `cancel_all_orders`, `order`, `open_orders`, `order_history`, `my_trades` |
| Wallet | `deposit_address`, `deposit_history`, `estimate_withdraw`, `withdraw`, `withdraw_history` |
| Streams | `stream_orders`, `stream_balances`, `stream_depth` (order book, no key needed) |

REST calls time out after `timeout` seconds (default 10), set on `Client`.
Filters on list methods are keyword arguments; times are a `datetime` or Unix
seconds (`start`, `end`).

`order` finds an open order by its ID. A filled or cancelled order may raise a
404, so look those up with `order_history`. `balance` raises an `APIError` for
an asset the account does not hold; `balances` lists every asset it holds.

## Signing

The SDK signs every private request for you. The server rejects a request
whose timestamp is more than 5 s old or more than 1 s in the future.

- Call `sync_time()` at start-up. Call it again if calls fail with
  `CODE_TIMESTAMP_INVALID`.
- On a slow network, allow more time with `Client(..., recv_window=10)`
  (seconds, at most 60).

To sign requests yourself, `satsio.sign` builds the `X-SIGNATURE` value.

## Errors

Every error the SDK raises is a `satsio.SatsioError`. Bad arguments raise
`ValueError` before anything is sent. A reply that is not 2xx raises
`satsio.APIError`, with the HTTP status, the API's `error_code`, the message
and the request ID.

```python
try:
    c.balances()
except satsio.APIError as e:
    log.warning("code %d: %s (request %s)", e.code, e.message, e.request_id)
    if satsio.is_rate_limited(e):
        time.sleep(e.retry_after or 1)
```

The SDK does not retry anything itself, because only you know when a retry is
safe:

- **Orders:** `place_order` has no client order ID yet. After a timeout, check
  `open_orders` before you send the order again, or you may place it twice.
- **Withdrawals:** `withdraw` needs a `client_withdraw_id` you choose. After a
  timeout, resend with the **same** ID. If the first request went through,
  the second is refused (`is_duplicate_withdraw`), so it never pays out twice.
- **Fee changes:** if the fee changed since `estimate_withdraw`, the server
  refuses with `CODE_WITHDRAW_FEE_CHANGED`, and `e.details` holds the new fee.
  Estimate again, then retry with a **new** `client_withdraw_id`. The server
  has already used up the old one, so the old ID would get a 409.

## Withdrawals

`estimate_withdraw` and `withdraw` take the asset's UUID, not its ticker. Get
it from `balances`:

```python
usdt = next(b for b in c.balances() if b.asset == "USDT")
est = c.estimate_withdraw(usdt.asset_id, "TRON", amount)
res = c.withdraw(asset_id=usdt.asset_id, network="TRON", to_address=to, amount=amount,
                 expected_fee=est.fee, client_withdraw_id="payout-2026-11-16-001")
```

## Lists

`open_orders`, `order_history`, `my_trades`, `deposit_history` and
`withdraw_history` return a `Page` with `items`, `page`, `total_count` and
`total_pages`. Pages start at 1 (`page=0` also means the first page). A page
holds at most 100 items.

## Streams

```python
with c.stream_orders("BTC_USDT") as s:   # or c.stream_balances()
    for o in s:
        log.info("order %d is %s", o.order_id, o.status)
# The loop ended without an error: the server ended the stream. Reconnect.
```

The server ends a stream within 30 s of its key being changed or deleted, and
when it restarts. The SDK does not reconnect for you. After you reconnect,
read the REST API for anything you missed.

`stream_balances` sends an event when a trade, deposit or withdrawal changes
a balance. Placing or cancelling an order sends none, though it moves funds
between `available` and `frozen`: read `balances` for that.

In `stream_orders` events, `total` is the quote amount filled so far. In REST
replies it is the order's value: price × amount, or for a market order what
it has spent.

A broken connection raises `SatsioError`. The server sends a keepalive every
30 s, so a stream raises if nothing arrives for `timeout` seconds (default
90; `None` waits forever). `close()` may be called from another thread to
stop a loop.

### Order book

`stream_depth` streams a market's order book and needs no key. Each event is
the whole top of the book, up to `limit` levels per side (5, 10, 20, 50, 100
or 500). So replace your copy with each event; there is nothing to merge.
The first event is the current book, so a reconnect needs no extra resync.

```python
with c.stream_depth("BTC_USDT", 20) as s:
    for book in s:  # asks lowest first, bids highest first
        if book.bids and book.asks:
            log.info("bid %s ask %s", book.bids[0].price, book.asks[0].price)
```

Updates come at most about every 100 ms. Unlike `depth`, the stream's
`OrderBook` has no `sequence`.

## Values that may be missing

Some decimal fields are `None` when the API has no value. For example, a
market's `last_price` is `None` until the market has traded.

## Development

```bash
python -m unittest discover -s tests
```

The tests run against local fake servers that check signatures the way the
API does.

To release a new version, see [RELEASING.md](RELEASING.md).
