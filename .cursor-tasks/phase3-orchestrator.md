# MIDTRADE — Phase 3: Orchestrator
# Prerequisites: Phase 1 (+ fixes) + Phase 2 fully applied and compiling

---

## TASK 3-A: Fix analyst.py — inject live context

### Problem
In `brain/analyst.py`, `analyze()` formats the prompt with hardcoded values:
```python
open_positions_count=0,
daily_pnl_pct=0.0,
```

### Change
Add two parameters to `analyze()` signature:
```python
def analyze(
    self,
    instrument: dict,
    market_data: MarketData,
    briefing: SessionBriefing,
    account: AccountInfo,
    rolling_stats: RollingStats,
    open_positions_count: int = 0,       # NEW
    daily_pnl_pct: float = 0.0,          # NEW
) -> AnalysisResult:
```
Pass them into the prompt `.format()` call.

---

## TASK 3-B: orchestrator.py — Main loop

File: `orchestrator.py`

This is the heart of MIDTRADE. Ties all modules together. Uses APScheduler for scheduling.

### Imports and initialization

```python
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
```

Class: `Orchestrator`

Constructor: `__init__(self)`
- Creates `Config()`
- Creates `Journal(config)`
- Creates `MT5Client(config)`
- Creates `KnowledgeGatherer(config)`
- Creates `MarketAnalyst(config)`
- Creates `PositionSizer(config)`
- Creates `RiskGate(config, journal)`
- Creates `BlockingScheduler(timezone="UTC")`
- Sets up logging (see TASK 3-C)

### Scheduler jobs

Register three jobs:

**Job 1 — Hourly market scan**
`CronTrigger(minute=5)` — runs at :05 of every hour (gives MT5 time to close candle)
Calls: `self.run_hourly_scan()`

**Job 2 — Position monitor**
`CronTrigger(minute="*/15")` — every 15 minutes
Calls: `self.run_position_monitor()`

**Job 3 — Daily stats update**
`CronTrigger(hour=21, minute=55, timezone="UTC")` — 5 min before forex day close
Calls: `self.update_daily_stats()`

Start scheduler with: `self._scheduler.start()`

---

### Method: `run_hourly_scan(self) -> None`

This is the main trading decision loop. Runs once per hour.

Steps (in order):

**Step 1 — Connect and get account state**
```python
account = self._mt5.account_info()
```
If MT5Error → log error, return early (do not crash scheduler).

**Step 2 — Get daily stats and check kill switches**
```python
daily_stats = self._journal.get_daily_stats()
```
If `daily_stats.daily_pnl_pct <= -config.RISK.max_daily_drawdown_pct`:
  → log "Daily drawdown limit hit — skipping scan"
  → return early

**Step 3 — Get all open positions**
```python
open_positions = self._mt5.get_positions()
```

**Step 4 — Compute current open risk percentage**
For each position with `sl` set:
```python
sl_distance = abs(pos.entry_price - pos.sl)
sym_info = self._mt5.symbol_info(pos.symbol)
risk_usd = sl_distance * pos.volume * sym_info.contract_size
# Normalize: for forex pairs price risk needs pip adjustment
# Simple safe approximation: risk_usd / account.equity
```
Sum all `risk_usd / account.equity` → `current_open_risk_pct: float`

**Step 5 — Get session briefing (once per scan, not per instrument)**
```python
symbols = [self._config.resolve_symbol(i["symbol"]) for i in self._config.INSTRUMENTS]
briefing = self._knowledge.get_session_briefing(symbols)
```
On any exception → use empty `SessionBriefing` (do not skip scan).

**Step 6 — For each instrument, run analysis and decision**
```python
for instrument in self._config.INSTRUMENTS:
    self._process_instrument(
        instrument, account, open_positions,
        daily_stats, briefing, current_open_risk_pct
    )
```

---

### Method: `_process_instrument(self, instrument, account, open_positions, daily_stats, briefing, current_open_risk_pct) -> None`

**Step 1 — Check session hours**
```python
now_utc_hour = datetime.utcnow().hour
if not (instrument["session_start_utc"] <= now_utc_hour < instrument["session_end_utc"]):
    return  # outside trading session for this instrument
```

**Step 2 — Check news block**
```python
broker_symbol = self._config.resolve_symbol(instrument["symbol"])
if broker_symbol in briefing.news_blocked_symbols:
    LOGGER.info("%s blocked by news event", broker_symbol)
    return
```

**Step 3 — Fetch market data**
```python
h4_df = self._mt5.get_ohlcv(broker_symbol, "H4", self._config.TIMEFRAMES["bias_bars"], self._config.INDICATORS)
h1_df = self._mt5.get_ohlcv(broker_symbol, "H1", self._config.TIMEFRAMES["entry_bars"], self._config.INDICATORS)
```
On MT5Error → log and skip instrument.

**Step 4 — Check ATR filter**
```python
current_atr = float(h1_df["atr14"].iloc[-1])
if current_atr < instrument["min_atr_filter"]:
    LOGGER.info("%s ATR %.5f below minimum — market too quiet", broker_symbol, current_atr)
    return
```

**Step 5 — Get rolling stats for this symbol**
```python
rolling_stats = self._journal.get_rolling_stats(symbol=instrument["symbol"])
```

**Step 6 — Compute open positions count and daily P&L for this scan**
```python
open_count = len(open_positions)
daily_pnl_pct = daily_stats.daily_pnl_pct
```

**Step 7 — Run Claude analysis**
```python
market_data = MarketData(symbol=broker_symbol, h4_df=h4_df, h1_df=h1_df, current_atr=current_atr)
result = self._analyst.analyze(
    instrument=instrument,
    market_data=market_data,
    briefing=briefing,
    account=account,
    rolling_stats=rolling_stats,
    open_positions_count=open_count,
    daily_pnl_pct=daily_pnl_pct,
)
```

**Step 8 — Log the decision regardless of outcome**
```python
decision_id = self._journal.log_decision(
    symbol=instrument["symbol"],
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
```

**Step 9 — If HOLD, stop here**
```python
if result.signal == "HOLD":
    LOGGER.info("%s → HOLD | %s", broker_symbol, result.hold_reason)
    return
```

**Step 10 — Calculate lot size**
```python
win_rate = rolling_stats.win_rate if rolling_stats.sufficient_data else None
avg_rr = rolling_stats.avg_rr if rolling_stats.sufficient_data else None
sym_info = self._mt5.symbol_info(broker_symbol)
lot_size = self._sizer.calculate_lot_size(
    symbol=instrument["symbol"],
    account_equity=account.equity,
    atr=current_atr,
    win_rate=win_rate,
    avg_rr=avg_rr,
    symbol_info=sym_info,
)
```

**Step 11 — Build TradeSignal**
```python
signal = TradeSignal(
    symbol=broker_symbol,
    side=result.signal,          # "BUY" or "SELL"
    confidence=result.confidence,
    rr_ratio=result.rr_ratio or 0.0,
    sl_price=result.sl_price or 0.0,
    tp_price=result.tp_price or 0.0,
    entry_price=result.entry_price or (sym_info.ask if result.signal == "BUY" else sym_info.bid),
    lot_size=lot_size,
    timeframe="H1",
    reasoning=result.reasoning,
)
```

**Step 12 — Run risk gate**
```python
gate = self._gate.check(
    signal=signal,
    account=account,
    open_positions=open_positions,
    daily_stats=DailyStats(
        daily_pnl=daily_stats.daily_pnl,
        daily_pnl_pct=daily_stats.daily_pnl_pct,
        weekly_pnl_pct=daily_stats.weekly_pnl_pct,
        trades_today=daily_stats.trades_today,
    ),
    current_open_risk_pct=current_open_risk_pct,
)
```

Update journal with gate result:
```python
# Update the decision record — add a method to Journal: update_decision_gate(id, gate_result, lot_size, sl, tp, entry)
self._journal.update_decision_gate(
    decision_id=decision_id,
    gate_result="APPROVED" if gate.approved else f"REJECTED: {gate.reason}",
    lot_size=signal.lot_size,
    sl_price=signal.sl_price,
    tp_price=signal.tp_price,
    entry_price=signal.entry_price,
)
```

If not approved:
```python
LOGGER.info("%s → GATE REJECTED: %s", broker_symbol, gate.reason)
return
```

**Step 13 — Execute order**
```python
order_result = self._mt5.place_order(
    symbol=broker_symbol,
    side=signal.side,
    volume=signal.lot_size,
    sl=signal.sl_price,
    tp=signal.tp_price,
    comment="midtrade",
)
```

If success:
```python
self._journal.log_trade_open(
    ticket=order_result.ticket or 0,
    decision_id=decision_id,
    symbol=instrument["symbol"],
    side=signal.side,
    open_price=signal.entry_price,
    lot_size=signal.lot_size,
    sl_price=signal.sl_price,
    tp_price=signal.tp_price,
    paper_trade=self._config.PAPER_TRADING,
)
LOGGER.info("%s → ORDER PLACED | %s %.2f lots | SL=%.5f TP=%.5f",
    broker_symbol, signal.side, signal.lot_size, signal.sl_price, signal.tp_price)
```

---

### Method: `run_position_monitor(self) -> None`

Checks open positions and manages trailing stops. Runs every 15 minutes.

For each open position:

1. Get current price from `mt5.symbol_info(pos.symbol)` 
2. Load the original trade from journal (by ticket) to get original SL distance (1R)
3. Calculate distance moved in R:
   ```
   if BUY: r_moved = (current_bid - open_price) / original_sl_distance
   if SELL: r_moved = (open_price - current_ask) / original_sl_distance
   ```
4. **Breakeven rule**: if `r_moved >= 1.0` and current SL is still below entry (for BUY) → move SL to entry + 1 pip (breakeven)
5. **Trailing rule**: if `r_moved >= 2.0` → trail SL by ATR×1.0 behind current price
6. If SL was modified → call `mt5.modify_position(ticket, sl=new_sl)`

Also: detect closed positions by comparing journal open trades against live MT5 positions.
If a trade is in journal as open but not in MT5 → it was closed (TP/SL hit or manual).
Reconstruct close data from `mt5.trade_history(days=1)` and call `journal.log_trade_close()`.

Exit reason heuristic:
- close_price near tp_price (within 3 pips) → "TP_HIT"
- close_price near sl_price (within 3 pips) → "SL_HIT"
- otherwise → "MANUAL"

---

### Method: `update_daily_stats(self) -> None`

Called daily at 21:55 UTC.

```python
account = self._mt5.account_info()
today = date.today().isoformat()

# Query today's closed trades from MT5 history
closed_today = self._mt5.trade_history(days=1)
wins = [t for t in closed_today if t.net_pnl > 0]
losses = [t for t in closed_today if t.net_pnl <= 0]
net_pnl = sum(t.net_pnl for t in closed_today)
```

Upsert into `daily_stats` table (INSERT OR REPLACE):
```python
self._journal.upsert_daily_stats(
    date=today,
    starting_equity=account.balance,   # approximate (balance is more stable than equity)
    ending_equity=account.equity,
    trades_count=len(closed_today),
    wins=len(wins),
    losses=len(losses),
    net_pnl=net_pnl,
)
```

Add `upsert_daily_stats()` method to `Journal` class.

---

## TASK 3-C: Logging setup

Add `setup_logging()` function at top of `orchestrator.py`:

```python
def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s UTC | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler("midtrade.log", encoding="utf-8"),
        ],
    )
```

---

## TASK 3-D: Entry point

At bottom of `orchestrator.py`:

```python
def main() -> None:
    setup_logging()
    LOGGER.info("MIDTRADE starting — paper_trading=%s", Config().PAPER_TRADING)
    orchestrator = Orchestrator()
    try:
        orchestrator.start()
    except (KeyboardInterrupt, SystemExit):
        LOGGER.info("MIDTRADE shutting down")

if __name__ == "__main__":
    main()
```

`Orchestrator.start()` method:
```python
def start(self) -> None:
    self._mt5.connect()
    LOGGER.info("MT5 connected | account equity=%.2f", self._mt5.account_info().equity)
    self._scheduler.start()   # blocking call — runs until KeyboardInterrupt
```

---

## TASK 3-E: memory/journal.py — two missing methods

Add to `Journal` class:

### `update_decision_gate(self, decision_id: int, gate_result: str, lot_size: float, sl_price: float, tp_price: float, entry_price: float) -> None`
```sql
UPDATE decisions
SET gate_result=?, lot_size=?, sl_price=?, tp_price=?, entry_price=?
WHERE id=?
```

### `upsert_daily_stats(self, date: str, starting_equity: float, ending_equity: float, trades_count: int, wins: int, losses: int, net_pnl: float) -> None`
```sql
INSERT INTO daily_stats (date, starting_equity, ending_equity, trades_count, wins, losses, net_pnl)
VALUES (?,?,?,?,?,?,?)
ON CONFLICT(date) DO UPDATE SET
  ending_equity=excluded.ending_equity,
  trades_count=excluded.trades_count,
  wins=excluded.wins,
  losses=excluded.losses,
  net_pnl=excluded.net_pnl
```

---

## After Phase 3 — Smoke test (paper mode)

1. Set `.env`: `PAPER_TRADING=true`, fill MT5 credentials for OANDA/TMS demo
2. Run: `python orchestrator.py`
3. Expected on first run:
   - MT5 connects successfully
   - Hourly scan fires at :05 (or trigger manually by changing cron to `minute="*"` temporarily)
   - For each instrument: fetches OHLCV, calls Claude, logs decision to journal.db
   - No real orders placed (paper mode)
   - Log file `midtrade.log` created with structured output
4. Inspect `memory/journal.db` with any SQLite viewer — decisions table should have rows

If smoke test passes → Phase 4 (learning + weekend intelligence).
