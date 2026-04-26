"""MIDTRADE Desktop Application — monitor and control the trading agent."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    import customtkinter as ctk
except ImportError:
    print("Installing customtkinter...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "customtkinter"])
    import customtkinter as ctk

import sqlite3

MIDTRADE_DIR = Path(__file__).resolve().parent
DB_PATH      = MIDTRADE_DIR / "memory" / "journal.db"
LOG_PATH     = MIDTRADE_DIR / "midtrade.log"
ENV_PATH     = MIDTRADE_DIR / ".env"
PYTHON_EXE   = sys.executable

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# ── helpers ───────────────────────────────────────────────────────────────────

def _read_env() -> dict[str, str]:
    result: dict[str, str] = {}
    if not ENV_PATH.exists():
        return result
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            result[k.strip()] = v.strip()
    return result


def _write_env(data: dict[str, str]) -> None:
    if not ENV_PATH.exists():
        lines = [f"{k}={v}" for k, v in data.items()]
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    original = ENV_PATH.read_text(encoding="utf-8").splitlines()
    written: set[str] = set()
    output: list[str] = []
    for line in original:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=")[0].strip()
            if k in data:
                output.append(f"{k}={data[k]}")
                written.add(k)
            else:
                output.append(line)
        else:
            output.append(line)
    for k, v in data.items():
        if k not in written:
            output.append(f"{k}={v}")
    ENV_PATH.write_text("\n".join(output) + "\n", encoding="utf-8")


def _get_orchestrator_pids() -> list[int]:
    try:
        result = subprocess.run(
            ["powershell", "-command",
             "Get-CimInstance Win32_Process | "
             "Where-Object {$_.CommandLine -like '*orchestrator.py*' -and "
             "$_.CommandLine -notlike '*powershell*' -and "
             "$_.CommandLine -notlike '*app.py*'} | "
             "Select-Object -ExpandProperty ProcessId"],
            capture_output=True, text=True, timeout=6,
        )
        return [int(l.strip()) for l in result.stdout.splitlines() if l.strip().isdigit()]
    except Exception:
        return []


def _kill_orchestrator() -> None:
    for pid in _get_orchestrator_pids():
        try:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        except Exception:
            pass


def _db_query(sql: str, params: tuple = ()) -> list[dict]:
    if not DB_PATH.exists():
        return []
    try:
        with sqlite3.connect(str(DB_PATH)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def _latest_equity() -> str:
    rows = _db_query("SELECT ending_equity FROM daily_stats ORDER BY date DESC LIMIT 1")
    if rows and rows[0].get("ending_equity"):
        return f"{float(rows[0]['ending_equity']):,.2f}"
    try:
        import re
        text = LOG_PATH.read_text(encoding="utf-8", errors="replace")
        matches = re.findall(r"account equity=([\d.]+)", text)
        if matches:
            return f"{float(matches[-1]):,.2f}"
    except Exception:
        pass
    return "—"


def _read_log(n: int = 100) -> list[str]:
    try:
        return LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except Exception:
        return ["(midtrade.log not found — agent may not have started yet)"]


# ── main app ──────────────────────────────────────────────────────────────────

class MIDTRADEApp(ctk.CTk):
    REFRESH_SECS = 30

    def __init__(self) -> None:
        super().__init__()
        self.title("MIDTRADE")
        self.geometry("1050x720")
        self.minsize(850, 560)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._env    = _read_env()
        self._alive  = True

        self._build_ui()
        self._schedule_auto_refresh()
        # First refresh after short delay so window renders first
        self.after(400, self._do_refresh)

    # ── BUILD ─────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self._build_topbar()
        self._tabs = ctk.CTkTabview(self, anchor="nw")
        self._tabs.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        for name in ("Status", "Decisions", "Log", "Config", "Info"):
            self._tabs.add(name)
        self._build_status_tab()
        self._build_decisions_tab()
        self._build_log_tab()
        self._build_config_tab()
        self._build_info_tab()

    def _build_topbar(self) -> None:
        bar = ctk.CTkFrame(self, height=52, corner_radius=0)
        bar.pack(fill="x")
        bar.pack_propagate(False)

        ctk.CTkLabel(
            bar, text="MIDTRADE",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(side="left", padx=14)

        self._dot   = ctk.CTkLabel(bar, text="●", font=ctk.CTkFont(size=16), text_color="gray")
        self._dot.pack(side="left", padx=(0, 3))
        self._slbl  = ctk.CTkLabel(bar, text="STOPPED", font=ctk.CTkFont(size=13))
        self._slbl.pack(side="left", padx=(0, 16))

        self._eqlbl = ctk.CTkLabel(bar, text="", font=ctk.CTkFont(size=13))
        self._eqlbl.pack(side="left", padx=8)
        self._mlbl  = ctk.CTkLabel(bar, text="", font=ctk.CTkFont(size=12, weight="bold"))
        self._mlbl.pack(side="left", padx=8)

        ctk.CTkButton(bar, text="Refresh now", width=100,
                      command=self._do_refresh).pack(side="right", padx=8, pady=8)
        self._btn_stop  = ctk.CTkButton(
            bar, text="STOP", width=88,
            fg_color="#7a2020", hover_color="#a03030",
            command=self._stop_agent,
        )
        self._btn_stop.pack(side="right", padx=(0, 4), pady=8)
        self._btn_start = ctk.CTkButton(
            bar, text="START", width=88,
            fg_color="#1e6b1e", hover_color="#289428",
            command=self._start_agent,
        )
        self._btn_start.pack(side="right", padx=(0, 4), pady=8)

    # ── STATUS TAB ────────────────────────────────────────────────────────────

    def _build_status_tab(self) -> None:
        tab = self._tabs.tab("Status")

        ctk.CTkLabel(tab, text="Open Positions",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=8, pady=(6, 2))
        self._pos_frame = ctk.CTkScrollableFrame(tab, height=140)
        self._pos_frame.pack(fill="x", padx=8, pady=(0, 6))

        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=2)
        self._pnl_lbl   = ctk.CTkLabel(row, text="Today P&L: —", font=ctk.CTkFont(size=13))
        self._pnl_lbl.pack(side="left", padx=10)
        self._tradelbl  = ctk.CTkLabel(row, text="Trades: 0",    font=ctk.CTkFont(size=13))
        self._tradelbl.pack(side="left", padx=10)
        self._declbl    = ctk.CTkLabel(row, text="Decisions today: 0", font=ctk.CTkFont(size=13))
        self._declbl.pack(side="left", padx=10)
        self._nextlbl   = ctk.CTkLabel(row, text="", font=ctk.CTkFont(size=11), text_color="gray")
        self._nextlbl.pack(side="right", padx=10)

        ctk.CTkLabel(tab, text="Recent log activity",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=8, pady=(8, 2))
        self._act_box = ctk.CTkTextbox(
            tab, font=ctk.CTkFont(family="Courier New", size=11), state="disabled",
        )
        self._act_box.pack(fill="both", expand=True, padx=8, pady=(0, 6))

    # ── DECISIONS TAB ─────────────────────────────────────────────────────────

    def _build_decisions_tab(self) -> None:
        tab = self._tabs.tab("Decisions")
        ctk.CTkLabel(
            tab, text="Last 20 decisions — includes full Claude chain-of-thought reasoning",
            font=ctk.CTkFont(size=12), text_color="gray",
        ).pack(anchor="w", padx=8, pady=(4, 2))
        self._dec_box = ctk.CTkTextbox(
            tab, font=ctk.CTkFont(family="Courier New", size=12),
            wrap="word", state="disabled",
        )
        self._dec_box.pack(fill="both", expand=True, padx=8, pady=(0, 6))

    # ── LOG TAB ───────────────────────────────────────────────────────────────

    def _build_log_tab(self) -> None:
        tab = self._tabs.tab("Log")
        ctk.CTkLabel(
            tab, text="midtrade.log — last 100 lines, auto-refreshes every 30 s",
            font=ctk.CTkFont(size=12), text_color="gray",
        ).pack(anchor="w", padx=8, pady=(4, 2))
        self._log_box = ctk.CTkTextbox(
            tab, font=ctk.CTkFont(family="Courier New", size=11),
            wrap="none", state="disabled",
        )
        self._log_box.pack(fill="both", expand=True, padx=8, pady=(0, 6))

    # ── CONFIG TAB ────────────────────────────────────────────────────────────

    def _build_config_tab(self) -> None:
        tab = self._tabs.tab("Config")
        self._cfg_entries: dict[str, ctk.CTkEntry] = {}

        FIELDS = [
            ("PAPER_TRADING",     "Paper Trading mode",          "true = no real orders",                False),
            ("BROKER",            "Broker profile",              "OANDA_TMS / TMS / LHFX",              False),
            ("MT5_PATH",          "MT5 terminal64.exe path",     r"e.g. C:\Program Files\...",           False),
            ("MT5_LOGIN",         "MT5 login (account number)",  "",                                      False),
            ("MT5_PASSWORD",      "MT5 password",                "",                                      True),
            ("MT5_SERVER",        "MT5 server",                  "e.g. OANDATMS-MT5",                    False),
            ("ANTHROPIC_API_KEY", "Anthropic API key",           "sk-ant-…",                             True),
        ]

        scroll = ctk.CTkScrollableFrame(tab)
        scroll.pack(fill="both", expand=True, padx=10, pady=8)

        ctk.CTkLabel(
            scroll,
            text="Changes take effect after restarting the agent (STOP then START).",
            font=ctk.CTkFont(size=12), text_color="#f39c12",
        ).pack(anchor="w", pady=(0, 10))

        for key, label, hint, secret in FIELDS:
            row = ctk.CTkFrame(scroll, fg_color="transparent")
            row.pack(fill="x", pady=5)
            ctk.CTkLabel(
                row, text=label, width=220, anchor="w",
                font=ctk.CTkFont(size=12, weight="bold"),
            ).pack(side="left")
            entry = ctk.CTkEntry(row, width=400, show="*" if secret else "",
                                 placeholder_text=hint)
            val = self._env.get(key, "")
            if val:
                entry.insert(0, val)
            entry.pack(side="left", padx=8)
            self._cfg_entries[key] = entry

        btn_row = ctk.CTkFrame(scroll, fg_color="transparent")
        btn_row.pack(anchor="w", pady=10)
        ctk.CTkButton(btn_row, text="Save .env", width=140,
                      command=self._save_config).pack(side="left", padx=(0, 12))
        self._cfg_status = ctk.CTkLabel(btn_row, text="")
        self._cfg_status.pack(side="left")

    # ── INFO TAB ──────────────────────────────────────────────────────────────

    def _build_info_tab(self) -> None:
        import sys as _sys
        _sys.path.insert(0, str(MIDTRADE_DIR))
        try:
            from config import Config, RiskConfig
            cfg = Config()
            risk: RiskConfig = cfg.RISK
        except Exception as exc:
            tab = self._tabs.tab("Info")
            ctk.CTkLabel(tab, text=f"Could not load config: {exc}").pack(pady=20)
            return

        tab = self._tabs.tab("Info")
        scroll = ctk.CTkScrollableFrame(tab)
        scroll.pack(fill="both", expand=True, padx=10, pady=8)

        def section(title: str) -> None:
            ctk.CTkLabel(
                scroll, text=title,
                font=ctk.CTkFont(size=14, weight="bold"),
                anchor="w",
            ).pack(fill="x", pady=(14, 4))
            ctk.CTkFrame(scroll, height=1, fg_color="#444").pack(fill="x", pady=(0, 6))

        def row(label: str, value: str) -> None:
            f = ctk.CTkFrame(scroll, fg_color="transparent")
            f.pack(fill="x", pady=2)
            ctk.CTkLabel(f, text=label, width=240, anchor="w",
                         font=ctk.CTkFont(size=12), text_color="gray").pack(side="left")
            ctk.CTkLabel(f, text=value, anchor="w",
                         font=ctk.CTkFont(size=12, weight="bold")).pack(side="left")

        # ── Instruments ────────────────────────────────────────────────────────
        section("Instrumenty")
        session_labels = {(7, 21): "Europa+USA 07-21 UTC", (13, 21): "USA 13-21 UTC",
                          (0, 21): "Azja+Europa+USA 00-21 UTC"}
        for inst in cfg.INSTRUMENTS:
            sym   = str(inst["symbol"])
            disp  = str(inst["display"])
            sess  = session_labels.get((int(inst["session_start_utc"]), int(inst["session_end_utc"])),
                                       f"{inst['session_start_utc']}-{inst['session_end_utc']} UTC")
            broker = cfg.resolve_symbol(sym)
            row(f"  {disp} ({sym})", f"broker: {broker}  |  sesja: {sess}  |  min ATR: {inst['min_atr_filter']}")

        # ── Strategy ───────────────────────────────────────────────────────────
        section("Strategia")
        row("Timeframe bias",      "H4 — kierunek trendu (EMA 21/50/200)")
        row("Timeframe wejścia",   "H1 — precyzja sygnału")
        row("Wskaźniki",           "EMA 21/50/200, RSI 14, MACD, ATR 14, Bollinger Bands")
        row("Detekcja reżimu",     "TRENDING / RANGING / BREAKOUT z H4 EMA + ATR")
        row("Analiza AI",          "Claude (ReAct 5-step): H4 → H1 → confluencja → ryzyko → news")
        row("Confluencja",         "min. wynik decyduje o sile sygnału (trend+momentum+wsparcie)")
        row("Wiedza makro",        "Kalendarz ForexFactory + DuckDuckGo (Trump/tariffs/events)")
        row("Uczenie się",         "Tygodniowe notatki wzorców per instrument (winning/losing patterns)")
        row("Skan",                "Co godzinę (minuta :05), pozycje monitorowane co 15 min")
        row("Poniedziałki",        "Opóźnienie wejść + lista unikanych instrumentów (gap risk)")

        # ── Risk Management ────────────────────────────────────────────────────
        section("Zarządzanie ryzykiem")
        row("Ryzyko per trade",    f"{risk.max_single_trade_risk_pct*100:.1f}% equity")
        row("Maks. ryzyko portfela", f"{risk.max_account_risk_pct*100:.0f}% equity łącznie (wszystkie pozycje)")
        row("Dzienny drawdown",    f"Stop trading przy -{risk.max_daily_drawdown_pct*100:.0f}% dziennie")
        row("Tygodniowy drawdown", f"Stop trading przy -{risk.max_weekly_drawdown_pct*100:.0f}% tygodniowo")
        row("Min R:R",             f"{risk.min_rr_ratio} — odrzuca sygnały poniżej tego progu")
        row("Stop Loss",           f"ATR × {risk.atr_sl_multiplier} (dynamiczny, rynkowy)")
        row("Trailing Stop",       "Break-even przy +1R, trailing 1:1 za ceną przy +2R")
        row("Blokada newsów",      f"±{risk.news_block_minutes} min od high-impact events (ForexFactory)")
        row("Rozmiar pozycji",     "Half-Kelly gdy ≥20 zamkniętych transakcji, ATR-based gdy mniej")
        row("Circuit breaker",     "3 błędy API → pauza 10 min (ochrona przed kosztami)")
        row("Paper trading",       "TAK" if cfg.PAPER_TRADING else "NIE — tryb LIVE")

    # ── ACTIONS ───────────────────────────────────────────────────────────────

    def _start_agent(self) -> None:
        if _get_orchestrator_pids():
            return
        try:
            subprocess.Popen(
                [PYTHON_EXE, str(MIDTRADE_DIR / "orchestrator.py")],
                cwd=str(MIDTRADE_DIR),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
            time.sleep(2)
            self._do_refresh()
        except Exception as exc:
            self._slbl.configure(text=f"Start failed: {exc}", text_color="#e74c3c")

    def _stop_agent(self) -> None:
        _kill_orchestrator()
        time.sleep(1)
        self._do_refresh()

    def _save_config(self) -> None:
        data = {k: e.get() for k, e in self._cfg_entries.items()}
        try:
            _write_env(data)
            self._env = _read_env()
            self._cfg_status.configure(
                text="Saved. Restart agent for changes to take effect.",
                text_color="#2ecc71",
            )
        except Exception as exc:
            self._cfg_status.configure(text=f"Error: {exc}", text_color="#e74c3c")

    # ── REFRESH ───────────────────────────────────────────────────────────────

    def _do_refresh(self) -> None:
        threading.Thread(target=self._fetch_and_update, daemon=True).start()

    def _fetch_and_update(self) -> None:
        pids    = _get_orchestrator_pids()
        equity  = _latest_equity()
        paper   = self._env.get("PAPER_TRADING", "true").lower() != "false"
        today   = datetime.utcnow().strftime("%Y-%m-%d")

        positions = _db_query(
            "SELECT symbol, side, lot_size, open_price, sl_price, tp_price, open_time "
            "FROM trades WHERE close_time IS NULL ORDER BY open_time DESC"
        )
        stats = _db_query(
            "SELECT net_pnl, trades_count FROM daily_stats WHERE date=?", (today,)
        )
        dec_count_rows = _db_query(
            "SELECT COUNT(*) AS c FROM decisions WHERE timestamp LIKE ?", (f"{today}%",)
        )
        decisions = _db_query(
            "SELECT timestamp, symbol, signal, confidence, h4_bias, reasoning, gate_result "
            "FROM decisions ORDER BY timestamp DESC LIMIT 20"
        )
        log_lines = _read_log(100)
        act_lines = log_lines[-18:]

        self.after(0, self._apply_update,
                   pids, equity, paper, positions, stats,
                   dec_count_rows, decisions, log_lines, act_lines)

    def _apply_update(
        self, pids, equity, paper, positions, stats,
        dec_count_rows, decisions, log_lines, act_lines,
    ) -> None:
        # --- top bar ---
        running = bool(pids)
        self._dot.configure(text_color="#2ecc71" if running else "#e74c3c")
        pid_str = f" (PID {pids[0]})" if running else ""
        self._slbl.configure(text=f"RUNNING{pid_str}" if running else "STOPPED",
                              text_color="#2ecc71" if running else "#e74c3c")
        self._eqlbl.configure(text=f"Equity: {equity} PLN" if equity != "—" else "")
        self._mlbl.configure(
            text="PAPER" if paper else "LIVE",
            text_color="#f39c12" if paper else "#e74c3c",
        )
        self._nextlbl.configure(
            text=f"Last refresh: {datetime.utcnow().strftime('%H:%M:%S')} UTC"
        )

        # --- positions ---
        for w in self._pos_frame.winfo_children():
            w.destroy()
        if not positions:
            ctk.CTkLabel(self._pos_frame, text="No open positions in journal",
                         text_color="gray").pack(anchor="w", padx=6, pady=4)
        else:
            cols  = ["Symbol", "Side", "Lots", "Entry", "SL", "TP", "Opened"]
            widths = [100, 55, 55, 95, 95, 95, 135]
            hrow = ctk.CTkFrame(self._pos_frame, fg_color="transparent")
            hrow.pack(fill="x")
            for c, w in zip(cols, widths):
                ctk.CTkLabel(hrow, text=c, width=w, anchor="w",
                             font=ctk.CTkFont(size=11, weight="bold")).pack(side="left")
            for pos in positions:
                pr = ctk.CTkFrame(self._pos_frame, fg_color="transparent")
                pr.pack(fill="x")
                sc = "#2ecc71" if pos["side"] == "BUY" else "#e74c3c"
                vals = [
                    pos["symbol"],
                    pos["side"],
                    str(pos["lot_size"]),
                    f"{float(pos['open_price'] or 0):.5g}",
                    f"{float(pos['sl_price'] or 0):.5g}",
                    f"{float(pos['tp_price'] or 0):.5g}",
                    str(pos["open_time"] or "")[:16],
                ]
                for val, w in zip(vals, widths):
                    ctk.CTkLabel(
                        pr, text=val, width=w, anchor="w",
                        font=ctk.CTkFont(size=11),
                        text_color=sc if val in ("BUY", "SELL") else "white",
                    ).pack(side="left")

        # --- stats ---
        pnl    = float((stats[0]["net_pnl"]      if stats else None) or 0)
        trades = int((stats[0]["trades_count"]    if stats else None) or 0)
        dcount = int((dec_count_rows[0]["c"]      if dec_count_rows else None) or 0)
        self._pnl_lbl.configure(
            text=f"Today P&L: {pnl:+.2f} PLN",
            text_color="#2ecc71" if pnl >= 0 else "#e74c3c",
        )
        self._tradelbl.configure(text=f"Trades: {trades}")
        self._declbl.configure(text=f"Decisions today: {dcount}")

        # --- activity log ---
        self._set_textbox(self._act_box, "\n".join(act_lines))

        # --- decisions ---
        lines: list[str] = []
        for d in decisions:
            ts   = str(d["timestamp"] or "")[:16]
            sym  = str(d["symbol"] or "").ljust(12)
            sig  = str(d["signal"] or "HOLD").ljust(5)
            conf = float(d["confidence"] or 0)
            h4   = str(d["h4_bias"] or "—")
            gate = str(d["gate_result"] or "")
            lines.append(f"{'─'*70}")
            lines.append(f"{ts}  {sym}  {sig}  conf={conf:.0%}  H4={h4}  gate={gate}")
            reasoning = str(d["reasoning"] or "").strip()
            if reasoning:
                for rl in reasoning.splitlines()[:30]:
                    lines.append(f"  {rl}")
            lines.append("")
        self._set_textbox(self._dec_box, "\n".join(lines))

        # --- log ---
        self._set_textbox(self._log_box, "\n".join(log_lines))

    @staticmethod
    def _set_textbox(box: ctk.CTkTextbox, text: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", text)
        box.see("end")
        box.configure(state="disabled")

    # ── AUTO-REFRESH ──────────────────────────────────────────────────────────

    def _schedule_auto_refresh(self) -> None:
        def tick() -> None:
            if self._alive:
                self._do_refresh()
                self.after(self.REFRESH_SECS * 1000, tick)
        self.after(self.REFRESH_SECS * 1000, tick)

    def _on_close(self) -> None:
        pids = _get_orchestrator_pids()
        if pids:
            dlg = ctk.CTkToplevel(self)
            dlg.title("Zamknij MIDTRADE")
            dlg.geometry("360x140")
            dlg.resizable(False, False)
            dlg.grab_set()
            dlg.lift()

            ctk.CTkLabel(
                dlg,
                text=f"Agent działa (PID {pids[0]}).\nCo zrobić z agentem?",
                font=ctk.CTkFont(size=13),
            ).pack(pady=(18, 12))

            btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
            btn_row.pack()

            def _stop_and_close():
                _kill_orchestrator()
                dlg.destroy()
                self._alive = False
                self.destroy()

            def _keep_and_close():
                dlg.destroy()
                self._alive = False
                self.destroy()

            def _cancel():
                dlg.destroy()

            ctk.CTkButton(btn_row, text="Zatrzymaj agenta", width=130,
                          fg_color="#7a2020", hover_color="#a03030",
                          command=_stop_and_close).pack(side="left", padx=6)
            ctk.CTkButton(btn_row, text="Zostaw w tle", width=120,
                          command=_keep_and_close).pack(side="left", padx=6)
            ctk.CTkButton(btn_row, text="Anuluj", width=80,
                          fg_color="gray30", hover_color="gray40",
                          command=_cancel).pack(side="left", padx=6)
        else:
            self._alive = False
            self.destroy()


# ── entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    app = MIDTRADEApp()
    app.mainloop()


if __name__ == "__main__":
    main()
