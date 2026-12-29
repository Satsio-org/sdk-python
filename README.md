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

`order` finds an open or closed order by its ID, and raises
`CODE_ORDER_NOT_FOUND` if the account has no such order. `balance` raises a 404
`APIError` for an unknown asset. `balances(satsio.SPOT)` or
`balances(satsio.FUNDING)` reads only that wallet; the other one is then `None`.

For a limit order, `quote_amount` is price × amount; for a market order it is
`None`. `filled_quote_amount` is what has been filled so far, before fees.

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

The codes have names, such as `CODE_INVALID_REQUEST`, `CODE_MARKET_NOT_FOUND`
and `CODE_RATE_LIMITED`; see [`errors.py`](satsio/errors.py). On
`CODE_RATE_LIMIT_UNAVAILABLE` and `CODE_WITHDRAW_LIMIT_UNAVAILABLE` (both 503),
try again later.

The SDK does not retry anything itself, because only you know when a retry is
safe:

- **Orders:** `place_order` has no client order ID yet. After a timeout, check
  `open_orders` before you send the order again, or you may place it twice.
- **Withdrawals:** `withdraw` needs a `client_withdraw_id` you choose. After a
  timeout or a lost reply, check `withdraw_history` first. If you resend, use
  the **same** ID, so the server refuses a duplicate (`is_duplicate_withdraw`).
  A new ID can pay out twice.
- **Used IDs:** an ID is used up for 24 hours once the request reaches the
  withdrawal service, even if the withdrawal is then refused or fails. So
  `is_duplicate_withdraw` does not prove that the first one was paid. A
  request refused earlier (bad request, amount limits, restricted account,
  daily limit) leaves the ID unused.
- **Fee changes:** if the fee changed since `estimate_withdraw`, the server
  refuses with `CODE_WITHDRAW_FEE_CHANGED`, and `e.details` holds the new fee.
  Estimate again, then retry with a **new** `client_withdraw_id`. The server
  has already used up the old one, so the old ID would get a 409.

## Withdrawals

`deposit_address`, `estimate_withdraw` and `withdraw` take the asset's ticker:

```python
est = c.estimate_withdraw("USDT", "TRON", amount)
res = c.withdraw(asset="USDT", network="TRON", to_address=to, amount=amount,
                 expected_fee=est.fee, client_withdraw_id="payout-2026-11-16-001")
```

## Lists

`open_orders`, `order_history`, `my_trades`, `deposit_history` and
`withdraw_history` return a `Page` with `items`, `page`, `total_count` and
`total_pages`. Pages start at 1 (`page=0` also means the first page). A page
holds 50 items unless you set `limit`, and at most 100. `start` and `end` are
each optional: `start` alone means everything since then.

## Streams

```python
orders = {}
with c.stream_orders() as s:   # every market; or c.stream_orders("BTC_USDT")
    for ev in s:
        if ev.is_snapshot:     # the current state: replaces everything you have
            orders.clear()
        for o in ev.items:     # every open order, or the one that changed
            orders[o.order_id] = o
# The loop ended without an error: the server ended the stream. Reconnect.
```

Each event is a `StreamEvent` with `is_snapshot` and `items`. The first one on
every connection is a snapshot. After that, each event is an update with one
item: replace your copy of it. A change made while you connect can be in the
snapshot and come again as an update.

- `stream_orders` sends the open orders, then an `Order` each time one is
  placed, filled or closed. `FILLED` and `CANCELED` mean it is closed.
- `stream_balances` sends a `SpotBalance` for every asset, then one each time a
  balance changes, including when an order freezes or frees funds.

The server ends a stream whose client falls behind, within 30 s of its key
being deleted or losing `read`, and when it restarts. The SDK does not
reconnect for you. The snapshot after a reconnect covers anything you missed,
so you don't need to read the REST API.

Each server allows 20 order and balance streams per user, and 100 order book
streams per IP. Over that, opening one raises `CODE_RATE_LIMITED`.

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

Updates come at most about every 100 ms. Compare `sequence` only within one
connection: it can be lower after a reconnect.

## Values that may be missing

Some decimal fields are `None` when the API has no value. For example, a
market's `last_price` is `None` until the market has traded.

## Upgrading from 0.1

0.2.0 follows the API's new formats and breaks these calls:

| 0.1 | 0.2 |
|---|---|
| `tickers()` returns a dict by symbol | a list sorted by symbol |
| `klines(..., countback=)` | `klines(..., limit=)`; no `2D` or `3D` |
| `Ticker.last_side` is `""` before the first trade | `None` |
| `Order.total` | `quote_amount` and `filled_quote_amount` |
| `Trade.filled_amount`, `total`, `total_after_fee` | `amount`, `quote_amount`, `quote_amount_after_fee` |
| `deposit_address(network)` | `deposit_address(asset, network)` |
| `estimate_withdraw(asset_id, ...)`, `withdraw(asset_id=...)` | the ticker: `estimate_withdraw(asset, ...)`, `withdraw(asset=...)` |
| `Deposit.created_at` and `Withdrawal.created_at` are strings | `datetime` |
| `stream_orders` yields `Order`, `stream_balances` yields `BalanceUpdate` | `StreamEvent` of `Order` or `SpotBalance` |
| `Withdrawal.error` | removed |
| `CODE_STREAM_SYMBOL_INVALID` | `CODE_INVALID_REQUEST` |
| `STATUS_PENDING_CANCEL`, `STOP_LIMIT`, `STOP_MARKET` | removed |

`start` without `end` on `open_orders`, `order_history` and `my_trades` no
longer stops after 24 hours, and lists return 50 items by default.

## Development

```bash
python -m unittest discover -s tests
```

The tests run against local fake servers that check signatures the way the
API does.

To release a new version, see [RELEASING.md](RELEASING.md).
