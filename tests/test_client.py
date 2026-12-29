"""Unit tests against a fake server that checks signatures the way backend
middleware/apikey.go does. Reply bodies copy the backend handlers (the same
fixtures as sdk-go's tests)."""

import hashlib
import hmac
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import satsio

KEY, SECRET = "test-key", "test-secret"
P = "/api/v1/ext"


class Req:
    def __init__(self, h: BaseHTTPRequestHandler, body: bytes):
        self.method, self.uri, self.headers, self.body = h.command, h.path, h.headers, body

    def verified(self) -> bool:
        msg = (self.headers.get("X-TIMESTAMP", "") + self.method + self.uri).encode() + self.body
        want = hmac.new(SECRET.encode(), msg, hashlib.sha256).hexdigest()
        return self.headers.get("X-API-KEY") == KEY and hmac.compare_digest(self.headers.get("X-SIGNATURE", ""), want)


class Fake:
    """An HTTP server on a free port. handler(req) returns (status, body,
    headers); body may be a function that writes to the socket itself."""

    def __init__(self, handler):
        self.done = threading.Event()  # set on close, to end held-open streams

        class H(BaseHTTPRequestHandler):
            def handle_one_request(h):
                h.raw_requestline = h.rfile.readline(65537)
                if not h.raw_requestline or not h.parse_request():
                    return
                n = int(h.headers.get("Content-Length") or 0)
                status, body, headers = handler(Req(h, h.rfile.read(n)))
                h.send_response(status)
                for k, v in (headers or {}).items():
                    h.send_header(k, v)
                if callable(body):
                    h.end_headers()
                    body(h.wfile)
                    return
                h.send_header("Content-Length", str(len(body)))
                h.end_headers()
                h.wfile.write(body.encode() if isinstance(body, str) else body)

            def log_message(h, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/v1"

    def close(self):
        self.done.set()
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def client(self, handler, **kw) -> satsio.Client:
        fake = Fake(handler)
        self.addCleanup(fake.close)
        self.fake = fake
        return satsio.Client(fake.url, api_key=KEY, api_secret=SECRET, **kw)

    def routes(self, routes: dict, signed: bool, calls: list | None = None):
        """Reply routes["METHOD uri"]; fail the test on anything else."""

        def h(r: Req):
            if signed and not r.verified():
                self.fail(f"bad signature on {r.method} {r.uri}")
            if not signed and r.headers.get("X-SIGNATURE"):
                self.fail(f"public call {r.uri} was signed")
            if calls is not None:
                calls.append(r)
            key = f"{r.method} {r.uri}"
            if key not in (routes or {}):
                self.fail(f"unexpected request {key}")
            return 200, routes[key], None

        return h


class ClientTest(Base):
    # Vectors made with: printf '%s' "$msg" | openssl dgst -sha256 -hmac test-secret
    def test_sign(self):
        ts = "1700000000000"
        self.assertEqual(
            satsio.sign(SECRET, ts, "GET", "/api/v1/ext/orders/open?symbol=BTC_USDT"),
            "85d0d11319804b669e4616bc1ae1df1c4ef17332c8c5f91ad80807d16d1e84dd",
        )
        self.assertEqual(
            satsio.sign(SECRET, ts, "POST", "/api/v1/ext/orders", b'{"amount":"1"}'),
            "9c6a349c71a8cc548a454faa1ed59259c75319ae321b9911ea7ce1a88b94779a",
        )

    def test_signed_request_passes_server_check(self):
        got = {}

        def h(r: Req):
            if not r.verified():
                return 401, '{"error_code":3202,"message":"bad signature"}', None
            got.update(uri=r.uri, body=r.body, window=r.headers.get("X-RECV-WINDOW"))
            return 200, '{"ok":true}', None

        c = self.client(h, recv_window=10)
        # A query value that needs escaping, so the signed URI must match the sent one.
        out = c._do("POST", "/orders", {"symbol": "BTC_USDT", "note": "a b&c"}, {"amount": "1"}, signed=True)
        self.assertEqual(out, {"ok": True})
        self.assertEqual(got, {"uri": P + "/orders?note=a+b%26c&symbol=BTC_USDT", "body": b'{"amount":"1"}', "window": "10000"})

    def test_unsigned_sends_no_key_headers(self):
        c = self.client(self.routes({"GET " + P + "/markets": '{"data":[]}'}, signed=False))
        self.assertEqual(c.markets(), [])

    def test_signed_call_without_key(self):
        c = satsio.Client("http://127.0.0.1:1")  # nothing listens; must fail before sending
        with self.assertRaises(satsio.NoAPIKeyError):
            c.balances()

    def test_api_errors(self):
        cases = [
            (401, None, '{"error_code":3202,"message":"bad signature","request_id":"r1"}', (3202, "bad signature", "r1", None), False, False),
            (409, None, '{"error_code":5006,"message":"dup"}', (5006, "dup", "", None), False, True),
            (429, "7", '{"error_code":1003,"message":"slow down"}', (1003, "slow down", "", 7.0), True, False),
            (502, None, "Bad Gateway\n", (0, "Bad Gateway", "", None), False, False),
        ]
        for status, retry, body, want, limited, dup in cases:
            with self.subTest(status=status):
                hdr = {"Retry-After": retry} if retry else None
                c = self.client(lambda r, s=status, b=body, h=hdr: (s, b, h))
                with self.assertRaises(satsio.APIError) as cm:
                    c._do("GET", "/x", signed=True)
                e = cm.exception
                self.assertEqual((e.status_code, (e.code, e.message, e.request_id, e.retry_after)), (status, want))
                self.assertEqual((satsio.is_rate_limited(e), satsio.is_duplicate_withdraw(e)), (limited, dup))

    def test_sync_time_shifts_timestamp(self):
        skew_ms = 90_000  # server is ahead of us
        seen = []

        def h(r: Req):
            if r.uri == P + "/time":
                return 200, f'{{"server_time":{int(time.time() * 1000) + skew_ms}}}', None
            seen.append(int(r.headers["X-TIMESTAMP"]))
            return 200, "{}", None

        c = self.client(h)
        c.sync_time()
        c._do("GET", "/account/balances", signed=True)
        self.assertLess(abs(seen[0] - (int(time.time() * 1000) + skew_ms)), 1000)

    def test_user_agent(self):
        # urllib's own User-Agent (Python-urllib/3.x) is refused by the API's edge.
        seen = []

        def h(r: Req):
            seen.append(r.headers.get("User-Agent"))
            return 200, '{"server_time":1}', None

        self.client(h).server_time()
        self.client(h, headers={"user-agent": "my-bot/1"}).server_time()
        self.assertRegex(seen[0], r"^satsio-python/")
        self.assertEqual(seen[1], "my-bot/1")

    def test_constructor_validates(self):
        for url, kw in [
            ("api.satsio.com/api/v1", {}),
            ("ftp://api.satsio.com/api/v1", {}),
            (satsio.DEFAULT_URL, {"recv_window": 61}),
            (satsio.DEFAULT_URL, {"api_key": "k"}),
            (satsio.DEFAULT_URL, {"timeout": 0}),
            (satsio.DEFAULT_URL, {"timeout": -1}),
        ]:
            with self.subTest(url=url, kw=kw), self.assertRaises(ValueError):
                satsio.Client(url, **kw)
        satsio.Client(satsio.DEFAULT_URL + "/", api_key="k", api_secret="s", recv_window=60)

    def test_headers_cannot_replace_signature(self):
        def h(r: Req):
            self.assertEqual(r.headers.get("Cookie"), "session=tok")
            self.assertEqual(r.headers.get("X-Extra"), "1")
            self.assertTrue(r.verified(), "signature header was replaced")
            return 200, "{}", None

        c = self.client(h, headers={"Cookie": "session=tok", "X-Extra": "1", "x-signature": "bad"})
        c._do("GET", "/account/balances", signed=True)

    def test_signed_request_is_not_redirected(self):
        hits = []

        def h(r: Req):
            hits.append(r.uri)
            if r.uri.startswith(P + "/time"):
                return 302, "", {"Location": P + "/elsewhere"}
            return 302, "", {"Location": "http://127.0.0.1:1/elsewhere"}

        c = self.client(h)
        with self.assertRaisesRegex(satsio.SatsioError, r"unexpected redirect \(HTTP 302\) to 127\.0\.0\.1"):
            c.balances()
        self.assertEqual(hits, [P + "/account/balances"])

    def test_bad_stream_timeout(self):
        c = self.client(lambda r: self.fail("request sent"))
        for timeout in (0, -1):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                c.stream_balances(timeout=timeout)

    def test_html_reply(self):
        c = self.client(lambda r: (200, "<!DOCTYPE html><html>Sign in</html>", None))
        with self.assertRaisesRegex(satsio.SatsioError, "got an HTML page"):
            c.server_time()

    def test_money_must_not_be_float(self):
        c = self.client(self.routes({}, signed=True))
        with self.assertRaises(TypeError):
            c.place_order("BTC_USDT", satsio.BUY, satsio.LIMIT, 0.1, "100")


class MarketTest(Base):
    def test_market_data(self):
        c = self.client(self.routes({
            "GET " + P + "/time": '{"server_time":1793750400123}',
            "GET " + P + "/markets": """{"data":[{"symbol":"BTC_USDT","base":"BTC","quote":"USDT","amount_precision":6,
                "price_precision":2,"fee_precision":8,"min_amount":"0.0001","min_total":"5","max_amount":"0",
                "max_market_amount":"10","is_active":true,"last_price":null,"change_24h":null,"base_volume_24h":null,
                "quote_volume_24h":null}]}""",
            "GET " + P + "/markets/BTC_USDT": '{"symbol":"BTC_USDT","min_total":"5","last_price":"65000.5","is_active":false}',
            "GET " + P + "/ticker?symbol=BTC_USDT": '{"symbol":"BTC_USDT","last_price":"65000","last_side":"BUY","high_24h":null,"bid_count":3}',
            "GET " + P + "/ticker": '{"data":[{"symbol":"BTC_USDT","last_price":null,"last_side":null},{"symbol":"ETH_USDT","last_price":"3000","last_side":"SELL"}]}',
            "GET " + P + "/depth?limit=2&symbol=BTC_USDT": """{"symbol":"BTC_USDT","sequence":42,
                "asks":[{"price":"101","amount":"1.5"}],"bids":[{"price":"99","amount":"2"},{"price":"98","amount":"3"}]}""",
            "GET " + P + "/trades/recent/BTC_USDT": """{"data":[{"trade_id":12,"price":"100","amount":"0.5","quote_amount":"50",
                "symbol":"BTC_USDT","side":"SELL","timestamp":1793750400123456}]}""",
            "GET " + P + "/klines?from=1793750400&limit=2&resolution=60&symbol=BTC_USDT&to=1793757600": """{"data":[
                {"time":1793750400,"open":"1","high":"3","low":"0.5","close":"2","volume":"10"},
                {"time":1793754000,"open":"2","high":"4","low":"1.5","close":"3","volume":"0"}]}""",
            "GET " + P + "/klines?from=1&resolution=1D&symbol=ETH_USDT&to=2": '{"data":[]}',
        }, signed=False))

        st = c.server_time()
        self.assertEqual(st, datetime(2026, 11, 4, 0, 0, 0, 123000, timezone.utc))

        [m] = c.markets()
        self.assertEqual((m.min_amount, m.max_market_amount, m.is_active, m.last_price), (Decimal("0.0001"), 10, True, None))
        m = c.market("BTC_USDT")
        self.assertEqual((m.last_price, m.is_active), (Decimal("65000.5"), False))

        tk = c.ticker("BTC_USDT")
        self.assertEqual((tk.last_side, tk.last_price, tk.high_24h, tk.bid_count), (satsio.BUY, 65000, None, 3))
        self.assertEqual([(t.symbol, t.last_price, t.last_side) for t in c.tickers()],
                         [("BTC_USDT", None, None), ("ETH_USDT", 3000, satsio.SELL)])

        ob = c.depth("BTC_USDT", 2)
        self.assertEqual((ob.sequence, len(ob.asks), len(ob.bids), ob.bids[1].amount), (42, 1, 2, 3))

        [t] = c.recent_trades("BTC_USDT")
        self.assertEqual((t.trade_id, t.side), (12, satsio.SELL))
        self.assertEqual(t.time, datetime(2026, 11, 4, 0, 0, 0, 123456, timezone.utc))

        kl = c.klines("BTC_USDT", "60", datetime.fromtimestamp(1793750400, timezone.utc), 1793757600, limit=2)
        self.assertEqual(kl[0], satsio.Kline(st.replace(microsecond=0), *map(Decimal, ("1", "3", "0.5", "2", "10"))))
        self.assertEqual((len(kl), kl[1].time.timestamp(), kl[1].volume), (2, 1793754000, 0))
        self.assertEqual(c.klines("ETH_USDT", "1D", 1, 2), [])

    def test_needs_symbol(self):
        c = self.client(self.routes({}, signed=False))  # any request fails the test
        for call in [
            lambda: c.market(""),
            lambda: c.ticker(""),
            lambda: c.depth(""),
            lambda: c.recent_trades(""),
            lambda: c.klines("", "1", 1, 2),
        ]:
            with self.assertRaisesRegex(ValueError, "symbol is required"):
                call()

    def test_unknown_market(self):
        c = self.client(lambda r: (404, '{"error_code":2212,"message":"unknown symbol","request_id":"r1"}', None))
        with self.assertRaises(satsio.APIError) as cm:
            c.klines("NOPE", "1", 1, 2)
        self.assertEqual((cm.exception.status_code, cm.exception.code), (404, satsio.CODE_MARKET_NOT_FOUND))


class AccountOrdersTest(Base):
    def test_account(self):
        c = self.client(self.routes({
            "GET " + P + "/account/balances": """{"data":[{"asset_id":"0190-uuid","asset":"BTC","balance_precision":8,
                "funding_wallet":{"balance":"1.5"},"spot_wallet":{"available":"0.4","frozen":"0.1","total":"0.5"}}]}""",
            "GET " + P + "/account/balances?account_type=SPOT": """{"data":[{"asset":"BTC","funding_wallet":null,
                "spot_wallet":{"available":"0.4","frozen":"0.1","total":"0.5"}}]}""",
            "GET " + P + "/account/balances/BTC": '{"asset_id":"0190-uuid","asset":"BTC","funding_wallet":{"balance":"0"},"spot_wallet":{"available":"2","frozen":"0","total":"2"}}',
            "GET " + P + "/account/fees?symbol=BTC_USDT": '[{"symbol":"BTC_USDT","maker_fee":"-0.0001","taker_fee":"0.00099"}]',
            "GET " + P + "/account/fees": "[]",
            "GET " + P + "/account/rate-limit": '[{"name":"requests","limit":1200,"window_seconds":60,"used":3}]',
        }, signed=True))
        [b] = c.balances()
        self.assertEqual((b.asset, b.funding.balance, b.spot.frozen, b.balance_precision), ("BTC", Decimal("1.5"), Decimal("0.1"), 8))
        [b] = c.balances(satsio.SPOT)
        self.assertEqual((b.funding, b.spot.total), (None, Decimal("0.5")))
        self.assertEqual(c.balance("BTC").spot.available, 2)
        [f] = c.fees("BTC_USDT")
        self.assertEqual((f.maker_fee, f.taker_fee), (Decimal("-0.0001"), Decimal("0.00099")))
        self.assertEqual(c.fees(), [])
        self.assertEqual(c.rate_limits(), [satsio.RateLimit("requests", 1200, 60, 3)])

    def test_place_order_body(self):
        calls = []
        reply = """{"order_id":77,"type":"LIMIT","status":"NEW","symbol":"BTC_USDT","side":"BUY","amount":"0.1",
            "filled_amount":"0","price":"100","quote_amount":"10","filled_quote_amount":"0","post_only":true,"created_at":"2026-11-16T10:00:00Z"}"""
        routes = self.routes({"POST " + P + "/orders": reply}, signed=True, calls=calls)
        c = self.client(lambda r: (201, *routes(r)[1:]))
        o = c.place_order("BTC_USDT", satsio.BUY, satsio.LIMIT, Decimal("0.10"), "100.0", post_only=True)
        self.assertEqual((o.order_id, o.status, o.price, o.quote_amount, o.post_only), (77, satsio.STATUS_NEW, 100, 10, True))
        self.assertEqual(o.created_at, datetime(2026, 11, 16, 10, tzinfo=timezone.utc))
        c.place_order("BTC_USDT", satsio.SELL, satsio.MARKET, 5, by_total=True)
        self.assertEqual([r.body for r in calls], [
            b'{"symbol":"BTC_USDT","side":"BUY","type":"LIMIT","amount":"0.1","price":"100","post_only":true}',
            b'{"symbol":"BTC_USDT","side":"SELL","type":"MARKET","amount":"5","by_total":true}',  # no price
        ])

    def test_order_calls(self):
        order = """{"order_id":9,"symbol":"BTC_USDT","side":"sell","type":"MARKET","status":"FILLED","price":null,
            "amount":"1","filled_amount":"1","quote_amount":null,"filled_quote_amount":"100","post_only":false,
            "created_at":"2026-11-16T10:00:00Z"}"""

        def page(items, n):
            return f'{{"data":[{items}],"pagination":{{"total_count":41,"page":{n},"limit":20,"total_pages":3}}}}'

        trade = ('{"trade_id":1,"order_id":9,"symbol":"BTC_USDT","side":"BUY","price":"100","amount":"1",'
                 '"quote_amount":"100","fee":"0.1","quote_amount_after_fee":"100.1","created_at":"2026-11-16T10:00:00Z"}')
        c = self.client(self.routes({
            "DELETE " + P + "/orders/9?symbol=BTC_USDT": '{"order_id":9,"status":"CANCELED","symbol":"BTC_USDT","side":"BUY","amount":"1","filled_amount":"0","price":"1","quote_amount":"1","filled_quote_amount":"0","created_at":"2026-11-16T10:00:00Z"}',
            "DELETE " + P + "/orders/open?symbol=BTC_USDT": '{"orders_cancelled":3}',
            "DELETE " + P + "/orders/all": '{"orders_cancelled":5}',
            "GET " + P + "/orders/9?symbol=BTC_USDT": order,
            "GET " + P + "/orders/open?from=2026-11-04T00%3A00%3A00Z&limit=20&page=2&side=BUY&status=NEW&symbol=BTC_USDT": page(order, 2),
            "GET " + P + "/orders/history?from=2026-11-04T00%3A00%3A00Z&page=2&status=FILLED&to=2026-11-05T00%3A00%3A00Z&type=MARKET": page(order, 2),
            "GET " + P + "/orders/history": page("", 1),
            "GET " + P + "/trades/my?from=2026-11-16T00%3A00%3A00Z&order_id=9&page=3": page(trade, 3),
        }, signed=True))

        o = c.cancel_order("BTC_USDT", 9)
        self.assertEqual((o.status, o.created_at), (satsio.STATUS_CANCELED, datetime(2026, 11, 16, 10, tzinfo=timezone.utc)))
        self.assertEqual(c.cancel_open_orders("BTC_USDT"), 3)
        self.assertEqual(c.cancel_all_orders(), 5)
        o = c.order("BTC_USDT", 9)
        self.assertEqual((o.side, o.price, o.type), (satsio.SELL, None, satsio.MARKET))
        self.assertEqual((o.quote_amount, o.filled_quote_amount), (None, 100))

        op = c.open_orders(symbol="BTC_USDT", side=satsio.BUY, status=satsio.STATUS_NEW, start=1793750400, page=2, limit=20)
        self.assertEqual((len(op.items), op.page, op.total_count, op.total_pages), (1, 2, 41, 3))
        start = datetime.fromtimestamp(1793750400, timezone.utc)
        hp = c.order_history(type=satsio.MARKET, status=satsio.STATUS_FILLED, start=start, end=start + timedelta(days=1), page=2)
        self.assertEqual((len(hp.items), hp.page), (1, 2))
        self.assertEqual(c.order_history(page=1).items, [])
        tp = c.my_trades(order_id=9, start=datetime(2026, 11, 16, tzinfo=timezone.utc), page=3)
        self.assertEqual((tp.items[0].amount, tp.items[0].quote_amount, tp.items[0].quote_amount_after_fee, tp.page),
                         (1, 100, Decimal("100.1"), 3))

    def test_order_calls_check_inputs(self):
        c = self.client(self.routes({}, signed=True))  # any request fails the test
        for call, msg in [
            (lambda: c.place_order("", satsio.BUY, satsio.LIMIT, 1, 1), "symbol"),
            (lambda: c.cancel_order("", 1), "symbol"),
            (lambda: c.cancel_order("BTC_USDT", 0), "order ID"),
            (lambda: c.cancel_open_orders(""), "symbol"),
            (lambda: c.order("BTC_USDT", 0), "order ID"),
        ]:
            with self.assertRaisesRegex(ValueError, msg):
                call()


class WalletTest(Base):
    def test_wallet(self):
        calls = []
        pg = '"pagination":{"total_count":1,"page":2,"limit":5,"total_pages":1}'
        c = self.client(self.routes({
            "GET " + P + "/deposit/address?asset=USDT&network=TRON": '{"asset":"USDT","network":"TRON","address":"T123","memo":null}',
            "GET " + P + "/deposit/history?asset=USDT&from=2026-11-01T00%3A00%3A00Z&limit=5&page=2": """{"data":[{"id":"d1","asset":"USDT",
                "network":"TRON","block_number":null,"from_address":"Tx","to_address":"T123","tx_hash":"h","status":"CONFIRMED",
                "amount":"25.5","created_at":"2026-11-02T00:00:00.000Z","explorer_url":null}],""" + pg + "}",
            "GET " + P + "/withdraw/history?network=TRON&status=PENDING": """{"data":[{"id":"w1","asset":"USDT","network":"TRON",
                "to_address":"Tdst","amount":"10","fee":"1","net_amount":"9","tx_hash":null,"status":"PENDING","memo":null,
                "created_at":"2026-11-02T00:00:00.000Z","explorer_url":null}],""" + pg + "}",
            "POST " + P + "/withdraw/estimate": '{"asset":"USDT","network":"TRON","amount":"10","fee":"1","net_amount":"9"}',
            "POST " + P + "/withdraw": '{"id":"w1","status":"PENDING"}',
        }, signed=True, calls=calls))

        self.assertEqual(c.deposit_address("USDT", "TRON"), satsio.DepositAddress("USDT", "TRON", "T123", None))
        dp = c.deposit_history(asset="USDT", start=datetime(2026, 11, 1, tzinfo=timezone.utc), page=2, limit=5)
        self.assertEqual((dp.items[0].amount, dp.items[0].block_number, dp.page), (Decimal("25.5"), None, 2))
        self.assertEqual(dp.items[0].created_at, datetime(2026, 11, 2, tzinfo=timezone.utc))
        wp = c.withdraw_history(network="TRON", status="PENDING")
        self.assertEqual((wp.items[0].net_amount, wp.items[0].tx_hash, wp.items[0].created_at), (9, None, dp.items[0].created_at))

        est = c.estimate_withdraw("USDT", "TRON", 10)
        self.assertEqual(est.fee, 1)
        res = c.withdraw(asset="USDT", network="TRON", to_address="Tdst", amount=10,
                         expected_fee=est.fee, client_withdraw_id="bot-1")
        self.assertEqual(res, satsio.WithdrawResult("w1", "PENDING"))

        bodies = {r.uri: r.body for r in calls}
        self.assertEqual(bodies[P + "/withdraw/estimate"], b'{"asset":"USDT","network":"TRON","amount":"10"}')
        self.assertEqual(bodies[P + "/withdraw"], b'{"asset":"USDT","network":"TRON","to_address":"Tdst","amount":"10","expected_fee":"1","client_withdraw_id":"bot-1"}')

    def test_withdraw_checks_inputs(self):
        c = self.client(self.routes({}, signed=True))  # any request fails the test
        for cid in ["", "x" * 65]:
            with self.assertRaises(ValueError):
                c.withdraw(asset="a", network="n", to_address="t", amount=1, expected_fee=0, client_withdraw_id=cid)
        for args in [("", "TRON"), ("USDT", "")]:
            with self.assertRaises(ValueError):
                c.deposit_address(*args)

    def test_withdraw_errors(self):
        for body, code, dup, details in [
            ('{"error_code":5006,"message":"client_withdraw_id already used"}', satsio.CODE_DUPLICATE_WITHDRAW_ID, True, None),
            ('{"error_code":6103,"message":"Withdrawal fee changed, please re-estimate","details":{"expected_fee":"1","current_fee":"1.2"}}',
             satsio.CODE_WITHDRAW_FEE_CHANGED, False, {"expected_fee": "1", "current_fee": "1.2"}),
        ]:
            c = self.client(lambda r, b=body: (409, b, None))
            with self.assertRaises(satsio.APIError) as cm:
                c.withdraw(asset="a", network="n", to_address="t", amount=1, expected_fee=0, client_withdraw_id="x")
            e = cm.exception
            self.assertEqual((e.code, satsio.is_duplicate_withdraw(e), e.details), (code, dup, details))


def sse(text: str):
    """A stream body that writes text and ends."""
    return lambda w: w.write(text.encode())


def order_json(order_id: int, status: str, filled: str) -> str:
    return (f'{{"order_id":{order_id},"symbol":"BTC_USDT","side":"BUY","type":"LIMIT","status":"{status}","price":"100",'
            f'"amount":"1","filled_amount":"{filled}","quote_amount":"100","filled_quote_amount":"{filled}",'
            '"post_only":false,"created_at":"2026-11-16T10:00:00Z"}')


class StreamTest(Base):
    # Messages follow section 6 of the /ext format: a snapshot, then updates.
    def test_stream_orders(self):
        def h(r: Req):
            self.assertTrue(r.verified())
            self.assertEqual(r.uri, P + "/stream/orders?symbol=BTC_USDT")
            return 200, sse(
                ": connected\n\n"
                f'event: snapshot\ndata: {{"data":[{order_json(7, "NEW", "0")},{order_json(8, "NEW", "0")}]}}\n\n'
                ": keepalive\n\n"
                "event: something_new\ndata: {}\n\n"  # unknown events are skipped
                f'event: update\ndata: {order_json(7, "FILLED", "1")}\n\n'
                f'event: update\ndata: {order_json(8, "FILLED", "1")}\n'  # cut off before its blank line: not an event
            ), {"Content-Type": "text/event-stream"}

        with self.client(h).stream_orders("BTC_USDT") as s:
            snap, update = s  # ends without an error when the server ends the stream
        self.assertEqual((snap.is_snapshot, [o.order_id for o in snap.items]), (True, [7, 8]))
        self.assertEqual((update.is_snapshot, len(update.items)), (False, 1))
        o = update.items[0]
        self.assertEqual((o.order_id, o.status, o.filled_quote_amount), (7, satsio.STATUS_FILLED, 1))
        self.assertEqual(o.created_at, datetime(2026, 11, 16, 10, tzinfo=timezone.utc))

    def test_stream_orders_every_market(self):
        def h(r: Req):
            self.assertTrue(r.verified())
            self.assertEqual(r.uri, P + "/stream/orders")
            return 200, sse('event: snapshot\ndata: {"data":[]}\n\n'), None

        with self.client(h).stream_orders() as s:
            self.assertEqual(list(s), [satsio.StreamEvent(True, [])])

    def test_stream_bad_snapshot(self):
        # Must not read as an empty snapshot, which means "drop everything".
        for data in ("{}", '{"data":null}', "[]", "{"):
            c = self.client(lambda r, d=data: (200, sse(f"event: snapshot\ndata: {d}\n\n"), None))
            with self.subTest(data=data), c.stream_orders() as s, self.assertRaisesRegex(satsio.SatsioError, "bad stream"):
                next(s)

    def test_stream_balances_and_close(self):
        def body(w):
            w.write(b": connected\n\n"
                    b'event: snapshot\ndata: {"data":[{"asset":"USDT","spot_wallet":{"available":"100","frozen":"0","total":"100"}}]}\n\n'
                    b'event: update\ndata: {"asset":"USDT","spot_wallet":{"available":"90","frozen":"10","total":"100"}}\n\n')
            w.flush()
            self.fake.done.wait(5)  # stay open like a real stream

        s = self.client(lambda r: (200, body, None)).stream_balances()
        self.assertEqual(next(s), satsio.StreamEvent(True, [satsio.SpotBalance("USDT", satsio.SpotWallet(Decimal(100), Decimal(0), Decimal(100)))]))
        ev = next(s)
        self.assertEqual((ev.is_snapshot, ev.items[0].asset, ev.items[0].spot.frozen), (False, "USDT", 10))
        # close() from another thread stops a blocked read, without an error.
        threading.Timer(0.05, s.close).start()
        t0 = time.monotonic()
        self.assertEqual(list(s), [])
        self.assertLess(time.monotonic() - t0, 2)

    def test_stream_read_timeout(self):
        def body(w):
            w.write(b": connected\n\n")
            w.flush()
            self.fake.done.wait(5)

        s = self.client(lambda r: (200, body, None)).stream_balances(timeout=0.1)
        with s, self.assertRaisesRegex(satsio.SatsioError, "stream"):
            next(s)

    def test_stream_open_errors(self):
        c = self.client(lambda r: (400, '{"error_code":1505,"message":"unknown market"}', None))
        with self.assertRaises(satsio.APIError) as cm:
            c.stream_orders("NOPE_USDT")
        self.assertEqual(cm.exception.code, satsio.CODE_INVALID_REQUEST)

    # Every depth message is a snapshot: the body of GET /depth.
    def test_stream_depth(self):
        def h(r: Req):
            self.assertEqual(r.uri, P + "/stream/depth?limit=5&symbol=BTC_USDT")
            self.assertIsNone(r.headers.get("X-SIGNATURE"), "public stream was signed")
            return 200, sse(
                ": connected\n\n"
                'event: snapshot\ndata: {"symbol":"BTC_USDT","sequence":5,"asks":[{"price":"101","amount":"1"}],"bids":[{"price":"99","amount":"2"}]}\n\n'
                ": keepalive\n\n"
                'event: snapshot\ndata: {"symbol":"BTC_USDT","sequence":6,"asks":[],"bids":[{"price":"99.5","amount":"0.5"},{"price":"99","amount":"2"}]}\n\n'
            ), None

        with self.client(h).stream_depth("BTC_USDT", 5) as s:
            books = list(s)
        self.assertEqual([b.sequence for b in books], [5, 6])
        self.assertEqual((books[0].symbol, books[0].asks[0].price), ("BTC_USDT", 101))
        self.assertEqual((books[1].asks, books[1].bids[0].price), ([], Decimal("99.5")))

    def test_stream_depth_needs_no_key(self):
        fake = Fake(lambda r: (200, sse('event: snapshot\ndata: {"symbol":"X_Y","asks":[],"bids":[]}\n\n'), None))
        self.addCleanup(fake.close)
        c = satsio.Client(fake.url)  # no key
        with c.stream_depth("X_Y") as s:
            self.assertEqual(next(s).symbol, "X_Y")
        with self.assertRaises(ValueError):
            c.stream_depth("")

    def test_stream_html_reply(self):
        c = self.client(lambda r: (200, "<html>Sign in</html>", {"Content-Type": "text/html; charset=utf-8"}))
        with self.assertRaisesRegex(satsio.SatsioError, "got an HTML page"):
            c.stream_depth("BTC_USDT")


if __name__ == "__main__":
    unittest.main()
