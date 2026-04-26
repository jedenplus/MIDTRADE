# MIDTRADE — Phase 1 Fixes
# Apply before starting Phase 2

---

## FIX 1: config.py — Broker symbol mapping

### Problem
Instrument names vary between brokers:
- OANDA: `XAUUSD`, `SPX500_USD`, `WTICOUSD`, `EUR_USD`, `USD_JPY`
- TMS: `XAUUSD`, `US500`, `OIL`, `EURUSD`, `USDJPY`
- LHFX (future): different again

Broker switching is a supervisor decision — config must support it without code changes.

### Change to `config.py`

Add a new section `BROKER` to the `Config` dataclass:

```python
@dataclass(frozen=True)
class BrokerConfig:
    name: str = "TMS"           # loaded from env: BROKER_NAME
    symbol_map: dict = field(default_factory=lambda: {})
    # symbol_map maps logical name → broker-specific MT5 symbol
    # e.g. {"XAUUSD": "XAUUSD", "US500": "US500", "USOIL": "OIL", ...}
```

Load `BROKER_NAME` from `.env`. Based on `BROKER_NAME`, populate `symbol_map` from a hardcoded lookup dict:

```python
BROKER_SYMBOL_MAPS = {
    "OANDA": {
        "XAUUSD": "XAUUSD",
        "US500":  "SPX500_USD",
        "USOIL":  "WTICOUSD",
        "EURUSD": "EUR_USD",
        "USDJPY": "USD_JPY",
    },
    "TMS": {
        "XAUUSD": "XAUUSD",
        "US500":  "US500",
        "USOIL":  "OIL",
        "EURUSD": "EURUSD",
        "USDJPY": "USDJPY",
    },
    "LHFX": {
        "XAUUSD": "XAUUSD",
        "US500":  "US500.cash",
        "USOIL":  "USOIL",
        "EURUSD": "EURUSD",
        "USDJPY": "USDJPY",
    },
}
```

Add a helper method to `Config`:
```python
def resolve_symbol(self, logical_name: str) -> str:
    """Return broker-specific MT5 symbol name for a logical instrument name."""
    return self.BROKER.symbol_map.get(logical_name, logical_name)
```

Add to `.env.example`:
```
BROKER_NAME=TMS
```

---

## FIX 2: risk/sizing.py — `check_account_risk_budget` units

### Problem
Current implementation:
```python
position_risk = abs(position.entry_price - position.sl) * position.volume
```
This gives risk in price units × lots — NOT in account currency. For CFDs the result is meaningless without pip_value and contract_size.

### Change
The method needs `symbol_info` per position to compute correctly. However, `check_account_risk_budget` doesn't currently have access to symbol info.

**Simple safe fix**: change the method signature to accept a `total_open_risk_pct` float that is pre-computed by the caller (orchestrator), who has access to symbol info. Remove the internal calculation entirely.

New signature:
```python
def check_account_risk_budget(
    self,
    current_open_risk_pct: float,   # pre-computed by orchestrator
    new_trade_risk_pct: float,
) -> bool:
    return (current_open_risk_pct + new_trade_risk_pct) <= self._config.RISK.max_account_risk_pct
```

Update `risk/gate.py` accordingly — `RiskGate.check()` must receive `current_open_risk_pct: float` as an additional parameter instead of computing it internally.

Updated `RiskGate.check()` signature:
```python
def check(
    self,
    signal: TradeSignal,
    account: AccountInfo,
    open_positions: list[Position],
    daily_stats: DailyStats,
    current_open_risk_pct: float,   # NEW — computed by orchestrator
) -> GateResult:
```

---

## FIX 3: execution/mt5_client.py — ClosedTrade open/close price

### Problem
In `trade_history()`, both `open_price` and `close_price` are set to `deal.price`. This is wrong — a closing deal only has the close price. The open price must come from the corresponding opening deal or position history.

### Change
In `trade_history()`, fetch deal pairs by `position_id`. For each `position_id`:
- Find the IN deal (entry=0) → open_price, open_time
- Find the OUT deal (entry=1) → close_price, close_time, profit, commission, swap

Match them by `position_id` field. Return only complete pairs (both IN and OUT found).

Update `ClosedTrade` dataclass — add field:
```python
position_id: int
```

---

## After applying fixes

Run:
```
python -m compileall .
```
Confirm no errors before proceeding to Phase 2.
