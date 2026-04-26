"""Performance analytics, Kelly cache refresh, and weekly review generation."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from config import Config
from memory.journal import Journal


class PerformanceAnalyzer:
    """Computes per-symbol Kelly fractions and weekly review artifacts."""

    def __init__(self, config: Config, journal: Journal):
        self._config = config
        self._journal = journal
        self._db_path = config.PATHS.journal_db
        self._ensure_schema()

    def recalculate_kelly_per_symbol(self) -> dict[str, float]:
        results: dict[str, float] = {}
        with sqlite3.connect(self._db_path) as conn:
            for instrument in self._config.INSTRUMENTS:
                symbol = str(instrument["symbol"])
                rows = conn.execute(
                    """
                    SELECT net_pnl, rr_achieved
                    FROM trades
                    WHERE symbol = ? AND close_time IS NOT NULL
                    ORDER BY close_time DESC
                    LIMIT 50
                    """,
                    (symbol,),
                ).fetchall()
                sample_size = len(rows)
                if sample_size < self._config.RISK.min_kelly_trades:
                    continue
                wins = [row for row in rows if float(row[0] or 0.0) > 0]
                win_rate = len(wins) / sample_size
                avg_rr = sum(float(row[1] or 0.0) for row in rows) / sample_size
                if avg_rr <= 0:
                    continue
                f_kelly = (avg_rr * win_rate - (1 - win_rate)) / avg_rr
                kelly_fraction = max(0.002, min(0.02, f_kelly * self._config.RISK.kelly_fraction))
                conn.execute(
                    """
                    INSERT INTO kelly_cache (symbol, updated_at, win_rate, avg_rr, kelly_fraction, sample_size)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol) DO UPDATE SET
                        updated_at=excluded.updated_at,
                        win_rate=excluded.win_rate,
                        avg_rr=excluded.avg_rr,
                        kelly_fraction=excluded.kelly_fraction,
                        sample_size=excluded.sample_size
                    """,
                    (symbol, datetime.utcnow().isoformat(), win_rate, avg_rr, kelly_fraction, sample_size),
                )
                results[symbol] = kelly_fraction
        return results

    def generate_weekly_review(self) -> str:
        since = (datetime.utcnow() - timedelta(days=7)).isoformat()
        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(
                """
                SELECT symbol, net_pnl, rr_achieved, ticket
                FROM trades
                WHERE close_time IS NOT NULL AND close_time >= ?
                ORDER BY close_time DESC
                """,
                (since,),
            ).fetchall()
        total_trades = len(rows)
        wins = [row for row in rows if float(row[1] or 0.0) > 0]
        win_rate = (len(wins) / total_trades) if total_trades else 0.0
        avg_rr = sum(float(row[2] or 0.0) for row in rows) / total_trades if total_trades else 0.0

        by_symbol: dict[str, float] = {}
        for symbol, net_pnl, _, _ in rows:
            by_symbol[symbol] = by_symbol.get(symbol, 0.0) + float(net_pnl or 0.0)
        best_symbol = max(by_symbol, key=by_symbol.get) if by_symbol else "N/A"
        worst_symbol = min(by_symbol, key=by_symbol.get) if by_symbol else "N/A"

        biggest_winner = max(rows, key=lambda row: float(row[1] or 0.0)) if rows else None
        biggest_loser = min(rows, key=lambda row: float(row[1] or 0.0)) if rows else None

        weekly_stats = self._journal.get_daily_stats()
        review = (
            f"# Weekly Review ({datetime.utcnow().isocalendar().year}-W{datetime.utcnow().isocalendar().week:02d})\n\n"
            f"- Total trades: {total_trades}\n"
            f"- Win rate: {win_rate * 100:.2f}%\n"
            f"- Avg R:R: {avg_rr:.3f}\n"
            f"- Best instrument: {best_symbol}\n"
            f"- Worst instrument: {worst_symbol}\n"
            f"- Biggest winner: {self._trade_line(biggest_winner)}\n"
            f"- Biggest loser: {self._trade_line(biggest_loser)}\n"
            f"- Max daily drawdown hit (proxy): {weekly_stats.daily_pnl_pct * 100:.2f}%\n"
        )
        target = Path(self._config.PATHS.knowledge_base) / "weekly_reviews"
        target.mkdir(parents=True, exist_ok=True)
        output_path = target / f"{datetime.utcnow().isocalendar().year}-W{datetime.utcnow().isocalendar().week:02d}.md"
        output_path.write_text(review, encoding="utf-8")
        return review

    def _ensure_schema(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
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

    def _trade_line(self, row: tuple | None) -> str:
        if not row:
            return "N/A"
        symbol, net_pnl, _, ticket = row
        return f"{symbol} ticket={ticket} pnl={float(net_pnl or 0.0):.2f}"
