"""Synchronous MetaTrader 5 client wrapper used by execution layer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

import pandas as pd
import pandas_ta as ta

from config import Config

try:
    import MetaTrader5 as mt5
except ImportError as exc:  # pragma: no cover - environment dependent
    mt5 = None
    MT5_IMPORT_ERROR = (
        "MetaTrader5 package is unavailable. Install MetaTrader 5 terminal on Windows and "
        "ensure `MetaTrader5` Python package is installed."
    )
    _MT5_IMPORT_EXCEPTION = exc
else:
    MT5_IMPORT_ERROR = ""
    _MT5_IMPORT_EXCEPTION = None


LOGGER = logging.getLogger(__name__)

TIMEFRAME_MAP: dict[str, int] = {
    "M1": mt5.TIMEFRAME_M1 if mt5 else 1,
    "M5": mt5.TIMEFRAME_M5 if mt5 else 5,
    "M15": mt5.TIMEFRAME_M15 if mt5 else 15,
    "M30": mt5.TIMEFRAME_M30 if mt5 else 30,
    "H1": mt5.TIMEFRAME_H1 if mt5 else 60,
    "H4": mt5.TIMEFRAME_H4 if mt5 else 240,
    "D1": mt5.TIMEFRAME_D1 if mt5 else 1440,
}


class MT5Error(Exception):
    """Raised when MT5 operations fail."""


@dataclass(frozen=True)
class AccountInfo:
    balance: float
    equity: float
    margin: float
    free_margin: float
    profit: float
    leverage: int
    currency: str


@dataclass(frozen=True)
class SymbolInfo:
    bid: float
    ask: float
    spread_points: float
    digits: int
    min_lot: float
    lot_step: float
    max_lot: float
    pip_value: float
    contract_size: float


@dataclass(frozen=True)
class Position:
    ticket: int
    symbol: str
    side: str
    volume: float
    entry_price: float
    sl: float | None
    tp: float | None
    profit: float
    swap: float
    commission: float


@dataclass(frozen=True)
class Order:
    ticket: int
    symbol: str
    side: str
    volume: float
    price: float
    sl: float | None
    tp: float | None
    status: str


@dataclass(frozen=True)
class OrderResult:
    success: bool
    ticket: int | None
    message: str
    paper_trade: bool


@dataclass(frozen=True)
class ClosedTrade:
    position_id: int
    ticket: int
    symbol: str
    side: str
    volume: float
    open_price: float
    close_price: float
    net_pnl: float
    open_time: datetime
    close_time: datetime


class MT5Client:
    """Small adapter around MetaTrader5 module with typed outputs."""

    def __init__(self, config: Config):
        self._config = config
        self._connected = False

    def connect(self) -> bool:
        self._assert_mt5_installed()
        login = int(self._config.MT5_LOGIN) if self._config.MT5_LOGIN else None
        password = self._config.MT5_PASSWORD or None
        server = self._config.MT5_SERVER or None
        path = self._config.MT5_PATH or None

        # Try 1: attach to already-running terminal via IPC — NO credentials passed.
        # Passing login/server to a running terminal triggers re-auth which times out.
        connected = mt5.initialize()
        if not connected:
            # Try 2: cold-start via explicit path with credentials (terminal not running).
            LOGGER.info("IPC attach failed, trying cold start with path: %s", path)
            connected = mt5.initialize(
                path=path, login=login, password=password, server=server
            )
        if not connected:
            code, message = mt5.last_error()
            raise MT5Error(f"MT5 initialize failed [{code}]: {message}")
        self._connected = True
        return True

    def disconnect(self) -> None:
        if mt5:
            mt5.shutdown()
        self._connected = False

    def account_info(self) -> AccountInfo:
        try:
            self._ensure_connected()
            info = mt5.account_info()
            if info is None:
                self._raise_last_error("Unable to fetch account info")
            return AccountInfo(
                balance=float(info.balance),
                equity=float(info.equity),
                margin=float(info.margin),
                free_margin=float(info.margin_free),
                profit=float(info.profit),
                leverage=int(info.leverage),
                currency=str(info.currency),
            )
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"account_info failed: {error}") from error

    def symbol_info(self, symbol: str) -> SymbolInfo:
        broker_symbol = self._config.resolve_symbol(symbol)
        try:
            self._ensure_connected()
            tick = mt5.symbol_info_tick(broker_symbol)
            info = mt5.symbol_info(broker_symbol)
            if tick is None or info is None:
                self._raise_last_error(f"Unable to fetch symbol info for {broker_symbol}")
            pip_value = float(info.trade_tick_value or (10 ** -int(info.digits)))
            return SymbolInfo(
                bid=float(tick.bid),
                ask=float(tick.ask),
                spread_points=float((tick.ask - tick.bid) * (10 ** int(info.digits))),
                digits=int(info.digits),
                min_lot=float(info.volume_min),
                lot_step=float(info.volume_step),
                max_lot=float(info.volume_max),
                pip_value=pip_value,
                contract_size=float(info.trade_contract_size or 1.0),
            )
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"symbol_info failed for {broker_symbol}: {error}") from error

    def get_ohlcv(self, symbol: str, timeframe: str, bars: int, indicators: list[str]) -> pd.DataFrame:
        broker_symbol = self._config.resolve_symbol(symbol)
        try:
            self._ensure_connected()
            mt5_tf = TIMEFRAME_MAP.get(timeframe.upper())
            if mt5_tf is None:
                raise MT5Error(f"Unsupported timeframe: {timeframe}")

            rates = mt5.copy_rates_from_pos(broker_symbol, mt5_tf, 0, bars + 1)
            if rates is None or len(rates) < 2:
                self._raise_last_error(f"Unable to fetch candles for {broker_symbol} {timeframe}")

            frame = pd.DataFrame(rates).iloc[1:].copy()
            frame["time"] = pd.to_datetime(frame["time"], unit="s", utc=True)
            frame = frame.rename(
                columns={"open": "o", "high": "h", "low": "l", "close": "c", "tick_volume": "vol"}
            )
            frame = frame[["time", "o", "h", "l", "c", "vol"]]
            self._apply_indicators(frame, indicators)
            return frame.reset_index(drop=True)
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"get_ohlcv failed for {broker_symbol}: {error}") from error

    def get_positions(self, symbol: str | None = None) -> list[Position]:
        broker_symbol = self._config.resolve_symbol(symbol) if symbol else None
        try:
            self._ensure_connected()
            rows = mt5.positions_get(symbol=broker_symbol) if broker_symbol else mt5.positions_get()
            if rows is None:
                self._raise_last_error("Unable to fetch positions")
            positions: list[Position] = []
            for row in rows:
                positions.append(
                    Position(
                        ticket=int(row.ticket),
                        symbol=str(row.symbol),
                        side="BUY" if int(row.type) == mt5.POSITION_TYPE_BUY else "SELL",
                        volume=float(row.volume),
                        entry_price=float(row.price_open),
                        sl=float(row.sl) if row.sl else None,
                        tp=float(row.tp) if row.tp else None,
                        profit=float(row.profit),
                        swap=float(row.swap),
                        commission=float(getattr(row, "commission", 0.0)),
                    )
                )
            return positions
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"get_positions failed: {error}") from error

    def get_orders(self, symbol: str | None = None) -> list[Order]:
        broker_symbol = self._config.resolve_symbol(symbol) if symbol else None
        try:
            self._ensure_connected()
            rows = mt5.orders_get(symbol=broker_symbol) if broker_symbol else mt5.orders_get()
            if rows is None:
                self._raise_last_error("Unable to fetch orders")
            orders: list[Order] = []
            for row in rows:
                orders.append(
                    Order(
                        ticket=int(row.ticket),
                        symbol=str(row.symbol),
                        side="BUY" if int(row.type) in (0, 2, 4) else "SELL",
                        volume=float(row.volume_current),
                        price=float(row.price_open),
                        sl=float(row.sl) if row.sl else None,
                        tp=float(row.tp) if row.tp else None,
                        status=str(row.state),
                    )
                )
            return orders
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"get_orders failed: {error}") from error

    def place_order(
        self,
        symbol: str,
        side: str,
        volume: float,
        order_type: str = "MARKET",
        price: float | None = None,
        sl: float | None = None,
        tp: float | None = None,
        comment: str = "midtrade",
    ) -> OrderResult:
        broker_symbol = self._config.resolve_symbol(symbol)
        try:
            self._ensure_connected()
            if self._config.PAPER_TRADING:
                LOGGER.info("PAPER ORDER %s %s vol=%.2f sl=%s tp=%s", side, broker_symbol, volume, sl, tp)
                return OrderResult(success=True, ticket=None, message="Paper trade logged", paper_trade=True)

            tick = mt5.symbol_info_tick(broker_symbol)
            if tick is None:
                self._raise_last_error(f"Missing tick for {broker_symbol}")
            market_price = float(tick.ask if side.upper() == "BUY" else tick.bid)
            request: dict[str, Any] = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": broker_symbol,
                "volume": volume,
                "type": mt5.ORDER_TYPE_BUY if side.upper() == "BUY" else mt5.ORDER_TYPE_SELL,
                "price": float(price if order_type.upper() != "MARKET" and price else market_price),
                "sl": sl or 0.0,
                "tp": tp or 0.0,
                "deviation": 20,
                "comment": comment,
                "type_filling": mt5.ORDER_FILLING_FOK,
                "type_time": mt5.ORDER_TIME_GTC,
            }
            result = mt5.order_send(request)
            if result is None:
                self._raise_last_error("order_send returned None")
            LOGGER.info("REAL ORDER %s %s vol=%.2f retcode=%s", side, broker_symbol, volume, result.retcode)
            success = int(result.retcode) == mt5.TRADE_RETCODE_DONE
            return OrderResult(
                success=success,
                ticket=int(result.order or 0),
                message=str(result.comment),
                paper_trade=False,
            )
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"place_order failed for {broker_symbol}: {error}") from error

    def close_position(self, ticket: int, volume: float | None = None) -> bool:
        self._ensure_connected()
        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            raise MT5Error(f"Position not found for ticket {ticket}")
        pos = positions[0]
        close_side = "SELL" if int(pos.type) == mt5.POSITION_TYPE_BUY else "BUY"
        result = self.place_order(
            symbol=str(pos.symbol),
            side=close_side,
            volume=float(volume or pos.volume),
            comment=f"close:{ticket}",
        )
        return result.success

    def modify_position(self, ticket: int, sl: float | None = None, tp: float | None = None) -> bool:
        self._ensure_connected()
        rows = mt5.positions_get(ticket=ticket)
        if not rows:
            raise MT5Error(f"Position not found for ticket {ticket}")
        position = rows[0]
        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": int(ticket),
            "symbol": str(position.symbol),
            "sl": float(sl if sl is not None else position.sl),
            "tp": float(tp if tp is not None else position.tp),
        }
        result = mt5.order_send(request)
        if result is None:
            self._raise_last_error("modify position failed")
        return int(result.retcode) == mt5.TRADE_RETCODE_DONE

    def trade_history(self, days: int = 30, symbol: str | None = None) -> list[ClosedTrade]:
        broker_symbol = self._config.resolve_symbol(symbol) if symbol else None
        try:
            self._ensure_connected()
            date_to = datetime.utcnow()
            date_from = date_to - timedelta(days=days)
            deals = mt5.history_deals_get(date_from, date_to, group=broker_symbol if broker_symbol else "*")
            if deals is None:
                self._raise_last_error("Unable to fetch trade history")

            deals_by_position: dict[int, dict[str, Any]] = {}
            for deal in deals:
                position_id = int(deal.position_id or 0)
                if position_id <= 0:
                    continue
                bucket = deals_by_position.setdefault(position_id, {})
                entry_type = int(deal.entry)
                if entry_type == mt5.DEAL_ENTRY_IN:
                    bucket["in"] = deal
                elif entry_type == mt5.DEAL_ENTRY_OUT:
                    bucket["out"] = deal

            history: list[ClosedTrade] = []
            for position_id, pair in deals_by_position.items():
                in_deal = pair.get("in")
                out_deal = pair.get("out")
                if in_deal is None or out_deal is None:
                    continue
                history.append(
                    ClosedTrade(
                        position_id=position_id,
                        ticket=int(out_deal.order or out_deal.ticket),
                        symbol=str(out_deal.symbol),
                        side="BUY" if int(in_deal.type) == mt5.DEAL_TYPE_BUY else "SELL",
                        volume=abs(float(in_deal.volume)),
                        open_price=float(in_deal.price),
                        close_price=float(out_deal.price),
                        net_pnl=float(out_deal.profit + out_deal.commission + out_deal.swap),
                        open_time=datetime.utcfromtimestamp(int(in_deal.time)),
                        close_time=datetime.utcfromtimestamp(int(out_deal.time)),
                    )
                )
            return history
        except MT5Error:
            raise
        except Exception as error:  # noqa: BLE001
            raise MT5Error(f"trade_history failed: {error}") from error

    def _ensure_connected(self) -> None:
        if not self._connected:
            self.connect()

    def _raise_last_error(self, prefix: str) -> None:
        code, message = mt5.last_error() if mt5 else (-1, MT5_IMPORT_ERROR)
        raise MT5Error(f"{prefix} [{code}]: {message}")

    def _assert_mt5_installed(self) -> None:
        if mt5 is None:
            raise MT5Error(MT5_IMPORT_ERROR) from _MT5_IMPORT_EXCEPTION

    def _apply_indicators(self, frame: pd.DataFrame, indicators: list[str]) -> None:
        if "EMA21" in indicators:
            frame["ema21"] = ta.ema(frame["c"], length=21)
        if "EMA50" in indicators:
            frame["ema50"] = ta.ema(frame["c"], length=50)
        if "EMA200" in indicators:
            frame["ema200"] = ta.ema(frame["c"], length=200)
        if "RSI14" in indicators:
            frame["rsi14"] = ta.rsi(frame["c"], length=14)
        if "MACD" in indicators:
            macd = ta.macd(frame["c"])
            frame["macd"] = macd["MACD_12_26_9"]
            frame["macd_signal"] = macd["MACDs_12_26_9"]
            frame["macd_hist"] = macd["MACDh_12_26_9"]
        if "ATR14" in indicators:
            frame["atr14"] = ta.atr(frame["h"], frame["l"], frame["c"], length=14)
        if "BB" in indicators:
            bb = ta.bbands(frame["c"], length=20)
            frame["bb_low"] = bb["BBL_20_2.0"]
            frame["bb_mid"] = bb["BBM_20_2.0"]
            frame["bb_high"] = bb["BBU_20_2.0"]
