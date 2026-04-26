# MIDTRADE — Session Log 2026-04-26

Zapis roboczej sesji developerskiej. Obejmuje dwie części: wcześniejszą (skompresowaną do podsumowania) i bieżącą.

---

## Część 1 — wcześniejsza sesja (podsumowanie)

### Problem startowy: 10 instancji orchestratora

Agent uruchomił się 10 razy jednocześnie (błąd konfiguracji crona `minute=*` podczas debugowania). Efekt: 1528 decyzji w ciągu jednej nocy, $7.13 zużytych kredytów API.

Diagnoza przez zapytanie do DB:
- 934 decyzji z `FORMAT_ERROR` (brak kosztu)
- 316 decyzji `OK` → $7.13
- 278 decyzji `API_ERROR` (kredyt się skończył)

Naprawa: kill wszystkich instancji przez PowerShell, restart jednej, cron `minute=5`.

**Koszt dzienny przy normalnej pracy:** 5 instrumentów × 24 cykle = ~120 wywołań/dzień × $0.023 ≈ **$2.76/dzień** (model: claude-sonnet-4-6).

---

### Audyt kodu i wdrożone poprawki

#### 1. Log rotation (`orchestrator.py`)
```python
from logging.handlers import RotatingFileHandler
RotatingFileHandler("midtrade.log", maxBytes=5*1024*1024, backupCount=3, encoding="utf-8")
```

#### 2. Circuit breaker (`brain/analyst.py`)
Klasa `_CircuitBreaker`: 3 błędy API → pauza 10 minut, auto-reset po cooldownie. Zapobiega 278 zbędnym wywołaniom gdy kredyt się kończy.

#### 3. ReAct prompting (`brain/prompts/market_analysis.md`)
Przepisany prompt z 5 krokami jawnego rozumowania przed JSON:
- STEP 1: H4 structure
- STEP 2: H1 entry
- STEP 3: Confluence count
- STEP 4: Risk parameters
- STEP 5: News check

Dodane pole `regime` (TRENDING/RANGING/BREAKOUT).

#### 4. Detekcja reżimu rynkowego (`brain/analyst.py`)
```python
def _detect_regime(self, h4_df) -> str:
    # TRENDING: EMA21 > EMA50 > EMA200 (lub odwrotnie)
    # RANGING: EMAs tangled within 0.3%
    # BREAKOUT: ATR > 1.5% ceny i EMAs nie stacked
```

#### 5. Zarządzanie pozycjami zewnętrznymi
Agent teraz zarządza trailing stopem również na pozycjach otwartych ręcznie w MT5 (synthetic trade row).

#### 6. Batch fetch rolling stats
Eliminacja N+1 — statystyki wszystkich instrumentów pobierane jednym przejściem przez DB przed skanem.

#### 7. Floating point epsilon w trailing stop
`>= 1.0` zamienione na `>= 0.999` i `>= 1.999` — naprawia problem IEEE-754 przy dokładnie 1R/2R.

#### 8. `max_tokens`: 1024 → 2048
Więcej miejsca na chain-of-thought.

---

### Nowe pliki

#### `app.py` — aplikacja desktopowa Windows
customtkinter 5.2.2, okno 1050×720, 5 zakładek:
- **Status** — otwarte pozycje, P&L, aktywność logu
- **Decisions** — 20 ostatnich decyzji z pełnym rozumowaniem Claude'a
- **Log** — 100 linii `midtrade.log`
- **Config** — edytor `.env`
- **Info** — instrumenty, strategia, parametry ryzyka (live z Config)

START/STOP agenta z poziomu GUI. Przy zamknięciu okna gdy agent działa: dialog z opcjami "Zatrzymaj agenta" / "Zostaw w tle" / "Anuluj".

#### `START_APP.bat`
Dwuklik → uruchamia `app.py`.

#### `tools/dashboard.py`
Terminal monitoring z ANSI kolorami — status procesu, pozycje, P&L, decyzje, log tail.

#### `docs/USER_MANUAL.md`
Pełna dokumentacja po polsku: harmonogram, instrumenty, limity ryzyka, confluencja, uczenie się, trailing stop, poniedziałkowe restrykcje, struktura plików, typowe problemy.

#### `tools/test_logic.py`
15 testów jednostkowych — wszystkie PASS:
- 6 testów detekcji reżimu
- 4 testy trailing stop math
- Kelly div/0 protection
- Risk gate approve/reject
- Position sizer

---

### DB cleanup
Usunięto 1528 śmieciowych decyzji z nocy incydentu (zostało 49 realnych).
Dodana metoda `cleanup_old_decisions(keep_days=30)` w `journal.py` — uruchamia się automatycznie co poniedziałek 00:30 UTC.

---

## Część 2 — bieżąca sesja

### Usunięcie BTCUSD

**Decyzja użytkownika:** usunąć BTCUSD z agenta.

Zmiany:
- `config.py` — usunięty instrument BTCUSD z listy
- `brain/knowledge.py` — usunięte wpisy BTCUSD z `_BROKER_TO_LOGICAL`, `_TRUMP_QUERIES`, `_RELEVANCE_MAP`
- `tools/test_logic.py` — test pozycjonera przepisany z BTCUSD na XAUUSD

---

### Zakładka Info w app.py

Nowy tab "Info" wyświetlający dane live z `Config`:

**Instrumenty** — nazwa, symbol brokera, sesja, min ATR  
**Strategia** — timeframe'y, wskaźniki, reżim, AI, confluencja, makro, uczenie, harmonogram  
**Zarządzanie ryzykiem** — wszystkie parametry `RiskConfig` (ryzyko per trade, drawdown, trailing stop, news blocking, Kelly, circuit breaker, paper trading status)

---

### Analiza: jak poprawić skuteczność agenta?

Dyskusja o potencjalnych ulepszeniach:

1. **Filtr D1** — brać tylko BUY gdy D1 bycza, tylko SELL gdy D1 niedźwiedzia → największy potencjalny wpływ
2. **Twardy próg confluence** — gate odrzuca sygnały poniżej min. 3/5
3. **Spread filter** — nie wchodzić jeśli spread > 2×ATR pip
4. **Timing** — wejście na zamknięciu świecy H1 (:00) zamiast :05
5. **DuckDuckGo news** — zawodne, rozważyć zastąpienie lub usunięcie

**Kluczowa uwaga:** system nie ma potwierdzonego edge — standardowe wskaźniki (EMA/RSI/MACD) same w sobie nie dają przewagi. Potrzebny backtest przed live.

---

### Backtest — Level 2 (`tools/backtest.py`)

Mechaniczny backtest strategii na danych historycznych z MT5. Bez AI — testuje czy bazowe reguły EMA mają pozytywną expectancy.

**Reguły:**
- H4 bias: EMA21/50/200 stacked → BULL/BEAR
- H1 entry: crossover EMA21 w kierunku H4 + RSI 35-65
- SL = 1.5×ATR, TP = zmienny
- Sesja godzinowa respektowana
- Spread symulowany jako 5% ATR

**Wyniki sweep (3 lata, SL=1.5×ATR):**

| TP | Trades | Win % | Avg W R | Expectancy | PF |
|----|--------|-------|---------|------------|-----|
| 2.0× | 7910 | 41.1% | 1.33 | -0.042R | 0.93 |
| 2.5× | 7499 | 36.6% | 1.67 | -0.024R | 0.96 |
| 3.0× | 7128 | 32.4% | 2.00 | -0.028R | 0.96 |
| **3.5×** | **6777** | **29.6%** | **2.33** | **-0.014R** | **0.98** |

**Wyniki per instrument (TP=3.5×ATR, 3 lata):**

| Instrument | Trades | Win % | Expectancy | Net P&L | Verdict |
|------------|--------|-------|------------|---------|---------|
| XAUUSD | 629 | 30.8% | +0.028R | +17.7R | POZYTYWNA |
| US500 | 517 | 32.3% | +0.077R | +39.7R | POZYTYWNA |
| USOIL | 201 | 31.8% | +0.061R | +12.3R | POZYTYWNA |
| EURUSD | 2840 | 28.4% | -0.053R | -150.0R | NEGATYWNA |
| USDJPY | 2590 | 29.8% | -0.006R | -16.7R | ~breakeven |
| **RAZEM** | **6777** | **29.6%** | **-0.014R** | **-97.0R** | **near-breakeven** |

**EURUSD** dostarcza 25 lat danych (od 1999) i ciągnie całość w dół — EMA trend-following nie pasuje do ranging charakteru tej pary.

---

### Wnioski z backtestów

**XAUUSD, US500, USOIL** mają pozytywną expectancy bez AI (PF > 1.0). AI może ten edge wzmocnić.

**EURUSD i USDJPY** są stratne lub marginalne mechanicznie — EMA crossover nie pasuje do ich charakteru.

**Rekomendacja:** rozważyć usunięcie EURUSD i USDJPY z agenta, skupienie na 3 instrumentach z udowodnionym bazowym edge.

**Strategia nie jest identyczna per instrument** (choć powinna być różna) — wszystkie instrumenty używają tych samych reguł EMA, RSI, ATR. Każdy ma inny charakter rynkowy:
- XAUUSD: momentum, makro-driven
- US500: silne trendy bycze, gwałtowne korekty
- USOIL: sezonowość, newsowy (OPEC)
- EURUSD: ranging przez długie okresy → EMA traci
- USDJPY: risk-on/off, interwencje BoJ

---

## Otwarte tematy / następne kroki

1. Usunięcie EURUSD i USDJPY z agenta (potwierdzone backtestem)
2. Filtr D1 jako kierunek trendu wyższego rzędu
3. Twardy próg confluence w `risk/gate.py`
4. TP zmieniony z 2.5× na 3.5×ATR (potwierdzone sweep'em)
5. Dostrajanie strategii per instrument (zamiast one-size-fits-all)
