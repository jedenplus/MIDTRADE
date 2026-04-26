# MIDTRADE — Phase 4: Learning Loop + Weekend Intelligence
# Prerequisites: Phase 3 (Orchestrator) fully working on demo

---

## TASK 4-A: Weekend Intelligence Mode

### Overview
Markets closed Fri ~22:00 UTC → Sun ~22:00 UTC.
Agent switches to read-only "intelligence gathering" mode.
No orders. No analysis. Only news collection + bias preparation.

### Scheduler additions (in orchestrator.py)

Add weekend jobs to APScheduler:
- Saturday + Sunday: every 6 hours → `run_weekend_scan()`
- Sunday 21:00 UTC → `generate_monday_briefing()`

### New file: `brain/weekend.py`

Class: `WeekendIntelligence`

Constructor: `__init__(self, config: Config, knowledge: KnowledgeGatherer, analyst: MarketAnalyst, journal: Journal)`

#### Method: `run_weekend_scan() -> WeekendScan`

For each of the 5 instruments:
1. Call `knowledge._search_instrument_news(symbol)` — same as weekday
2. Call `knowledge._get_contrarian_context(symbol, news_text)`
3. Score gap risk: "LOW" | "MEDIUM" | "HIGH"
   - HIGH if any of: war escalation keywords, central bank emergency, OPEC emergency meeting,
     sovereign default, major election result surprise
   - MEDIUM if: scheduled weekend summit, notable political speech, significant economic revision
   - LOW: otherwise

Persist each scan to a new SQLite table `weekend_scans`:
```sql
CREATE TABLE IF NOT EXISTS weekend_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    symbol TEXT NOT NULL,
    news_summary TEXT,
    contrarian_signal TEXT,
    gap_risk TEXT,          -- LOW | MEDIUM | HIGH
    raw_notes TEXT
)
```

`WeekendScan` dataclass:
```python
@dataclass
class WeekendScan:
    timestamp: datetime
    scans: dict[str, InstrumentWeekendData]  # symbol → data

@dataclass
class InstrumentWeekendData:
    symbol: str
    news_summary: str
    contrarian_signal: str
    gap_risk: str   # LOW | MEDIUM | HIGH
```

#### Method: `generate_monday_briefing() -> MondayBriefing`

Aggregates all WeekendScans from the past 48h.
Calls Claude API with a dedicated prompt (`brain/prompts/monday_briefing.md`).

Prompt instructs Claude to:
- Summarize key weekend events per instrument
- Set opening bias: BULLISH | BEARISH | NEUTRAL | WAIT
- Flag instruments with high gap risk → recommend waiting for 2 H1 candles before entry
- Flag instruments to avoid on Monday entirely if event is too disruptive

`MondayBriefing` dataclass:
```python
@dataclass
class MondayBriefing:
    generated_at: datetime
    instrument_biases: dict[str, str]       # symbol → "BULLISH|BEARISH|NEUTRAL|WAIT"
    gap_risk: dict[str, str]                # symbol → "LOW|MEDIUM|HIGH"
    wait_for_candles: dict[str, int]        # symbol → number of H1 candles to skip
    avoid_today: list[str]                  # symbols to skip entirely Monday
    summary: str                            # 3-5 sentence narrative
```

Save MondayBriefing to a new table `monday_briefings` in journal.db.

Orchestrator reads MondayBriefing at Sunday 21:30 UTC and applies:
- `wait_for_candles[symbol]` → skip first N H1 cycles for that instrument on Monday
- `avoid_today` → exclude instruments from Monday's scan entirely

### New prompt: `brain/prompts/monday_briefing.md`

```markdown
You are MIDTRADE preparing for Monday market open.

## Weekend Events Summary
{weekend_news_per_instrument}

## Gap Risk Assessment (preliminary)
{gap_risk_per_instrument}

## Current Open Positions
{open_positions}

Your task: assess how weekend events impact each instrument's opening bias.

For each instrument return:
- Opening bias (BULLISH/BEARISH/NEUTRAL/WAIT)
- Gap risk (LOW/MEDIUM/HIGH)
- Candles to skip before entering (0, 1, or 2)
- Whether to avoid entirely on Monday (true/false)

WAIT means: market conditions unclear, do not trade until H4 structure re-establishes.

Return ONLY valid JSON:
{
  "instruments": {
    "SYMBOL": {
      "bias": "BULLISH|BEARISH|NEUTRAL|WAIT",
      "gap_risk": "LOW|MEDIUM|HIGH",
      "wait_candles": 0|1|2,
      "avoid_monday": true|false,
      "reason": "one sentence"
    }
  },
  "summary": "3-5 sentence narrative of key weekend themes"
}
```

---

## TASK 4-B: Learning Loop — Kelly Recalculation

### Weekly Kelly update (runs every Monday 00:00 UTC)

Add to orchestrator weekly job: `recalculate_kelly()`

In `memory/stats.py` (new file):

Class: `PerformanceAnalyzer`

Method: `recalculate_kelly_per_symbol() -> dict[str, float]`
- For each instrument: query last 50 closed trades from journal
- If >= 20 trades: compute half-Kelly fraction
- Store result in a new table `kelly_cache`:
```sql
CREATE TABLE IF NOT EXISTS kelly_cache (
    symbol TEXT PRIMARY KEY,
    updated_at TEXT,
    win_rate REAL,
    avg_rr REAL,
    kelly_fraction REAL,
    sample_size INTEGER
)
```
- `PositionSizer` reads from `kelly_cache` instead of computing on the fly

Method: `generate_weekly_review() -> str`
- Queries last 7 days of trades
- Computes: total trades, win rate, avg R:R, best instrument, worst instrument,
  biggest winner, biggest loser, max daily drawdown hit
- Returns formatted markdown string
- Saved to `knowledge_base/weekly_reviews/YYYY-WW.md`

---

## TASK 4-C: Skill files — pattern memory (Hermes-inspired)

After every 10 closed trades on an instrument, agent auto-generates a skill file.

New method in `brain/analyst.py`: `generate_skill_note(symbol, recent_trades) -> str`

Calls Claude with recent trade data and asks:
- What patterns preceded winning trades?
- What patterns preceded losing trades?
- Any time-of-day or news-context patterns?

Output saved to: `knowledge_base/learned/{symbol}_patterns.md`
These files are injected into the analysis prompt in Phase 3 (as additional context section).

---

## TASK 4-D: Broker switching support (supervisor action)

When supervisor (user) changes broker:
1. Update `.env`: `BROKER_NAME=LHFX`
2. Run: `python -m midtrade.tools.verify_symbols` — new utility script that:
   - Connects to MT5
   - For each logical instrument, tries to fetch symbol_info using mapped name
   - Reports which mappings work and which fail
   - Suggests corrections based on available symbols list

New file: `tools/verify_symbols.py`

Run as: `python tools/verify_symbols.py`
Output: plaintext report + suggested `symbol_map` update for `config.py`
