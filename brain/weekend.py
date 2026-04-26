"""Weekend intelligence collection and Monday briefing generation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path

from config import Config
from brain.knowledge import KnowledgeGatherer
from brain.analyst import MarketAnalyst
from memory.journal import Journal

LOGGER = logging.getLogger(__name__)

_HIGH_GAP_KEYWORDS = [
    "war escalation",
    "emergency rate",
    "opec emergency",
    "sovereign default",
    "election surprise",
]
_MEDIUM_GAP_KEYWORDS = [
    "summit",
    "political speech",
    "economic revision",
]


@dataclass
class InstrumentWeekendData:
    symbol: str
    news_summary: str
    contrarian_signal: str
    gap_risk: str


@dataclass
class WeekendScan:
    timestamp: datetime
    scans: dict[str, InstrumentWeekendData]


@dataclass
class MondayBriefing:
    generated_at: datetime
    instrument_biases: dict[str, str]
    gap_risk: dict[str, str]
    wait_for_candles: dict[str, int]
    avoid_today: list[str]
    summary: str


class WeekendIntelligence:
    """Runs read-only weekend scans and generates Monday open briefing."""

    def __init__(self, config: Config, knowledge: KnowledgeGatherer, analyst: MarketAnalyst, journal: Journal):
        self._config = config
        self._knowledge = knowledge
        self._analyst = analyst
        self._journal = journal
        prompts_dir = Path(__file__).resolve().parent / "prompts"
        self._monday_prompt = (prompts_dir / "monday_briefing.md").read_text(encoding="utf-8")

    def run_weekend_scan(self) -> WeekendScan:
        timestamp = datetime.now(timezone.utc)
        scans: dict[str, InstrumentWeekendData] = {}
        for instrument in self._config.INSTRUMENTS:
            symbol = str(instrument["symbol"])
            news_summary = self._knowledge._search_instrument_news(symbol)
            contrarian_signal = self._knowledge._get_contrarian_context(news_summary)
            gap_risk = self._score_gap_risk(news_summary)
            scans[symbol] = InstrumentWeekendData(
                symbol=symbol,
                news_summary=news_summary,
                contrarian_signal=contrarian_signal,
                gap_risk=gap_risk,
            )
            self._journal.log_weekend_scan(
                timestamp=timestamp.isoformat(),
                symbol=symbol,
                news_summary=news_summary,
                contrarian_signal=contrarian_signal,
                gap_risk=gap_risk,
                raw_notes="",
            )
        return WeekendScan(timestamp=timestamp, scans=scans)

    def generate_monday_briefing(self, open_positions: list[dict] | None = None) -> MondayBriefing:
        scans = self._journal.get_weekend_scans(hours=48)
        payload_by_symbol: dict[str, list[dict]] = {}
        for row in scans:
            payload_by_symbol.setdefault(row["symbol"], []).append(row)
        weekend_news = json.dumps(payload_by_symbol, ensure_ascii=True)

        preliminary_gap = {symbol: rows[0]["gap_risk"] for symbol, rows in payload_by_symbol.items() if rows}
        prompt = self._monday_prompt.format(
            weekend_news_per_instrument=weekend_news,
            gap_risk_per_instrument=json.dumps(preliminary_gap, ensure_ascii=True),
            open_positions=json.dumps(open_positions or [], ensure_ascii=True),
        )
        raw = self._analyst._call_claude(prompt)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as err:
            LOGGER.error("Monday briefing JSON parse failed: %s | raw: %s", err, raw[:200])
            parsed = {}
        instruments = parsed.get("instruments", {})
        instrument_biases = {symbol: str(data.get("bias", "WAIT")) for symbol, data in instruments.items()}
        gap_risk = {symbol: str(data.get("gap_risk", "MEDIUM")) for symbol, data in instruments.items()}
        wait_for_candles = {symbol: int(data.get("wait_candles", 0) or 0) for symbol, data in instruments.items()}
        avoid_today = [symbol for symbol, data in instruments.items() if bool(data.get("avoid_monday", False))]
        briefing = MondayBriefing(
            generated_at=datetime.now(timezone.utc),
            instrument_biases=instrument_biases,
            gap_risk=gap_risk,
            wait_for_candles=wait_for_candles,
            avoid_today=avoid_today,
            summary=str(parsed.get("summary", "")),
        )
        self._journal.save_monday_briefing(
            generated_at=briefing.generated_at.isoformat(),
            instrument_biases=briefing.instrument_biases,
            gap_risk=briefing.gap_risk,
            wait_for_candles=briefing.wait_for_candles,
            avoid_today=briefing.avoid_today,
            summary=briefing.summary,
        )
        return briefing

    def _score_gap_risk(self, text: str) -> str:
        lowered = text.lower()
        if any(keyword in lowered for keyword in _HIGH_GAP_KEYWORDS):
            return "HIGH"
        if any(keyword in lowered for keyword in _MEDIUM_GAP_KEYWORDS):
            return "MEDIUM"
        return "LOW"
