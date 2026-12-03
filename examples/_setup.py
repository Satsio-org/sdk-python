"""Shared by the examples: builds the client from environment variables.

    SATSIO_URL      API root; default satsio.DEFAULT_URL
    SATSIO_KEY      API key and secret; leave out for public data only
    SATSIO_SECRET
"""

import logging
import os
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal

import satsio

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("example")


def client() -> satsio.Client:
    """A client configured from the environment."""
    return satsio.Client(
        os.environ.get("SATSIO_URL") or satsio.DEFAULT_URL,
        api_key=os.environ.get("SATSIO_KEY"),
        api_secret=os.environ.get("SATSIO_SECRET"),
    )


def resting_buy(m: satsio.Market, best_bid: Decimal) -> tuple[Decimal, Decimal]:
    """Price and amount for a buy at half the best bid, at the market's minimum
    size, so it rests in the book. Rounded to the market's steps, or the server
    refuses the order."""
    price = (best_bid / 2).quantize(Decimal(1).scaleb(-m.price_precision), ROUND_HALF_UP)
    # Smallest amount that meets both the minimum amount and the minimum order value.
    amount = (m.min_total / price).quantize(Decimal(1).scaleb(-m.amount_precision), ROUND_UP)
    return price, max(amount, m.min_amount)
