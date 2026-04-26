"""SQLite-backed trading journal for decisions, trades, and rolling metrics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import sqlite3
from typing import Any

from config import Config


@dataclass(frozen=True)
class DailyStats:
    daily_pnl: float
    daily_pnl_pct: float
    weekly_pnl_pct: float
    trades_today: int


@dataclass(frozen=True)
class RollingStats:
    win_rate: float
    avg_rr: float
    total_trades: int
    expectancy: float
    sufficient_data: bool


class Journal:
    """Persists trading decisions and computes performance statistics."""

    def __init__(self, config: Config):
        self._config = config
        self._db_path = config.PATHS.journal_db
        self._ensure_schema()

    def log_decision(self, **kwargs: Any) -> int:
        payload = {
            "timestamp": kwargs.get("timestamp", datetime.utcnow().isoformat()),
            "symbol": kwargs.get("symbol", ""),
            "timeframe": kwargs.get("timeframe", ""),
            "signal": kwargs.get("signal", "HOLD"),
            "confidence": kwargs.get("confidence"),
            "reasoning": kwargs.get("reasoning", ""),
            "macro_context": kwargs.get("macro_context", ""),
            "h4_bias": kwargs.get("h4_bias", ""),
            "indicators_snapshot": self._to_json(kwargs.get("indicators_snapshot", {})),
            "gate_result": kwargs.get("gate_result", ""),
            "lot_size": kwargs.get("lot_size"),
            "entry_price": kwargs.get("entry_price"),
            "sl_price": kwargs.get("sl_price"),
            "tp_price": kwargs.get("tp_price"),
            "ticket": kwargs.get("ticket"),
            "paper_trade": 1 if kwargs.get("paper_trade", True) else 0,
        }
        with sqlite3.connect(self._db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO decisions (
                    timestamp, symbol, timeframe, signal, confidence, reasoning, macro_context,
                    h4_bias, indicators_snapshot, gate_result, lot_size, entry_price, sl_price,
                    tp_price, ticket, paper_trade
                ) VALUES (
                    :timestamp, :symbol, :timeframe, :signal, :confidence, :reasoning, :macro_context,
                    :h4_bias, :indicators_snapshot, :gate_result, :lot_size, :entry_price, :sl_price,
                    :tp_price, :ticket, :paper_trade
                )
                """,
                payload,
            )
            return int(cursor.lastrowid)

    def log_trade_open(self, ticket: int, decision_id: int, **kwargs: Any) -> None:
        payload = {
            "ticket": ticket,
            "symbol": kwargs.get("symbol", ""),
            "side": kwargs.get("side", ""),
            "open_time": kwargs.get("open_time", datetime.utcnow().isoformat()),
            "open_price": kwargs.get("open_price"),
            "lot_size": kwargs.get("lot_size"),
            "sl_price": kwargs.get("sl_price"),
            "tp_price": kwargs.get("tp_price"),
            "decision_id": decision_id,
            "paper_trade": 1 if kwargs.get("paper_trade", True) else 0,
        }
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO trades (
                    ticket, symbol, side, open_time, open_price, lot_size,
                    sl_price, tp_price, decision_id, paper_trade
                ) VALUES (
                    :ticket, :symbol, :side, :open_time, :open_price, :lot_size,
                    :sl_price, :tp_price, :decision_id, :paper_trade
                )
                """,
                payload,
            )

    def log_trade_close(self, ticket: int, **kwargs: Any) -> None:
        payload = {
            "ticket": ticket,
            "close_time": kwargs.get("close_time", datetime.utcnow().isoformat()),
            "close_price": kwargs.get("close_price"),
            "gross_pnl": kwargs.get("gross_pnl", 0.0),
            "commission": kwargs.get("commission", 0.0),
            "swap": kwargs.get("swap", 0.0),
            "net_pnl": kwargs.get("net_pnl", 0.0),
            "pips": kwargs.get("pips", 0.0),
            "rr_achieved": kwargs.get("rr_achieved", 0.0),
            "exit_reason": kwargs.get("exit_reason", "MANUAL"),
        }
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE trades
                SET close_time = :close_time,
                    close_price = :close_price,
                    gross_pnl = :gross_pnl,
                    commission = :commission,
                    swap = :swap,
                    net_pnl = :net_pnl,
                    pips = :pips,
                    rr_achieved = :rr_achieved,
                    exit_reason = :exit_reason
                WHERE ticket = :ticket
                """,
                payload,
            )

    def get_daily_stats(self, date_value: str | None = None) -> DailyStats:
        lookup_date = date_value or date.today().isoformat()
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT starting_equity, net_pnl, trades_count FROM daily_stats WHERE date = ?",
                (lookup_date,),
            ).fetchone()
        if not row:
            return DailyStats(daily_pnl=0.0, daily_pnl_pct=0.0, weekly_pnl_pct=0.0, trades_today=0)

        starting_equity = float(row[0] or 0.0)
        daily_pnl = float(row[1] or 0.0)
        daily_pnl_pct = daily_pnl / starting_equity if starting_equity else 0.0
        weekly_pnl_pct = self.get_weekly_pnl_pct(starting_equity) if starting_equity else 0.0
        return DailyStats(
            daily_pnl=daily_pnl,
            daily_pnl_pct=daily_pnl_pct,
            weekly_pnl_pct=weekly_pnl_pct,
            trades_today=int(row[2] or 0),
        )

    def get_rolling_stats(self, symbol: str | None = None, n: int = 50) -> RollingStats:
        query = "SELECT net_pnl, rr_achieved FROM trades WHERE close_time IS NOT NULL"
        params: list[Any] = []
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        query += " ORDER BY close_time DESC LIMIT ?"
        params.append(n)

        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(query, params).fetchall()

        total = len(rows)
        if total == 0:
            return RollingStats(0.0, 0.0, 0, 0.0, False)

        wins = [row for row in rows if float(row[0] or 0.0) > 0]
        win_rate = len(wins) / total
        avg_rr = sum(float(row[1] or 0.0) for row in rows) / total
        avg_win_rr = sum(float(row[1] or 0.0) for row in wins) / len(wins) if wins else 0.0
        expectancy = win_rate * avg_win_rr - (1 - win_rate) * 1.0
        sufficient_data = total >= self._config.RISK.min_kelly_trades
        return RollingStats(win_rate, avg_rr, total, expectancy, sufficient_data)

    def get_weekly_pnl_pct(self, starting_equity: float) -> float:
        if starting_equity <= 0:
            return 0.0
        today = date.today()
        week_start = today - timedelta(days=today.weekday())
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(net_pnl), 0) FROM daily_stats WHERE date >= ?",
                (week_start.isoformat(),),
            ).fetchone()
        weekly_pnl = float(row[0] or 0.0)
        return weekly_pnl / starting_equity

    def get_open_decisions(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT d.*
                FROM decisions d
                LEFT JOIN trades t ON t.decision_id = d.id
                WHERE t.id IS NULL OR t.close_time IS NULL
                ORDER BY d.timestamp DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_open_trades(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT *
                FROM trades
                WHERE close_time IS NULL
                ORDER BY open_time DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def update_decision_gate(
        self,
        decision_id: int,
        gate_result: str,
        lot_size: float,
        sl_price: float,
        tp_price: float,
        entry_price: float,
    ) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE decisions
                SET gate_result = ?, lot_size = ?, sl_price = ?, tp_price = ?, entry_price = ?
                WHERE id = ?
                """,
                (gate_result, lot_size, sl_price, tp_price, entry_price, decision_id),
            )

    def upsert_daily_stats(
        self,
        date: str,
        starting_equity: float,
        ending_equity: float,
        trades_count: int,
        wins: int,
        losses: int,
        net_pnl: float,
    ) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO daily_stats (date, starting_equity, ending_equity, trades_count, wins, losses, net_pnl)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    ending_equity=excluded.ending_equity,
                    trades_count=excluded.trades_count,
                    wins=excluded.wins,
                    losses=excluded.losses,
                    net_pnl=excluded.net_pnl
                """,
                (date, starting_equity, ending_equity, trades_count, wins, losses, net_pnl),
            )

    def log_weekend_scan(
        self,
        timestamp: str,
        symbol: str,
        news_summary: str,
        contrarian_signal: str,
        gap_risk: str,
        raw_notes: str,
    ) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO weekend_scans (timestamp, symbol, news_summary, contrarian_signal, gap_risk, raw_notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (timestamp, symbol, news_summary, contrarian_signal, gap_risk, raw_notes),
            )

    def get_weekend_scans(self, hours: int = 48) -> list[dict[str, Any]]:
        cutoff = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT *
                FROM weekend_scans
                WHERE timestamp >= ?
                ORDER BY timestamp DESC
                """,
                (cutoff,),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_monday_briefing(
        self,
        generated_at: str,
        instrument_biases: dict[str, str],
        gap_risk: dict[str, str],
        wait_for_candles: dict[str, int],
        avoid_today: list[str],
        summary: str,
    ) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO monday_briefings (
                    generated_at, instrument_biases, gap_risk, wait_for_candles, avoid_today, summary
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    generated_at,
                    self._to_json(instrument_biases),
                    self._to_json(gap_risk),
                    self._to_json(wait_for_candles),
                    self._to_json(avoid_today),
                    summary,
                ),
            )

    def get_latest_monday_briefing(self) -> dict[str, Any] | None:
        with sqlite3.connect(self._db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM monday_briefings
                ORDER BY generated_at DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["instrument_biases"] = json.loads(data["instrument_biases"] or "{}")
        data["gap_risk"] = json.loads(data["gap_risk"] or "{}")
        data["wait_for_candles"] = json.loads(data["wait_for_candles"] or "{}")
        data["avoid_today"] = json.loads(data["avoid_today"] or "[]")
        return data

    def cleanup_old_decisions(self, keep_days: int = 30) -> int:
        """Delete decisions older than keep_days that have no associated trade.

        Decisions linked to a trade row are kept regardless of age (audit trail).
        Returns the number of rows deleted.
        """
        cutoff = (datetime.utcnow() - timedelta(days=keep_days)).isoformat()
        with sqlite3.connect(self._db_path) as conn:
            cursor = conn.execute(
                """
                DELETE FROM decisions
                WHERE timestamp < ?
                  AND id NOT IN (SELECT DISTINCT decision_id FROM trades WHERE decision_id IS NOT NULL)
                """,
                (cutoff,),
            )
            return cursor.rowcount

    def _ensure_schema(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    signal TEXT NOT NULL,
                    confidence REAL,
                    reasoning TEXT,
                    macro_context TEXT,
                    h4_bias TEXT,
                    indicators_snapshot TEXT,
                    gate_result TEXT,
                    lot_size REAL,
                    entry_price REAL,
                    sl_price REAL,
                    tp_price REAL,
                    ticket INTEGER,
                    paper_trade INTEGER DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket INTEGER UNIQUE NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    open_time TEXT,
                    close_time TEXT,
                    open_price REAL,
                    close_price REAL,
                    lot_size REAL,
                    sl_price REAL,
                    tp_price REAL,
                    gross_pnl REAL,
                    commission REAL,
                    swap REAL,
                    net_pnl REAL,
                    pips REAL,
                    rr_achieved REAL,
                    exit_reason TEXT,
                    decision_id INTEGER REFERENCES decisions(id),
                    paper_trade INTEGER DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_stats (
                    date TEXT PRIMARY KEY,
                    starting_equity REAL,
                    ending_equity REAL,
                    trades_count INTEGER,
                    wins INTEGER,
                    losses INTEGER,
                    gross_pnl REAL,
                    net_pnl REAL,
                    max_drawdown_pct REAL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weekend_scans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    news_summary TEXT,
                    contrarian_signal TEXT,
                    gap_risk TEXT,
                    raw_notes TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS monday_briefings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    generated_at TEXT NOT NULL,
                    instrument_biases TEXT NOT NULL,
                    gap_risk TEXT NOT NULL,
                    wait_for_candles TEXT NOT NULL,
                    avoid_today TEXT NOT NULL,
                    summary TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kelly_cache (
                    symbol TEXT PRIMARY KEY,
                    updated_at TEXT,
                    win_rate REAL,
                    avg_rr REAL,
                    kelly_fraction REAL,
                    sample_size INTEGER
                )
                """
            )

    def _to_json(self, value: Any) -> str:
        return json.dumps(value, ensure_ascii=True)
