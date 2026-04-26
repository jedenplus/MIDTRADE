"""Position sizing logic based on fixed-risk and Kelly-adjusted exposure."""

from __future__ import annotations

import math
import sqlite3

from config import Config
from execution.mt5_client import SymbolInfo


class PositionSizer:
    """Calculates lot sizes and validates aggregate account risk budget."""

    def __init__(self, config: Config):
        self._config = config
        self._db_path = config.PATHS.journal_db

    def calculate_lot_size(
        self,
        symbol: str,
        account_equity: float,
        atr: float,
        win_rate: float | None,
        avg_rr: float | None,
        symbol_info: SymbolInfo,
    ) -> float:
        base_risk = account_equity * self._config.RISK.max_single_trade_risk_pct
        cached_kelly = self._get_cached_kelly_fraction(symbol)
        if cached_kelly is not None:
            base_risk = account_equity * cached_kelly
        elif win_rate is not None and avg_rr is not None and avg_rr > 0:
            f_kelly = (avg_rr * win_rate - (1 - win_rate)) / avg_rr
            f_kelly = max(0.002, min(0.02, f_kelly * self._config.RISK.kelly_fraction))
            base_risk = account_equity * f_kelly

        sl_distance = max(atr * self._config.RISK.atr_sl_multiplier, 1e-10)
        risk_per_lot = self._estimate_risk_per_lot(symbol, sl_distance, symbol_info)
        raw_lot_size = base_risk / max(risk_per_lot, 1e-10)

        step = symbol_info.lot_step if symbol_info.lot_step > 0 else 0.01
        lot_size = math.floor(raw_lot_size / step) * step
        lot_size = max(symbol_info.min_lot, min(symbol_info.max_lot, lot_size))
        return round(lot_size, 8)

    def check_account_risk_budget(
        self,
        current_open_risk_pct: float,
        new_trade_risk_pct: float,
    ) -> bool:
        return (current_open_risk_pct + new_trade_risk_pct) <= self._config.RISK.max_account_risk_pct

    def _estimate_risk_per_lot(self, symbol: str, sl_distance: float, symbol_info: SymbolInfo) -> float:
        # For indices, crypto and commodities: direct price × contract_size
        direct_symbols = ("US", "BTC", "ETH", "XBT", "NAS", "UK", "GER", "JP")
        if any(symbol.startswith(prefix) for prefix in direct_symbols) or symbol.endswith("IDX"):
            return sl_distance * symbol_info.contract_size
        # For forex and gold: use pip-based calculation
        pip_move = sl_distance / max(symbol_info.pip_value, 1e-10)
        return pip_move * symbol_info.pip_value * symbol_info.contract_size

    def _get_cached_kelly_fraction(self, symbol: str) -> float | None:
        try:
            with sqlite3.connect(self._db_path) as conn:
                row = conn.execute(
                    "SELECT kelly_fraction FROM kelly_cache WHERE symbol = ?",
                    (symbol,),
                ).fetchone()
            if not row:
                return None
            value = float(row[0] or 0.0)
            if value <= 0:
                return None
            return value
        except sqlite3.Error:
            return None
