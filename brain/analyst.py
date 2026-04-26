"""Claude-powered market analyst for structured trade decisions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time

import anthropic
import pandas as pd

from config import Config
from execution.mt5_client import AccountInfo
from memory.journal import RollingStats
from brain.knowledge import SessionBriefing

LOGGER = logging.getLogger(__name__)

_CIRCUIT_MAX_FAILURES = 3
_CIRCUIT_COOLDOWN_SECS = 600  # 10 minutes


class _CircuitBreaker:
    """Open after N consecutive API failures; auto-resets after cooldown."""

    def __init__(self, max_failures: int = _CIRCUIT_MAX_FAILURES, cooldown: int = _CIRCUIT_COOLDOWN_SECS) -> None:
        self._max = max_failures
        self._cooldown = cooldown
        self._failures = 0
        self._opened_at: float | None = None

    def is_open(self) -> bool:
        if self._opened_at is None:
            return False
        if time.time() - self._opened_at >= self._cooldown:
            LOGGER.info("Circuit breaker reset after cooldown")
            self._failures = 0
            self._opened_at = None
            return False
        return True

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self._max:
            self._opened_at = time.time()
            LOGGER.warning(
                "Circuit breaker OPEN after %d consecutive API failures — "
                "pausing analysis for %d minutes",
                self._failures,
                self._cooldown // 60,
            )


@dataclass
class MarketData:
    symbol: str
    h4_df: pd.DataFrame
    h1_df: pd.DataFrame
    current_atr: float


@dataclass
class AnalysisResult:
    symbol: str
    signal: str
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
    raw_response: str
    analysis_timestamp: datetime


class MarketAnalyst:
    """Runs prompt-based market analysis with Claude API and safe fallbacks."""

    def __init__(self, config: Config):
        self._config = config
        self._client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
        prompts_dir = Path(__file__).resolve().parent / "prompts"
        self._system_prompt = (prompts_dir / "system.md").read_text(encoding="utf-8")
        self._analysis_prompt_template = (prompts_dir / "market_analysis.md").read_text(encoding="utf-8")
        self._circuit = _CircuitBreaker()

    def analyze(
        self,
        instrument: dict,
        market_data: MarketData,
        briefing: SessionBriefing,
        account: AccountInfo,
        rolling_stats: RollingStats,
        open_positions_count: int = 0,
        daily_pnl_pct: float = 0.0,
    ) -> AnalysisResult:
        symbol = market_data.symbol
        if self._circuit.is_open():
            return self._hold_result(symbol, "", "Circuit breaker open — API temporarily paused")
        prompt = ""  # ensure prompt is always bound for retry path
        try:
            h4_data = self._dataframe_slice_to_json(market_data.h4_df, rows=20, max_chars=3000)
            h1_data = self._dataframe_slice_to_json(market_data.h1_df, rows=30, max_chars=4000)
            economic_events = self._events_to_text(briefing)
            learned_patterns = self._load_learned_patterns(symbol)
            regime = self._detect_regime(market_data.h4_df)
            prompt = self._analysis_prompt_template.format(
                symbol=symbol,
                display_name=instrument.get("display", symbol),
                regime=regime,
                h4_data=h4_data,
                h1_data=h1_data,
                equity=round(account.equity, 2),
                currency=account.currency,
                open_positions_count=open_positions_count,
                daily_pnl_pct=daily_pnl_pct,
                macro_context=briefing.instrument_news.get(symbol, ""),
                economic_events=economic_events,
                contrarian_signal=briefing.contrarian_signals.get(symbol, ""),
                win_rate=round(rolling_stats.win_rate * 100, 2),
                avg_rr=round(rolling_stats.avg_rr, 3),
                expectancy=round(rolling_stats.expectancy, 3),
                learned_patterns=learned_patterns,
            )
            full_response, json_text = self._call_claude_full(prompt)
            try:
                parsed = json.loads(json_text)
            except json.JSONDecodeError as error:
                LOGGER.error("Claude JSON parse error for %s: %s", symbol, error)
                self._circuit.record_failure()
                return self._hold_result(symbol, full_response, f"JSON parse error: {error}")
            self._circuit.record_success()
            return self._build_result(symbol, parsed, full_response)
        except anthropic.RateLimitError as error:
            LOGGER.warning("Rate limit for %s, waiting and retrying once: %s", symbol, error)
            time.sleep(60)
            try:
                full_response, json_text = self._call_claude_full(prompt)
                parsed = json.loads(json_text)
                self._circuit.record_success()
                return self._build_result(symbol, parsed, full_response)
            except Exception as retry_error:  # noqa: BLE001
                LOGGER.error("Retry failed for %s: %s", symbol, retry_error)
                self._circuit.record_failure()
                return self._hold_result(symbol, "", f"Rate limit retry failed: {retry_error}")
        except anthropic.APIError as error:
            LOGGER.error("Anthropic API error for %s: %s", symbol, error)
            self._circuit.record_failure()
            return self._hold_result(symbol, "", f"API error: {error}")
        except Exception as error:  # noqa: BLE001
            LOGGER.error("Unexpected analyze error for %s: %s", symbol, error)
            return self._hold_result(symbol, "", f"Unexpected error: {error}")

    def _detect_regime(self, h4_df: pd.DataFrame) -> str:
        """Classify current market regime from H4 EMA structure and ATR width.

        Returns one of: TRENDING | RANGING | BREAKOUT
        """
        try:
            if h4_df.empty:
                return "UNKNOWN"
            last = h4_df.iloc[-1]
            ema21 = float(last.get("ema21", 0) or 0)
            ema50 = float(last.get("ema50", 0) or 0)
            ema200 = float(last.get("ema200", 0) or 0)
            close = float(last.get("c", 0) or 0)
            atr = float(last.get("atr14", 0) or 0)
            if ema21 <= 0 or ema50 <= 0 or ema200 <= 0 or close <= 0:
                return "UNKNOWN"
            # EMAs stacked in order → trending
            bull_trend = ema21 > ema50 > ema200
            bear_trend = ema21 < ema50 < ema200
            # ATR relative to price as a volatility proxy
            atr_pct = atr / close if close > 0 else 0
            # EMAs tangled within 0.3% of each other → ranging
            spread_21_50 = abs(ema21 - ema50) / close
            spread_50_200 = abs(ema50 - ema200) / close
            if spread_21_50 < 0.003 and spread_50_200 < 0.005:
                return "RANGING"
            # Price outside recent EMA range with elevated ATR → breakout
            if atr_pct > 0.015 and not (bull_trend or bear_trend):
                return "BREAKOUT"
            if bull_trend or bear_trend:
                return "TRENDING"
            return "RANGING"
        except Exception:  # noqa: BLE001
            return "UNKNOWN"

    def _call_claude(self, prompt: str) -> str:
        """Call Claude and return only extracted JSON (used by generate_skill_note)."""
        full, _json = self._call_claude_full(prompt)
        return _json

    def _call_claude_full(self, prompt: str) -> tuple[str, str]:
        """Call Claude and return (full_response, extracted_json).

        full_response includes chain-of-thought reasoning before the JSON block.
        """
        response = self._client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=2048,
            system=self._system_prompt,
            messages=[{"role": "user", "content": prompt}],
        )
        chunks: list[str] = []
        for block in response.content:
            text = getattr(block, "text", "")
            if text:
                chunks.append(text)
        raw = "\n".join(chunks).strip()
        json_text = self._extract_json(raw)
        return raw, json_text

    def _extract_json(self, text: str) -> str:
        """Strip markdown code fences and extract the first JSON object."""
        import re as _re
        text = _re.sub(r"```(?:json)?\s*", "", text).strip()
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            return text[start: end + 1]
        return text

    def _dataframe_slice_to_json(self, frame: pd.DataFrame, rows: int, max_chars: int) -> str:
        columns = ["time", "o", "h", "l", "c", "ema21", "ema50", "ema200", "rsi14", "macd", "macd_hist", "atr14"]
        existing = [column for column in columns if column in frame.columns]
        output = frame.tail(rows)[existing].to_json(orient="records", date_format="iso")
        return output[:max_chars]

    def _events_to_text(self, briefing: SessionBriefing) -> str:
        if not briefing.upcoming_high_impact_events:
            return "None"
        lines = []
        for event in briefing.upcoming_high_impact_events:
            lines.append(
                (
                    f"- {event.datetime_utc.isoformat()} | {event.country} | {event.title} "
                    f"(forecast: {event.forecast}, previous: {event.previous})"
                )
            )
        return "\n".join(lines)

    def _build_result(self, symbol: str, parsed: dict, raw_text: str) -> AnalysisResult:
        return AnalysisResult(
            symbol=symbol,
            signal=str(parsed.get("signal", "HOLD")),
            confidence=float(parsed.get("confidence", 0.0) or 0.0),
            h4_bias=str(parsed.get("h4_bias", "NEUTRAL")),
            entry_price=self._to_optional_float(parsed.get("entry_price")),
            sl_price=self._to_optional_float(parsed.get("sl_price")),
            tp_price=self._to_optional_float(parsed.get("tp_price")),
            rr_ratio=self._to_optional_float(parsed.get("rr_ratio")),
            confluence_score=int(parsed.get("confluence_score", 0) or 0),
            confluence_factors=list(parsed.get("confluence_factors", [])),
            reasoning=str(parsed.get("reasoning", "")),
            hold_reason=str(parsed.get("hold_reason", "")),
            news_concern=str(parsed.get("news_concern", "")),
            raw_response=raw_text,
            analysis_timestamp=datetime.now(timezone.utc),
        )

    def _hold_result(self, symbol: str, raw_response: str, reason: str) -> AnalysisResult:
        return AnalysisResult(
            symbol=symbol,
            signal="HOLD",
            confidence=0.0,
            h4_bias="NEUTRAL",
            entry_price=None,
            sl_price=None,
            tp_price=None,
            rr_ratio=None,
            confluence_score=0,
            confluence_factors=[],
            reasoning=reason,
            hold_reason=reason,
            news_concern="",
            raw_response=raw_response,
            analysis_timestamp=datetime.now(timezone.utc),
        )

    def _to_optional_float(self, value: object) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def generate_skill_note(self, symbol: str, recent_trades: list[dict]) -> str:
        """Generate learned pattern note from recent closed trades."""
        prompt = (
            "Analyze recent trades and extract concise pattern learnings.\n"
            f"Symbol: {symbol}\n"
            f"Recent trades JSON: {json.dumps(recent_trades, ensure_ascii=True)}\n"
            "Return markdown with sections: Winning Patterns, Losing Patterns, Timing/News Context."
        )
        try:
            note = self._call_claude(prompt)
        except Exception as error:  # noqa: BLE001
            LOGGER.error("Skill note generation failed for %s: %s", symbol, error)
            note = f"# {symbol} Patterns\n\nGeneration failed: {error}\n"
        return note.strip()

    def _load_learned_patterns(self, symbol: str) -> str:
        learned_path = Path(self._config.PATHS.knowledge_base) / "learned" / f"{symbol}_patterns.md"
        if not learned_path.exists():
            return ""
        content = learned_path.read_text(encoding="utf-8").strip()
        return content[:2500]
