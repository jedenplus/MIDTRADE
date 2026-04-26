# MIDTRADE — Phase 2: Brain
# Prerequisites: Phase 1 + phase1-fixes.md fully applied and compiling

---

## TASK 2-A: brain/knowledge.py — Market context gathering

File: `brain/knowledge.py`

Class: `KnowledgeGatherer`

Purpose: collects external context (news, macro, sentiment) BEFORE Claude analysis.
Uses web search and economic calendar. Results are plain text/dicts — no LLM calls here.

Constructor: `__init__(self, config: Config)`

### Method: `get_session_briefing(self, symbols: list[str]) -> SessionBriefing`

Called once per trading session (or hourly if running continuously).
Returns a `SessionBriefing` dataclass.

Internal steps (implement each as a private method):
1. `_get_upcoming_events(hours_ahead: int = 24) -> list[EconomicEvent]`
   - Fetch from https://nfs.faireconomy.media/ff_calendar_thisweek.json (free, no key)
   - Parse: title, date, country, impact ("High"/"Medium"/"Low"), forecast, previous
   - Return only High-impact events in next `hours_ahead` hours
   - If fetch fails: log warning, return empty list (never crash)

2. `_search_instrument_news(symbol: str) -> str`
   - Use `requests.get("https://www.google.com/search?q={query}&num=5")` with headers
   - Query: f"{symbol} price forecast today {datetime.utcnow().strftime('%Y-%m')}"
   - Parse response with basic string extraction (no BeautifulSoup dependency)
   - Extract: page title snippets only (first 500 chars of response text after filtering tags)
   - Return as plain string summary
   - Fallback: return "" on any error

3. `_check_news_block(events: list[EconomicEvent], symbol: str) -> bool`
   - Returns True if there's a High-impact event for a relevant currency within
     config.RISK.news_block_minutes minutes of now
   - Relevance map: EURUSD→["EUR","USD"], USDJPY→["USD","JPY"],
     XAUUSD→["USD"], US500→["USD"], USOIL→["USD"]

4. `_get_contrarian_context(symbol: str, news_text: str) -> str`
   - Simple heuristic — no LLM needed
   - Check news_text for bullish keywords: ["record high", "all-time high", "surge", "rally",
     "everyone buying", "buy gold", "must buy", "analysts bullish"]
   - Check for bearish keywords: ["crash", "collapse", "everyone selling", "analysts bearish",
     "avoid", "worst"]
   - If strong bullish consensus detected → return "CONTRARIAN_BEARISH: mainstream media
     bullish consensus — elevated reversal risk"
   - If strong bearish consensus → return "CONTRARIAN_BULLISH: mainstream media bearish
     consensus — elevated reversal risk"
   - Else → return ""

Dataclasses (define in this file):
```python
@dataclass
class EconomicEvent:
    title: str
    datetime_utc: datetime
    country: str
    impact: str       # "High" | "Medium" | "Low"
    forecast: str
    previous: str

@dataclass
class SessionBriefing:
    timestamp: datetime
    upcoming_high_impact_events: list[EconomicEvent]
    news_blocked_symbols: list[str]   # symbols with event within news_block_minutes
    instrument_news: dict[str, str]   # symbol → news summary
    contrarian_signals: dict[str, str]  # symbol → contrarian context string
```

---

## TASK 2-B: brain/prompts/ — System prompts

Create the following markdown files in `brain/prompts/`. These are loaded at runtime as strings.

### `brain/prompts/system.md`

```markdown
You are MIDTRADE, an autonomous professional forex/CFD trader.
You think like a senior prop trader with 15+ years of experience.
You are disciplined, data-driven, and contrarian when the crowd is wrong.

Your job:
1. Analyze multi-timeframe market data (H4 bias, H1 entry)
2. Assess macro/news context provided to you
3. Generate a precise trading decision with exact entry, SL, TP
4. Be conservative — HOLD is always valid if conditions are not ideal

You NEVER:
- Override risk management rules
- Chase price after a missed entry
- Trade against the H4 trend without explicit reversal confirmation
- Enter within 30 minutes of high-impact news

Your output MUST be valid JSON matching the schema provided in each prompt.
```

### `brain/prompts/market_analysis.md`

```markdown
Analyze the following market data and return a trading decision.

## Instrument
{symbol} ({display_name})

## H4 Data (bias/structure) — last 20 candles
{h4_data}

## H1 Data (entry timing) — last 30 candles
{h1_data}

## Account State
- Equity: {equity} {currency}
- Open positions: {open_positions_count}
- Today P&L: {daily_pnl_pct}%

## Market Context
{macro_context}

## Economic Events (next 24h)
{economic_events}

## Contrarian Signal
{contrarian_signal}

## Historical Performance on {symbol} (last 20 trades)
- Win rate: {win_rate}%
- Avg R:R achieved: {avg_rr}
- Expectancy: {expectancy}

## Your Task
Analyze market structure, momentum, and context.
Determine H4 bias first, then look for H1 entry confirmation.
Required confluence (need at least 3 of 4):
1. EMA alignment (21/50/200 stacked in trend direction)
2. MACD histogram agrees with direction
3. RSI14 between 40-60 (not overbought/oversold at entry)
4. Price at or near key level (support/resistance/EMA touch)

Return ONLY valid JSON with this exact schema:
```json
{
  "signal": "BUY" | "SELL" | "HOLD",
  "confidence": 0.0-1.0,
  "h4_bias": "BULLISH" | "BEARISH" | "NEUTRAL",
  "entry_price": float | null,
  "sl_price": float | null,
  "tp_price": float | null,
  "rr_ratio": float | null,
  "confluence_score": int,
  "confluence_factors": ["factor1", "factor2", ...],
  "reasoning": "2-3 sentence explanation",
  "hold_reason": "why not trading now (if HOLD)",
  "news_concern": "any macro/news risk to flag"
}
```
```

---

## TASK 2-C: brain/analyst.py — Claude API integration

File: `brain/analyst.py`

Class: `MarketAnalyst`

Constructor: `__init__(self, config: Config)`
- Initializes `anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)`
- Loads system prompt from `brain/prompts/system.md`
- Loads analysis prompt template from `brain/prompts/market_analysis.md`

### Method: `analyze(self, instrument: dict, market_data: MarketData, briefing: SessionBriefing, account: AccountInfo, rolling_stats: RollingStats) -> AnalysisResult`

`MarketData` dataclass (define in this file):
```python
@dataclass
class MarketData:
    symbol: str
    h4_df: pd.DataFrame    # last 20 rows
    h1_df: pd.DataFrame    # last 30 rows
    current_atr: float     # ATR14 from H1, last closed candle
```

`AnalysisResult` dataclass:
```python
@dataclass
class AnalysisResult:
    symbol: str
    signal: str            # "BUY" | "SELL" | "HOLD"
    confidence: float
    h4_bias: str
    entry_price: float | None
    sl_price: float | None
    tp_price: float | None
    rr_ratio: float | None
    confluence_score: int
    confluence_factors: list[str]
    reasoning: str
    hold_reason: str
    news_concern: str
    raw_response: str      # full Claude response for logging
    analysis_timestamp: datetime
```

Internal logic of `analyze()`:

1. Prepare H4 summary: take last 20 rows of h4_df, keep columns
   [time, o, h, l, c, ema21, ema50, ema200, rsi14, macd, macd_hist, atr14]
   Convert to compact JSON string (orient="records", date_format="iso")
   Truncate to max 3000 chars if needed.

2. Prepare H1 summary: same, last 30 rows, same columns. Max 4000 chars.

3. Format economic events as plain text list.

4. Fill prompt template by replacing all {placeholders}.

5. Call Claude API:
```python
response = self._client.messages.create(
    model="claude-sonnet-4-6",
    max_tokens=1024,
    system=self._system_prompt,
    messages=[{"role": "user", "content": filled_prompt}]
)
```

6. Extract text from response, parse JSON with `json.loads()`.
   On JSON parse error: log error, return `AnalysisResult` with signal="HOLD",
   confidence=0.0, reasoning="JSON parse error: {e}".

7. Build and return `AnalysisResult` from parsed dict.

Error handling:
- `anthropic.RateLimitError`: wait 60s, retry once
- `anthropic.APIError`: log and return HOLD
- Any other exception: log and return HOLD
- Never raise — always return an AnalysisResult

---

## TASK 2-D: knowledge_base/ — Instrument profiles

Populate the 5 instrument markdown files in `knowledge_base/instruments/`.
These are loaded by the analyst as additional context (optional, not injected into prompt by default — but used in Phase 3 for position monitor logic).

### `knowledge_base/instruments/XAUUSD.md`
Key characteristics:
- Safe haven — inverse correlation with USD, positive with fear/geopolitics
- Best sessions: London open (8-10 UTC), New York open (13-15 UTC)
- Avoid: thin Asian session, FOMC/CPI days until dust settles
- Typical daily ATR: 15-25 USD
- Key levels: round numbers ($50 increments) act as magnets
- Contrarian note: when financial TV runs "gold to $X000" headlines, expect consolidation

### `knowledge_base/instruments/US500.md`
Key characteristics:
- Risk-on barometer — follows Fed narrative closely
- Best session: 13:30-16:00 UTC (US cash open)
- Avoid: pre-FOMC, pre-NFP, earnings season peaks
- Typical daily ATR: 20-50 points
- Correlation: positive with risk appetite, negative with VIX spikes
- Contrarian note: "Buy the dip" consensus on financial Twitter → often more dip coming

### `knowledge_base/instruments/USOIL.md`
Key characteristics:
- Geopolitically sensitive — OPEC meetings, Middle East headlines move price sharply
- Best session: 13:00-20:00 UTC
- Inventory data (Wednesday 14:30 UTC) = high-impact event — block ±1h
- Typical daily ATR: 0.8-2.5 USD
- Contango/backwardation affects long-term holds — relevant for swap costs
- Contrarian note: "Oil to $X" analyst price targets on mainstream media → fade

### `knowledge_base/instruments/EURUSD.md`
Key characteristics:
- Most liquid FX pair — tight spreads, reliable technicals
- Best session: Frankfurt/London overlap 7-12 UTC
- ECB and Fed meetings dominate medium-term direction
- Typical daily ATR: 60-100 pips
- Tends to respect EMA200 on H4 as key dynamic S/R
- Contrarian note: extreme retail long/short positioning from COT → mean reversion likely

### `knowledge_base/instruments/USDJPY.md`
Key characteristics:
- Risk-on/risk-off barometer in FX space
- BoJ intervention risk when approaching 150+ (watch for verbal warnings)
- Best session: Tokyo open (00:00-03:00 UTC) and US session (13:00-20:00 UTC)
- Typical daily ATR: 80-150 pips
- Strong correlation with US10Y yield — check bond market direction
- Contrarian note: when yen "carry trade unwind" dominates headlines → near bottom

### `knowledge_base/strategies/multi_tf_confluence.md`
Populate with the strategy rules:
- H4 determines bias: 3 consecutive HH+HL = bullish, 3 LL+LH = bearish
- H1 entry: price pulls back to EMA21, RSI14 between 40-60, MACD histogram turning
- Minimum confluence: 3 of 4 factors confirmed
- SL: behind most recent swing high/low OR ATR×1.5 (whichever is wider)
- TP: next major S/R level, minimum R:R 1.5
- Trailing: move SL to breakeven after price moves 1R in profit

### `knowledge_base/playbooks/contrarian_rules.md`
Populate with contrarian heuristics:
- "Gold breaking records" headlines → reduce long bias, look for short setup
- "Analysts raise price targets" after 20%+ move → expect pullback
- CNBC/Bloomberg segment on "why oil must go higher" → oil likely near top
- Retail sentiment >75% long on any instrument → fade direction
- Fear & Greed extreme values (>80 or <20) → counter-trend bias
- "This time is different" narratives → classic contrarian entry zone

---

## TASK 2-E: brain/__init__.py

Export clean public API:
```python
from brain.analyst import MarketAnalyst, MarketData, AnalysisResult
from brain.knowledge import KnowledgeGatherer, SessionBriefing
```

---

## After Phase 2

Run:
```
python -m compileall .
```

Then manually test:
```python
from config import Config
from brain.knowledge import KnowledgeGatherer

cfg = Config()
kg = KnowledgeGatherer(cfg)
briefing = kg.get_session_briefing(["XAUUSD", "EURUSD"])
print(briefing)
```
Confirm briefing returns without crash (news fetch may fail gracefully — that's OK).

Phase 3 (Orchestrator) will be specified after Phase 2 review.
