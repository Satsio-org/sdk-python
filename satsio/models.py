"""Types the API returns. Every price, amount and fee is a Decimal, never a
float. A decimal the API may leave out (it sends "" or null, e.g. the last
price of a market that has not traded) is None."""

from __future__ import annotations

import dataclasses
import types
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import cache
from typing import Any, Generic, NewType, TypeVar, Union, get_args, get_origin, get_type_hints

from .errors import SatsioError

# Side is an order or trade side. Replies are upper-cased: some routes pass
# the stored value through as is.
Side = NewType("Side", str)
BUY = Side("BUY")
SELL = Side("SELL")

# Order types. Stop types only appear on orders placed on the website.
LIMIT = "LIMIT"
MARKET = "MARKET"
STOP_LIMIT = "STOP-LIMIT"
STOP_MARKET = "STOP-MARKET"

# Order statuses.
STATUS_NEW = "NEW"
STATUS_PARTIALLY_FILLED = "PARTIALLY_FILLED"
STATUS_PENDING_CANCEL = "PENDING_CANCEL"
STATUS_FILLED = "FILLED"
STATUS_CANCELED = "CANCELED"

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _json(name: str) -> Any:
    """A field whose JSON key differs from its Python name."""
    return field(default="", metadata={"json": name})


@dataclass
class Market:
    """A trading pair and its order rules."""

    symbol: str = ""  # e.g. BTC_USDT
    base: str = ""
    quote: str = ""
    amount_precision: int = 0
    price_precision: int = 0
    fee_precision: int = 0
    min_amount: Decimal = Decimal(0)
    min_total: Decimal = Decimal(0)  # smallest price × amount allowed
    max_amount: Decimal = Decimal(0)  # limit orders; 0 means no limit
    max_market_amount: Decimal = Decimal(0)  # market orders; 0 means no limit
    # False means new orders are refused; open ones can still be cancelled.
    is_active: bool = False
    last_price: Decimal | None = None
    change_24h: Decimal | None = None  # percent: 5.00 means +5%
    base_volume_24h: Decimal | None = None
    quote_volume_24h: Decimal | None = None


@dataclass
class Ticker:
    """A market's 24-hour (and 7-day) statistics. Price and volume fields are
    None until the market has traded."""

    symbol: str = ""
    base: str = ""
    quote: str = ""
    last_price: Decimal | None = None
    last_amount: Decimal | None = None
    last_side: Side = Side("")  # taker side of the last trade; "" if none
    change_24h: Decimal | None = None  # percent
    high_24h: Decimal | None = None
    low_24h: Decimal | None = None
    base_volume_24h: Decimal | None = None
    quote_volume_24h: Decimal | None = None
    change_7d: Decimal | None = None  # percent
    base_volume_7d: Decimal | None = None
    bid_count: int = 0
    ask_count: int = 0


@dataclass
class PriceLevel:
    """One price in the order book and the total amount at it."""

    price: Decimal = Decimal(0)
    amount: Decimal = Decimal(0)


@dataclass
class OrderBook:
    """A depth snapshot. Asks are lowest first, bids highest first."""

    symbol: str = ""
    sequence: int = 0
    asks: list[PriceLevel] = field(default_factory=list)
    bids: list[PriceLevel] = field(default_factory=list)


@dataclass
class PublicTrade:
    """A trade in a market."""

    price: Decimal = Decimal(0)
    amount: Decimal = Decimal(0)
    quote_amount: Decimal = Decimal(0)
    symbol: str = ""
    side: Side = Side("")  # taker side
    timestamp: int = 0  # Unix microseconds

    @property
    def time(self) -> datetime:
        return _EPOCH + timedelta(microseconds=self.timestamp)


@dataclass
class Kline:
    """One candle. time is when it opens."""

    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass
class FundingWallet:
    balance: Decimal = Decimal(0)


@dataclass
class SpotWallet:
    available: Decimal = Decimal(0)
    frozen: Decimal = Decimal(0)  # locked in open orders
    total: Decimal = Decimal(0)


@dataclass
class Balance:
    """One asset's balance in the funding wallet (deposits and withdrawals)
    and the spot wallet (trading)."""

    asset: str = ""  # ticker, e.g. BTC
    asset_id: str = ""  # UUID; pass it to estimate_withdraw and withdraw
    balance_precision: int = 0
    funding: FundingWallet = field(default_factory=FundingWallet, metadata={"json": "funding_wallet"})
    spot: SpotWallet = field(default_factory=SpotWallet, metadata={"json": "spot_wallet"})


@dataclass
class FeeRate:
    """The caller's fee rate in one market. Rates are fractions: 0.00099
    means 0.099%. A negative rate is a rebate."""

    symbol: str = ""
    maker_fee: Decimal = Decimal(0)
    taker_fee: Decimal = Decimal(0)


@dataclass
class RateLimit:
    """The key's use of one of its limits in the current window."""

    name: str = ""  # "requests", "orders" or "history"
    limit: int = 0
    window_seconds: int = 0
    used: int = 0


@dataclass
class Order:
    """One of the caller's orders. Which fields are set depends on the call:
    created_at is None in cancel_order's reply, price is None for a market
    order, and post_only is only set in place_order's reply."""

    order_id: int = 0
    symbol: str = ""
    side: Side = Side("")
    type: str = ""
    status: str = ""
    amount: Decimal | None = None
    filled_amount: Decimal = Decimal(0)
    price: Decimal | None = None
    # In the quote asset: price × amount, or for a market order what it has
    # spent. In stream_orders events, the quote amount filled so far.
    total: Decimal | None = None
    post_only: bool = False
    created_at: datetime | None = None


@dataclass
class Trade:
    """One of the caller's fills."""

    trade_id: int = 0
    order_id: int = 0
    symbol: str = ""
    side: Side = Side("")
    price: Decimal = Decimal(0)
    filled_amount: Decimal = Decimal(0)
    total: Decimal = Decimal(0)  # quote asset, before fee
    fee: Decimal = Decimal(0)  # quote asset
    total_after_fee: Decimal = Decimal(0)  # buy: total + fee; sell: total − fee
    created_at: datetime | None = None


@dataclass
class BalanceUpdate:
    """A change to one asset's spot balance, from stream_balances."""

    asset: str = ""  # ticker, e.g. BTC
    available: Decimal = Decimal(0)
    frozen: Decimal = Decimal(0)
    total: Decimal = Decimal(0)


@dataclass
class DepositAddress:
    """The caller's address for deposits on one network."""

    address: str = ""
    network: str = ""


@dataclass
class Deposit:
    """One incoming transfer. Optional fields are None until known."""

    id: str = ""
    asset: str = ""
    network: str = ""
    block_number: int | None = None
    from_address: str | None = None
    to_address: str | None = None
    tx_hash: str | None = None
    status: str = ""  # upper case
    amount: Decimal = Decimal(0)
    created_at: str = ""  # as the blockchain service sends it
    explorer_url: str | None = None


@dataclass
class Withdrawal:
    """One outgoing transfer."""

    id: str = ""  # the id withdraw returned
    asset: str = ""
    network: str = ""
    to_address: str = ""
    amount: Decimal = Decimal(0)
    fee: Decimal = Decimal(0)
    net_amount: Decimal = Decimal(0)  # what the address receives
    tx_hash: str | None = None
    status: str = ""  # upper case
    memo: str | None = None
    error: str | None = None
    created_at: str = ""
    explorer_url: str | None = None


@dataclass
class WithdrawEstimate:
    """The fee the withdrawal would cost now."""

    asset: str = ""
    network: str = ""
    amount: Decimal = Decimal(0)
    fee: Decimal = Decimal(0)
    net_amount: Decimal = Decimal(0)


@dataclass
class WithdrawResult:
    """The new withdrawal's id and first status."""

    id: str = _json("trackId")  # Withdrawal.id in withdraw_history
    status: str = ""


T = TypeVar("T")


@dataclass
class Page(Generic[T]):
    """One page of a list. Pages start at 1."""

    items: list[T]
    page: int
    limit: int
    total_count: int
    total_pages: int


@cache
def _hints(cls: type) -> dict[str, Any]:
    return get_type_hints(cls)


def decode(tp: Any, v: Any) -> Any:
    """Build a value of type tp from parsed JSON (floats parsed as Decimal)."""
    origin = get_origin(tp)
    if origin is Union or origin is types.UnionType:  # X | None
        inner = next(a for a in get_args(tp) if a is not type(None))
        if v is None or (inner is Decimal and v == ""):
            return None
        return decode(inner, v)
    if origin is list:
        return [decode(get_args(tp)[0], x) for x in v or []]
    if origin is dict:
        return {k: decode(get_args(tp)[1], x) for k, x in (v or {}).items()}
    if dataclasses.is_dataclass(tp):
        if not isinstance(v, dict):
            raise SatsioError(f"satsio: want a JSON object for {tp.__name__}, got {v!r}")
        hints = _hints(tp)
        kw = {}
        for f in dataclasses.fields(tp):
            key = f.metadata.get("json", f.name)
            if key in v:
                kw[f.name] = decode(hints[f.name], v[key])
        return tp(**kw)
    if v is None:
        return None
    if tp is Decimal:
        try:
            return Decimal(v)
        except (InvalidOperation, TypeError) as e:
            raise SatsioError(f"satsio: bad decimal {v!r}") from e
    if tp is Side:
        return Side(str(v).upper())
    if tp is datetime:
        return datetime.fromisoformat(v)
    return v
