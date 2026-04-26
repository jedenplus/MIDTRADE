# MIDTRADE â€” Cursor Task Instructions
# Project Manager: Claude | Developer: Cursor
# Stack: Python 3.12 | MT5 Python library | Claude API | APScheduler | SQLite
# All paths relative to: C:\Users\win\Documents\Claude\Projects\MIDTRADE\

---

## PHASE 1 â€” Foundation (execute in order)

### TASK 1-A: Project Scaffold + requirements.txt

Create the following directory structure (empty __init__.py in each package):

```
MIDTRADE/
â”śâ”€â”€ orchestrator.py          (empty for now)
â”śâ”€â”€ config.py
â”śâ”€â”€ requirements.txt
â”śâ”€â”€ .env.example
â”śâ”€â”€ brain/
â”‚   â”śâ”€â”€ __init__.py
â”‚   â”śâ”€â”€ analyst.py           (empty for now)
â”‚   â”śâ”€â”€ knowledge.py         (empty for now)
â”‚   â””â”€â”€ prompts/
â”‚       â””â”€â”€ .gitkeep
â”śâ”€â”€ risk/
â”‚   â”śâ”€â”€ __init__.py
â”‚   â”śâ”€â”€ gate.py
â”‚   â””â”€â”€ sizing.py
â”śâ”€â”€ execution/
â”‚   â”śâ”€â”€ __init__.py
â”‚   â””â”€â”€ mt5_client.py
â”śâ”€â”€ memory/
â”‚   â”śâ”€â”€ __init__.py
â”‚   â””â”€â”€ journal.py
â””â”€â”€ knowledge_base/
    â”śâ”€â”€ strategies/
    â”‚   â””â”€â”€ multi_tf_confluence.md   (empty for now)
    â”śâ”€â”€ playbooks/
    â”‚   â””â”€â”€ contrarian_rules.md      (empty for now)
    â””â”€â”€ instruments/
        â”śâ”€â”€ XAUUSD.md
        â”śâ”€â”€ US500.md
        â”śâ”€â”€ USOIL.md
        â”śâ”€â”€ EURUSD.md
        â””â”€â”€ USDJPY.md
```

`requirements.txt` must include:
```
anthropic>=0.40.0
MetaTrader5>=5.0.45
pandas>=2.0.0
pandas-ta>=0.3.14b
APScheduler>=3.10.0
python-dotenv>=1.0.0
requests>=2.31.0
```

`.env.example`:
```
MT5_LOGIN=
MT5_PASSWORD=
MT5_SERVER=
MT5_PATH=
ANTHROPIC_API_KEY=
PAPER_TRADING=true
```

---

### TASK 1-B: config.py

File: `config.py`

Define a single `Config` dataclass (or plain class with class attributes â€” no external dependencies, just stdlib).

Required sections:

**INSTRUMENTS** â€” list of 5 dicts, each with:
- `symbol`: str (MT5 symbol name)
- `display`: str (human name)
- `pip_digits`: int (decimal places for price display)
- `session_start_utc`: int (hour, market opens)
- `session_end_utc`: int (hour, market closes)
- `min_atr_filter`: float (minimum ATR in price units to trade â€” filters dead market)

Instruments:
1. XAUUSD â€” Gold â€” 2 digits â€” sessions 7-21 UTC
2. US500 â€” S&P 500 â€” 1 digit â€” sessions 13-21 UTC (US session only)
3. USOIL â€” WTI Crude â€” 2 digits â€” sessions 13-21 UTC
4. EURUSD â€” Euro/USD â€” 5 digits â€” sessions 7-21 UTC
5. USDJPY â€” USD/Yen â€” 3 digits â€” sessions 0-21 UTC

**RISK** â€” dataclass or dict:
- `max_account_risk_pct`: float = 0.06        # 6% max total open risk
- `max_single_trade_risk_pct`: float = 0.01   # 1% per trade base (Kelly adjusted)
- `max_daily_drawdown_pct`: float = 0.03      # -3% â†’ stop trading for the day
- `max_weekly_drawdown_pct`: float = 0.06     # -6% â†’ halve sizes for the week
- `min_rr_ratio`: float = 1.5                 # minimum risk:reward required
- `atr_sl_multiplier`: float = 1.5            # SL = entry Â± ATR Ă— 1.5
- `kelly_fraction`: float = 0.5               # half-Kelly
- `min_kelly_trades`: int = 20                # min trades before Kelly is trusted
- `news_block_minutes`: int = 30              # block trades Â±30min of high-impact events

**TIMEFRAMES** â€” dict:
- `bias`: str = "H4"
- `entry`: str = "H1"
- `monitor_interval_minutes`: int = 15
- `bias_bars`: int = 100
- `entry_bars`: int = 150

**INDICATORS** â€” list of str:
- ["EMA21", "EMA50", "EMA200", "RSI14", "MACD", "ATR14", "BB"]

**PATHS** â€” dataclass:
- `journal_db`: str = "memory/journal.db"
- `knowledge_base`: str = "knowledge_base/"

Config must load `.env` via `python-dotenv` and expose:
- `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`, `MT5_PATH` (from env)
- `ANTHROPIC_API_KEY` (from env)
- `PAPER_TRADING: bool` (from env, default True)

---

### TASK 1-C: execution/mt5_client.py

File: `execution/mt5_client.py`

Thin synchronous wrapper around the `MetaTrader5` Python library.
Do NOT use async. Do NOT use MCP protocol. Import MetaTrader5 directly.

Class: `MT5Client`

Constructor: `__init__(self, config: Config)`
- reads login/password/server/path from config
- does NOT connect on init

Methods (all return typed dataclasses or raise `MT5Error(Exception)`):

```python
def connect(self) -> bool
    # mt5.initialize() with credentials
    # raises MT5Error if fails

def disconnect(self) -> None
    # mt5.shutdown()

def account_info(self) -> AccountInfo
    # returns: balance, equity, margin, free_margin, profit, leverage, currency

def symbol_info(self, symbol: str) -> SymbolInfo
    # returns: bid, ask, spread_points, digits, min_lot, lot_step, pip_value

def get_ohlcv(self, symbol: str, timeframe: str, bars: int, indicators: list[str]) -> pd.DataFrame
    # timeframe: "H1", "H4", etc.
    # calculates indicators using pandas_ta
    # returns DataFrame with columns: time, o, h, l, c, vol + indicator columns
    # last row = most recent closed candle (skip index 0 which is still forming)

def get_positions(self, symbol: str = None) -> list[Position]
    # returns open positions filtered by symbol if provided

def get_orders(self, symbol: str = None) -> list[Order]

def place_order(self, symbol: str, side: str, volume: float,
                order_type: str = "MARKET", price: float = None,
                sl: float = None, tp: float = None,
                comment: str = "midtrade") -> OrderResult
    # if config.PAPER_TRADING=True: log only, return mock OrderResult with paper_trade=True
    # if PAPER_TRADING=False: execute via mt5.order_send()

def close_position(self, ticket: int, volume: float = None) -> bool

def modify_position(self, ticket: int, sl: float = None, tp: float = None) -> bool

def trade_history(self, days: int = 30, symbol: str = None) -> list[ClosedTrade]
```

Define these dataclasses in the same file:
`AccountInfo`, `SymbolInfo`, `Position`, `Order`, `OrderResult`, `ClosedTrade`

All methods must:
- Call `_ensure_connected()` which calls `connect()` if not already connected
- Catch mt5 errors and raise `MT5Error` with message
- Log every order placement (paper or real) to Python `logging` at INFO level

---

### TASK 1-D: risk/sizing.py

File: `risk/sizing.py`

Class: `PositionSizer`

Constructor: `__init__(self, config: Config)`

Methods:

```python
def calculate_lot_size(
    self,
    symbol: str,
    account_equity: float,
    atr: float,          # current ATR14 value in price units
    win_rate: float,     # rolling win rate from journal (0.0-1.0), None if < min_kelly_trades
    avg_rr: float,       # average realized R:R from journal, None if < min_kelly_trades
    symbol_info: SymbolInfo
) -> float
```

Logic (in order):
1. Compute base_risk = account_equity Ă— config.RISK.max_single_trade_risk_pct
2. If win_rate and avg_rr are available AND journal has >= min_kelly_trades:
   - Compute Kelly: f = (avg_rr * win_rate - (1 - win_rate)) / avg_rr
   - Apply half-Kelly: f = f * config.RISK.kelly_fraction
   - Clamp f to range [0.002, 0.02] (safety bounds)
   - base_risk = account_equity * f
3. sl_distance = atr * config.RISK.atr_sl_multiplier
4. lot_size = base_risk / (sl_distance / symbol_info.pip_value * symbol_info.contract_size)
   â€” adjust formula based on instrument type (metals, indices use different pip math)
5. Round down to nearest symbol_info.lot_step
6. Clamp to [symbol_info.min_lot, symbol_info.max_lot]
7. Return lot_size

Also add:
```python
def check_account_risk_budget(
    self,
    open_positions: list[Position],
    account_equity: float,
    new_trade_risk_pct: float
) -> bool
```
Returns True if adding a new trade would keep total open risk under config.RISK.max_account_risk_pct.
Estimate open risk for each position as: (entry_price - sl) Ă— volume Ă— pip_value.

---

### TASK 1-E: risk/gate.py

File: `risk/gate.py`

Class: `RiskGate`

This is the HARDCODED safety layer. NO external calls. NO LLM. Pure math and rules.

Constructor: `__init__(self, config: Config, journal)`
(journal is the Journal instance for reading stats)

Method:
```python
def check(self, signal: TradeSignal, account: AccountInfo,
          open_positions: list[Position], daily_stats: DailyStats) -> GateResult
```

`TradeSignal` dataclass (define in this file):
- symbol: str
- side: str  # "BUY" | "SELL"
- confidence: float  # 0.0-1.0 from analyst
- rr_ratio: float
- sl_price: float
- tp_price: float
- entry_price: float
- lot_size: float
- timeframe: str
- reasoning: str

`DailyStats` dataclass:
- daily_pnl: float         # today's realized + unrealized P&L
- daily_pnl_pct: float     # as % of starting equity
- weekly_pnl_pct: float
- trades_today: int

`GateResult` dataclass:
- approved: bool
- reason: str              # why approved or rejected

Rejection rules (check in this order, return on first failure):
1. `daily_pnl_pct <= -config.RISK.max_daily_drawdown_pct` â†’ REJECT "Daily drawdown limit reached"
2. `weekly_pnl_pct <= -config.RISK.max_weekly_drawdown_pct` â†’ REJECT "Weekly drawdown limit reached"
3. `signal.rr_ratio < config.RISK.min_rr_ratio` â†’ REJECT "R:R below minimum"
4. `signal.confidence < 0.65` â†’ REJECT "Confidence below threshold"
5. Account budget check via PositionSizer.check_account_risk_budget â†’ REJECT if over
6. Correlation check: if open_positions has position on correlated instrument:
   - Correlated pairs: {XAUUSD â†” USDJPY (safe havens), US500 â†” USOIL (risk-on)}
   - REJECT if same-direction exposure already open on correlated instrument
7. Max 2 open positions per instrument â†’ REJECT if already 2
8. Max 5 open positions total â†’ REJECT if at limit

If all pass â†’ APPROVED

---

### TASK 1-F: memory/journal.py

File: `memory/journal.py`

Class: `Journal`

Uses SQLite (stdlib `sqlite3`). DB path from config.

On `__init__`, create tables if not exist:

**Table: decisions**
```sql
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    signal TEXT NOT NULL,           -- BUY | SELL | HOLD
    confidence REAL,
    reasoning TEXT,                 -- full Claude analysis text
    macro_context TEXT,             -- news/sentiment summary
    h4_bias TEXT,
    indicators_snapshot TEXT,       -- JSON
    gate_result TEXT,               -- APPROVED | REJECTED + reason
    lot_size REAL,
    entry_price REAL,
    sl_price REAL,
    tp_price REAL,
    ticket INTEGER,                 -- MT5 ticket if placed, NULL if not
    paper_trade INTEGER DEFAULT 1
)
```

**Table: trades**
```sql
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket INTEGER UNIQUE NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    open_time TEXT,
    close_time TEXT,
    open_price REAL,
    close_price REAL,
    lot_size REAL,
    sl_price REAL,
    tp_price REAL,
    gross_pnl REAL,
    commission REAL,
    swap REAL,
    net_pnl REAL,
    pips REAL,
    rr_achieved REAL,               -- actual R:R realized
    exit_reason TEXT,               -- TP_HIT | SL_HIT | MANUAL | TRAILING
    decision_id INTEGER REFERENCES decisions(id),
    paper_trade INTEGER DEFAULT 1
)
```

**Table: daily_stats**
```sql
CREATE TABLE IF NOT EXISTS daily_stats (
    date TEXT PRIMARY KEY,
    starting_equity REAL,
    ending_equity REAL,
    trades_count INTEGER,
    wins INTEGER,
    losses INTEGER,
    gross_pnl REAL,
    net_pnl REAL,
    max_drawdown_pct REAL
)
```

Methods:
```python
def log_decision(self, **kwargs) -> int          # returns decision id
def log_trade_open(self, ticket, decision_id, **kwargs) -> None
def log_trade_close(self, ticket, **kwargs) -> None
def get_daily_stats(self, date: str = None) -> DailyStats    # date=None â†’ today
def get_rolling_stats(self, symbol: str = None, n: int = 50) -> RollingStats
    # returns: win_rate, avg_rr, total_trades, expectancy
def get_weekly_pnl_pct(self, starting_equity: float) -> float
def get_open_decisions(self) -> list[dict]        # decisions with no close_time in trades
```

`RollingStats` dataclass:
- win_rate: float
- avg_rr: float
- total_trades: int
- expectancy: float  # win_rate * avg_win_rr - (1-win_rate) * 1.0
- sufficient_data: bool  # True if total_trades >= config.RISK.min_kelly_trades

---

## PHASE 2 â€” Brain (do not start until Phase 1 is complete and reviewed)

Will be specified after Phase 1 review.

---

## PHASE 3 â€” Orchestrator loop

Will be specified after Phase 2 review.

---

## NOTES FOR CURSOR

- Use Python 3.12 type hints everywhere
- No global state â€” pass config/dependencies via constructors
- All monetary values in account currency (no currency conversion needed for same-currency account)
- Logging: use Python stdlib `logging`, NOT print()
- Every file must have a module-level docstring explaining its purpose
- Do not install packages not in requirements.txt
- For MT5 Windows-only import, wrap in try/except ImportError with clear error message
- Paper trading mode: all order methods must check config.PAPER_TRADING and simulate if True

