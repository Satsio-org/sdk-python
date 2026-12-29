"""Client for the Satsio external trading API (/api/v1/ext). Public market
data needs no key; every other call is signed with an API key and secret."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import importlib.metadata
import json
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Generic, TypeVar
from urllib.parse import quote, urlencode, urlsplit

from .errors import APIError, NoAPIKeyError, SatsioError
from .models import (
    Balance,
    Deposit,
    DepositAddress,
    FeeRate,
    Kline,
    Market,
    Order,
    OrderBook,
    Page,
    PublicTrade,
    RateLimit,
    SpotBalance,
    StreamEvent,
    Ticker,
    Trade,
    Withdrawal,
    WithdrawEstimate,
    WithdrawResult,
    decode,
)

DEFAULT_URL = "https://api.satsio.com/api/v1"
"""The Satsio API root to pass to Client."""

_BASE_PATH = "/ext"  # the external API, under the API root

try:
    _VERSION = importlib.metadata.version("satsio")
except importlib.metadata.PackageNotFoundError:  # run from a source checkout
    _VERSION = "dev"
# Sent on every request unless headers sets its own. urllib's default,
# Python-urllib/3.x, is refused by the API's edge with a 403 (error 1010).
_USER_AGENT = f"satsio-python/{_VERSION}"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_NO_SYMBOL = "satsio: symbol is required, e.g. BTC_USDT"
_NO_ORDER_ID = "satsio: order ID is required"

T = TypeVar("T")
Number = Decimal | str | int
Time = datetime | int  # an int is Unix seconds


def sign(secret: str, timestamp: str, method: str, request_uri: str, body: bytes = b"") -> str:
    """The X-SIGNATURE value for a request:
    hex(HMAC-SHA256(secret, timestamp + method + request_uri + body)).
    request_uri is the path with its query string, exactly as sent, e.g.
    /api/v1/ext/orders/open?symbol=BTC_USDT. body is the raw bytes sent."""
    msg = (timestamp + method + request_uri).encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


class Client:
    """Calls the external API. Safe to share between threads.

    base_url is the API root, normally DEFAULT_URL; the client calls the
    external API under it, at base_url + "/ext".

    headers are added to every request. They cannot replace the signing
    headers.

    recv_window is how old, in seconds, a signed request may be when it
    reaches the server (X-RECV-WINDOW). None means the server default, 5 s;
    the maximum is 60 s.

    timeout is the socket timeout of REST calls, in seconds. Streams take
    their own.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        headers: dict[str, str] | None = None,
        recv_window: float | None = None,
        timeout: float = 10.0,
    ) -> None:
        u = urlsplit(base_url)
        if u.scheme not in ("http", "https") or not u.netloc:
            raise ValueError(f"satsio: base URL must be like {DEFAULT_URL}, got {base_url!r}")
        if recv_window is not None and not 0.001 <= recv_window <= 60:
            raise ValueError(f"satsio: recv_window must be 0.001 to 60 seconds, got {recv_window}")
        if not timeout > 0:
            raise ValueError(f"satsio: timeout must be more than 0 seconds, got {timeout}")
        if bool(api_key) != bool(api_secret):
            raise ValueError("satsio: api_key and api_secret must both be set")
        self._origin = f"{u.scheme}://{u.netloc}"
        self._path = u.path.rstrip("/")  # e.g. /api/v1
        self._key = api_key or ""
        self._secret = api_secret or ""
        self._headers = dict(headers or {})
        self._recv_window = recv_window
        self._timeout = timeout
        self._offset_ms = 0  # server clock minus local clock, set by sync_time

    def sync_time(self) -> None:
        """Read the server clock (GET /time) and correct the timestamps of
        later signed requests by the difference. Call it at start-up, and
        again if calls fail with CODE_TIMESTAMP_INVALID."""
        start = time.time()
        server = self.server_time()
        end = time.time()
        # Assume the server read its clock halfway through the round trip.
        local_ms = round((start + end) / 2 * 1000)
        self._offset_ms = (server - _EPOCH) // timedelta(milliseconds=1) - local_ms

    # ---- market data (no key) ----

    def server_time(self) -> datetime:
        """The server clock, in UTC."""
        v = self._do("GET", "/time")
        return _EPOCH + timedelta(milliseconds=v["server_time"])

    def markets(self) -> list[Market]:
        """All trading pairs, including disabled ones (is_active False)."""
        return decode(list[Market], self._do("GET", "/markets").get("data"))

    def market(self, symbol: str) -> Market:
        """One trading pair. Unlike markets(), the server leaves its price and
        volume fields None; use ticker() for those. A symbol that is not
        listed raises an APIError with CODE_MARKET_NOT_FOUND, here and in the
        other market data calls."""
        return decode(Market, self._do("GET", "/markets/" + _seg(_need_symbol(symbol))))

    def ticker(self, symbol: str) -> Ticker:
        """One market's ticker."""
        return decode(Ticker, self._do("GET", "/ticker", {"symbol": _need_symbol(symbol)}))

    def tickers(self) -> list[Ticker]:
        """The ticker of every listed market, sorted by symbol."""
        return decode(list[Ticker], self._do("GET", "/ticker").get("data"))

    def depth(self, symbol: str, limit: int = 0) -> OrderBook:
        """An order book snapshot with up to limit levels per side (1 to 500).
        limit 0 uses the server default, 50."""
        q = {"symbol": _need_symbol(symbol)}
        if limit:
            q["limit"] = str(limit)
        return decode(OrderBook, self._do("GET", "/depth", q))

    def recent_trades(self, symbol: str) -> list[PublicTrade]:
        """The latest trades in a market."""
        v = self._do("GET", "/trades/recent/" + _seg(_need_symbol(symbol)))
        return decode(list[PublicTrade], v.get("data"))

    def klines(self, symbol: str, resolution: str, start: Time, end: Time, limit: int = 0) -> list[Kline]:
        """Candles, oldest first. No candles in the range gives [].

        resolution: minutes "1", "5", "15", "30", "60", "240", "720", or
        "1D" (or "D"), "1W". "1M" is accepted but has no candles. Anything
        else raises an APIError with CODE_INVALID_REQUEST. start must be
        before end; second precision. limit, if set, keeps only the last
        limit candles of the range."""
        q = {"symbol": _need_symbol(symbol), "resolution": resolution, "from": _unix(start), "to": _unix(end)}
        if limit > 0:
            q["limit"] = str(limit)
        return decode(list[Kline], self._do("GET", "/klines", q).get("data"))

    # ---- account (read) ----

    def balances(self, account_type: str | None = None) -> list[Balance]:
        """Every asset the account holds in either wallet. With account_type
        FUNDING or SPOT, only that wallet is read, and the other one is None
        in each Balance."""
        q = {"account_type": account_type} if account_type else None
        return decode(list[Balance], self._do("GET", "/account/balances", q, signed=True).get("data"))

    def balance(self, asset: str) -> Balance:
        """One asset's balance, e.g. "BTC". An unknown asset raises a 404
        APIError."""
        if not asset:
            raise ValueError("satsio: asset is required, e.g. BTC")
        return decode(Balance, self._do("GET", "/account/balances/" + _seg(asset), signed=True))

    def fees(self, symbol: str | None = None) -> list[FeeRate]:
        """The caller's fee rates for symbol, or for every market."""
        q = {"symbol": symbol} if symbol else None
        return decode(list[FeeRate], self._do("GET", "/account/fees", q, signed=True))

    def rate_limits(self) -> list[RateLimit]:
        """The key's current use of each of its rate limits."""
        return decode(list[RateLimit], self._do("GET", "/account/rate-limit", signed=True))

    # ---- orders (trade to write, read to read) ----

    def place_order(
        self,
        symbol: str,
        side: str,
        type: str,
        amount: Number,
        price: Number | None = None,
        *,
        post_only: bool = False,
        by_total: bool = False,
    ) -> Order:
        """Place a LIMIT or MARKET order. The server checks the market's rules
        (precision, minimum and maximum amount); see Market.

        amount is in the base asset, e.g. BTC; with by_total, in the quote
        asset. price is required for LIMIT, ignored for MARKET. post_only
        refuses the order if it would trade at once (maker only).

        Not safe to resend after a timeout: the API has no client order ID
        yet, so check open_orders() first."""
        body: dict[str, Any] = {"symbol": _need_symbol(symbol), "side": side, "type": type, "amount": _num(amount)}
        if price is not None and Decimal(p := _num(price)):
            body["price"] = p
        if post_only:
            body["post_only"] = True
        if by_total:
            body["by_total"] = True
        return decode(Order, self._do("POST", "/orders", body=body, signed=True))

    def cancel_order(self, symbol: str, order_id: int) -> Order:
        """Cancel one order; returns it with status CANCELED. The engine finds
        orders by market and ID, so symbol is required."""
        q = {"symbol": _need_symbol(symbol)}
        return decode(Order, self._do("DELETE", f"/orders/{_need_id(order_id)}", q, signed=True))

    def cancel_open_orders(self, symbol: str) -> int:
        """Cancel all open orders in one market; returns how many."""
        v = self._do("DELETE", "/orders/open", {"symbol": _need_symbol(symbol)}, signed=True)
        return int(v.get("orders_cancelled", 0))

    def cancel_all_orders(self) -> int:
        """Cancel all open orders in every market; returns how many. If it
        fails part way, calling it again is safe."""
        return int(self._do("DELETE", "/orders/all", signed=True).get("orders_cancelled", 0))

    def order(self, symbol: str, order_id: int) -> Order:
        """One order by ID, open or closed. An ID that is not one of the
        caller's orders raises an APIError with CODE_ORDER_NOT_FOUND."""
        q = {"symbol": _need_symbol(symbol)}
        return decode(Order, self._do("GET", f"/orders/{_need_id(order_id)}", q, signed=True))

    def open_orders(
        self,
        *,
        symbol: str | None = None,
        side: str | None = None,
        type: str | None = None,
        status: str | None = None,
        start: Time | None = None,
        end: Time | None = None,
        page: int = 0,
        limit: int = 0,
    ) -> Page[Order]:
        """Open orders. status may be STATUS_NEW or STATUS_PARTIALLY_FILLED;
        None means both. start and end are each optional. limit is 1 to 100;
        0 means 50."""
        q = _query(
            page, limit, symbol=symbol, side=side, type=type, status=status, start=_rfc3339(start), end=_rfc3339(end)
        )
        return self._page(Order, "/orders/open", q)

    def order_history(
        self,
        *,
        symbol: str | None = None,
        side: str | None = None,
        type: str | None = None,
        status: str | None = None,
        start: Time | None = None,
        end: Time | None = None,
        page: int = 0,
        limit: int = 0,
    ) -> Page[Order]:
        """The caller's orders, open and closed, newest first. Set status to
        narrow it: "open", "closed", or one status such as STATUS_FILLED.
        start and end are each optional. limit is 1 to 100; 0 means 50."""
        q = _query(
            page, limit, symbol=symbol, side=side, type=type, status=status, start=_rfc3339(start), end=_rfc3339(end)
        )
        return self._page(Order, "/orders/history", q)

    def my_trades(
        self,
        *,
        symbol: str | None = None,
        side: str | None = None,
        order_id: int = 0,
        start: Time | None = None,
        end: Time | None = None,
        page: int = 0,
        limit: int = 0,
    ) -> Page[Trade]:
        """The caller's fills. start and end are each optional. limit is 1 to
        100; 0 means 50."""
        q = _query(
            page, limit, symbol=symbol, side=side, order_id=order_id, start=_rfc3339(start), end=_rfc3339(end)
        )
        return self._page(Trade, "/trades/my", q)

    # ---- wallet ----

    def deposit_address(self, asset: str, network: str) -> DepositAddress:
        """The caller's address for deposits of asset (a ticker, e.g. USDT) on
        a network. If memo is not None, a deposit must carry it."""
        if not asset or not network:
            raise ValueError("satsio: asset and network are required")
        q = {"asset": asset, "network": network}
        return decode(DepositAddress, self._do("GET", "/deposit/address", q, signed=True))

    def deposit_history(
        self,
        *,
        asset: str | None = None,
        status: str | None = None,
        start: Time | None = None,
        end: Time | None = None,
        page: int = 0,
        limit: int = 0,
    ) -> Page[Deposit]:
        """Deposits, newest first. status is PENDING or CONFIRMED. limit is 1
        to 100; 0 means 50."""
        q = _query(page, limit, asset=asset, status=status, start=_rfc3339(start), end=_rfc3339(end))
        return self._page(Deposit, "/deposit/history", q)

    def withdraw_history(
        self,
        *,
        asset: str | None = None,
        network: str | None = None,
        status: str | None = None,
        start: Time | None = None,
        end: Time | None = None,
        page: int = 0,
        limit: int = 0,
    ) -> Page[Withdrawal]:
        """Withdrawals, newest first. status is PENDING, SUCCESSFUL or FAILED.
        limit is 1 to 100; 0 means 50."""
        q = _query(
            page, limit, asset=asset, network=network, status=status, start=_rfc3339(start), end=_rfc3339(end)
        )
        return self._page(Withdrawal, "/withdraw/history", q)

    def estimate_withdraw(
        self, asset: str, network: str, amount: Number, to_address: str | None = None
    ) -> WithdrawEstimate:
        """The current fee for a withdrawal. asset is the ticker, e.g. USDT."""
        body = {"asset": asset, "network": network, "amount": _num(amount)}
        if to_address:
            body["to_address"] = to_address
        return decode(WithdrawEstimate, self._do("POST", "/withdraw/estimate", body=body, signed=True))

    def withdraw(
        self,
        *,
        asset: str,
        network: str,
        to_address: str,
        amount: Number,
        expected_fee: Number,
        client_withdraw_id: str,
        memo: str | None = None,
    ) -> WithdrawResult:
        """Send funds to an address. Needs a key with the withdraw permission
        and an IP allowlist. asset is the ticker, e.g. USDT.

        expected_fee is WithdrawEstimate.fee. If the fee has changed since, the
        server refuses with CODE_WITHDRAW_FEE_CHANGED and the ID is used up:
        estimate again and send with a new client_withdraw_id.

        client_withdraw_id is your own ID, 1 to 64 characters. It is used up
        for 24 hours once the request reaches the withdrawal service, even if
        that service then refuses it or fails; sending it again is refused
        (is_duplicate_withdraw). A request refused earlier (bad request,
        amount limits, restricted account, CODE_WITHDRAW_DAILY_LIMIT,
        CODE_WITHDRAW_LIMIT_UNAVAILABLE) leaves the ID unused.

        After a timeout or a lost reply, check withdraw_history() first. If
        you resend, use the same ID, so the server refuses a duplicate: a new
        ID can pay out twice.

        memo is for networks that need one."""
        if not 1 <= len(client_withdraw_id or "") <= 64:
            raise ValueError("satsio: client_withdraw_id must be 1 to 64 characters")
        body = {
            "asset": asset,
            "network": network,
            "to_address": to_address,
            "amount": _num(amount),
            "expected_fee": _num(expected_fee),
        }
        if memo:
            body["memo"] = memo
        body["client_withdraw_id"] = client_withdraw_id
        return decode(WithdrawResult, self._do("POST", "/withdraw", body=body, signed=True))

    # ---- streams ----

    def stream_orders(
        self, symbol: str | None = None, *, timeout: float | None = 90.0
    ) -> Stream[StreamEvent[Order]]:
        """The caller's open orders in one market, or in every market without
        symbol. The first event is a snapshot of the open orders; then each
        event is one order that was placed, filled or closed. Keep them by
        order_id; STATUS_FILLED and STATUS_CANCELED mean the order is closed.
        A change made while connecting can be in the snapshot and come again
        as an update.

        timeout is the most seconds to wait for any data. The server sends a
        keepalive every 30 s, so a longer silence means the connection is
        dead. None waits forever."""
        q = {"symbol": symbol} if symbol else None
        return self._stream(_event_of(Order), _BASE_PATH + "/stream/orders", q, True, timeout)

    def stream_balances(self, *, timeout: float | None = 90.0) -> Stream[StreamEvent[SpotBalance]]:
        """The caller's spot balances. The first event is a snapshot of every
        asset; then each event is one asset whose balance changed, from a
        trade, a transfer, or an order placed or closed (frozen funds). See
        stream_orders for timeout."""
        return self._stream(_event_of(SpotBalance), _BASE_PATH + "/stream/balances", None, True, timeout)

    def stream_depth(self, symbol: str, limit: int = 0, *, timeout: float | None = 90.0) -> Stream[OrderBook]:
        """A market's order book. Needs no API key. Every event is the whole
        top of the book, not a change: replace your copy with it. The first
        event is the book as it is when the stream opens; after that, at most
        one comes about every 100 ms while the book changes. Asks are lowest
        first, bids highest first. Compare sequence only within one
        connection: it can be lower after a reconnect.

        limit is the levels per side: 5, 10, 20, 50, 100 or 500. 0 means 50.
        See stream_orders for timeout."""
        q = {"symbol": _need_symbol(symbol)}
        if limit:
            q["limit"] = str(limit)
        return self._stream(_whole_book, _BASE_PATH + "/stream/depth", q, False, timeout)

    # ---- plumbing ----

    def _do(
        self, method: str, path: str, query: dict[str, str] | None = None, body: Any = None, signed: bool = False
    ) -> Any:
        """Send one request to the external API (/ext + path) and return the
        parsed 2xx JSON body ({} if empty), with floats as Decimal."""
        path = _BASE_PATH + path
        with self._send(method, path, query, body, signed, self._timeout) as resp:
            try:
                data = resp.read()
            except (OSError, http.client.HTTPException) as e:
                raise SatsioError(f"satsio: read response: {e}") from e
            status = resp.getcode()
            if not 200 <= status <= 299:
                raise APIError.from_response(status, resp.headers, data)
        if not data.strip():
            return {}
        try:
            return json.loads(data, parse_float=Decimal)
        except ValueError as e:
            if data.lstrip().startswith(b"<"):
                raise _html_error(method, path, resp) from None
            raise SatsioError(f"satsio: decode {method} {path}: {e}") from e

    def _send(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None,
        body: Any,
        signed: bool,
        timeout: float | None,
    ) -> Any:
        """Build, sign and send a request to path under the API root (e.g.
        "/ext/time" or "/ext/stream/depth"). Returns the response, 2xx or not; the
        caller must close it."""
        if signed and not self._key:
            raise NoAPIKeyError()
        qs = urlencode(sorted(query.items())) if query else ""
        uri = self._path + path + (f"?{qs}" if qs else "")
        # Encode once: the signed bytes must be the sent bytes.
        raw = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        headers = {"User-Agent": _USER_AGENT, **self._headers, "Accept": "application/json"}
        if raw is not None:
            headers["Content-Type"] = "application/json"
        if signed:
            ts = str(int(time.time() * 1000) + self._offset_ms)
            headers["X-API-KEY"] = self._key
            headers["X-TIMESTAMP"] = ts
            headers["X-SIGNATURE"] = sign(self._secret, ts, method, uri, raw or b"")
            if self._recv_window:
                headers["X-RECV-WINDOW"] = str(round(self._recv_window * 1000))
        req = urllib.request.Request(self._origin + uri, data=raw, headers=headers, method=method)
        try:
            # A signed request is not followed to another URL: its signing
            # headers would go along, and its signature only fits this URL.
            if signed:
                return _no_redirect.open(req, timeout=timeout)
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            return e  # a non-2xx reply; the caller reads its body
        except _Redirected as e:
            raise SatsioError(f"satsio: {method} {path}: unexpected redirect (HTTP {e.code}) to {e.host}") from None
        except (OSError, http.client.HTTPException) as e:
            raise SatsioError(f"satsio: {method} {path}: {e}") from e

    def _page(self, tp: type[T], path: str, q: dict[str, str]) -> Page[T]:
        """Read a {"data": [...], "pagination": {...}} reply. Every route
        reports a 1-based page."""
        v = self._do("GET", path, q, signed=True)
        p = v.get("pagination") or {}
        return Page(
            items=decode(list[tp], v.get("data")),  # type: ignore[valid-type]
            page=int(p.get("page", 0)),
            limit=int(p.get("limit", 0)),
            total_count=int(p.get("total_count", 0)),
            total_pages=int(p.get("total_pages", 0)),
        )

    def _stream(
        self,
        parse: Callable[[str, Any], T],
        path: str,
        q: dict[str, str] | None,
        signed: bool,
        timeout: float | None,
    ) -> Stream[T]:
        if timeout is not None and not timeout > 0:
            raise ValueError(f"satsio: stream timeout must be more than 0 seconds or None, got {timeout}")
        resp = self._send("GET", path, q, None, signed, timeout)
        status = resp.getcode()
        if status != 200:
            with resp:
                body = resp.read(64 << 10)
            raise APIError.from_response(status, resp.headers, body)
        if resp.headers.get("Content-Type", "").startswith("text/html"):
            resp.close()
            raise _html_error("GET", path, resp)
        return Stream(resp, parse)


class Stream(Generic[T]):
    """Live events (Server-Sent Events). Iterate it, and close it when done:

        with client.stream_orders("BTC_USDT") as s:
            for ev in s:
                ...

    Iteration stops without an error when the server ends the stream. It does
    so when the client falls behind, within 30 s of the key being deleted or
    losing the read permission, and on restarts. Reconnect: the first event is
    a new snapshot that replaces the old state. A broken connection raises
    SatsioError. Read it from one thread only; close() may be called from
    another thread to stop it.
    """

    def __init__(self, resp: Any, parse: Callable[[str, Any], T]) -> None:
        self._resp = resp
        self._parse = parse  # (event name, parsed JSON data) to the value to yield
        self._closed = False

    def __iter__(self) -> Stream[T]:
        return self

    def __next__(self) -> T:
        """Wait for the next event. Comments (": keepalive") and events other
        than snapshot and update are skipped."""
        name = ""
        data: list[str] = []
        while True:
            try:
                line = self._resp.readline()
            except Exception as e:
                # close() from another thread can break http.client mid-read in any way.
                if self._closed:
                    raise StopIteration from None
                if isinstance(e, (OSError, ValueError, http.client.HTTPException)):
                    raise SatsioError(f"satsio: stream: {e}") from e
                raise
            if not line:
                raise StopIteration
            text = line.decode("utf-8").rstrip("\r\n")
            if text:
                key, _, value = text.partition(":")  # a comment has an empty key
                value = value.removeprefix(" ")
                if key == "event":
                    name = value
                elif key == "data":
                    data.append(value)
                continue
            # A blank line ends the event.
            if data and name in ("snapshot", "update"):
                try:
                    msg = json.loads("\n".join(data), parse_float=Decimal)
                except ValueError as e:
                    raise SatsioError(f"satsio: bad stream event: {e}") from e
                return self._parse(name, msg)
            name, data = "", []

    def close(self) -> None:
        """End the stream. Safe to call from another thread to stop a read."""
        self._closed = True
        # shortcut: reaches into http.client internals to shut the socket, so a
        # read blocked in another thread returns; revisit if CPython changes them.
        try:
            self._resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
        except (AttributeError, OSError):
            pass
        self._resp.close()

    def __enter__(self) -> Stream[T]:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _event_of(tp: type[T]) -> Callable[[str, Any], StreamEvent[T]]:
    """Parses a snapshot, {"data": [tp, ...]}, or an update, one tp."""

    def parse(name: str, msg: Any) -> StreamEvent[T]:
        if name == "update":
            return StreamEvent(False, [decode(tp, msg)])
        # Checked, because an empty snapshot tells the caller to drop everything.
        if not isinstance(msg, dict) or not isinstance(msg.get("data"), list):
            raise SatsioError(f"satsio: bad stream snapshot: {msg!r}")
        return StreamEvent(True, decode(list[tp], msg["data"]))  # type: ignore[valid-type]

    return parse


def _whole_book(name: str, msg: Any) -> OrderBook:
    return decode(OrderBook, msg)


class _Redirected(Exception):
    def __init__(self, code: int, host: str | None) -> None:
        self.code, self.host = code, host


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        fp.close()
        raise _Redirected(code, urlsplit(newurl).hostname)


_no_redirect = urllib.request.build_opener(_RefuseRedirect)


def _html_error(method: str, path: str, resp: Any) -> SatsioError:
    """An HTML page where JSON was expected, e.g. from a wrong base URL."""
    return SatsioError(
        f"satsio: {method} {path}: got an HTML page, not JSON (HTTP {resp.getcode()} from "
        f"{urlsplit(resp.geturl()).hostname}); check the base URL"
    )


def _need_symbol(symbol: str) -> str:
    if not symbol:
        raise ValueError(_NO_SYMBOL)
    return symbol


def _need_id(order_id: int) -> int:
    if not order_id:
        raise ValueError(_NO_ORDER_ID)
    return int(order_id)


def _seg(s: str) -> str:
    """Escape one path segment."""
    return quote(s, safe="")


def _num(v: Number) -> str:
    """Money as the API wants it: a plain decimal string, no exponent."""
    if isinstance(v, (float, bool)):
        raise TypeError(f"satsio: pass money as Decimal, str or int, not {type(v).__name__}")
    try:
        d = Decimal(v)
    except (InvalidOperation, TypeError) as e:
        raise ValueError(f"satsio: bad number {v!r}") from e
    if not d.is_finite():
        raise ValueError(f"satsio: bad number {v!r}")
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _unix(t: Time | None) -> str | None:
    if t is None:
        return None
    return str(int(t.timestamp()) if isinstance(t, datetime) else int(t))


def _rfc3339(t: Time | None) -> str | None:
    if t is None:
        return None
    dt = t if isinstance(t, datetime) else datetime.fromtimestamp(t, timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _query(page: int, limit: int, *, start: str | None = None, end: str | None = None, **kw: Any) -> dict[str, str]:
    """A list route's query. Empty values are not sent. Every list route
    counts pages from 1, and reads a missing page as 1."""
    q = {k: str(v) for k, v in kw.items() if v}
    if start:
        q["from"] = start
    if end:
        q["to"] = end
    if page > 1:
        q["page"] = str(page)
    if limit > 0:
        q["limit"] = str(limit)
    return q
