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

    addr = c.deposit_address(args.asset, args.network)
    log.info("deposit %s on %s to %s (memo: %s)", addr.asset, addr.network, addr.address, addr.memo or "none needed")

    deposits = c.deposit_history(asset=args.asset, start=datetime.now(timezone.utc) - timedelta(days=30))
    for d in deposits.items:
        log.info("deposit %s %s %s on %s: %s", d.created_at, d.amount, d.asset, d.network, d.status)

    for w in c.withdraw_history(asset=args.asset).items:
        log.info("withdrawal %s %s %s to %s: %s (fee %s)", w.id, w.amount, w.asset, w.to_address, w.status, w.fee)

    if not args.amount:
        return
    amount = Decimal(args.amount)

    est = c.estimate_withdraw(args.asset, args.network, amount, args.to or None)
    log.info("withdrawing %s %s costs %s; %s arrives", est.amount, est.asset, est.fee, est.net_amount)

    if not args.send:
        log.info("dry run; add --send to withdraw")
        return
    if not args.to:
        raise SystemExit("--to is required")
    res = withdraw(c, asset=args.asset, network=args.network, to_address=args.to, amount=amount,
                   memo=args.memo or None, expected_fee=est.fee)
    log.info("withdrawal %s: %s", res.id, res.status)


def withdraw(c: satsio.Client, *, expected_fee: Decimal, **req) -> satsio.WithdrawResult:
    """Send a withdrawal and handle the cases a bot must get right:
    - no reply (timeout): look for it in withdraw_history. If it is not
      there, resend with the SAME ID, so the server refuses it if the first
      one got through (is_duplicate_withdraw). A new ID could pay twice.
    - fee changed since the estimate: the server has used up the ID, so
      estimate again and send with a NEW ID."""
    cid = new_id()
    started = datetime.now(timezone.utc) - timedelta(minutes=1)  # allow for clock differences
    for attempt in range(1, 4):
        try:
            return c.withdraw(expected_fee=expected_fee, client_withdraw_id=cid, **req)
        except satsio.APIError as e:
            if satsio.is_duplicate_withdraw(e):
                # An earlier attempt used the ID, but may have been refused after that.
                if w := find_withdrawal(c, started, req):
                    return satsio.WithdrawResult(w.id, w.status)
                raise SystemExit(f"ID {cid} is used but no withdrawal is listed; check before sending again") from e
            if attempt == 3 or e.code != satsio.CODE_WITHDRAW_FEE_CHANGED:
                raise
            log.info("fee changed (%s); estimating again", e.details)
            est = c.estimate_withdraw(req["asset"], req["network"], req["amount"], req["to_address"])
            expected_fee, cid = est.fee, new_id()
        except satsio.SatsioError as e:
            log.info("no reply (%s); checking withdraw_history", e)
            if w := find_withdrawal(c, started, req):
                return satsio.WithdrawResult(w.id, w.status)
            if attempt == 3:
                raise
            log.info("not listed; resending with the same ID")
    raise AssertionError("unreachable")


def find_withdrawal(c: satsio.Client, since: datetime, req: dict) -> satsio.Withdrawal | None:
    """The withdrawal made since then with the same address and amount. The
    history does not show client_withdraw_id, so this assumes that nothing
    else sends the same amount to the same address at the same time."""
    recent = c.withdraw_history(asset=req["asset"], network=req["network"], start=since, limit=100)
    for w in recent.items:
        if w.to_address == req["to_address"] and w.amount == req["amount"]:
            return w
    return None


def new_id() -> str:
    """A client_withdraw_id: 1 to 64 characters, unique per withdrawal. Keep
    it (e.g. in your database) before sending, so a restarted bot can resend
    with the same one."""
    return f"example-{time.time_ns()}"


if __name__ == "__main__":
    main()
