"""Deposits and withdrawals: the deposit address, deposit and withdrawal
history, a fee estimate and, with --send, a real withdrawal.

    SATSIO_KEY=... SATSIO_SECRET=... \\
      python examples/wallet.py --asset USDT --network TRON --to T... --amount 10

Reading needs the read permission. --send needs the withdraw permission, which
only works for a key with an IP allowlist, and moves real funds.
"""

import argparse
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import satsio
from _setup import client, log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asset", default="USDT", help="asset ticker")
    ap.add_argument("--network", default="TRON", help="network to deposit or withdraw on")
    ap.add_argument("--to", default="", help="address to withdraw to")
    ap.add_argument("--amount", default="", help="amount to withdraw")
    ap.add_argument("--memo", default="", help="memo, for networks that need one")
    ap.add_argument("--send", action="store_true", help="really withdraw")
    args = ap.parse_args()

    c = client()
    c.sync_time()

    addr = c.deposit_address(args.network)
    log.info("deposit %s on %s to %s", args.asset, addr.network, addr.address)

    deposits = c.deposit_history(asset=args.asset, start=datetime.now(timezone.utc) - timedelta(days=30))
    for d in deposits.items:
        log.info("deposit %s %s %s on %s: %s", d.created_at, d.amount, d.asset, d.network, d.status)

    for w in c.withdraw_history(asset=args.asset).items:
        log.info("withdrawal %s %s %s to %s: %s (fee %s)", w.id, w.amount, w.asset, w.to_address, w.status, w.fee)

    if not args.amount:
        return
    amount = Decimal(args.amount)

    # Withdrawals take the asset's UUID, which balances() gives next to its ticker.
    asset_id = find_asset_id(c, args.asset)

    est = c.estimate_withdraw(asset_id, args.network, amount, args.to or None)
    log.info("withdrawing %s %s costs %s; %s arrives", est.amount, est.asset, est.fee, est.net_amount)

    if not args.send:
        log.info("dry run; add --send to withdraw")
        return
    if not args.to:
        raise SystemExit("--to is required")
    res = withdraw(c, asset_id=asset_id, network=args.network, to_address=args.to, amount=amount,
                   memo=args.memo or None, expected_fee=est.fee)
    log.info("withdrawal %s: %s", res.id, res.status)


def withdraw(c: satsio.Client, *, expected_fee: Decimal, **req) -> satsio.WithdrawResult:
    """Send a withdrawal and handle the cases a bot must get right:
    - no reply (timeout): resend with the SAME ID. If the first one went
      through, the server refuses the second (is_duplicate_withdraw) instead
      of paying twice.
    - fee changed since the estimate: the server has used up the ID, so
      estimate again and send with a NEW ID."""
    cid = new_id()
    for attempt in range(1, 4):
        try:
            return c.withdraw(expected_fee=expected_fee, client_withdraw_id=cid, **req)
        except satsio.APIError as e:
            if satsio.is_duplicate_withdraw(e):
                # An earlier attempt with this ID went through: find it by status.
                raise SystemExit(f"withdrawal {cid} was already sent; see withdraw_history") from e
            if attempt == 3 or e.code != satsio.CODE_WITHDRAW_FEE_CHANGED:
                raise  # refused: retrying won't help
            log.info("fee changed (%s); estimating again", e.details)
            est = c.estimate_withdraw(req["asset_id"], req["network"], req["amount"], req["to_address"])
            expected_fee, cid = est.fee, new_id()
        except satsio.SatsioError as e:
            if attempt == 3:
                raise
            log.info("no reply (%s); resending with the same ID", e)
    raise AssertionError("unreachable")


def find_asset_id(c: satsio.Client, ticker: str) -> str:
    for b in c.balances():
        if b.asset == ticker:
            return b.asset_id
    raise SystemExit(f"no {ticker} balance to withdraw")


def new_id() -> str:
    """A client_withdraw_id: 1 to 64 characters, unique per withdrawal. Keep
    it (e.g. in your database) before sending, so a restarted bot can resend
    with the same one."""
    return f"example-{time.time_ns()}"


if __name__ == "__main__":
    main()
