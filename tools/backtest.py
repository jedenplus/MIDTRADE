"""
MIDTRADE Rule-Based Backtest — Level 2 Validation
==================================================
Tests the core EMA trend-following strategy on MT5 historical data.
No AI involved — answers: "does the base strategy have positive expectancy?"

Strategy rules (mechanical proxy for what the agent does):
  H4 bias  : EMA21 > EMA50 > EMA200 → BULLISH
             EMA21 < EMA50 < EMA200 → BEARISH
  H1 entry : price crosses EMA21 in bias direction (pullback entry)
             RSI14 between 35-65 (not overbought/oversold at entry)
             Session hours respected (same as live agent)
  SL       : entry ± ATR14_h1 x sl_mult
  TP       : entry ± ATR14_h1 x tp_mult
  Size     : one position per instrument at a time

Usage:
  python tools/backtest.py                        # defaults: 3yr, SL=1.5, TP=2.5
  python tools/backtest.py --years 5 --sl 1.5 --tp 3.0
  python tools/backtest.py --sweep                # test TP 2.0 / 2.5 / 3.0 / 3.5
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import MetaTrader5 as mt5
except ImportError:
    print("MetaTrader5 not installed. Run: pip install MetaTrader5")
    sys.exit(1)

from config import Config

# -- Parameters ----------------------------------------------------------------

@dataclass
class BacktestParams:
    years: int = 3
    sl_atr_mult: float = 1.5
    tp_atr_mult: float = 2.5
    rsi_lo: float = 35.0   # min RSI for BUY entry
    rsi_hi: float = 65.0   # max RSI for SELL entry
    spread_atr_pct: float = 0.05  # spread = ATR * this (conservative)


# -- Indicator helpers ---------------------------------------------------------

def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()

def _rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)

def _atr(hi: pd.Series, lo: pd.Series, cl: pd.Series, n: int = 14) -> pd.Series:
    tr = pd.concat([hi - lo, (hi - cl.shift()).abs(), (lo - cl.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()

def _add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ema21"]  = _ema(df["c"], 21)
    df["ema50"]  = _ema(df["c"], 50)
    df["ema200"] = _ema(df["c"], 200)
    df["rsi14"]  = _rsi(df["c"], 14)
    df["atr14"]  = _atr(df["h"], df["l"], df["c"], 14)
    return df.iloc[210:]  # drop EMA200 warmup period


# -- MT5 data fetch ------------------------------------------------------------

_TF_MAP = {"H4": mt5.TIMEFRAME_H4, "H1": mt5.TIMEFRAME_H1}

def _fetch(symbol: str, tf: str, years: int) -> pd.DataFrame | None:
    utc_from = datetime.now(timezone.utc) - timedelta(days=365 * years + 60)
    rates = mt5.copy_rates_from(symbol, _TF_MAP[tf], utc_from, 200_000)
    if rates is None or len(rates) == 0:
        return None
    df = pd.DataFrame(rates)[["time", "open", "high", "low", "close"]]
    df.columns = ["t", "o", "h", "l", "c"]
    df["t"] = pd.to_datetime(df["t"], unit="s", utc=True)
    return df.set_index("t").sort_index()


# -- Trade data structures -----------------------------------------------------

@dataclass
class Trade:
    symbol: str
    side: str
    entry_time: pd.Timestamp
    entry_price: float
    sl: float
    tp: float
    exit_time: pd.Timestamp | None = None
    exit_price: float | None = None
    result: str | None = None   # WIN / LOSS
    pnl_r: float = 0.0          # profit in R-multiples
    rr_achieved: float = 0.0


@dataclass
class SymbolResult:
    symbol: str
    display: str
    trades: list[Trade] = field(default_factory=list)

    @property
    def closed(self) -> list[Trade]:
        return [t for t in self.trades if t.result in ("WIN", "LOSS")]

    @property
    def win_rate(self) -> float:
        c = self.closed
        return sum(1 for t in c if t.result == "WIN") / len(c) if c else 0.0

    @property
    def avg_win_rr(self) -> float:
        wins = [t for t in self.closed if t.result == "WIN"]
        return sum(t.rr_achieved for t in wins) / len(wins) if wins else 0.0

    @property
    def expectancy(self) -> float:
        c = self.closed
        if not c:
            return 0.0
        wr = self.win_rate
        wins = [t for t in c if t.result == "WIN"]
        losses = [t for t in c if t.result == "LOSS"]
        avg_w = sum(t.rr_achieved for t in wins) / len(wins) if wins else 0.0
        avg_l = abs(sum(t.pnl_r for t in losses) / len(losses)) if losses else 1.0
        return wr * avg_w - (1 - wr) * avg_l

    @property
    def profit_factor(self) -> float:
        gw = sum(t.pnl_r for t in self.closed if t.result == "WIN")
        gl = abs(sum(t.pnl_r for t in self.closed if t.result == "LOSS"))
        return gw / gl if gl > 0 else 0.0

    @property
    def max_drawdown_r(self) -> float:
        c = self.closed
        if not c:
            return 0.0
        running = peak = max_dd = 0.0
        for t in c:
            running += t.pnl_r
            if running > peak:
                peak = running
            max_dd = max(max_dd, peak - running)
        return max_dd

    def by_year(self) -> dict[int, list[Trade]]:
        d: dict[int, list[Trade]] = {}
        for t in self.closed:
            d.setdefault(t.entry_time.year, []).append(t)
        return d


# -- Core simulation -----------------------------------------------------------

def _run_symbol(
    symbol: str,
    display: str,
    broker_symbol: str,
    session_start: int,
    session_end: int,
    min_atr: float,
    params: BacktestParams,
) -> SymbolResult | None:
    h4_raw = _fetch(broker_symbol, "H4", params.years)
    h1_raw = _fetch(broker_symbol, "H1", params.years)

    if h4_raw is None or h1_raw is None:
        print(f"  [SKIP] {broker_symbol}: MT5 returned no data")
        return None
    if len(h4_raw) < 400 or len(h1_raw) < 600:
        print(f"  [SKIP] {broker_symbol}: not enough history ({len(h4_raw)} H4, {len(h1_raw)} H1 bars)")
        return None

    h4 = _add_indicators(h4_raw)
    h1 = _add_indicators(h1_raw)
    return _simulate(symbol, display, h4, h1, session_start, session_end, min_atr, params)


def _simulate(
    symbol: str,
    display: str,
    h4: pd.DataFrame,
    h1: pd.DataFrame,
    session_start: int,
    session_end: int,
    min_atr: float,
    params: BacktestParams,
) -> SymbolResult | None:
    h4_idx = h4.index

    res = SymbolResult(symbol=symbol, display=display)
    open_trade: Trade | None = None

    # Pre-convert to numpy for fast searchsorted O(log n) H4 lookup
    h4_idx_np = h4_idx.asi8  # nanoseconds int64

    h1_arr  = h1.to_numpy()          # shape (n, cols)
    h1_cols = {c: i for i, c in enumerate(h1.columns)}
    C = h1_cols["c"]; H_ = h1_cols["h"]; L_ = h1_cols["l"]
    E21 = h1_cols["ema21"]; A14 = h1_cols["atr14"]; R14 = h1_cols["rsi14"]
    h4_arr  = h4.to_numpy()
    h4_cols = {c: i for i, c in enumerate(h4.columns)}
    H4E21 = h4_cols["ema21"]; H4E50 = h4_cols["ema50"]; H4E200 = h4_cols["ema200"]

    for i in range(1, len(h1)):
        row      = h1_arr[i]
        bar_time = h1.index[i]
        prev_row = h1_arr[i - 1]

        # Session filter (same as live agent)
        bar_hour = bar_time.hour
        if session_end < 24 and not (session_start <= bar_hour < session_end):
            continue

        atr_val = float(row[A14])
        if np.isnan(atr_val) or np.isnan(row[E21]) or np.isnan(row[R14]):
            continue
        if atr_val < min_atr:
            continue

        # -- Manage open position ---------------------------------------------
        if open_trade is not None:
            sl_dist = abs(open_trade.entry_price - open_trade.sl)
            hit_sl = hit_tp = False
            if open_trade.side == "BUY":
                hit_sl = float(row[L_]) <= open_trade.sl
                hit_tp = float(row[H_]) >= open_trade.tp
            else:
                hit_sl = float(row[H_]) >= open_trade.sl
                hit_tp = float(row[L_]) <= open_trade.tp

            if hit_sl or hit_tp:
                open_trade.exit_time = bar_time
                if hit_sl and hit_tp:
                    open_trade.result = "LOSS"
                    open_trade.exit_price = open_trade.sl
                    open_trade.pnl_r = -1.0
                    open_trade.rr_achieved = 0.0
                elif hit_tp:
                    open_trade.result = "WIN"
                    open_trade.exit_price = open_trade.tp
                    tp_dist = abs(open_trade.tp - open_trade.entry_price)
                    open_trade.rr_achieved = tp_dist / sl_dist if sl_dist > 0 else 0.0
                    open_trade.pnl_r = open_trade.rr_achieved
                else:
                    open_trade.result = "LOSS"
                    open_trade.exit_price = open_trade.sl
                    open_trade.pnl_r = -1.0
                    open_trade.rr_achieved = 0.0
                res.trades.append(open_trade)
                open_trade = None

        if open_trade is not None:
            continue  # one position at a time

        # -- H4 bias — O(log n) binary search --------------------------------
        pos = np.searchsorted(h4_idx_np, bar_time.value, side="left") - 1
        if pos < 0:
            continue
        h4b = h4_arr[pos]
        if np.isnan(h4b[H4E21]):
            continue

        h4_bull = h4b[H4E21] > h4b[H4E50] > h4b[H4E200]
        h4_bear = h4b[H4E21] < h4b[H4E50] < h4b[H4E200]

        # -- H1 entry signal (EMA21 crossover in bias direction) --------------
        close      = float(row[C])
        ema21      = float(row[E21])
        prev_close = float(prev_row[C])
        prev_ema21 = float(prev_row[E21])
        rsi_val    = float(row[R14])
        spread     = atr_val * params.spread_atr_pct

        signal: str | None = None
        if h4_bull and prev_close < prev_ema21 and close > ema21 and params.rsi_lo < rsi_val < params.rsi_hi:
            signal = "BUY"
        elif h4_bear and prev_close > prev_ema21 and close < ema21 and params.rsi_lo < rsi_val < params.rsi_hi:
            signal = "SELL"

        if signal is None:
            continue

        entry  = close + spread if signal == "BUY" else close - spread
        sl_d   = atr_val * params.sl_atr_mult
        tp_d   = atr_val * params.tp_atr_mult
        sl     = entry - sl_d if signal == "BUY" else entry + sl_d
        tp     = entry + tp_d if signal == "BUY" else entry - tp_d

        open_trade = Trade(
            symbol=symbol, side=signal,
            entry_time=bar_time, entry_price=entry, sl=sl, tp=tp,
        )

    # Close any still-open trade at last price (mark-to-market)
    if open_trade is not None:
        last = h1.iloc[-1]
        lp = float(last["c"])
        open_trade.exit_time  = h1.index[-1]
        open_trade.exit_price = lp
        sl_d   = abs(open_trade.entry_price - open_trade.sl)
        pnl_d  = (lp - open_trade.entry_price) if open_trade.side == "BUY" else (open_trade.entry_price - lp)
        rr     = pnl_d / sl_d if sl_d > 0 else 0.0
        open_trade.pnl_r       = rr
        open_trade.rr_achieved = max(rr, 0.0)
        open_trade.result      = "WIN" if rr > 0 else "LOSS"
        res.trades.append(open_trade)

    return res


# -- Report --------------------------------------------------------------------

def _print_report(results: list[SymbolResult], params: BacktestParams) -> None:
    W = 68
    print("\n" + "=" * W)
    print(f"  MIDTRADE BACKTEST — {params.years}yr | SL={params.sl_atr_mult}xATR | TP={params.tp_atr_mult}xATR")
    print("=" * W)

    all_closed: list[Trade] = []

    for res in results:
        c = res.closed
        if not c:
            print(f"\n  {res.display} ({res.symbol}): 0 closed trades")
            continue
        all_closed.extend(c)

        wins   = [t for t in c if t.result == "WIN"]
        losses = [t for t in c if t.result == "LOSS"]
        net    = sum(t.pnl_r for t in c)

        print(f"\n  {'-'*60}")
        print(f"  {res.display} ({res.symbol})")
        print(f"  Trades : {len(c)}   Wins: {len(wins)}   Losses: {len(losses)}")
        print(f"  Win rate   : {res.win_rate*100:.1f}%")
        print(f"  Avg win R  : {res.avg_win_rr:.2f}x")
        print(f"  Expectancy : {res.expectancy:+.3f}R per trade")
        print(f"  Profit fct : {res.profit_factor:.2f}")
        print(f"  Net P&L    : {net:+.1f}R   Max DD: {res.max_drawdown_r:.1f}R")

        for year, trades in sorted(res.by_year().items()):
            wr  = sum(1 for t in trades if t.result == "WIN") / len(trades) * 100
            pnl = sum(t.pnl_r for t in trades)
            bar = "+" * int(max(pnl, 0) * 2) + "-" * int(max(-pnl, 0) * 2)
            print(f"    {year}: {len(trades):3d} trades | WR {wr:4.0f}% | {pnl:+6.1f}R  {bar[:30]}")

    # -- Combined -------------------------------------------------------------
    if not all_closed:
        print("\n  No closed trades across all instruments.")
        return

    total  = len(all_closed)
    wins_n = sum(1 for t in all_closed if t.result == "WIN")
    wr     = wins_n / total
    wins   = [t for t in all_closed if t.result == "WIN"]
    losses = [t for t in all_closed if t.result == "LOSS"]
    avg_w  = sum(t.rr_achieved for t in wins) / len(wins) if wins else 0.0
    avg_l  = abs(sum(t.pnl_r for t in losses) / len(losses)) if losses else 1.0
    exp    = wr * avg_w - (1 - wr) * avg_l
    gw     = sum(t.pnl_r for t in wins)
    gl     = abs(sum(t.pnl_r for t in losses))
    pf     = gw / gl if gl > 0 else 0.0
    net    = sum(t.pnl_r for t in all_closed)

    print(f"\n  {'='*60}")
    print(f"  COMBINED — ALL INSTRUMENTS")
    print(f"  Trades : {total}   Wins: {wins_n}   Losses: {len(losses)}")
    print(f"  Win rate   : {wr*100:.1f}%")
    print(f"  Avg win R  : {avg_w:.2f}x")
    print(f"  Expectancy : {exp:+.3f}R per trade")
    print(f"  Profit fct : {pf:.2f}")
    print(f"  Net P&L    : {net:+.1f}R")

    print(f"\n  {'-'*60}")
    if exp > 0.05:
        verdict = "POSITIVE expectancy — base strategy has edge without AI"
    elif exp > -0.05:
        verdict = "NEAR-BREAKEVEN — AI layer must add measurable alpha to be profitable"
    else:
        verdict = "NEGATIVE expectancy — base rules lose money; AI or rule revision needed"
    print(f"  VERDICT: {verdict}")
    print("=" * W)


def _sweep(cfg: Config, params: BacktestParams) -> None:
    """Test multiple TP levels — fetch data once per instrument, reuse across TP levels."""
    tp_levels = [2.0, 2.5, 3.0, 3.5]

    # Pre-fetch and prepare data for all instruments (done once)
    print("Fetching and preparing data...")
    prepared: list[tuple] = []  # (inst_meta, h4, h1)
    for inst in cfg.INSTRUMENTS:
        sym    = str(inst["symbol"])
        broker = cfg.resolve_symbol(sym)
        print(f"  {sym} ({broker})...", end=" ", flush=True)
        h4_raw = _fetch(broker, "H4", params.years)
        h1_raw = _fetch(broker, "H1", params.years)
        if h4_raw is None or h1_raw is None or len(h4_raw) < 400 or len(h1_raw) < 600:
            print("SKIP (no data)")
            continue
        h4 = _add_indicators(h4_raw)
        h1 = _add_indicators(h1_raw)
        print(f"{len(h4)} H4 bars, {len(h1)} H1 bars")
        prepared.append((inst, h4, h1))

    print(f"\nTP SENSITIVITY SWEEP  (SL={params.sl_atr_mult}xATR, {params.years}yr)")
    print(f"{'TP mult':>8} | {'Trades':>7} | {'Win %':>7} | {'Avg W R':>8} | {'Expect':>8} | {'PF':>6}")
    print("-" * 62)

    best_exp = -999.0
    rows = []
    for tp in tp_levels:
        p = BacktestParams(years=params.years, sl_atr_mult=params.sl_atr_mult, tp_atr_mult=tp)
        all_closed: list[Trade] = []
        for inst, h4, h1 in prepared:
            r = _simulate(
                symbol=str(inst["symbol"]),
                display=str(inst["display"]),
                h4=h4, h1=h1,
                session_start=int(inst["session_start_utc"]),
                session_end=int(inst["session_end_utc"]),
                min_atr=float(inst["min_atr_filter"]),
                params=p,
            )
            if r:
                all_closed.extend(r.closed)

        if not all_closed:
            continue

        n      = len(all_closed)
        wins   = [t for t in all_closed if t.result == "WIN"]
        losses = [t for t in all_closed if t.result == "LOSS"]
        wr     = len(wins) / n
        avg_w  = sum(t.rr_achieved for t in wins) / len(wins) if wins else 0.0
        avg_l  = abs(sum(t.pnl_r for t in losses) / len(losses)) if losses else 1.0
        exp    = wr * avg_w - (1 - wr) * avg_l
        gw     = sum(t.pnl_r for t in wins)
        gl     = abs(sum(t.pnl_r for t in losses))
        pf     = gw / gl if gl > 0 else 0.0
        best_exp = max(best_exp, exp)
        rows.append((tp, n, wr, avg_w, exp, pf))

    for tp, n, wr, avg_w, exp, pf in rows:
        marker = " <--" if exp == best_exp else ""
        print(f"  {tp:>5}x  | {n:>7} | {wr*100:>6.1f}% | {avg_w:>8.2f} | {exp:>+8.3f} | {pf:>6.2f}{marker}")
    print()


# -- Entry point ---------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="MIDTRADE rule-based backtest")
    parser.add_argument("--years", type=int,   default=3,   help="Years of history (default 3)")
    parser.add_argument("--sl",    type=float, default=1.5, help="SL ATR multiplier (default 1.5)")
    parser.add_argument("--tp",    type=float, default=2.5, help="TP ATR multiplier (default 2.5)")
    parser.add_argument("--sweep", action="store_true",     help="Run TP sensitivity sweep")
    args = parser.parse_args()

    params = BacktestParams(years=args.years, sl_atr_mult=args.sl, tp_atr_mult=args.tp)
    cfg    = Config()

    print(f"Connecting to MT5 (login={cfg.MT5_LOGIN}, server={cfg.MT5_SERVER})...")
    if not mt5.initialize(
        login=int(cfg.MT5_LOGIN) if cfg.MT5_LOGIN else 0,
        password=cfg.MT5_PASSWORD,
        server=cfg.MT5_SERVER,
    ):
        print(f"MT5 init failed: {mt5.last_error()}")
        sys.exit(1)

    info = mt5.account_info()
    print(f"Connected: {info.name} | Balance: {info.balance:,.2f} {info.currency}")
    print(f"Params: {params.years}yr | SL={params.sl_atr_mult}xATR | TP={params.tp_atr_mult}xATR\n")

    if args.sweep:
        _sweep(cfg, params)
        mt5.shutdown()
        return

    results: list[SymbolResult] = []
    for inst in cfg.INSTRUMENTS:
        sym    = str(inst["symbol"])
        broker = cfg.resolve_symbol(sym)
        print(f"  Processing {sym} ({broker})...")
        r = _run_symbol(
            symbol=sym,
            display=str(inst["display"]),
            broker_symbol=broker,
            session_start=int(inst["session_start_utc"]),
            session_end=int(inst["session_end_utc"]),
            min_atr=float(inst["min_atr_filter"]),
            params=params,
        )
        if r:
            results.append(r)

    mt5.shutdown()
    _print_report(results, params)


if __name__ == "__main__":
    main()
