"""Hard safety checks that approve or reject incoming trade signals."""

from __future__ import annotations

from dataclasses import dataclass

from config import Config
from execution.mt5_client import AccountInfo, Position
from risk.sizing import PositionSizer


@dataclass(frozen=True)
class TradeSignal:
    symbol: str
    side: str
    confidence: float
    rr_ratio: float
    sl_price: float
    tp_price: float
    entry_price: float
    lot_size: float
    timeframe: str
    reasoning: str


@dataclass(frozen=True)
class DailyStats:
    daily_pnl: float
    daily_pnl_pct: float
    weekly_pnl_pct: float
    trades_today: int


@dataclass(frozen=True)
class GateResult:
    approved: bool
    reason: str


class RiskGate:
    """Pure rule-based gate that enforces hard trading constraints."""

    # Correlation map: logical OR broker symbol → correlated logical/broker symbols.
    # Kept broad so it catches both naming conventions (XAUUSD and GOLD.pro, etc.).
    _CORRELATED: dict[str, list[str]] = {
        "XAUUSD":   ["USDJPY", "USDJPY.pro"],
        "GOLD.pro": ["USDJPY", "USDJPY.pro"],
        "USDJPY":   ["XAUUSD", "GOLD.pro"],
        "USDJPY.pro": ["XAUUSD", "GOLD.pro"],
        "US500":    ["USOIL", "OILWTI.pro", "OIL"],
        "US500.pro": ["USOIL", "OILWTI.pro", "OIL"],
        "USOIL":    ["US500", "US500.pro", "US500.cash"],
        "OILWTI.pro": ["US500", "US500.pro", "US500.cash"],
    }

    def __init__(self, config: Config, journal):
        self._config = config
        self._journal = journal
        self._sizer = PositionSizer(config)

    def check(
        self,
        signal: TradeSignal,
        account: AccountInfo,
        open_positions: list[Position],
        daily_stats: DailyStats,
        current_open_risk_pct: float,
    ) -> GateResult:
        if daily_stats.daily_pnl_pct <= -self._config.RISK.max_daily_drawdown_pct:
            return GateResult(False, "Daily drawdown limit reached")
        if daily_stats.weekly_pnl_pct <= -self._config.RISK.max_weekly_drawdown_pct:
            return GateResult(False, "Weekly drawdown limit reached")
        if signal.rr_ratio < self._config.RISK.min_rr_ratio:
            return GateResult(False, "R:R below minimum")
        if signal.confidence < 0.65:
            return GateResult(False, "Confidence below threshold")
        if not self._sizer.check_account_risk_budget(
            current_open_risk_pct=current_open_risk_pct,
            new_trade_risk_pct=self._config.RISK.max_single_trade_risk_pct,
        ):
            return GateResult(False, "Account risk budget exceeded")
        if self._has_correlated_same_side(signal, open_positions):
            return GateResult(False, "Correlated same-direction exposure already open")
        if self._open_for_symbol(signal.symbol, open_positions) >= 2:
            return GateResult(False, "Max open positions for instrument reached")
        if len(open_positions) >= 5:
            return GateResult(False, "Max open positions total reached")
        return GateResult(True, "APPROVED")

    def _has_correlated_same_side(self, signal: TradeSignal, open_positions: list[Position]) -> bool:
        correlated_symbols = self._CORRELATED.get(signal.symbol, [])
        if not correlated_symbols:
            return False
        return any(pos.symbol in correlated_symbols and pos.side == signal.side for pos in open_positions)

    def _open_for_symbol(self, symbol: str, open_positions: list[Position]) -> int:
        return sum(1 for position in open_positions if position.symbol == symbol)
