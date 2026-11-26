"""Shared by the examples: builds the client from environment variables.

    SATSIO_URL      API root; default satsio.DEFAULT_URL
    SATSIO_KEY      API key and secret; leave out for public data only
    SATSIO_SECRET

For a server behind Cloudflare Access (such as stage), also set one of:

    SATSIO_CF_AUTH  the CF_Authorization cookie: the token alone, or the whole
                    Cookie header copied from the browser (quote it)
    CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET  a service token
"""

import logging
import os
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal
from http.cookies import SimpleCookie

import satsio

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("example")


def client() -> satsio.Client:
    """A client configured from the environment."""
    headers = {}
    if v := os.environ.get("SATSIO_CF_AUTH", "").strip():
        headers["Cookie"] = "CF_Authorization=" + cf_token(v)
    if cid := os.environ.get("CF_ACCESS_CLIENT_ID"):
        headers["CF-Access-Client-Id"] = cid
        headers["CF-Access-Client-Secret"] = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
    return satsio.Client(
        os.environ.get("SATSIO_URL") or satsio.DEFAULT_URL,
        api_key=os.environ.get("SATSIO_KEY"),
        api_secret=os.environ.get("SATSIO_SECRET"),
        headers=headers,
    )


def cf_token(v: str) -> str:
    """Take the CF_Authorization value out of a whole Cookie header, so other
    cookies in it (such as a website login) are never sent."""
    if "=" not in v:
        return v  # the token alone (a JWT has no '=')
    jar = SimpleCookie(v)
    if "CF_Authorization" not in jar:
        raise SystemExit("SATSIO_CF_AUTH has no CF_Authorization cookie; quote the value, since a shell stops at ';'")
    return jar["CF_Authorization"].value


def resting_buy(m: satsio.Market, best_bid: Decimal) -> tuple[Decimal, Decimal]:
    """Price and amount for a buy at half the best bid, at the market's minimum
    size, so it rests in the book. Rounded to the market's steps, or the server
    refuses the order."""
    price = (best_bid / 2).quantize(Decimal(1).scaleb(-m.price_precision), ROUND_HALF_UP)
    # Smallest amount that meets both the minimum amount and the minimum order value.
    amount = (m.min_total / price).quantize(Decimal(1).scaleb(-m.amount_precision), ROUND_UP)
    return price, max(amount, m.min_amount)
