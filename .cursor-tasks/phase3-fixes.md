# MIDTRADE — Phase 3 Fixes + OANDA TMS Configuration
# Apply before smoke test

---

## FIX 1: orchestrator.py — broker_symbol in MT5 calls (CRITICAL)

In `_process_instrument()`, four calls use `symbol` (logical name) instead of
`broker_symbol` (broker-specific MT5 name). This breaks when broker names differ.

Find these four lines and replace:

```python
# BEFORE (wrong — uses logical name):
h4_df = self._mt5.get_ohlcv(symbol, "H4", int(self._config.TIMEFRAMES["bias_bars"]), self._config.INDICATORS)
h1_df = self._mt5.get_ohlcv(symbol, "H1", int(self._config.TIMEFRAMES["entry_bars"]), self._config.INDICATORS)
sym_info = self._mt5.symbol_info(symbol)
order_result = self._mt5.place_order(
    symbol=symbol,

# AFTER (correct — uses broker symbol for all MT5 calls):
h4_df = self._mt5.get_ohlcv(broker_symbol, "H4", int(self._config.TIMEFRAMES["bias_bars"]), self._config.INDICATORS)
h1_df = self._mt5.get_ohlcv(broker_symbol, "H1", int(self._config.TIMEFRAMES["entry_bars"]), self._config.INDICATORS)
sym_info = self._mt5.symbol_info(broker_symbol)
order_result = self._mt5.place_order(
    symbol=broker_symbol,
```

All journal calls (`log_decision`, `log_trade_open`) keep `symbol=symbol` (logical name) — do NOT change those.

---

## FIX 2: config.py — OANDA TMS symbol map + MT5 path

### Step 1 — Add OANDA_TMS to BROKER_SYMBOL_MAPS

In `config.py`, find `BROKER_SYMBOL_MAPS` dict and add/replace the `"OANDA_TMS"` entry.

**Important**: OANDA TMS MT5 uses standard naming without underscores for most pairs.
The exact names must be confirmed by running `python tools/verify_symbols.py` after applying
this fix — the map below is the most likely starting point based on OANDA TMS MT5 conventions.

```python
BROKER_SYMBOL_MAPS = {
    "OANDA_TMS": {
        "XAUUSD": "XAUUSD",        # Gold — standard, very likely correct
        "US500":  "US500",          # S&P 500 CFD — verify, may be "SPX500" or "US500.cash"
        "USOIL":  "USOIL",          # WTI Crude — verify, may be "OIL.WTI" or "USOil"
        "EURUSD": "EURUSD",         # Euro/USD — standard, very likely correct
        "USDJPY": "USDJPY",         # USD/Yen — standard, very likely correct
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

### Step 2 — Update .env.example

Add MT5_PATH for OANDA TMS terminal:

```
BROKER_NAME=OANDA_TMS
MT5_PATH=C:\Program Files\OANDA TMS MT5 Terminal\terminal64.exe
```

User must copy `.env.example` → `.env` and fill in MT5_LOGIN, MT5_PASSWORD, MT5_SERVER.

---

## FIX 3: tools/verify_symbols.py — run after fixes applied

This script connects to MT5 and checks which symbol names actually work.
Run it before the full smoke test:

```
cd C:\Users\win\Documents\Claude\Projects\MIDTRADE
python tools/verify_symbols.py
```

Expected output format:
```
Broker: OANDA_TMS | Terminal: C:\Program Files\OANDA TMS MT5 Terminal\terminal64.exe
Connecting to MT5...

XAUUSD   → "XAUUSD"   [OK]   bid=3320.45
US500    → "US500"    [FAIL] symbol not found
US500    → trying "SPX500"... [OK]   bid=5612.1
USOIL    → "USOIL"   [OK]   bid=62.84
EURUSD   → "EURUSD"  [OK]   bid=1.08412
USDJPY   → "USDJPY"  [OK]   bid=142.310

Suggested symbol_map corrections:
  "US500": "SPX500"    ← update BROKER_SYMBOL_MAPS["OANDA_TMS"]
```

If any symbol shows [FAIL], the script should automatically try common aliases:
- US500: try "SPX500", "US500.cash", "NAS100" (unlikely but check)
- USOIL: try "OIL.WTI", "USOil", "WTICOUSD", "CL.NYMEX"
- XAUUSD: try "XAU/USD", "GOLD"
- EURUSD: try "EUR/USD"
- USDJPY: try "USD/JPY"

After running: update `BROKER_SYMBOL_MAPS["OANDA_TMS"]` in `config.py` with confirmed names.

---

## After all fixes — smoke test sequence

```bash
# 1. Verify symbols (MT5 must be running and logged in to demo)
python tools/verify_symbols.py

# 2. Update BROKER_SYMBOL_MAPS if needed based on output above

# 3. Confirm .env has:
#    PAPER_TRADING=true
#    BROKER_NAME=OANDA_TMS
#    MT5_PATH=C:\Program Files\OANDA TMS MT5 Terminal\terminal64.exe
#    MT5_LOGIN=<demo account number>
#    MT5_PASSWORD=<demo password>
#    MT5_SERVER=<OANDA TMS server name, e.g. "OANDA-Demo-1">
#    ANTHROPIC_API_KEY=<key>

# 4. For immediate test (don't wait for :05), temporarily patch orchestrator:
#    Change CronTrigger(minute=5) to CronTrigger(minute="*")
#    Run for 2-3 minutes, verify journal.db gets rows, then revert

# 5. Start
python orchestrator.py
```

Verify in `midtrade.log`:
- "MT5 connected | account equity=..."
- Per instrument: either "→ HOLD" or "→ GATE REJECTED" or "→ ORDER PLACED (paper)"
- No unhandled exceptions

Verify in `memory/journal.db` (use any SQLite viewer):
- `decisions` table has rows with symbol, signal, confidence, reasoning
- gate_result populated (APPROVED / REJECTED: ...)
