"""Quick test for knowledge sources: DuckDuckGo news + Trump context."""
import sys
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")

from brain.knowledge import KnowledgeGatherer
from config import Config

kg = KnowledgeGatherer(Config())

print("=== DuckDuckGo: Gold news ===")
news = kg._search_instrument_news("XAUUSD")
print(f"  chars={len(news)}")
print(f"  {news[:400]}")

print()
print("=== DuckDuckGo: Trump/tariff context for Gold ===")
trump = kg._search_trump_context("XAUUSD")
print(f"  chars={len(trump)}")
print(f"  {trump[:400]}")

print()
print("=== Contrarian signal ===")
sig = kg._get_contrarian_context(news)
print(f"  {sig or '(none)'}")

print()
print("=== Full session briefing (1 symbol) ===")
briefing = kg.get_session_briefing(["GOLD.pro"])
print(f"  events={len(briefing.upcoming_high_impact_events)}")
print(f"  blocked={briefing.news_blocked_symbols}")
print(f"  contrarian: {briefing.contrarian_signals.get('GOLD.pro', '(none)')}")
print(f"  news snippet: {briefing.instrument_news.get('GOLD.pro', '')[:200]}")
