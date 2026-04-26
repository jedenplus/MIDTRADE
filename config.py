"""Central configuration for MIDTRADE runtime and risk controls."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()

BROKER_SYMBOL_MAPS: dict[str, dict[str, str]] = {
    # OANDA TMS MT5 — forex/CFD use .pro suffix; crypto (BTCUSD) has no suffix
    "OANDA_TMS": {
        "XAUUSD": "GOLD.pro",
        "US500":  "US500.pro",
        "USOIL":  "OILWTI.pro",
        "EURUSD": "EURUSD.pro",
        "USDJPY": "USDJPY.pro",
        "BTCUSD": "BTCUSD",
    },
    "TMS": {
        "XAUUSD": "XAUUSD",
        "US500":  "US500",
        "USOIL":  "OIL",
        "EURUSD": "EURUSD",
        "USDJPY": "USDJPY",
        "BTCUSD": "BTCUSD",
    },
    "LHFX": {
        "XAUUSD": "XAUUSD",
        "US500":  "US500.cash",
        "USOIL":  "USOIL",
        "EURUSD": "EURUSD",
        "USDJPY": "USDJPY",
        "BTCUSD": "BTCUSD",
    },
}


@dataclass(frozen=True)
class RiskConfig:
    """Risk limits and guardrails for trade approval and sizing."""

    max_account_risk_pct: float = 0.06
    max_single_trade_risk_pct: float = 0.01
    max_daily_drawdown_pct: float = 0.03
    max_weekly_drawdown_pct: float = 0.06
    min_rr_ratio: float = 1.5
    atr_sl_multiplier: float = 1.5
    kelly_fraction: float = 0.5
    min_kelly_trades: int = 20
    news_block_minutes: int = 30


@dataclass(frozen=True)
class PathsConfig:
    """Filesystem paths used by local persistence and knowledge base."""

    journal_db: str = "memory/journal.db"
    knowledge_base: str = "knowledge_base/"


@dataclass(frozen=True)
class BrokerConfig:
    """Broker-specific symbol mapping and identity."""

    name: str = field(default_factory=lambda: os.getenv("BROKER_NAME", "TMS").strip().upper() or "TMS")
    symbol_map: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Config:
    """Application configuration composed from defaults and environment."""

    INSTRUMENTS: list[dict[str, str | int | float]] = field(
        default_factory=lambda: [
            {
                "symbol": "XAUUSD",
                "display": "Gold",
                "pip_digits": 2,
                "session_start_utc": 7,
                "session_end_utc": 21,
                "min_atr_filter": 1.0,
            },
            {
                "symbol": "US500",
                "display": "S&P 500",
                "pip_digits": 1,
                "session_start_utc": 13,
                "session_end_utc": 21,
                "min_atr_filter": 2.0,
            },
            {
                "symbol": "USOIL",
                "display": "WTI Crude",
                "pip_digits": 2,
                "session_start_utc": 13,
                "session_end_utc": 21,
                "min_atr_filter": 0.4,
            },
            {
                "symbol": "EURUSD",
                "display": "Euro/USD",
                "pip_digits": 5,
                "session_start_utc": 7,
                "session_end_utc": 21,
                "min_atr_filter": 0.0006,
            },
            {
                "symbol": "USDJPY",
                "display": "USD/Yen",
                "pip_digits": 3,
                "session_start_utc": 0,
                "session_end_utc": 21,
                "min_atr_filter": 0.08,
            },
        ]
    )
    RISK: RiskConfig = field(default_factory=RiskConfig)
    TIMEFRAMES: dict[str, str | int] = field(
        default_factory=lambda: {
            "bias": "H4",
            "entry": "H1",
            "monitor_interval_minutes": 15,
            "bias_bars": 100,
            "entry_bars": 150,
        }
    )
    INDICATORS: list[str] = field(
        default_factory=lambda: ["EMA21", "EMA50", "EMA200", "RSI14", "MACD", "ATR14", "BB"]
    )
    PATHS: PathsConfig = field(default_factory=PathsConfig)
    BROKER: BrokerConfig = field(
        default_factory=lambda: BrokerConfig(
            symbol_map=BROKER_SYMBOL_MAPS.get(
                os.getenv("BROKER_NAME", "TMS").strip().upper() or "TMS",
                BROKER_SYMBOL_MAPS["TMS"],
            )
        )
    )

    MT5_LOGIN: str = field(default_factory=lambda: os.getenv("MT5_LOGIN", ""))
    MT5_PASSWORD: str = field(default_factory=lambda: os.getenv("MT5_PASSWORD", ""))
    MT5_SERVER: str = field(default_factory=lambda: os.getenv("MT5_SERVER", ""))
    MT5_PATH: str = field(default_factory=lambda: os.getenv("MT5_PATH", ""))
    ANTHROPIC_API_KEY: str = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    PAPER_TRADING: bool = field(
        default_factory=lambda: os.getenv("PAPER_TRADING", "true").strip().lower() == "true"
    )

    def resolve_symbol(self, logical_name: str) -> str:
        """Return broker-specific MT5 symbol name for a logical instrument name."""
        return self.BROKER.symbol_map.get(logical_name, logical_name)
