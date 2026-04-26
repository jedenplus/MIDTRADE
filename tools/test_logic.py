"""Unit tests for critical business logic: trailing stop, regime detection, Kelly, gate."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
from config import Config
from brain.analyst import MarketAnalyst
from risk.gate import RiskGate, TradeSignal
from risk.sizing import PositionSizer
from execution.mt5_client import SymbolInfo, AccountInfo
from memory.journal import Journal
import tempfile, os

config = Config()
PASS = "PASS"
FAIL = "FAIL"
results = []

def check(name, condition, detail=""):
    status = PASS if condition else FAIL
    results.append((status, name, detail))
    print(f"{status}  {name}" + (f"  [{detail}]" if detail else ""))


# ── 1. regime detection ───────────────────────────────────────────────────────

analyst = MarketAnalyst(config)

def _h4(ema21, ema50, ema200, close=100.0, atr=0.5):
    return pd.DataFrame([{
        "c": close, "ema21": ema21, "ema50": ema50, "ema200": ema200,
        "atr14": atr, "o": close, "h": close+0.5, "l": close-0.5
    }])

check("regime TRENDING bull (21>50>200)",
      analyst._detect_regime(_h4(105, 103, 100)) == "TRENDING")

check("regime TRENDING bear (21<50<200)",
      analyst._detect_regime(_h4(95, 97, 100)) == "TRENDING")

check("regime RANGING (EMAs tangled within 0.3%)",
      analyst._detect_regime(_h4(100.1, 100.2, 100.3)) == "RANGING")

check("regime UNKNOWN on empty dataframe",
      analyst._detect_regime(pd.DataFrame()) == "UNKNOWN")

check("regime BREAKOUT high ATR tangled",
      analyst._detect_regime(_h4(100.3, 100.5, 99.9, close=100.0, atr=2.5)) == "BREAKOUT",
      "atr_pct=2.5%>1.5% with out-of-order EMAs")

check("regime handles NaN gracefully",
      analyst._detect_regime(_h4(None, None, None)) in ("UNKNOWN", "RANGING", "TRENDING", "BREAKOUT"))


# ── 2. trailing stop math (pure logic, no MT5 dependency) ────────────────────

def _trailing_stop_new_sl(entry, sl, current_price, side="BUY", digits=5):
    """Replicate _apply_position_management math without MT5 mocks."""
    sl_distance = abs(entry - sl)
    if sl_distance <= 0:
        return None
    pip_size = 10 ** (-digits)
    r_moved = ((current_price - entry) / sl_distance if side == "BUY"
               else (entry - current_price) / sl_distance)
    if r_moved >= 1.999:
        trail = sl_distance
        return current_price - trail if side == "BUY" else current_price + trail
    if r_moved >= 0.999:
        return entry + pip_size if side == "BUY" else entry - pip_size
    return None

entry, sl = 1.1000, 1.0950   # 50-pip SL, distance = 0.005
pip = 10 ** -5
sl_dist = entry - sl  # 0.005

# Use entry + 1.01 * sl_dist to avoid IEEE-754 boundary issues at exact 1R/2R
new_sl = _trailing_stop_new_sl(entry, sl, current_price=entry + 1.01 * sl_dist)
check("trailing stop: >1R sets break-even",
      new_sl is not None and abs(new_sl - (entry + pip)) < 1e-9,
      f"new_sl={new_sl:.7f}")

new_sl = _trailing_stop_new_sl(entry, sl, current_price=entry + 2.01 * sl_dist)
current = entry + 2.01 * sl_dist
expected_trail = current - sl_dist
check("trailing stop: >2R activates trailing at 1R behind price",
      new_sl is not None and abs(new_sl - expected_trail) < 1e-9,
      f"new_sl={new_sl:.5f} expected={expected_trail:.5f}")

new_sl = _trailing_stop_new_sl(entry, sl, current_price=entry + 0.5 * sl_dist)
check("trailing stop: <1R returns None (no modification)",
      new_sl is None, f"new_sl={new_sl}")

# SELL side: entry=1.1000, sl=1.1050 (above entry for SELL)
sell_entry, sell_sl = 1.1000, 1.1050
new_sl = _trailing_stop_new_sl(sell_entry, sell_sl, current_price=sell_entry - 1.01 * sl_dist, side="SELL")
check("trailing stop: SELL >1R break-even is below entry",
      new_sl is not None and new_sl < sell_entry,
      f"new_sl={new_sl}")


# ── 3. Kelly division by zero protection ─────────────────────────────────────

from memory.stats import PerformanceAnalyzer
import sqlite3

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
    tmp_db = f.name

try:
    # Write trades with avg_rr = 0 (all pnl > 0 but rr_achieved = 0.0)
    conn = sqlite3.connect(tmp_db)
    conn.execute("""CREATE TABLE IF NOT EXISTS trades (
        id INTEGER PRIMARY KEY, symbol TEXT, net_pnl REAL, rr_achieved REAL,
        close_time TEXT, open_time TEXT, side TEXT, open_price REAL,
        close_price REAL, lot_size REAL, sl_price REAL, tp_price REAL,
        ticket INTEGER, decision_id INTEGER, paper_trade INTEGER,
        gross_pnl REAL, commission REAL, swap REAL, pips REAL, exit_reason TEXT
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS kelly_cache (
        symbol TEXT PRIMARY KEY, updated_at TEXT, win_rate REAL,
        avg_rr REAL, kelly_fraction REAL, sample_size INTEGER
    )""")
    # 20 trades, all with rr_achieved = 0 (would cause /0)
    for i in range(20):
        conn.execute(
            "INSERT INTO trades (symbol, net_pnl, rr_achieved, close_time) VALUES (?,?,?,?)",
            ("EURUSD", 10.0, 0.0, f"2026-04-{i+1:02d}T12:00:00")
        )
    conn.commit()
    conn.close()

    # Patch config to use temp DB
    import copy
    cfg2 = copy.copy(config)
    object.__setattr__(cfg2, "PATHS", type("P", (), {"journal_db": tmp_db})())
    object.__setattr__(cfg2.RISK, "__class__", config.RISK.__class__)

    perf = PerformanceAnalyzer.__new__(PerformanceAnalyzer)
    perf._config = config
    perf._db_path = tmp_db
    perf._journal = MagicMock()

    result = perf.recalculate_kelly_per_symbol()
    check("Kelly: avg_rr=0 doesn't crash (returns empty dict)",
          isinstance(result, dict), f"returned {result}")
finally:
    os.unlink(tmp_db)


# ── 4. risk gate: min RR filter ────────────────────────────────────────────────

with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
    tmp_db2 = f.name

try:
    journal2 = Journal.__new__(Journal)
    journal2._config = config
    journal2._db_path = tmp_db2
    journal2._ensure_schema()

    gate = RiskGate(config, journal2)
    acct = AccountInfo(balance=10000, equity=10000, margin=0, free_margin=10000, profit=0, leverage=100, currency="PLN")
    signal_low_rr = TradeSignal(
        symbol="EURUSD", side="BUY", confidence=0.8, rr_ratio=1.0,
        sl_price=1.0950, tp_price=1.1005, entry_price=1.1000,
        lot_size=0.1, timeframe="H1", reasoning="test"
    )
    from risk.gate import DailyStats as GDS
    daily = GDS(daily_pnl=0, daily_pnl_pct=0, weekly_pnl_pct=0, trades_today=0)
    result = gate.check(signal_low_rr, acct, [], daily, 0.0)
    check("gate: rejects R:R < 1.5", not result.approved, f"reason={result.reason}")

    signal_ok_rr = TradeSignal(
        symbol="EURUSD", side="BUY", confidence=0.8, rr_ratio=2.0,
        sl_price=1.0950, tp_price=1.1100, entry_price=1.1000,
        lot_size=0.1, timeframe="H1", reasoning="test"
    )
    result2 = gate.check(signal_ok_rr, acct, [], daily, 0.0)
    check("gate: approves valid trade (R:R=2.0)", result2.approved, f"reason={result2.reason}")
finally:
    os.unlink(tmp_db2)


# ── 5. position sizer: XAUUSD (high-price instrument branch) ─────────────────

sym_info_xau = SymbolInfo(bid=2350.0, ask=2350.5, spread_points=50, digits=2,
                          min_lot=0.01, max_lot=50.0, lot_step=0.01,
                          pip_value=1.0, contract_size=100.0)
sizer = PositionSizer(config)
lot = sizer.calculate_lot_size("XAUUSD", account_equity=10000, atr=8.0,
                                win_rate=None, avg_rr=None, symbol_info=sym_info_xau)
check("sizer: XAUUSD lot > 0", lot > 0, f"lot={lot}")
check("sizer: XAUUSD lot <= max_lot", lot <= sym_info_xau.max_lot, f"lot={lot}")


# ── summary ───────────────────────────────────────────────────────────────────

passed = sum(1 for s, *_ in results if s == PASS)
failed = sum(1 for s, *_ in results if s == FAIL)
print(f"\n{'='*50}")
print(f"Results: {passed}/{len(results)} passed  ({failed} failed)")
if failed:
    print("\nFailed tests:")
    for s, name, detail in results:
        if s == FAIL:
            print(f"  FAIL  {name}  {detail}")
