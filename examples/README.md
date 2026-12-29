# Examples

Each file is a program you can run on its own. They read their settings from
the environment (see [`_setup.py`](_setup.py)). Install the SDK first, from
the repo root, so the examples can import it:

```bash
pip install -e .
export SATSIO_KEY=...      # not needed for marketdata or orderbook
export SATSIO_SECRET=...
python examples/<name>.py [flags]
```

`SATSIO_URL` defaults to `https://api.satsio.com/api/v1`.

| Example | Shows | Key permission | Moves funds? |
|---|---|---|---|
| [`marketdata`](marketdata.py) | Server time, markets and their rules, tickers, order book, recent trades, candles | none | no |
| [`account`](account.py) | Balances (all, and one asset), fee rates, rate-limit use | read | no |
| [`orders`](orders.py) | Place, read and cancel an order; page through order history and fills; retry when rate limited | read, trade | only with `--yes` |
| [`wallet`](wallet.py) | Deposit address and history, withdrawal history, fee estimate, a safe withdrawal with retries | read, withdraw | only with `--send` |
| [`streams`](streams.py) | Live copies of the open orders and spot balances that survive reconnects | read | no |
| [`orderbook`](orderbook.py) | A live order book from the depth stream: best prices, spread, every level with `--book` | none | no |
| [`bot`](bot.py) | All of the above together in one small bot | read, trade | only with `--trade` |

Without their flag, `orders`, `wallet` and `bot` only read. With the flag,
they use real funds, so try them on a test environment first. The `orders`
example places a post-only buy at half the best bid, at the market's minimum
size, so it rests in the book; then it cancels it.

## Patterns worth copying

- **Clock sync:** every example that signs calls `sync_time()` first. The
  server refuses requests more than 5 s old.
- **Retrying reads:** see `retry` in [`orders`](orders.py). Wait for
  `APIError.retry_after` on a 429. Never retry `place_order` this way: there
  is no client order ID yet, so a resend can place a second order.
- **Withdrawing safely:** see `withdraw` in [`wallet`](wallet.py).
  - If there was no reply, check `withdraw_history` first. If you resend, use
    the same `client_withdraw_id`: a new one can pay out twice.
  - If the fee changed, estimate again and send with a **new** ID, because
    the server has already used up the old one.
- **Streams:** see `follow` in [`streams`](streams.py).
  - When a stream ends, reconnect with backoff.
  - Replace everything you hold with each snapshot, and one entry with each
    update. The snapshot after a reconnect covers anything you missed.
