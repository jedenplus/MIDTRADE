"""Verify both prompt templates format() without crash."""
import sys
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")
from pathlib import Path

prompts_dir = Path(r"C:\Users\win\Documents\Claude\Projects\MIDTRADE\brain\prompts")

# market_analysis.md
t = (prompts_dir / "market_analysis.md").read_text()
try:
    filled = t.format(
        symbol="BTCUSD", display_name="Bitcoin/USD",
        regime="TRENDING",
        h4_data="[]", h1_data="[]",
        equity=28000.0, currency="PLN",
        open_positions_count=0, daily_pnl_pct=0.0,
        macro_context="test", economic_events="None",
        contrarian_signal="", learned_patterns="",
        win_rate=55.0, avg_rr=1.8, expectancy=0.3,
    )
    print(f"PASS  market_analysis.md ({len(filled)} chars)")
except Exception as e:
    print(f"FAIL  market_analysis.md: {e}")

# monday_briefing.md
t2 = (prompts_dir / "monday_briefing.md").read_text()
try:
    filled2 = t2.format(
        weekend_news_per_instrument='{"BTCUSD": []}',
        gap_risk_per_instrument='{"BTCUSD": "LOW"}',
        open_positions='[]',
    )
    print(f"PASS  monday_briefing.md ({len(filled2)} chars)")
except Exception as e:
    print(f"FAIL  monday_briefing.md: {e}")

# Check _extract_json strips fences
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")
from brain.analyst import MarketAnalyst
from config import Config
analyst = MarketAnalyst(Config())

cases = [
    ('plain JSON', '{"signal": "HOLD", "confidence": 0.5}'),
    ('with fences', '```json\n{"signal": "BUY", "confidence": 0.8}\n```'),
    ('with preamble', 'Here is my analysis:\n```json\n{"signal": "SELL"}\n```\nDone.'),
]
for name, raw in cases:
    result = analyst._extract_json(raw)
    try:
        import json
        parsed = json.loads(result)
        print(f"PASS  _extract_json ({name}) -> signal={parsed.get('signal')}")
    except Exception as e:
        print(f"FAIL  _extract_json ({name}): {e} | got: {result[:80]}")
