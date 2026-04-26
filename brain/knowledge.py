"""Market context gathering for events, news snippets, and contrarian cues.

Sources:
- ForexFactory calendar (JSON) — high-impact economic events
- DuckDuckGo HTML search — instrument news + Trump/tariff news (no API key)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import random
import re
from typing import Any
import requests

from config import Config

LOGGER = logging.getLogger(__name__)

# Broker symbol suffix to strip when doing relevance lookups (e.g. "GOLD.pro" → "XAUUSD")
_BROKER_TO_LOGICAL: dict[str, str] = {
    "GOLD.pro": "XAUUSD",
    "US500.pro": "US500",
    "OILWTI.pro": "USOIL",
    "EURUSD.pro": "EURUSD",
    "USDJPY.pro": "USDJPY",
    # TMS / LHFX names (no suffix)
    "XAUUSD": "XAUUSD",
    "US500": "US500",
    "US500.cash": "US500",
    "OIL": "USOIL",
    "USOIL": "USOIL",
    "EURUSD": "EURUSD",
    "USDJPY": "USDJPY",
}

# DuckDuckGo queries for Trump/geopolitical context per instrument
_SNIPPET_RE = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.DOTALL)

_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36 Edg/123.0",
]

_TRUMP_QUERIES: dict[str, str] = {
    "XAUUSD": "Trump tariff gold federal reserve dollar 2026",
    "US500": "Trump economy tariff S&P market 2026",
    "USOIL": "Trump oil OPEC energy sanctions 2026",
    "EURUSD": "Trump tariff Europe euro dollar 2026",
    "USDJPY": "Trump tariff Japan dollar yen 2026",
}


@dataclass
class EconomicEvent:
    title: str
    datetime_utc: datetime
    country: str
    impact: str
    forecast: str
    previous: str


@dataclass
class SessionBriefing:
    timestamp: datetime
    upcoming_high_impact_events: list[EconomicEvent]
    news_blocked_symbols: list[str]
    instrument_news: dict[str, str]
    contrarian_signals: dict[str, str]


class KnowledgeGatherer:
    """Collects non-LLM market context from external sources."""

    _EVENTS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    _DDG_URL = "https://html.duckduckgo.com/html/"

    _BULLISH_KEYWORDS = [
        "record high", "all-time high", "surge", "rally",
        "everyone buying", "buy gold", "must buy", "analysts bullish",
        "bullish", "soaring", "skyrocketing",
    ]
    _BEARISH_KEYWORDS = [
        "crash", "collapse", "everyone selling", "analysts bearish",
        "avoid", "worst", "plunge", "bearish", "tumble",
    ]
    _RELEVANCE_MAP = {
        "EURUSD": ["EUR", "USD"],
        "USDJPY": ["USD", "JPY"],
        "XAUUSD": ["USD"],
        "US500": ["USD"],
        "USOIL": ["USD"],
    }

    def __init__(self, config: Config):
        self._config = config

    def get_session_briefing(self, symbols: list[str]) -> SessionBriefing:
        events = self._get_upcoming_events(hours_ahead=24)
        instrument_news: dict[str, str] = {}
        contrarian_signals: dict[str, str] = {}
        news_blocked_symbols: list[str] = []

        for broker_symbol in symbols:
            logical = _BROKER_TO_LOGICAL.get(broker_symbol, broker_symbol)
            news_text = self._search_instrument_news(logical)
            trump_text = self._search_trump_context(logical)
            combined = f"{news_text}\n\nGeopolitical/Trump context: {trump_text}".strip() if trump_text else news_text
            instrument_news[broker_symbol] = combined
            contrarian_signals[broker_symbol] = self._get_contrarian_context(combined)
            if self._check_news_block(events, logical):
                news_blocked_symbols.append(broker_symbol)

        return SessionBriefing(
            timestamp=datetime.now(timezone.utc),
            upcoming_high_impact_events=events,
            news_blocked_symbols=news_blocked_symbols,
            instrument_news=instrument_news,
            contrarian_signals=contrarian_signals,
        )

    # ------------------------------------------------------------------
    # Economic calendar
    # ------------------------------------------------------------------

    def _get_upcoming_events(self, hours_ahead: int = 24) -> list[EconomicEvent]:
        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(hours=hours_ahead)
        try:
            response = requests.get(self._EVENTS_URL, timeout=15)
            response.raise_for_status()
            payload = response.json()
        except Exception as error:
            LOGGER.warning("Economic events fetch failed: %s", error)
            return []

        events: list[EconomicEvent] = []
        for item in payload if isinstance(payload, list) else []:
            if str(item.get("impact", "")).strip().lower() != "high":
                continue
            event_dt = self._parse_event_datetime(item)
            if event_dt is None or event_dt < now or event_dt > cutoff:
                continue
            events.append(
                EconomicEvent(
                    title=str(item.get("title", "")).strip(),
                    datetime_utc=event_dt,
                    country=str(item.get("country", "")).strip().upper(),
                    impact="High",
                    forecast=str(item.get("forecast", "")).strip(),
                    previous=str(item.get("previous", "")).strip(),
                )
            )
        return sorted(events, key=lambda e: e.datetime_utc)

    def _check_news_block(self, events: list[EconomicEvent], logical_symbol: str) -> bool:
        now = datetime.now(timezone.utc)
        block_window = timedelta(minutes=self._config.RISK.news_block_minutes)
        relevant_countries = set(self._RELEVANCE_MAP.get(logical_symbol, []))
        if not relevant_countries:
            return False
        for event in events:
            if event.country not in relevant_countries:
                continue
            if abs(event.datetime_utc - now) <= block_window:
                return True
        return False

    # ------------------------------------------------------------------
    # DuckDuckGo news search
    # ------------------------------------------------------------------

    def _ddg_snippets(self, query: str) -> str:
        """POST to DuckDuckGo HTML and extract result__snippet text."""
        try:
            response = requests.post(
                self._DDG_URL,
                data={"q": query},
                headers={
                    "User-Agent": random.choice(_USER_AGENTS),
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=15,
                allow_redirects=True,
            )
            response.raise_for_status()
            raw_snippets = _SNIPPET_RE.findall(response.text)
            snippets = [re.sub(r"<[^>]+>", "", s).strip() for s in raw_snippets[:5]]
            return " | ".join(s for s in snippets if s)[:700]
        except requests.Timeout:
            LOGGER.warning("DuckDuckGo search timeout for: %s", query[:50])
            return ""
        except Exception as error:
            LOGGER.warning("DuckDuckGo search failed (%s): %s", query[:40], error)
            return ""

    def _search_instrument_news(self, logical_symbol: str) -> str:
        display_names = {
            "XAUUSD": "Gold XAU",
            "US500": "S&P 500",
            "USOIL": "crude oil WTI",
            "EURUSD": "EUR/USD euro",
            "USDJPY": "USD/JPY yen",
            "BTCUSD": "Bitcoin BTC price",
        }
        query = f"{display_names.get(logical_symbol, logical_symbol)} price forecast {datetime.utcnow().strftime('%Y-%m')}"
        return self._ddg_snippets(query)

    def _search_trump_context(self, logical_symbol: str) -> str:
        """Search for Trump/geopolitical news relevant to this instrument."""
        query = _TRUMP_QUERIES.get(logical_symbol, "")
        if not query:
            return ""
        return self._ddg_snippets(query)

    # ------------------------------------------------------------------
    # Contrarian signal (keyword heuristic)
    # ------------------------------------------------------------------

    def _get_contrarian_context(self, news_text: str) -> str:
        text = news_text.lower()
        bullish_hits = sum(kw in text for kw in self._BULLISH_KEYWORDS)
        bearish_hits = sum(kw in text for kw in self._BEARISH_KEYWORDS)
        if bullish_hits >= 2 and bullish_hits > bearish_hits:
            return "CONTRARIAN_BEARISH: mainstream media bullish consensus - elevated reversal risk"
        if bearish_hits >= 2 and bearish_hits > bullish_hits:
            return "CONTRARIAN_BULLISH: mainstream media bearish consensus - elevated reversal risk"
        return ""

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _parse_event_datetime(self, item: dict[str, Any]) -> datetime | None:
        date_str = str(item.get("date") or item.get("dateUtc") or "").strip()
        time_str = str(item.get("time") or "00:00").strip()
        candidates = [f"{date_str} {time_str}", date_str]
        formats = [
            "%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M%p", "%Y-%m-%d",
            "%Y/%m/%d %H:%M", "%Y/%m/%d", "%m-%d-%Y %H:%M",
        ]
        for candidate in candidates:
            if not candidate:
                continue
            normalized = candidate.replace("GMT", "").replace("UTC", "").strip()
            for dt_format in formats:
                try:
                    return datetime.strptime(normalized, dt_format).replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
            try:
                return datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone(timezone.utc)
            except ValueError:
                continue
        return None

    def _strip_tags(self, html: str) -> str:
        no_scripts = re.sub(r"<script.*?>.*?</script>", " ", html, flags=re.IGNORECASE | re.DOTALL)
        no_styles = re.sub(r"<style.*?>.*?</style>", " ", no_scripts, flags=re.IGNORECASE | re.DOTALL)
        return re.sub(r"<[^>]+>", " ", no_styles)
