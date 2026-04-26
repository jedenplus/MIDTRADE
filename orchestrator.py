"""Main orchestration loop wiring all MIDTRADE runtime components."""

from __future__ import annotations

from datetime import date, datetime, timezone
import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from brain.analyst import MarketAnalyst, MarketData
from brain.knowledge import SessionBriefing
from brain.weekend import WeekendIntelligence
from config import Config
from execution.mt5_client import MT5Client, MT5Error, Position
from memory.journal import DailyStats as JournalDailyStats
from memory.journal import Journal
from memory.stats import PerformanceAnalyzer
from risk.gate import DailyStats as GateDailyStats
from risk.gate import RiskGate, TradeSignal
from risk.sizing import PositionSizer

LOGGER = logging.getLogger(__name__)


def setup_logging() -> None:
    """Configure console and file logging format for runtime diagnostics."""
    import time as _time
    from logging.handlers import RotatingFileHandler

    formatter = logging.Formatter(
        fmt="%(asctime)s UTC | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    formatter.converter = _time.gmtime  # force UTC timestamps

    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        RotatingFileHandler(
            "midtrade.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        ),
    ]
    for handler in handlers:
        handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in handlers:
        root.addHandler(handler)


class Orchestrator:
    """Coordinates scanning, decisioning, execution, and lifecycle jobs."""

    def __init__(self):
        self._config = Config()
        self._journal = Journal(self._config)
        self._mt5 = MT5Client(self._config)
        self._knowledge = self._build_knowledge()
        self._analyst = MarketAnalyst(self._config)
        self._sizer = PositionSizer(self._config)
        self._gate = RiskGate(self._config, self._journal)
        self._weekend = WeekendIntelligence(self._config, self._knowledge, self._analyst, self._journal)
        self._performance = PerformanceAnalyzer(self._config, self._journal)
        self._scheduler = BlockingScheduler(timezone="UTC")
        self._register_jobs()

    def start(self) -> None:
        self._mt5.connect()
        LOGGER.info("MT5 connected | account equity=%.2f", self._mt5.account_info().equity)
        self._scheduler.start()

    def run_hourly_scan(self) -> None:
        try:
            account = self._mt5.account_info()
        except MT5Error as error:
            LOGGER.error("Hourly scan aborted: %s", error)
            return

        daily_stats = self._journal.get_daily_stats()
        if daily_stats.daily_pnl_pct <= -self._config.RISK.max_daily_drawdown_pct:
            LOGGER.warning("Daily drawdown limit hit - skipping scan")
            return

        open_positions = self._mt5.get_positions()
        current_open_risk_pct = self._compute_open_risk_pct(open_positions, account.equity)

        symbols = [self._config.resolve_symbol(str(i["symbol"])) for i in self._config.INSTRUMENTS]
        try:
            briefing = self._knowledge.get_session_briefing(symbols)
        except Exception as error:  # noqa: BLE001
            LOGGER.error("Knowledge briefing failed, using empty fallback: %s", error)
            briefing = SessionBriefing(
                timestamp=datetime.now(timezone.utc),
                upcoming_high_impact_events=[],
                news_blocked_symbols=[],
                instrument_news={},
                contrarian_signals={},
            )

        monday_briefing = self._journal.get_latest_monday_briefing()
        # Batch-fetch rolling stats for all symbols once (avoids N DB opens per scan)
        rolling_stats_map = {
            str(i["symbol"]): self._journal.get_rolling_stats(symbol=str(i["symbol"]))
            for i in self._config.INSTRUMENTS
        }
        for instrument in self._config.INSTRUMENTS:
            self._process_instrument(
                instrument=instrument,
                account=account,
                open_positions=open_positions,
                daily_stats=daily_stats,
                briefing=briefing,
                current_open_risk_pct=current_open_risk_pct,
                monday_briefing=monday_briefing,
                rolling_stats=rolling_stats_map.get(str(instrument["symbol"])),
            )

    def run_position_monitor(self) -> None:
        try:
            open_positions = self._mt5.get_positions()
            open_trade_rows = self._journal.get_open_trades()
        except Exception as error:  # noqa: BLE001
            LOGGER.error("Position monitor failed during data fetch: %s", error)
            return

        open_trade_by_ticket = {int(row["ticket"]): row for row in open_trade_rows}
        for position in open_positions:
            trade = open_trade_by_ticket.get(position.ticket)
            if trade is None:
                # Position not in journal (manually opened). Build synthetic row
                # from MT5 data so trailing-stop logic still applies.
                if not position.sl or position.sl <= 0:
                    continue  # cannot manage without a stop-loss
                if not position.entry_price or position.entry_price <= 0:
                    continue
                trade = {
                    "open_price": position.entry_price,
                    "sl_price": position.sl,
                    "tp_price": position.tp,
                }
                LOGGER.info(
                    "Managing external position %s %s (ticket=%d) via synthetic row",
                    position.symbol,
                    position.side,
                    position.ticket,
                )
            try:
                self._apply_position_management(position, trade)
            except Exception as error:  # noqa: BLE001
                LOGGER.error("Position management failed for %s: %s", position.ticket, error)

        self._reconcile_closed_trades(open_positions, open_trade_rows)

    def update_daily_stats(self) -> None:
        account = self._mt5.account_info()
        today = date.today().isoformat()
        closed_today = self._mt5.trade_history(days=1)
        wins = [trade for trade in closed_today if trade.net_pnl > 0]
        losses = [trade for trade in closed_today if trade.net_pnl <= 0]
        net_pnl = sum(trade.net_pnl for trade in closed_today)
        self._journal.upsert_daily_stats(
            date=today,
            starting_equity=account.balance,
            ending_equity=account.equity,
            trades_count=len(closed_today),
            wins=len(wins),
            losses=len(losses),
            net_pnl=net_pnl,
        )

    def run_weekend_scan(self) -> None:
        scan = self._weekend.run_weekend_scan()
        LOGGER.info("Weekend scan completed at %s for %d instruments", scan.timestamp.isoformat(), len(scan.scans))

    def generate_monday_briefing(self) -> None:
        open_positions = [position.__dict__ for position in self._mt5.get_positions()]
        briefing = self._weekend.generate_monday_briefing(open_positions=open_positions)
        LOGGER.info("Monday briefing generated at %s", briefing.generated_at.isoformat())

    def cleanup_old_decisions(self) -> None:
        deleted = self._journal.cleanup_old_decisions(keep_days=30)
        LOGGER.info("DB cleanup: deleted %d stale decisions older than 30 days", deleted)

    def recalculate_kelly(self) -> None:
        updated = self._performance.recalculate_kelly_per_symbol()
        review = self._performance.generate_weekly_review()
        LOGGER.info("Kelly cache updated for symbols: %s", sorted(updated.keys()))
        LOGGER.info("Weekly review generated (%d chars)", len(review))

        for instrument in self._config.INSTRUMENTS:
            symbol = str(instrument["symbol"])
            recent = self._recent_closed_trades(symbol=symbol, limit=10)
            if len(recent) < 10:
                continue
            note = self._analyst.generate_skill_note(symbol, recent)
            target_dir = self._knowledge_base_path("learned")
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / f"{symbol}_patterns.md").write_text(note, encoding="utf-8")

    def _process_instrument(
        self,
        instrument: dict,
        account,
        open_positions: list[Position],
        daily_stats: JournalDailyStats,
        briefing: SessionBriefing,
        current_open_risk_pct: float,
        monday_briefing: dict | None,
        rolling_stats=None,
    ) -> None:
        symbol = str(instrument["symbol"])
        broker_symbol = self._config.resolve_symbol(symbol)
        now_utc_hour = datetime.utcnow().hour
        start_hour = int(instrument["session_start_utc"])
        end_hour = int(instrument["session_end_utc"])
        # end_hour=24 means always open (crypto 24/7)
        if end_hour < 24 and not (start_hour <= now_utc_hour < end_hour):
            return

        if broker_symbol in briefing.news_blocked_symbols:
            LOGGER.info("%s blocked by news event", broker_symbol)
            return

        if self._is_monday_restricted(symbol, monday_briefing):
            return

        try:
            h4_df = self._mt5.get_ohlcv(
                broker_symbol,
                "H4",
                int(self._config.TIMEFRAMES["bias_bars"]),
                self._config.INDICATORS,
            )
            h1_df = self._mt5.get_ohlcv(
                broker_symbol,
                "H1",
                int(self._config.TIMEFRAMES["entry_bars"]),
                self._config.INDICATORS,
            )
        except MT5Error as error:
            LOGGER.error("%s data fetch failed: %s", broker_symbol, error)
            return

        try:
            current_atr = float(h1_df["atr14"].iloc[-1])
        except (KeyError, IndexError, ValueError, TypeError) as error:
            LOGGER.error("%s ATR extraction failed: %s", broker_symbol, error)
            return
        min_atr_filter = float(instrument["min_atr_filter"])
        if current_atr < min_atr_filter:
            LOGGER.info("%s ATR %.5f below minimum %.5f", broker_symbol, current_atr, min_atr_filter)
            return

        if rolling_stats is None:
            rolling_stats = self._journal.get_rolling_stats(symbol=symbol)
        result = self._analyst.analyze(
            instrument=instrument,
            market_data=MarketData(symbol=broker_symbol, h4_df=h4_df, h1_df=h1_df, current_atr=current_atr),
            briefing=briefing,
            account=account,
            rolling_stats=rolling_stats,
            open_positions_count=len(open_positions),
            daily_pnl_pct=daily_stats.daily_pnl_pct,
        )
        decision_id = self._journal.log_decision(
            symbol=symbol,
            timeframe="H1",
            signal=result.signal,
            confidence=result.confidence,
            reasoning=result.reasoning,
            macro_context=briefing.instrument_news.get(broker_symbol, ""),
            h4_bias=result.h4_bias,
            indicators_snapshot={"atr": current_atr, "confluence": result.confluence_score},
            gate_result="PENDING",
            paper_trade=self._config.PAPER_TRADING,
        )
        if result.signal == "HOLD":
            LOGGER.info("%s -> HOLD | %s", broker_symbol, result.hold_reason)
            return

        win_rate = rolling_stats.win_rate if rolling_stats.sufficient_data else None
        avg_rr = rolling_stats.avg_rr if rolling_stats.sufficient_data else None
        try:
            sym_info = self._mt5.symbol_info(broker_symbol)
        except MT5Error as error:
            LOGGER.error("%s symbol_info failed: %s", broker_symbol, error)
            return
        lot_size = self._sizer.calculate_lot_size(
            symbol=symbol,
            account_equity=account.equity,
            atr=current_atr,
            win_rate=win_rate,
            avg_rr=avg_rr,
            symbol_info=sym_info,
        )
        signal = TradeSignal(
            symbol=broker_symbol,
            side=result.signal,
            confidence=result.confidence,
            rr_ratio=result.rr_ratio or 0.0,
            sl_price=result.sl_price or 0.0,
            tp_price=result.tp_price or 0.0,
            entry_price=result.entry_price or (sym_info.ask if result.signal == "BUY" else sym_info.bid),
            lot_size=lot_size,
            timeframe="H1",
            reasoning=result.reasoning,
        )
        gate = self._gate.check(
            signal=signal,
            account=account,
            open_positions=open_positions,
            daily_stats=GateDailyStats(
                daily_pnl=daily_stats.daily_pnl,
                daily_pnl_pct=daily_stats.daily_pnl_pct,
                weekly_pnl_pct=daily_stats.weekly_pnl_pct,
                trades_today=daily_stats.trades_today,
            ),
            current_open_risk_pct=current_open_risk_pct,
        )
        self._journal.update_decision_gate(
            decision_id=decision_id,
            gate_result="APPROVED" if gate.approved else f"REJECTED: {gate.reason}",
            lot_size=signal.lot_size,
            sl_price=signal.sl_price,
            tp_price=signal.tp_price,
            entry_price=signal.entry_price,
        )
        if not gate.approved:
            LOGGER.info("%s -> GATE REJECTED: %s", broker_symbol, gate.reason)
            return

        order_result = self._mt5.place_order(
            symbol=broker_symbol,
            side=signal.side,
            volume=signal.lot_size,
            sl=signal.sl_price,
            tp=signal.tp_price,
            comment="midtrade",
        )
        if order_result.success:
            self._journal.log_trade_open(
                ticket=order_result.ticket or 0,
                decision_id=decision_id,
                symbol=symbol,
                side=signal.side,
                open_price=signal.entry_price,
                lot_size=signal.lot_size,
                sl_price=signal.sl_price,
                tp_price=signal.tp_price,
                paper_trade=self._config.PAPER_TRADING,
            )
            LOGGER.info(
                "%s -> ORDER PLACED | %s %.2f lots | SL=%.5f TP=%.5f",
                broker_symbol,
                signal.side,
                signal.lot_size,
                signal.sl_price,
                signal.tp_price,
            )

    def _register_jobs(self) -> None:
        self._scheduler.add_job(self.run_hourly_scan, CronTrigger(minute=5))
        self._scheduler.add_job(self.run_position_monitor, CronTrigger(minute="*/15"))
        self._scheduler.add_job(self.update_daily_stats, CronTrigger(hour=21, minute=55, timezone="UTC"))
        self._scheduler.add_job(self.run_weekend_scan, CronTrigger(day_of_week="sat,sun", hour="*/6", minute=0))
        self._scheduler.add_job(self.generate_monday_briefing, CronTrigger(day_of_week="sun", hour=21, minute=0))
        self._scheduler.add_job(self.recalculate_kelly, CronTrigger(day_of_week="mon", hour=0, minute=0))
        self._scheduler.add_job(self.cleanup_old_decisions, CronTrigger(day_of_week="mon", hour=0, minute=30))

    def _compute_open_risk_pct(self, open_positions: list[Position], account_equity: float) -> float:
        if account_equity <= 0:
            return 0.0
        total_risk_pct = 0.0
        for position in open_positions:
            if position.sl is None:
                continue
            try:
                sym_info = self._mt5.symbol_info(position.symbol)
            except MT5Error:
                continue
            if not position.entry_price or position.entry_price <= 0:
                continue
            sl_distance = abs(position.entry_price - position.sl)
            risk_value = sl_distance * position.volume * sym_info.contract_size
            total_risk_pct += risk_value / account_equity
        return total_risk_pct

    def _apply_position_management(self, position: Position, trade_row: dict) -> None:
        sym_info = self._mt5.symbol_info(position.symbol)
        open_price = float(trade_row.get("open_price") or position.entry_price)
        sl_price = float(trade_row.get("sl_price") or position.sl or 0.0)
        if sl_price <= 0:
            return
        original_sl_distance = abs(open_price - sl_price)
        if original_sl_distance <= 0:
            return

        current_price = sym_info.bid if position.side == "BUY" else sym_info.ask
        if position.side == "BUY":
            r_moved = (current_price - open_price) / original_sl_distance
        else:
            r_moved = (open_price - current_price) / original_sl_distance
        pip_size = 10 ** (-sym_info.digits)
        new_sl: float | None = None
        if r_moved >= 1.999:  # ≥2R with floating-point tolerance
            trail_distance = original_sl_distance
            new_sl = current_price - trail_distance if position.side == "BUY" else current_price + trail_distance
        elif r_moved >= 0.999:  # ≥1R with floating-point tolerance
            new_sl = open_price + pip_size if position.side == "BUY" else open_price - pip_size

        if new_sl is None:
            return
        if position.side == "BUY" and (position.sl is None or new_sl > position.sl):
            self._mt5.modify_position(position.ticket, sl=new_sl, tp=position.tp)
        if position.side == "SELL" and (position.sl is None or new_sl < position.sl):
            self._mt5.modify_position(position.ticket, sl=new_sl, tp=position.tp)

    def _reconcile_closed_trades(self, live_positions: list[Position], open_trade_rows: list[dict]) -> None:
        live_tickets = {position.ticket for position in live_positions}
        closed_candidates = [row for row in open_trade_rows if int(row["ticket"]) not in live_tickets]
        if not closed_candidates:
            return
        history = self._mt5.trade_history(days=1)
        history_by_ticket = {trade.ticket: trade for trade in history}
        for row in closed_candidates:
            ticket = int(row["ticket"])
            closed = history_by_ticket.get(ticket)
            if closed is None:
                continue
            tp_price = float(row.get("tp_price") or 0.0)
            sl_price = float(row.get("sl_price") or 0.0)
            exit_reason = "MANUAL"
            # Tolerance = 0.1% of close price — works for forex (tiny) and BTC (large)
            tolerance = closed.close_price * 0.001
            if tp_price and abs(closed.close_price - tp_price) <= tolerance:
                exit_reason = "TP_HIT"
            elif sl_price and abs(closed.close_price - sl_price) <= tolerance:
                exit_reason = "SL_HIT"
            self._journal.log_trade_close(
                ticket=ticket,
                close_time=closed.close_time.isoformat(),
                close_price=closed.close_price,
                net_pnl=closed.net_pnl,
                gross_pnl=closed.net_pnl,
                exit_reason=exit_reason,
            )

    def _recent_closed_trades(self, symbol: str, limit: int = 10) -> list[dict]:
        import sqlite3

        with sqlite3.connect(self._config.PATHS.journal_db) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT ticket, symbol, side, open_price, close_price, net_pnl, rr_achieved, close_time
                FROM trades
                WHERE symbol = ? AND close_time IS NOT NULL
                ORDER BY close_time DESC
                LIMIT ?
                """,
                (symbol, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def _build_knowledge(self):
        from brain.knowledge import KnowledgeGatherer

        return KnowledgeGatherer(self._config)

    def _knowledge_base_path(self, child: str):
        from pathlib import Path

        return Path(self._config.PATHS.knowledge_base) / child

    def _is_monday_restricted(self, symbol: str, monday_briefing: dict | None) -> bool:
        if monday_briefing is None:
            return False
        if datetime.utcnow().weekday() != 0:
            return False
        if symbol in set(monday_briefing.get("avoid_today", [])):
            LOGGER.info("%s skipped due to Monday briefing avoid list", symbol)
            return True
        wait_map = monday_briefing.get("wait_for_candles", {})
        wait_candles = int(wait_map.get(symbol, 0) or 0)
        if wait_candles <= 0:
            return False
        # Forex week opens Sunday 22:00 UTC → Monday 00:00 UTC = 2h since open.
        # hours_since_open on Monday: hour + 2 (22→0=2h, 01→3h, etc.)
        now = datetime.utcnow()
        hours_since_open = now.hour + 2
        if hours_since_open < wait_candles:
            LOGGER.info("%s waiting for %d H1 candles since Mon open (%dh elapsed)", symbol, wait_candles, hours_since_open)
            return True
        return False


def main() -> None:
    setup_logging()
    LOGGER.info("MIDTRADE starting - paper_trading=%s", Config().PAPER_TRADING)
    orchestrator = Orchestrator()
    try:
        orchestrator.start()
    except (KeyboardInterrupt, SystemExit):
        LOGGER.info("MIDTRADE shutting down")


if __name__ == "__main__":
    main()
