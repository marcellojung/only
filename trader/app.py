"""KIS 국내주식 30분봉·일봉 전략 자동매매 서버.

공식 KIS Open API의 REST 주문/잔고 API와 H0STCNT0 웹소켓 체결가를 사용한다.
실전 주문은 AUTO_TRADE_ENABLED와 REAL_TRADE_CONFIRM 두 안전장치가 모두 필요하다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import uvicorn
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

KST = ZoneInfo("Asia/Seoul")
REST_URL = "https://openapi.koreainvestment.com:9443"
WS_URL = "ws://ops.koreainvestment.com:21000"
REAL_CONFIRM = "I_UNDERSTAND_REAL_MONEY"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """PyInstaller onefile 내부 정적 파일 또는 소스 폴더 위치."""
    return Path(getattr(sys, "_MEIPASS", app_dir()))


load_dotenv(app_dir() / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_key: str = os.getenv("KIS_APP_KEY", "").strip()
    app_secret: str = os.getenv("KIS_APP_SECRET", "").strip()
    account_no: str = os.getenv("KIS_ACCOUNT_NO", "").strip()
    account_product: str = os.getenv("KIS_ACCOUNT_PRODUCT", "01").strip()
    symbols: tuple[str, ...] = tuple(x.strip() for x in os.getenv("SYMBOLS", "005930").split(",") if x.strip())
    double_bottom_tolerance: float = float(os.getenv("DOUBLE_BOTTOM_TOLERANCE", "0.03"))
    daily_support_tolerance: float = float(os.getenv("DAILY_120_SUPPORT_TOLERANCE", "0.03"))
    min_pullback: float = float(os.getenv("MIN_PULLBACK_FROM_PEAK", "0.10"))
    max_order_krw: int = int(os.getenv("MAX_ORDER_KRW", "100000"))
    max_daily_orders: int = int(os.getenv("MAX_DAILY_ORDERS", "3"))
    auto_trade: bool = env_bool("AUTO_TRADE_ENABLED")
    real_confirm: str = os.getenv("REAL_TRADE_CONFIRM", "").strip()
    control_key: str = os.getenv("CONTROL_KEY", "change-this-key").strip()
    db_path: str = os.getenv("DB_PATH", "autotrading.db").strip()
    kis_rest_interval: float = float(os.getenv("KIS_REST_INTERVAL", "0.20"))
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    broker_connection: bool = env_bool("BROKER_CONNECTION_ENABLED", True)

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.app_key or not self.app_secret:
            errors.append("KIS_APP_KEY/KIS_APP_SECRET 미설정")
        if len(self.account_no) != 8 or not self.account_no.isdigit():
            errors.append("KIS_ACCOUNT_NO는 8자리 숫자여야 함")
        if not self.symbols or any(len(x) != 6 or not x.isdigit() for x in self.symbols):
            errors.append("SYMBOLS는 쉼표로 구분한 6자리 종목코드여야 함")
        if any(not 0 < value < 0.25 for value in (self.double_bottom_tolerance, self.daily_support_tolerance, self.min_pullback)):
            errors.append("전략 허용값은 0보다 크고 0.25보다 작아야 함")
        if self.max_order_krw <= 0 or self.max_daily_orders <= 0:
            errors.append("주문 한도는 0보다 커야 함")
        if not 0.05 <= self.kis_rest_interval <= 5:
            errors.append("KIS_REST_INTERVAL은 0.05~5초 사이여야 함")
        return errors

    @property
    def db_file(self) -> Path:
        p = Path(self.db_path)
        return p if p.is_absolute() else app_dir() / p

    @property
    def live_armed(self) -> bool:
        return self.auto_trade and self.real_confirm == REAL_CONFIRM


settings = Settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("kis-autotrader")


@dataclass(frozen=True)
class Tick:
    symbol: str
    at: datetime
    price: int
    volume: int


def floor_30m(value: datetime) -> datetime:
    return value.replace(minute=(value.minute // 30) * 30, second=0, microsecond=0)


def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2 / (period + 1)
    result = [values[0]]
    for value in values[1:]:
        result.append(alpha * value + (1 - alpha) * result[-1])
    return result


def sma(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    running = 0.0
    for i, value in enumerate(values):
        running += value
        if i >= period:
            running -= values[i - period]
        if i >= period - 1:
            result[i] = running / period
    return result


def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(len(values) - period, len(values))]
    gain = sum(max(x, 0) for x in changes) / period
    loss = sum(max(-x, 0) for x in changes) / period
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


def ichimoku_cloud(rows: list[dict[str, Any]], index: int = -1) -> tuple[float, float] | None:
    """해당 일자의 26일 선행된 일목 구름 하단/상단을 반환한다."""
    i = index if index >= 0 else len(rows) + index
    base = i - 26
    if base < 51:
        return None

    def midpoint(period: int) -> float:
        window = rows[base - period + 1:base + 1]
        return (max(float(x["high"]) for x in window) + min(float(x["low"]) for x in window)) / 2

    span_a = (midpoint(9) + midpoint(26)) / 2
    span_b = midpoint(52)
    return min(span_a, span_b), max(span_a, span_b)


def has_double_bottom(lows: list[float], tolerance: float) -> bool:
    """최근 24개 봉에서 3~18봉 떨어진 유사한 두 스윙 저점을 찾는다."""
    if len(lows) < 9:
        return False
    offset = max(0, len(lows) - 24)
    pivots = [i for i in range(max(1, offset), len(lows) - 1) if lows[i] <= lows[i - 1] and lows[i] <= lows[i + 1]]
    for left in pivots:
        for right in pivots:
            if 3 <= right - left <= 18:
                similar = abs(lows[right] - lows[left]) / max(lows[left], 1) <= tolerance
                neckline = max(lows[left:right + 1])
                if similar and neckline >= max(lows[left], lows[right]) * 1.02:
                    return True
    return False


INDICATORS = {"close", "open", "high", "low", "volume", "sma20", "sma120", "volume_avg20", "rsi14", "ichimoku_lower", "ichimoku_upper"}
OPERATORS = {"greater", "less", "cross_above", "cross_below"}
TIMEFRAMES = {"30m", "daily"}


def indicator_series(rows: list[dict[str, Any]], name: str) -> list[float | None]:
    if name in {"close", "open", "high", "low", "volume"}:
        return [float(x[name]) for x in rows]
    closes = [float(x["close"]) for x in rows]
    if name == "sma20":
        return sma(closes, 20)
    if name == "sma120":
        return sma(closes, 120)
    if name == "volume_avg20":
        return sma([float(x["volume"]) for x in rows], 20)
    if name == "rsi14":
        return [rsi(closes[:i + 1]) for i in range(len(closes))]
    if name in {"ichimoku_lower", "ichimoku_upper"}:
        result: list[float | None] = []
        for i in range(len(rows)):
            cloud = ichimoku_cloud(rows, i)
            result.append(None if cloud is None else cloud[0 if name == "ichimoku_lower" else 1])
        return result
    raise ValueError(name)


def condition_matches(condition: dict[str, Any], bars: list[dict[str, Any]], daily: list[dict[str, Any]]) -> bool:
    for rule in condition["rules"]:
        rows = bars if rule["timeframe"] == "30m" else daily
        if len(rows) < 2:
            return False
        left = indicator_series(rows, rule["left"])
        if rule["right_mode"] == "indicator":
            right = indicator_series(rows, rule["right"])
        else:
            right = [float(rule["value"])] * len(rows)
        if any(x is None for x in (left[-2], left[-1], right[-2], right[-1])):
            return False
        lp, lc, rp, rc = float(left[-2]), float(left[-1]), float(right[-2]), float(right[-1])
        operator = rule["operator"]
        matched = (
            (operator == "greater" and lc > rc)
            or (operator == "less" and lc < rc)
            or (operator == "cross_above" and lp <= rp and lc > rc)
            or (operator == "cross_below" and lp >= rp and lc < rc)
        )
        if not matched:
            return False
    return True


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._init()

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        return con

    def _init(self) -> None:
        with self.connect() as con:
            con.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS candles (
                    symbol TEXT NOT NULL, start TEXT NOT NULL,
                    open INTEGER NOT NULL, high INTEGER NOT NULL,
                    low INTEGER NOT NULL, close INTEGER NOT NULL,
                    volume INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(symbol, start)
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL, symbol TEXT NOT NULL,
                    candle_start TEXT NOT NULL, side TEXT NOT NULL,
                    qty INTEGER NOT NULL, price INTEGER NOT NULL,
                    status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
                    broker_order_no TEXT NOT NULL DEFAULT '',
                    strategy TEXT NOT NULL DEFAULT '', target_price INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(symbol, candle_start, side)
                );
                CREATE TABLE IF NOT EXISTS daily_candles (
                    symbol TEXT NOT NULL, date TEXT NOT NULL,
                    open INTEGER NOT NULL, high INTEGER NOT NULL, low INTEGER NOT NULL,
                    close INTEGER NOT NULL, volume INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(symbol, date)
                );
                CREATE TABLE IF NOT EXISTS strategies (
                    code TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL,
                    description TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conditions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                    rules_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watchlist (
                    symbol TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS state (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                """
            )
            con.execute("INSERT OR IGNORE INTO state(key,value) VALUES('paused','0')")
            columns = {x["name"] for x in con.execute("PRAGMA table_info(orders)").fetchall()}
            if "strategy" not in columns:
                con.execute("ALTER TABLE orders ADD COLUMN strategy TEXT NOT NULL DEFAULT ''")
            if "target_price" not in columns:
                con.execute("ALTER TABLE orders ADD COLUMN target_price INTEGER NOT NULL DEFAULT 0")
            watchlist_columns = {x["name"] for x in con.execute("PRAGMA table_info(watchlist)").fetchall()}
            if "name" not in watchlist_columns:
                con.execute("ALTER TABLE watchlist ADD COLUMN name TEXT NOT NULL DEFAULT ''")
            strategy_rows = [
                ("double_bottom_ma", "30분봉 쌍바닥·이평 출발", 1, "쌍바닥 후 20이평 상향 돌파 또는 20·120이평 동시 돌파"),
                ("daily_120_support", "일봉 120이평 지지", 1, "첫 상승 뒤 조정에서 일봉 120이평을 지지"),
                ("ichimoku_entry", "일봉 일목구름 진입", 1, "구름 아래에서 일목균형표 구름 안으로 진입"),
                ("volume_breakout", "추세·거래량 돌파", 0, "20일 신고가와 평균 대비 1.5배 거래량, 정배열, RSI 확인"),
            ]
            con.executemany("INSERT OR IGNORE INTO strategies(code,name,enabled,description) VALUES(?,?,?,?)", strategy_rows)
            con.executemany(
                "INSERT OR IGNORE INTO watchlist(symbol,created_at) VALUES(?,?)",
                [(symbol, datetime.now(KST).isoformat()) for symbol in settings.symbols],
            )

    def add_tick(self, tick: Tick) -> str:
        start = floor_30m(tick.at).isoformat()
        with self.lock, self.connect() as con:
            con.execute(
                """INSERT INTO candles(symbol,start,open,high,low,close,volume)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(symbol,start) DO UPDATE SET
                     high=max(high,excluded.high), low=min(low,excluded.low),
                     close=excluded.close, volume=volume+excluded.volume""",
                (tick.symbol, start, tick.price, tick.price, tick.price, tick.price, tick.volume),
            )
        return start

    def add_minute_bar(self, symbol: str, at: datetime, o: int, h: int, low: int, c: int, volume: int) -> None:
        start = floor_30m(at).isoformat()
        with self.lock, self.connect() as con:
            row = con.execute("SELECT start FROM candles WHERE symbol=? AND start=?", (symbol, start)).fetchone()
            if row:
                con.execute(
                    "UPDATE candles SET high=max(high,?),low=min(low,?),close=?,volume=volume+? WHERE symbol=? AND start=?",
                    (h, low, c, volume, symbol, start),
                )
            else:
                con.execute(
                    "INSERT INTO candles(symbol,start,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)",
                    (symbol, start, o, h, low, c, volume),
                )

    def reset_today(self, symbol: str) -> None:
        """재시작 시 REST 초기 봉이 기존 당일 봉에 중복 합산되지 않게 한다."""
        today = datetime.now(KST).date().isoformat()
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM candles WHERE symbol=? AND substr(start,1,10)=?", (symbol, today))

    def replace_minute_bars(self, symbol: str, day: date, rows: list[tuple[datetime, int, int, int, int, int]]) -> None:
        """조회가 끝난 뒤 하루치만 한 트랜잭션으로 교체해 실패 시 기존 봉을 보존한다."""
        buckets: dict[str, list[int]] = {}
        for at, o, h, low, c, volume in sorted(rows, key=lambda x: x[0]):
            start = floor_30m(at).isoformat()
            if start not in buckets:
                buckets[start] = [o, h, low, c, volume]
            else:
                bar = buckets[start]
                bar[1], bar[2], bar[3], bar[4] = max(bar[1], h), min(bar[2], low), c, bar[4] + volume
        if not buckets:
            return
        values = [(symbol, start, *bar) for start, bar in buckets.items()]
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM candles WHERE symbol=? AND substr(start,1,10)=?", (symbol, day.isoformat()))
            con.executemany(
                "INSERT INTO candles(symbol,start,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)",
                values,
            )

    def candle_day_count(self, symbol: str, day: str) -> int:
        with self.connect() as con:
            row = con.execute("SELECT count(*) n FROM candles WHERE symbol=? AND substr(start,1,10)=?", (symbol, day)).fetchone()
        return int(row["n"])

    def has_candle_day(self, symbol: str, day: str) -> bool:
        with self.connect() as con:
            return con.execute("SELECT 1 FROM candles WHERE symbol=? AND substr(start,1,10)=? LIMIT 1", (symbol, day)).fetchone() is not None

    def upsert_daily(self, symbol: str, rows: list[dict[str, Any]]) -> None:
        values = []
        for row in rows:
            try:
                values.append((symbol, row["stck_bsop_date"], int(row["stck_oprc"]), int(row["stck_hgpr"]), int(row["stck_lwpr"]), int(row["stck_clpr"]), int(row.get("acml_vol", 0))))
            except (KeyError, ValueError, TypeError):
                continue
        with self.lock, self.connect() as con:
            con.executemany(
                """INSERT INTO daily_candles(symbol,date,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(symbol,date) DO UPDATE SET open=excluded.open,high=excluded.high,
                   low=excluded.low,close=excluded.close,volume=excluded.volume""",
                values,
            )

    def daily(self, symbol: str, limit: int = 220) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = [dict(x) for x in con.execute("SELECT * FROM daily_candles WHERE symbol=? ORDER BY date DESC LIMIT ?", (symbol, limit)).fetchall()]
        rows.reverse()
        return rows

    def daily_count(self, symbol: str) -> int:
        with self.connect() as con:
            row = con.execute("SELECT count(*) n FROM daily_candles WHERE symbol=?", (symbol,)).fetchone()
        return int(row["n"])

    def candles(self, symbol: str, limit: int, completed_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM candles WHERE symbol=?"
        args: list[Any] = [symbol]
        if completed_only:
            sql += " AND start<?"
            args.append(floor_30m(datetime.now(KST)).isoformat())
        sql += " ORDER BY start DESC LIMIT ?"
        args.append(limit)
        with self.connect() as con:
            rows = [dict(x) for x in con.execute(sql, args).fetchall()]
        rows.reverse()
        return rows

    def insert_order_intent(self, symbol: str, candle: str, side: str, qty: int, price: int, strategy: str, target: int = 0) -> int | None:
        try:
            with self.lock, self.connect() as con:
                cur = con.execute(
                    "INSERT INTO orders(created_at,symbol,candle_start,side,qty,price,status,strategy,target_price) VALUES(?,?,?,?,?,?,?,?,?)",
                    (datetime.now(KST).isoformat(), symbol, candle, side, qty, price, "PENDING", strategy, target),
                )
                return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return None

    def update_order(self, order_id: int, status: str, message: str, broker_no: str = "") -> None:
        with self.connect() as con:
            con.execute(
                "UPDATE orders SET status=?,message=?,broker_order_no=? WHERE id=?",
                (status, message[:500], broker_no, order_id),
            )

    def orders(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(x) for x in con.execute("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def active_target(self, symbol: str) -> int:
        with self.connect() as con:
            row = con.execute("SELECT target_price FROM orders WHERE symbol=? AND side='BUY' AND status='SENT' ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
        return int(row["target_price"]) if row else 0

    def strategies(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(x) for x in con.execute("SELECT code,name,enabled,description FROM strategies ORDER BY rowid").fetchall()]

    def strategy_enabled(self, code: str) -> bool:
        with self.connect() as con:
            row = con.execute("SELECT enabled FROM strategies WHERE code=?", (code,)).fetchone()
        return bool(row and row["enabled"])

    def set_strategy(self, code: str, enabled: bool) -> bool:
        with self.connect() as con:
            cur = con.execute("UPDATE strategies SET enabled=? WHERE code=?", (int(enabled), code))
        return cur.rowcount > 0

    def conditions(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT id,name,enabled,rules_json,created_at,updated_at FROM conditions"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY id DESC"
        with self.connect() as con:
            rows = [dict(x) for x in con.execute(sql).fetchall()]
        for row in rows:
            row["rules"] = json.loads(row.pop("rules_json"))
        return rows

    def save_condition(self, name: str, rules: list[dict[str, Any]], enabled: bool, condition_id: int | None = None) -> int:
        now = datetime.now(KST).isoformat()
        payload = json.dumps(rules, ensure_ascii=False, separators=(",", ":"))
        with self.lock, self.connect() as con:
            if condition_id is None:
                cur = con.execute(
                    "INSERT INTO conditions(name,enabled,rules_json,created_at,updated_at) VALUES(?,?,?,?,?)",
                    (name, int(enabled), payload, now, now),
                )
                return int(cur.lastrowid)
            cur = con.execute(
                "UPDATE conditions SET name=?,enabled=?,rules_json=?,updated_at=? WHERE id=?",
                (name, int(enabled), payload, now, condition_id),
            )
            if cur.rowcount == 0:
                raise KeyError(condition_id)
            return condition_id

    def set_condition(self, condition_id: int, enabled: bool) -> bool:
        with self.connect() as con:
            cur = con.execute("UPDATE conditions SET enabled=?,updated_at=? WHERE id=?", (int(enabled), datetime.now(KST).isoformat(), condition_id))
        return cur.rowcount > 0

    def delete_condition(self, condition_id: int) -> bool:
        with self.connect() as con:
            cur = con.execute("DELETE FROM conditions WHERE id=?", (condition_id,))
        return cur.rowcount > 0

    def symbols(self) -> tuple[str, ...]:
        with self.connect() as con:
            return tuple(x["symbol"] for x in con.execute("SELECT symbol FROM watchlist ORDER BY created_at,symbol").fetchall())

    def symbol_names(self) -> dict[str, str]:
        with self.connect() as con:
            return {x["symbol"]: x["name"] for x in con.execute("SELECT symbol,name FROM watchlist").fetchall()}

    def symbol_name(self, symbol: str) -> str:
        with self.connect() as con:
            row = con.execute("SELECT name FROM watchlist WHERE symbol=?", (symbol,)).fetchone()
        return row["name"] if row else ""

    def set_symbol_name(self, symbol: str, name: str) -> bool:
        with self.connect() as con:
            cur = con.execute("UPDATE watchlist SET name=? WHERE symbol=?", (name.strip(), symbol))
        return cur.rowcount > 0

    def add_symbol(self, symbol: str, name: str = "") -> bool:
        with self.connect() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO watchlist(symbol,name,created_at) VALUES(?,?,?)",
                (symbol, name.strip(), datetime.now(KST).isoformat()),
            )
        return cur.rowcount > 0

    def remove_symbol(self, symbol: str) -> bool:
        with self.connect() as con:
            cur = con.execute("DELETE FROM watchlist WHERE symbol=?", (symbol,))
        return cur.rowcount > 0

    def daily_order_count(self) -> int:
        today = datetime.now(KST).date().isoformat()
        with self.connect() as con:
            row = con.execute(
                "SELECT count(*) n FROM orders WHERE substr(created_at,1,10)=? AND status IN ('PENDING','SENT')",
                (today,),
            ).fetchone()
        return int(row["n"])

    def paused(self) -> bool:
        with self.connect() as con:
            return con.execute("SELECT value FROM state WHERE key='paused'").fetchone()["value"] == "1"

    def set_paused(self, paused: bool) -> None:
        with self.connect() as con:
            con.execute("UPDATE state SET value=? WHERE key='paused'", ("1" if paused else "0",))

    def get_state(self, key: str, default: str = "") -> str:
        with self.connect() as con:
            row = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        with self.connect() as con:
            con.execute(
                "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )


db = Database(settings.db_file)
log.info("SQLite DB 영구 저장 경로: %s", settings.db_file)


class KISClient:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.http = httpx.AsyncClient(base_url=REST_URL, timeout=15)
        self.token = ""
        self.token_expiry = datetime.min.replace(tzinfo=KST)
        self.token_lock = asyncio.Lock()
        self.request_lock = asyncio.Lock()
        self.next_request_at = 0.0

    async def close(self) -> None:
        await self.http.aclose()

    async def access_token(self) -> str:
        if self.token and datetime.now(KST) < self.token_expiry - timedelta(minutes=5):
            return self.token
        async with self.token_lock:
            if self.token and datetime.now(KST) < self.token_expiry - timedelta(minutes=5):
                return self.token
            fingerprint = hashlib.sha256(self.cfg.app_key.encode()).hexdigest()[:16]
            try:
                cached = json.loads(db.get_state("kis_access_token", "{}"))
                cached_expiry = datetime.fromisoformat(cached.get("expires_at", ""))
                if cached.get("app_fingerprint") == fingerprint and datetime.now(KST) < cached_expiry - timedelta(minutes=5):
                    self.token, self.token_expiry = cached["token"], cached_expiry
                    log.info("저장된 KIS 접근토큰 재사용 (만료 %s)", cached_expiry.isoformat())
                    return self.token
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                pass

            res = await self.http.post(
                "/oauth2/tokenP",
                json={"grant_type": "client_credentials", "appkey": self.cfg.app_key, "appsecret": self.cfg.app_secret},
                headers={"content-type": "application/json; charset=utf-8"},
            )
            if res.is_error:
                try:
                    error = res.json()
                    code = error.get("error_code") or error.get("msg_cd") or error.get("error") or ""
                    message = error.get("error_description") or error.get("msg1") or res.text
                except ValueError:
                    code, message = "", res.text
                hint = "실전 앱키/앱시크릿 일치 여부를 확인하세요. 반복 실행했다면 모든 앱을 종료하고 1분 뒤 다시 실행하세요."
                raise RuntimeError(f"KIS 접근토큰 발급 실패 HTTP {res.status_code} {code}: {message}. {hint}")
            data = res.json()
            self.token = data["access_token"]
            expired_text = data.get("access_token_token_expired", "")
            try:
                self.token_expiry = datetime.strptime(expired_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
            except (ValueError, TypeError):
                self.token_expiry = datetime.now(KST) + timedelta(seconds=int(data.get("expires_in", 86400)))
            db.set_state("kis_access_token", json.dumps({
                "app_fingerprint": fingerprint, "token": self.token, "expires_at": self.token_expiry.isoformat(),
            }, separators=(",", ":")))
            log.info("새 KIS 접근토큰 발급 완료 (만료 %s)", self.token_expiry.isoformat())
            return self.token

    async def headers(self, tr_id: str) -> dict[str, str]:
        return {
            "authorization": f"Bearer {await self.access_token()}",
            "appkey": self.cfg.app_key,
            "appsecret": self.cfg.app_secret,
            "tr_id": tr_id,
            "custtype": "P",
            "content-type": "application/json; charset=utf-8",
        }

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """모든 KIS REST 조회를 간격 제한하고 EGW00201은 지수 백오프로 재시도한다."""
        for attempt in range(4):
            async with self.request_lock:
                loop = asyncio.get_running_loop()
                delay = self.next_request_at - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                response = await self.http.request(method, path, **kwargs)
                self.next_request_at = loop.time() + self.cfg.kis_rest_interval
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            message_code = str(payload.get("msg_cd") or payload.get("error_code") or "")
            message = str(payload.get("msg1") or payload.get("error_description") or response.text)
            rate_limited = response.status_code == 429 or message_code == "EGW00201" or "초당 거래건수" in message
            if not rate_limited or attempt == 3:
                return response
            wait_seconds = 1.0 * (2 ** attempt)
            log.warning("KIS 요청 한도 초과: %.1f초 후 재시도 (%s/3)", wait_seconds, attempt + 1)
            await asyncio.sleep(wait_seconds)
        return response

    async def approval_key(self) -> str:
        res = await self.request(
            "POST", "/oauth2/Approval",
            json={"grant_type": "client_credentials", "appkey": self.cfg.app_key, "secretkey": self.cfg.app_secret},
        )
        if res.is_error:
            try:
                data = res.json()
                message = data.get("error_description") or data.get("msg1") or res.text
            except ValueError:
                message = res.text
            raise RuntimeError(f"KIS 웹소켓 접속키 발급 실패 HTTP {res.status_code}: {message}")
        return res.json()["approval_key"]

    async def validate_symbol(self, symbol: str) -> str:
        res = await self.request(
            "GET", "/uapi/domestic-stock/v1/quotations/search-stock-info",
            params={"PRDT_TYPE_CD": "300", "PDNO": symbol},
            headers=await self.headers("CTPF1002R"),
        )
        data = res.json()
        if res.is_error or data.get("rt_cd") != "0":
            raise RuntimeError(data.get("msg1", res.text))
        output = data.get("output", {})
        if isinstance(output, list):
            output = output[0] if output else {}
        name = str(output.get("prdt_abrv_name") or output.get("prdt_name") or "").strip()
        if not output or not name:
            raise RuntimeError("조회할 수 없는 국내주식 종목코드입니다")
        return name

    async def balance(self) -> list[dict[str, Any]]:
        params = {
            "CANO": self.cfg.account_no, "ACNT_PRDT_CD": self.cfg.account_product,
            "AFHR_FLPR_YN": "N", "OFL_YN": "", "INQR_DVSN": "02", "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N", "FNCG_AMT_AUTO_RDPT_YN": "N", "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "", "CTX_AREA_NK100": "",
        }
        res = await self.request(
            "GET", "/uapi/domestic-stock/v1/trading/inquire-balance",
            params=params, headers=await self.headers("TTTC8434R"),
        )
        data = res.json()
        if res.is_error or data.get("rt_cd") != "0":
            raise RuntimeError(data.get("msg1", res.text))
        return data.get("output1", [])

    async def position_qty(self, symbol: str) -> int:
        for item in await self.balance():
            if item.get("pdno") == symbol:
                return int(item.get("hldg_qty", 0))
        return 0

    async def order(self, side: str, symbol: str, qty: int, price: int) -> tuple[str, str]:
        tr_id = "TTTC0012U" if side == "BUY" else "TTTC0011U"
        body = {
            "CANO": self.cfg.account_no, "ACNT_PRDT_CD": self.cfg.account_product,
            "PDNO": symbol, "ORD_DVSN": "00", "ORD_QTY": str(qty),
            "ORD_UNPR": str(price), "EXCG_ID_DVSN_CD": "KRX",
            "SLL_TYPE": "01" if side == "SELL" else "", "CNDT_PRIC": "",
        }
        res = await self.request(
            "POST", "/uapi/domestic-stock/v1/trading/order-cash",
            json=body, headers=await self.headers(tr_id),
        )
        data = res.json()
        if res.is_error or data.get("rt_cd") != "0":
            raise RuntimeError(data.get("msg1", res.text))
        output = data.get("output", {})
        return str(output.get("ODNO", "")), data.get("msg1", "주문 접수")

    async def seed_today_minutes(self, symbol: str) -> None:
        """당일 1분봉을 역방향 조회해 30분봉 DB를 준비한다."""
        today = datetime.now(KST).date()
        if db.candle_day_count(symbol, today.isoformat()) > 0:
            log.info("%s 당일 30분봉 DB 존재: REST 재조회 생략", symbol)
            return
        cursor = datetime.now(KST).strftime("%H%M%S")
        seen: set[str] = set()
        minute_bars: list[tuple[datetime, int, int, int, int, int]] = []
        for _ in range(14):  # 30개 x 14회면 정규장 전체를 포함
            params = {
                "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol,
                "FID_INPUT_HOUR_1": cursor, "FID_PW_DATA_INCU_YN": "Y", "FID_ETC_CLS_CODE": "",
            }
            res = await self.request(
                "GET", "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice",
                params=params, headers=await self.headers("FHKST03010200"),
            )
            data = res.json()
            if res.is_error or data.get("rt_cd") != "0":
                raise RuntimeError(data.get("msg1", res.text))
            rows = data.get("output2", [])
            if not rows:
                break
            oldest = "235959"
            for row in reversed(rows):  # 오래된 분부터 반영해 open/close 순서 보존
                hm = row.get("stck_cntg_hour", "")
                if len(hm) != 6 or hm in seen:
                    continue
                seen.add(hm)
                at = datetime.combine(today, time(int(hm[:2]), int(hm[2:4]), int(hm[4:])), KST)
                minute_bars.append((
                    at, int(row["stck_oprc"]), int(row["stck_hgpr"]),
                    int(row["stck_lwpr"]), int(row["stck_prpr"]), int(row.get("cntg_vol", 0)),
                ))
                oldest = min(oldest, hm)
            if oldest <= "090000":
                break
            earlier = datetime.strptime(oldest, "%H%M%S") - timedelta(minutes=1)
            cursor = earlier.strftime("%H%M%S")
        db.replace_minute_bars(symbol, today, minute_bars)

    async def seed_historical_30m(self, symbol: str) -> None:
        """30분봉 120이평 계산에 필요한 과거 일별 분봉을 채운다."""
        if len(db.candles(symbol, 200)) >= 200:
            log.info("%s 과거 30분봉 200개 이상: REST 재조회 생략", symbol)
            return
        for days_back in range(1, 36):
            day = datetime.now(KST).date() - timedelta(days=days_back)
            day_text = day.strftime("%Y%m%d")
            if day.weekday() >= 5 or db.candle_day_count(symbol, day.isoformat()) >= 12:
                continue
            seen: set[str] = set()
            minute_bars: list[tuple[datetime, int, int, int, int, int]] = []
            cursor = "153000"
            for _ in range(4):
                params = {
                    "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol,
                    "FID_INPUT_HOUR_1": cursor, "FID_INPUT_DATE_1": day_text,
                    "FID_PW_DATA_INCU_YN": "N", "FID_FAKE_TICK_INCU_YN": "",
                }
                res = await self.request(
                    "GET", "/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice",
                    params=params, headers=await self.headers("FHKST03010230"),
                )
                data = res.json()
                if res.is_error or data.get("rt_cd") != "0":
                    raise RuntimeError(data.get("msg1", res.text))
                rows = [x for x in data.get("output2", []) if x.get("stck_bsop_date") == day_text]
                if not rows:
                    break
                oldest = "235959"
                for row in reversed(rows):
                    hm = row.get("stck_cntg_hour", "")
                    if len(hm) != 6 or hm in seen:
                        continue
                    seen.add(hm)
                    at = datetime.combine(day, time(int(hm[:2]), int(hm[2:4]), int(hm[4:])), KST)
                    minute_bars.append((at, int(row["stck_oprc"]), int(row["stck_hgpr"]), int(row["stck_lwpr"]), int(row["stck_prpr"]), int(row.get("cntg_vol", 0))))
                    oldest = min(oldest, hm)
                if oldest <= "090000":
                    break
                cursor = (datetime.strptime(oldest, "%H%M%S") - timedelta(minutes=1)).strftime("%H%M%S")
            db.replace_minute_bars(symbol, day, minute_bars)
            if len(db.candles(symbol, 200)) >= 200:
                break

    async def seed_daily(self, symbol: str) -> None:
        """일봉 220일을 수정주가 기준으로 저장한다."""
        if db.daily_count(symbol) >= 200:
            log.info("%s 일봉 200개 이상: REST 재조회 생략", symbol)
            return
        end = datetime.now(KST).date()
        ranges = (
            (end - timedelta(days=420), end - timedelta(days=281)),
            (end - timedelta(days=280), end - timedelta(days=141)),
            (end - timedelta(days=140), end),
        )
        for older, newer in ranges:
            params = {
                "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": older.strftime("%Y%m%d"), "FID_INPUT_DATE_2": newer.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0",
            }
            res = await self.request(
                "GET", "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
                params=params, headers=await self.headers("FHKST03010100"),
            )
            data = res.json()
            if res.is_error or data.get("rt_cd") != "0":
                raise RuntimeError(data.get("msg1", res.text))
            db.upsert_daily(symbol, data.get("output2", []))


kis = KISClient(settings)


class Trader:
    def __init__(self):
        self.ws_connected = False
        self.last_tick: dict[str, dict[str, Any]] = {}
        self.last_signals: dict[str, dict[str, Any]] = {}
        self.last_error = ""
        self.stop_event = asyncio.Event()
        self.active_ws = None

    async def seed(self) -> None:
        for symbol in db.symbols():
            await self.seed_symbol(symbol)

    async def seed_symbol(self, symbol: str) -> None:
        if db.symbol_name(symbol) in {"", symbol}:
            try:
                db.set_symbol_name(symbol, await kis.validate_symbol(symbol))
            except Exception as exc:
                self.last_error = f"종목명 {symbol}: {exc}"
                log.warning(self.last_error)
        try:
            await kis.seed_daily(symbol)
            await kis.seed_historical_30m(symbol)
            await kis.seed_today_minutes(symbol)
        except Exception as exc:
            self.last_error = f"초기 분봉 {symbol}: {exc}"
            log.warning(self.last_error)

    async def activate_symbol(self, symbol: str) -> None:
        await self.seed_symbol(symbol)
        if self.active_ws is not None:
            try:
                await self.active_ws.close()
            except Exception:
                pass

    async def on_tick(self, tick: Tick) -> None:
        previous = self.last_tick.get(tick.symbol)
        current_start = db.add_tick(tick)
        self.last_tick[tick.symbol] = {"at": tick.at.isoformat(), "price": tick.price, "volume": tick.volume}
        if previous and floor_30m(datetime.fromisoformat(previous["at"])).isoformat() != current_start:
            await self.evaluate(tick.symbol)

    def signal(self, symbol: str) -> dict[str, Any]:
        bars = db.candles(symbol, 140)
        daily = db.daily(symbol, 230)
        candidates: list[dict[str, Any]] = []

        if len(bars) >= 121:
            closes = [float(x["close"]) for x in bars]
            lows = [float(x["low"]) for x in bars]
            ma20, ma120 = sma(closes, 20), sma(closes, 120)
            cross20 = closes[-2] <= float(ma20[-2]) and closes[-1] > float(ma20[-1])
            cross_both = closes[-2] <= min(float(ma20[-2]), float(ma120[-2])) and closes[-1] > max(float(ma20[-1]), float(ma120[-1]))
            if db.strategy_enabled("double_bottom_ma") and ((has_double_bottom(lows, settings.double_bottom_tolerance) and cross20) or cross_both):
                candidates.append({"side": "BUY", "strategy": "double_bottom_ma", "target": 0, "reason": "쌍바닥+20이평 출발" if not cross_both else "20·120이평 동시 돌파"})

        if len(daily) >= 150:
            closes_d = [float(x["close"]) for x in daily]
            lows_d = [float(x["low"]) for x in daily]
            highs_d = [float(x["high"]) for x in daily]
            volumes = [float(x["volume"]) for x in daily]
            ma20d, ma120d = sma(closes_d, 20), sma(closes_d, 120)
            cloud, prev_cloud = ichimoku_cloud(daily), ichimoku_cloud(daily, -2)
            current120 = float(ma120d[-1])
            prior_clear = all(lows_d[i] > float(ma120d[i]) * (1 + settings.daily_support_tolerance) for i in range(-11, -1) if ma120d[i] is not None)
            peak = max(highs_d[-61:-1])
            pulled_back = (peak - closes_d[-1]) / peak >= settings.min_pullback
            touches120 = lows_d[-1] <= current120 * (1 + settings.daily_support_tolerance) and closes_d[-1] >= current120 * (1 - settings.daily_support_tolerance)
            rising120 = current120 > float(ma120d[-11])
            if db.strategy_enabled("daily_120_support") and prior_clear and pulled_back and touches120 and rising120:
                strong = closes_d[-1] > float(ma20d[-1]) and float(ma20d[-1]) > float(ma20d[-6])
                target = int((cloud[1] if strong else cloud[0]) if cloud else 0)
                if target <= closes_d[-1]:
                    target = 0
                candidates.append({"side": "BUY", "strategy": "daily_120_support", "target": target, "reason": "상승 후 첫 120일선 지지", "strong": strong})

            if db.strategy_enabled("ichimoku_entry") and cloud and prev_cloud:
                entered = closes_d[-2] < prev_cloud[0] and cloud[0] <= closes_d[-1] <= cloud[1]
                if entered:
                    candidates.append({"side": "BUY", "strategy": "ichimoku_entry", "target": int(cloud[1]), "reason": "일봉 종가가 구름 아래에서 구름 안으로 진입"})

            if db.strategy_enabled("volume_breakout"):
                avg_volume = sum(volumes[-21:-1]) / 20
                momentum = rsi(closes_d)
                breakout = closes_d[-1] > max(highs_d[-21:-1])
                trend = float(ma20d[-1]) > current120 and current120 > float(ma120d[-6])
                if breakout and volumes[-1] >= avg_volume * 1.5 and trend and momentum is not None and 50 <= momentum <= 75:
                    candidates.append({"side": "BUY", "strategy": "volume_breakout", "target": 0, "reason": "20일 고가·거래량 돌파+정배열+RSI", "rsi": round(momentum, 2)})

        for condition in db.conditions(enabled_only=True):
            try:
                if condition_matches(condition, bars, daily):
                    candidates.append({
                        "side": "BUY", "strategy": f"custom:{condition['id']}", "target": 0,
                        "reason": f"사용자 조건: {condition['name']}",
                    })
            except (KeyError, TypeError, ValueError) as exc:
                log.warning("사용자 조건 %s 판정 실패: %s", condition.get("id"), exc)

        if candidates:
            return candidates[0] | {"all_matches": [x["strategy"] for x in candidates]}
        return {"side": "HOLD", "strategy": "", "target": 0, "reason": "활성 전략 조건 불충족"}

    async def evaluate(self, symbol: str) -> None:
        try:
            await kis.seed_daily(symbol)
        except Exception as exc:
            log.warning("일봉 갱신 %s: %s", symbol, exc)
        result = self.signal(symbol)
        self.last_signals[symbol] = result
        signal = result["side"]
        log.info("signal symbol=%s result=%s", symbol, result)
        if db.paused() or not settings.live_armed:
            return
        if db.daily_order_count() >= settings.max_daily_orders:
            self.last_error = "일일 주문 횟수 한도 도달"
            return
        rows = db.candles(symbol, 1)
        if not rows:
            return
        price, candle = int(rows[-1]["close"]), rows[-1]["start"]
        try:
            held = await kis.position_qty(symbol)
            target = db.active_target(symbol)
            if held > 0 and target > 0 and price >= target:
                signal, result = "SELL", {"side": "SELL", "strategy": "target_exit", "target": target, "reason": "일목구름 목표가 도달"}
            elif held > 0 and len(db.candles(symbol, 22)) >= 21:
                recent = db.candles(symbol, 22)
                recent_close = [float(x["close"]) for x in recent]
                recent_ma = sma(recent_close, 20)
                if recent_close[-2] >= float(recent_ma[-2]) and recent_close[-1] < float(recent_ma[-1]):
                    signal, result = "SELL", {"side": "SELL", "strategy": "ma20_exit", "target": 0, "reason": "30분봉 20이평 하향 이탈"}
            if signal == "HOLD":
                return
            qty = settings.max_order_krw // price if signal == "BUY" and held == 0 else held if signal == "SELL" else 0
            if qty <= 0:
                return
            order_id = db.insert_order_intent(symbol, candle, signal, qty, price, result["strategy"], int(result.get("target", 0)))
            if order_id is None:
                return
            try:
                broker_no, message = await kis.order(signal, symbol, qty, price)
                db.update_order(order_id, "SENT", message, broker_no)
            except Exception as exc:
                db.update_order(order_id, "ERROR", str(exc))
                raise
        except Exception as exc:
            self.last_error = f"주문 처리 {symbol}: {exc}"
            log.exception(self.last_error)

    @staticmethod
    def parse_ws(raw: str) -> list[Tick]:
        if not raw.startswith("0|H0STCNT0|"):
            return []
        parts = raw.split("|", 3)
        if len(parts) != 4:
            return []
        count, fields = int(parts[2]), parts[3].split("^")
        width = 46
        ticks: list[Tick] = []
        for i in range(count):
            row = fields[i * width:(i + 1) * width]
            if len(row) < width:
                break
            try:
                date, hm = row[33], row[1]
                at = datetime.strptime(date + hm, "%Y%m%d%H%M%S").replace(tzinfo=KST)
                ticks.append(Tick(row[0], at, int(row[2]), int(row[12])))
            except (ValueError, IndexError):
                continue
        return ticks

    async def websocket_loop(self) -> None:
        backoff = 2
        while not self.stop_event.is_set():
            try:
                approval = await kis.approval_key()
                async with websockets.connect(WS_URL, ping_interval=None, open_timeout=15) as ws:
                    self.active_ws = ws
                    for symbol in db.symbols():
                        message = {
                            "header": {"approval_key": approval, "custtype": "P", "tr_type": "1", "content-type": "utf-8"},
                            "body": {"input": {"tr_id": "H0STCNT0", "tr_key": symbol}},
                        }
                        await ws.send(json.dumps(message))
                    self.ws_connected, backoff = True, 2
                    async for raw in ws:
                        if isinstance(raw, bytes):
                            raw = raw.decode()
                        if raw.startswith("{"):
                            data = json.loads(raw)
                            if data.get("header", {}).get("tr_id") == "PINGPONG":
                                await ws.send(raw)
                            elif data.get("body", {}).get("rt_cd") not in (None, "0"):
                                log.warning("websocket response: %s", data)
                            continue
                        for tick in self.parse_ws(raw):
                            await self.on_tick(tick)
                self.active_ws = None
                self.ws_connected = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.active_ws = None
                self.ws_connected = False
                self.last_error = f"웹소켓: {exc}"
                log.warning("%s; %s초 후 재연결", self.last_error, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)


trader = Trader()


@asynccontextmanager
async def lifespan(_: FastAPI):
    errors = settings.validate()
    tasks: list[asyncio.Task] = []
    if not settings.broker_connection:
        log.warning("BROKER_CONNECTION_ENABLED=false: 브로커 연결 없이 실행")
    elif errors:
        trader.last_error = "; ".join(errors)
        log.error("설정 오류: %s", trader.last_error)
    else:
        tasks.append(asyncio.create_task(trader.seed(), name="kis-initial-history"))
        tasks.append(asyncio.create_task(trader.websocket_loop(), name="kis-websocket"))
    yield
    trader.stop_event.set()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await kis.close()


app = FastAPI(title="KIS 30분봉 자동매매", version="1.0.0", lifespan=lifespan)
app.mount("/ui", StaticFiles(directory=resource_dir() / "ui"), name="ui")


def status_data() -> dict[str, Any]:
    return {
        "mode": "실전투자", "live_order_armed": settings.live_armed,
        "paused": db.paused(), "websocket_connected": trader.ws_connected,
        "symbols": db.symbols(), "symbol_names": db.symbol_names(),
        "db_path": str(settings.db_file), "db_persistent": True,
        "strategies": db.strategies(), "last_signals": trader.last_signals,
        "max_order_krw": settings.max_order_krw, "daily_orders": db.daily_order_count(),
        "max_daily_orders": settings.max_daily_orders, "last_tick": trader.last_tick,
        "last_error": trader.last_error, "config_errors": settings.validate(),
    }


@app.get("/", response_class=FileResponse)
async def dashboard() -> Path:
    return resource_dir() / "ui" / "index.html"


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    return status_data()


@app.get("/api/candles/{symbol}")
async def api_candles(symbol: str, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    if symbol not in db.symbols():
        raise HTTPException(404, "설정에 없는 종목입니다")
    return db.candles(symbol, limit, completed_only=False)


@app.get("/api/daily/{symbol}")
async def api_daily(symbol: str, limit: int = Query(220, ge=1, le=500)) -> list[dict[str, Any]]:
    if symbol not in db.symbols():
        raise HTTPException(404, "설정에 없는 종목입니다")
    return db.daily(symbol, limit)


@app.get("/api/orders")
async def api_orders(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    return db.orders(limit)


class ControlRequest(BaseModel):
    paused: bool


class StrategyRequest(BaseModel):
    enabled: bool


class SymbolRequest(BaseModel):
    symbol: str


class ConditionRule(BaseModel):
    timeframe: str
    left: str
    operator: str
    right_mode: str
    right: str = ""
    value: float = 0


class ConditionRequest(BaseModel):
    name: str
    enabled: bool = True
    rules: list[ConditionRule]


def validate_condition(body: ConditionRequest) -> list[dict[str, Any]]:
    if not body.name.strip() or len(body.name.strip()) > 60:
        raise HTTPException(422, "조건 이름은 1~60자여야 합니다")
    if not 1 <= len(body.rules) <= 10:
        raise HTTPException(422, "조건식은 1~10개여야 합니다")
    rules = [x.model_dump() for x in body.rules]
    for rule in rules:
        if rule["timeframe"] not in TIMEFRAMES or rule["left"] not in INDICATORS or rule["operator"] not in OPERATORS:
            raise HTTPException(422, "지원하지 않는 조건식입니다")
        if rule["right_mode"] not in {"indicator", "value"}:
            raise HTTPException(422, "비교 대상 형식이 올바르지 않습니다")
        if rule["right_mode"] == "indicator" and rule["right"] not in INDICATORS:
            raise HTTPException(422, "비교 지표가 올바르지 않습니다")
    return rules


@app.post("/api/control")
async def api_control(body: ControlRequest, x_control_key: str = Header(default="")) -> dict[str, bool]:
    if not settings.control_key or x_control_key != settings.control_key:
        raise HTTPException(403, "CONTROL_KEY가 올바르지 않습니다")
    db.set_paused(body.paused)
    return {"paused": db.paused()}


@app.post("/api/strategies/{code}")
async def api_strategy(code: str, body: StrategyRequest, x_control_key: str = Header(default="")) -> dict[str, Any]:
    if not settings.control_key or x_control_key != settings.control_key:
        raise HTTPException(403, "CONTROL_KEY가 올바르지 않습니다")
    if not db.set_strategy(code, body.enabled):
        raise HTTPException(404, "없는 전략입니다")
    return {"code": code, "enabled": body.enabled}


@app.post("/api/symbols")
async def api_add_symbol(body: SymbolRequest, x_control_key: str = Header(default="")) -> dict[str, Any]:
    if not settings.control_key or x_control_key != settings.control_key:
        raise HTTPException(403, "CONTROL_KEY가 올바르지 않습니다")
    symbol = body.symbol.strip()
    if len(symbol) != 6 or not symbol.isdigit():
        raise HTTPException(422, "국내주식 종목코드는 6자리 숫자여야 합니다")
    if symbol in db.symbols():
        return {"symbol": symbol, "added": False, "message": "이미 추가된 종목입니다"}
    try:
        name = await kis.validate_symbol(symbol)
    except Exception as exc:
        raise HTTPException(400, f"종목 확인 실패: {exc}") from None
    db.add_symbol(symbol, name)
    asyncio.create_task(trader.activate_symbol(symbol), name=f"seed-{symbol}")
    return {"symbol": symbol, "name": name, "added": True}


@app.get("/api/conditions")
async def api_conditions() -> list[dict[str, Any]]:
    return db.conditions()


@app.post("/api/conditions")
async def api_create_condition(body: ConditionRequest, x_control_key: str = Header(default="")) -> dict[str, Any]:
    if not settings.control_key or x_control_key != settings.control_key:
        raise HTTPException(403, "CONTROL_KEY가 올바르지 않습니다")
    condition_id = db.save_condition(body.name.strip(), validate_condition(body), body.enabled)
    return {"id": condition_id}


@app.put("/api/conditions/{condition_id}")
async def api_update_condition(condition_id: int, body: ConditionRequest, x_control_key: str = Header(default="")) -> dict[str, Any]:
    if not settings.control_key or x_control_key != settings.control_key:
        raise HTTPException(403, "CONTROL_KEY가 올바르지 않습니다")
    try:
        db.save_condition(body.name.strip(), validate_condition(body), body.enabled, condition_id)
    except KeyError:
        raise HTTPException(404, "없는 조건입니다") from None
    return {"id": condition_id}


@app.delete("/api/conditions/{condition_id}")
async def api_delete_condition(condition_id: int, x_control_key: str = Header(default="")) -> dict[str, bool]:
    if not settings.control_key or x_control_key != settings.control_key:
        raise HTTPException(403, "CONTROL_KEY가 올바르지 않습니다")
    if not db.delete_condition(condition_id):
        raise HTTPException(404, "없는 조건입니다")
    return {"deleted": True}


def main() -> None:
    # 모아(only) 실행기에서 함께 띄울 때는 TRADER_OPEN_BROWSER=false로 브라우저 자동 열기를 끈다.
    # 실제 주문 API가 있으므로 바인딩 주소는 항상 127.0.0.1(로컬 전용)로 고정한다.
    port = int(os.getenv("TRADER_PORT", "8001"))
    url = f"http://127.0.0.1:{port}"
    if env_bool("TRADER_OPEN_BROWSER", True):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level=settings.log_level.lower())


if __name__ == "__main__":
    main()
