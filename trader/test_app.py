import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import httpx

os.environ.setdefault("KIS_APP_KEY", "test")
os.environ.setdefault("KIS_APP_SECRET", "test")
os.environ.setdefault("KIS_ACCOUNT_NO", "12345678")
os.environ.setdefault("REAL_TRADE_CONFIRM", "")
os.environ.setdefault("DB_PATH", os.path.join(tempfile.gettempdir(), "kis_autotrader_test.db"))

from app import KISClient, REST_URL, Database, Settings, Tick, condition_matches, ema, floor_30m, has_double_bottom, ichimoku_cloud, sma


class CoreTests(unittest.TestCase):
    def test_floor_30m(self):
        dt = datetime(2026, 7, 15, 10, 44, 12, tzinfo=ZoneInfo("Asia/Seoul"))
        self.assertEqual(floor_30m(dt).strftime("%H:%M:%S"), "10:30:00")

    def test_ema(self):
        values = [1.0, 2.0, 3.0]
        self.assertEqual(ema(values, 1), values)
        self.assertAlmostEqual(ema(values, 2)[-1], 2.5555555556)

    def test_sma_and_double_bottom(self):
        self.assertEqual(sma([1, 2, 3, 4], 3), [None, None, 2.0, 3.0])
        lows = [110, 105, 100, 104, 110, 106, 101, 105, 112]
        self.assertTrue(has_double_bottom(lows, 0.03))

    def test_ichimoku_cloud(self):
        rows = [{"high": i + 10, "low": i, "close": i + 5} for i in range(100)]
        cloud = ichimoku_cloud(rows)
        self.assertIsNotNone(cloud)
        self.assertLessEqual(cloud[0], cloud[1])

    def test_tick_upserts_candle(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "test.db"))
            db.add_tick(Tick("005930", datetime(2026, 7, 15, 9, 1, tzinfo=ZoneInfo("Asia/Seoul")), 70000, 2))
            db.add_tick(Tick("005930", datetime(2026, 7, 15, 9, 29, tzinfo=ZoneInfo("Asia/Seoul")), 70100, 3))
            rows = db.candles("005930", 10, completed_only=False)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["open"], 70000)
            self.assertEqual(rows[0]["close"], 70100)
            self.assertEqual(rows[0]["volume"], 5)

    def test_custom_condition_and_db(self):
        rows = [{"open": i, "high": i + 2, "low": i - 1, "close": i + 1, "volume": 100 + i} for i in range(1, 130)]
        condition = {"rules": [{"timeframe": "daily", "left": "close", "operator": "greater", "right_mode": "indicator", "right": "sma20", "value": 0}]}
        self.assertTrue(condition_matches(condition, rows, rows))
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "conditions.db"))
            condition_id = db.save_condition("종가 20일선 위", condition["rules"], True)
            saved = db.conditions()
            self.assertEqual(saved[0]["id"], condition_id)
            self.assertEqual(saved[0]["rules"][0]["left"], "close")
            self.assertTrue(db.delete_condition(condition_id))

    def test_state_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "state.db"))
            self.assertEqual(db.get_state("missing"), "")
            db.set_state("token", "cached")
            self.assertEqual(db.get_state("token"), "cached")
            db.set_state("token", "renewed")
            self.assertEqual(db.get_state("token"), "renewed")

    def test_watchlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "watchlist.db"))
            symbol = "999999"
            self.assertTrue(db.add_symbol(symbol, "테스트종목"))
            self.assertIn(symbol, db.symbols())
            self.assertEqual(db.symbol_name(symbol), "테스트종목")
            self.assertEqual(db.symbol_names()[symbol], "테스트종목")
            self.assertFalse(db.add_symbol(symbol))
            self.assertTrue(db.remove_symbol(symbol))

    def test_watchlist_name_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old-watchlist.db")
            with sqlite3.connect(path) as con:
                con.execute("CREATE TABLE watchlist (symbol TEXT PRIMARY KEY, created_at TEXT NOT NULL)")
                con.execute("INSERT INTO watchlist(symbol,created_at) VALUES('000660','2026-01-01T00:00:00+09:00')")
            db = Database(path)
            self.assertEqual(db.symbol_name("000660"), "")
            self.assertTrue(db.set_symbol_name("000660", "SK하이닉스"))
            self.assertEqual(db.symbol_names()["000660"], "SK하이닉스")

    def test_database_reopen_keeps_existing_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "persistent.db")
            first = Database(path)
            first.add_symbol("999998", "저장확인")
            first.add_tick(Tick("999998", datetime(2026, 7, 15, 9, 1, tzinfo=ZoneInfo("Asia/Seoul")), 12345, 7))
            reopened = Database(path)
            self.assertEqual(reopened.symbol_name("999998"), "저장확인")
            self.assertEqual(reopened.candles("999998", 1, completed_only=False)[0]["close"], 12345)
            self.assertEqual(reopened.candle_day_count("999998", "2026-07-15"), 1)
            self.assertEqual(reopened.daily_count("999998"), 0)


class KISClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_symbol_name_and_rate_limit_retry(self):
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(200, json={"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."})
            self.assertEqual(request.url.params["PRDT_TYPE_CD"], "300")
            return httpx.Response(200, json={"rt_cd": "0", "output": {"pdno": "000660", "prdt_abrv_name": "SK하이닉스"}})

        client = KISClient(Settings(app_key="key", app_secret="secret", account_no="12345678", kis_rest_interval=0.05))
        await client.http.aclose()
        client.http = httpx.AsyncClient(base_url=REST_URL, transport=httpx.MockTransport(handler))
        client.token = "cached"
        client.token_expiry = datetime.now(ZoneInfo("Asia/Seoul")).replace(year=2099)
        try:
            with patch("app.asyncio.sleep", new=AsyncMock()):
                self.assertEqual(await client.validate_symbol("000660"), "SK하이닉스")
            self.assertEqual(calls, 2)
        finally:
            await client.close()

    async def test_existing_chart_data_skips_all_history_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Database(os.path.join(tmp, "existing.db"))
            symbol = "999997"
            now = datetime.now(ZoneInfo("Asia/Seoul"))
            with existing.connect() as con:
                con.executemany(
                    "INSERT INTO candles(symbol,start,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)",
                    [(symbol, (now - timedelta(minutes=30 * (201 - i))).isoformat(), 100, 110, 90, 105, 10) for i in range(200)],
                )
                con.execute(
                    "INSERT INTO candles(symbol,start,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)",
                    (symbol, now.replace(minute=0, second=0, microsecond=0).isoformat(), 100, 110, 90, 105, 10),
                )
                con.executemany(
                    "INSERT INTO daily_candles(symbol,date,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)",
                    [(symbol, (now.date() - timedelta(days=i)).strftime("%Y%m%d"), 100, 110, 90, 105, 10) for i in range(200)],
                )
            client = KISClient(Settings(app_key="key", app_secret="secret", account_no="12345678"))
            client.request = AsyncMock()
            try:
                with patch("app.db", existing):
                    await client.seed_daily(symbol)
                    await client.seed_historical_30m(symbol)
                    await client.seed_today_minutes(symbol)
                client.request.assert_not_awaited()
            finally:
                await client.close()


if __name__ == "__main__":
    unittest.main()
