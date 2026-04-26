Analyze the following market data and return a trading decision.

## Instrument
{symbol} ({display_name})

## Market Regime
{regime}

## H4 Data (bias/structure) - last 20 candles
{h4_data}

## H1 Data (entry timing) - last 30 candles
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

## Learned Patterns
{learned_patterns}

## Historical Performance on {symbol} (last 20 trades)
- Win rate: {win_rate}%
- Avg R:R achieved: {avg_rr}
- Expectancy: {expectancy}

## Your Task — Think Step by Step

Work through each step explicitly before writing the JSON:

STEP 1 — H4 STRUCTURE: What does the 4H chart say? Are EMAs (21/50/200) stacked or tangled? Is MACD above/below zero? Define the dominant bias (BULLISH/BEARISH/NEUTRAL).

STEP 2 — H1 ENTRY SIGNAL: Does H1 confirm the H4 bias? Look for: EMA reclaim after pullback, MACD cross, RSI between 40-60, price at a key level. If H1 contradicts H4, do not enter.

STEP 3 — CONFLUENCE COUNT: Count how many of the 4 factors are met:
1. EMA alignment (21/50/200 stacked in trend direction)
2. MACD histogram agrees with direction
3. RSI14 between 40-60 (not at extremes)
4. Price at key level (support/resistance/EMA touch)
Need at least 3/4 to trade.

STEP 4 — RISK PARAMETERS: If trading, calculate:
- Entry: current ask (BUY) or bid (SELL)
- SL: 1.5× ATR beyond nearest swing high/low
- TP: at minimum 1.8R from entry
- Adjust for regime — in ranging markets widen SL and tighten TP.

STEP 5 — NEWS/MACRO CHECK: Any reason to hold regardless of technicals? High-impact event within 2h? Strong contrarian signal? Earnings/OPEC/Fed? If yes → HOLD.

After writing your reasoning for each step, return ONLY the JSON block below:

```json
{{
  "signal": "BUY" | "SELL" | "HOLD",
  "confidence": 0.0-1.0,
  "h4_bias": "BULLISH" | "BEARISH" | "NEUTRAL",
  "regime": "TRENDING" | "RANGING" | "BREAKOUT",
  "entry_price": float | null,
  "sl_price": float | null,
  "tp_price": float | null,
  "rr_ratio": float | null,
  "confluence_score": int,
  "confluence_factors": ["factor1", "factor2"],
  "reasoning": "2-3 sentence summary of your analysis",
  "hold_reason": "why not trading now (if HOLD)",
  "news_concern": "any macro/news risk to flag"
}}
```
