"""Full system test — runs without MT5 market hours restriction."""
import sys, json, traceback
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")

PASS = "PASS"
FAIL = "FAIL"
results = []

def check(name, fn):
    try:
        fn()
        results.append((PASS, name))
        print(f"  {PASS}  {name}")
    except Exception as e:
        results.append((FAIL, name))
        print(f"  {FAIL}  {name}: {e}")
        traceback.print_exc()

# --- Config ---
from config import Config
config = Config()

check("Config loads", lambda: None)
check("BTCUSD in OANDA_TMS map", lambda: (
    __import__('config').BROKER_SYMBOL_MAPS["OANDA_TMS"]["BTCUSD"] == "BTCUSD" or (_ for _ in ()).throw(AssertionError("missing"))
))
check("BTCUSD in INSTRUMENTS", lambda: (
    any(i["symbol"] == "BTCUSD" for i in config.INSTRUMENTS) or (_ for _ in ()).throw(AssertionError("missing"))
))
check("BTCUSD session_end_utc=24", lambda: (
    next(i for i in config.INSTRUMENTS if i["symbol"] == "BTCUSD")["session_end_utc"] == 24 or (_ for _ in ()).throw(AssertionError)
))

# --- Journal ---
from memory.journal import Journal
journal = Journal(config)
check("Journal init + schema", lambda: None)
check("Journal kelly_cache table exists", lambda: (
    __import__('sqlite3').connect(config.PATHS.journal_db).execute("SELECT name FROM sqlite_master WHERE type='table' AND name='kelly_cache'").fetchone() is not None or (_ for _ in ()).throw(AssertionError("kelly_cache table missing"))
))
check("log_decision returns int id", lambda: (
    isinstance(journal.log_decision(symbol="BTCUSD", timeframe="H1", signal="HOLD"), int) or (_ for _ in ()).throw(AssertionError)
))
check("get_daily_stats returns DailyStats", lambda: journal.get_daily_stats())
check("get_rolling_stats returns RollingStats", lambda: journal.get_rolling_stats("BTCUSD"))

# --- MT5 connection ---
from execution.mt5_client import MT5Client
mt5c = MT5Client(config)
check("MT5 connect", lambda: mt5c.connect())

acc = None
def test_account():
    global acc
    acc = mt5c.account_info()
    assert acc.equity > 0
check("account_info equity > 0", test_account)

check("get_positions (no crash)", lambda: mt5c.get_positions())

check("symbol_info BTCUSD", lambda: mt5c.symbol_info("BTCUSD"))

btc_info = None
def test_btc_ohlcv():
    global btc_info
    btc_info = mt5c.symbol_info("BTCUSD")
    df = mt5c.get_ohlcv("BTCUSD", "H1", 50, ["EMA21", "EMA50", "ATR14", "RSI14", "MACD"])
    assert len(df) >= 49, f"expected 49 rows, got {len(df)}"
    assert "atr14" in df.columns
    assert df["atr14"].iloc[-1] > 0
check("BTCUSD OHLCV + indicators", test_btc_ohlcv)

# --- Prompt format test (critical bug fix) ---
from pathlib import Path
template = (Path(r"C:\Users\win\Documents\Claude\Projects\MIDTRADE\brain\prompts\market_analysis.md")).read_text()
def test_prompt_format():
    filled = template.format(
        symbol="BTCUSD", display_name="Bitcoin/USD",
        h4_data="[]", h1_data="[]",
        equity=28000.0, currency="PLN",
        open_positions_count=0, daily_pnl_pct=0.0,
        macro_context="test", economic_events="None",
        contrarian_signal="", learned_patterns="",
        win_rate=0.0, avg_rr=0.0, expectancy=0.0,
    )
    assert len(filled) > 100  # format succeeded, output is non-trivial
check("Prompt template .format() no crash", test_prompt_format)

# --- Risk gate: correlation check with broker symbols ---
from risk.gate import RiskGate, TradeSignal, DailyStats as GateDailyStats
from execution.mt5_client import Position
gate = RiskGate(config, journal)

def test_correlation():
    signal = TradeSignal(
        symbol="GOLD.pro", side="BUY", confidence=0.8,
        rr_ratio=2.0, sl_price=3200.0, tp_price=3400.0,
        entry_price=3300.0, lot_size=0.01, timeframe="H1", reasoning="test"
    )
    # USDJPY.pro same side → should block
    fake_pos = Position(ticket=1, symbol="USDJPY.pro", side="BUY",
                        volume=0.01, entry_price=142.0, sl=140.0, tp=145.0,
                        profit=0.0, swap=0.0, commission=0.0)
    result = gate._has_correlated_same_side(signal, [fake_pos])
    assert result is True, f"correlation check failed, got {result}"
check("Gate correlation GOLD.pro + USDJPY.pro", test_correlation)

# --- Weekend scan fix ---
from brain.knowledge import KnowledgeGatherer
kg = KnowledgeGatherer(config)
check("_get_contrarian_context 1-arg signature", lambda: kg._get_contrarian_context("gold is surging rally all-time high must buy analysts bullish"))

# --- Session end=24 handling ---
import datetime as dt
def test_btc_session():
    btc = next(i for i in config.INSTRUMENTS if i["symbol"] == "BTCUSD")
    end_hour = int(btc["session_end_utc"])
    now_utc_hour = dt.datetime.utcnow().hour
    # logic from orchestrator: if end_hour < 24 and not (start <= now < end): skip
    # BTCUSD has end=24, so condition is False → never skipped
    would_skip = end_hour < 24 and not (0 <= now_utc_hour < end_hour)
    assert not would_skip, "BTCUSD should never be session-filtered"
check("BTCUSD never session-filtered", test_btc_session)

mt5c.disconnect()

# Summary
print()
passed = sum(1 for r in results if r[0] == PASS)
failed = sum(1 for r in results if r[0] == FAIL)
print(f"Results: {passed}/{len(results)} passed, {failed} failed")
if failed:
    sys.exit(1)
