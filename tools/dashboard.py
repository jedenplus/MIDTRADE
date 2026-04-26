"""MIDTRADE monitoring dashboard — run anytime to see what the agent is doing."""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import Config

# ── ANSI colours (Windows 10+ supports these) ──────────────────────────────
RESET  = "\033[0m"
BOLD   = "\033[1m"
GREEN  = "\033[92m"
RED    = "\033[91m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
DIM    = "\033[2m"


def _color(text: str, code: str) -> str:
    return f"{code}{text}{RESET}"


def _signal_color(signal: str) -> str:
    if signal == "BUY":
        return _color(signal, GREEN + BOLD)
    if signal == "SELL":
        return _color(signal, RED + BOLD)
    return _color(signal, YELLOW)


def _bar(value: float, max_val: float = 1.0, width: int = 20) -> str:
    filled = int(min(value / max_val, 1.0) * width)
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def show_header(config: Config) -> None:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    mode = _color("PAPER", YELLOW) if config.PAPER_TRADING else _color("LIVE", RED + BOLD)
    print()
    print(_color("=" * 65, CYAN))
    print(_color("  MIDTRADE  DASHBOARD", BOLD + CYAN) + f"   {now}   mode={mode}")
    print(_color("=" * 65, CYAN))


def show_open_positions(db_path: str) -> None:
    print(_color("\n[ OPEN TRADES ]", BOLD))
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT symbol, side, lot_size, open_price, sl_price, tp_price,
                   open_time, paper_trade
            FROM trades
            WHERE close_time IS NULL
            ORDER BY open_time DESC
            """
        ).fetchall()

    if not rows:
        print(_color("  (no open positions in journal)", DIM))
        return

    for r in rows:
        tag = _color("[PAPER]", YELLOW) if r["paper_trade"] else _color("[LIVE]", RED)
        side = _color(r["side"], GREEN if r["side"] == "BUY" else RED)
        print(
            f"  {tag} {_color(r['symbol'], BOLD)}  {side}  "
            f"{r['lot_size']} lots  @ {r['open_price']:.5g}  "
            f"SL={r['sl_price']:.5g}  TP={r['tp_price']:.5g}  "
            f"opened {r['open_time'][:16]}"
        )


def show_recent_decisions(db_path: str, limit: int = 10) -> None:
    print(_color(f"\n[ LAST {limit} DECISIONS ]", BOLD))
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT timestamp, symbol, signal, confidence, h4_bias,
                   reasoning, macro_context, gate_result
            FROM decisions
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    if not rows:
        print(_color("  (no decisions yet)", DIM))
        return

    for r in rows:
        conf = float(r["confidence"] or 0.0)
        gate = r["gate_result"] or ""
        gate_str = (
            _color("APPROVED", GREEN) if "APPROVED" in gate
            else _color(gate[:18], RED) if "REJECTED" in gate
            else _color(gate, DIM)
        )
        print(
            f"\n  {_color(r['timestamp'][:16], DIM)}  "
            f"{_color(r['symbol'], BOLD):20s}  "
            f"{_signal_color(r['signal'])}  "
            f"conf={conf:.0%}  H4={r['h4_bias'] or '?'}  gate={gate_str}"
        )
        # Show reasoning (could be multi-line chain-of-thought)
        reasoning = (r["reasoning"] or "").strip()
        if reasoning:
            # Truncate to first 600 chars for readability
            preview = reasoning[:600]
            if len(reasoning) > 600:
                preview += "..."
            for line in preview.splitlines():
                print(_color(f"    {line}", DIM))


def show_daily_stats(db_path: str) -> None:
    today = datetime.utcnow().strftime("%Y-%m-%d")
    print(_color("\n[ TODAY'S STATS ]", BOLD))
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT starting_equity, ending_equity, net_pnl, trades_count, wins, losses FROM daily_stats WHERE date = ?",
            (today,),
        ).fetchone()

    if not row:
        print(_color("  (no stats for today yet)", DIM))
        return

    eq_start, eq_end, pnl, count, wins, losses = row
    pnl = float(pnl or 0)
    count = int(count or 0)
    color = GREEN if pnl >= 0 else RED
    print(
        f"  P&L: {_color(f'{pnl:+.2f}', color)}  "
        f"trades={count}  W={wins}  L={losses}  "
        f"equity={eq_end:.2f}"
    )


def show_log_tail(log_path: str, lines: int = 20) -> None:
    print(_color(f"\n[ LAST {lines} LOG LINES ]", BOLD))
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        tail = all_lines[-lines:]
        for line in tail:
            line = line.rstrip()
            if "ERROR" in line:
                print(_color(f"  {line}", RED))
            elif "WARNING" in line:
                print(_color(f"  {line}", YELLOW))
            elif "HOLD" in line:
                print(_color(f"  {line}", DIM))
            elif "BUY" in line or "SELL" in line or "ORDER" in line:
                print(_color(f"  {line}", GREEN))
            else:
                print(f"  {line}")
    except FileNotFoundError:
        print(_color("  midtrade.log not found", RED))


def show_process_status() -> None:
    print(_color("\n[ PROCESS STATUS ]", BOLD))
    try:
        import subprocess
        result = subprocess.run(
            ["powershell", "-command",
             "Get-CimInstance Win32_Process | Where-Object {$_.CommandLine -like '*orchestrator.py*'} | "
             "Select-Object ProcessId, @{Name='MB';Expression={[int]($_.WorkingSetSize/1MB)}} | "
             "Format-Table -AutoSize"],
            capture_output=True, text=True, timeout=8
        )
        lines = [l for l in result.stdout.splitlines() if l.strip() and "Where-Object" not in l]
        if len(lines) <= 2:
            print(_color("  orchestrator NOT running", RED + BOLD))
        else:
            for line in lines:
                print(f"  {line}")
    except Exception as e:
        print(_color(f"  could not check process: {e}", DIM))


def main() -> None:
    # Enable ANSI on Windows
    os.system("")

    config = Config()
    db_path = str(config.PATHS.journal_db)
    log_path = str(Path(__file__).resolve().parent.parent / "midtrade.log")

    show_header(config)
    show_process_status()
    show_open_positions(db_path)
    show_daily_stats(db_path)
    show_recent_decisions(db_path, limit=10)
    show_log_tail(log_path, lines=20)

    print()
    print(_color("=" * 65, CYAN))
    print(_color("  Tip: run again anytime — Ctrl+C to exit", DIM))
    print()


if __name__ == "__main__":
    main()
