# MIDTRADE — User Manual

## Czym jest MIDTRADE?

MIDTRADE to autonomiczny bot tradingowy który działa 24/7 na Twoim komputerze. Co godzinę analizuje rynki przy pomocy Claude AI i otwiera/zarządza pozycjami przez MetaTrader 5. Ty nic nie musisz robić — bot podejmuje decyzje sam.

---

## Jak uruchomić

```
cd C:\Users\win\Documents\Claude\Projects\MIDTRADE
python orchestrator.py
```

Zostaw okno otwarte — bot działa dopóki okno jest aktywne. Możesz zminimalizować okno terminala.

**Sprawdzenie czy działa** — uruchom dashboard:
```
python tools\dashboard.py
```

---

## Jak sprawdzić co robi bot (Dashboard)

```
cd C:\Users\win\Documents\Claude\Projects\MIDTRADE
python tools\dashboard.py
```

Dashboard pokazuje:
- Czy proces orchestratora jest uruchomiony i ile pamięci zajmuje
- Otwarte pozycje zapisane przez bota
- Ostatnie 10 decyzji z pełnym uzasadnieniem Claude'a (w tym chain-of-thought STEP 1-5)
- Dzisiejsze statystyki P&L
- Ostatnie 20 linii loga

---

## Harmonogram działania

| Czas UTC        | Co robi bot                                              |
|-----------------|----------------------------------------------------------|
| Co godzinę :05  | Skanuje wszystkie instrumenty, wywołuje Claude AI         |
| Co 15 minut     | Sprawdza otwarte pozycje (trailing stop, break-even)      |
| Pn-Nd co 6h     | Weekend scan — zbiera newsy dla BTCUSD                   |
| Niedz. 21:00    | Generuje briefing na poniedziałkowe otwarcie             |
| Pon. 00:00      | Przelicza Kelly Criterion, generuje skill notes          |
| 21:55 UTC       | Zapisuje statystyki dnia                                  |

---

## Instrumenty

| Symbol   | Nazwa               | Sesja (UTC)   | Min. ATR |
|----------|---------------------|---------------|----------|
| EURUSD   | Euro/Dollar         | 07:00–21:00   | 0.0003   |
| USDJPY   | Dollar/Yen          | 00:00–21:00   | 0.03     |
| XAUUSD   | Złoto               | 07:00–21:00   | 0.5      |
| US500    | S&P 500             | 14:30–21:00   | 3.0      |
| USOIL    | Ropa naftowa        | 07:00–21:00   | 0.2      |
| BTCUSD   | Bitcoin             | 24/7          | 200.0    |

Bot sprawdza tylko te instrumenty w podanych oknach sesji. Poza sesją jest automatycznie HOLD.

---

## Tryb Paper vs Live

W pliku `.env`:
```
PAPER_TRADING=true   # symulacja — żadnych realnych transakcji
PAPER_TRADING=false  # live — realne zlecenia przez MT5
```

W trybie paper bot analizuje rynki i zapisuje decyzje do bazy danych, ale nie wysyła zleceń do MT5.

---

## Zarządzanie ryzykiem (automatyczne)

Bot nigdy nie przekroczy tych limitów:

| Limit                     | Wartość | Opis                                       |
|---------------------------|---------|--------------------------------------------|
| Ryzyko na transakcję      | 1%      | Maksimum kapitału ryzykowanego per trade    |
| Ryzyko łączne otwarte     | 6%      | Suma ryzyka wszystkich otwartych pozycji    |
| Dzienny drawdown          | 3%      | Po przekroczeniu — brak nowych transakcji  |
| Min. R:R                  | 1.5     | Odrzuca zlecenia z gorszym stosunkiem       |
| Blokada newsów            | 30 min  | Brak wejść przed/po high-impact events     |
| Min. confluence           | 3/4     | Wymaga 3 z 4 sygnałów potwierdzenia        |

---

## Co to jest confluence?

Claude sprawdza 4 warunki i wchodzi tylko jeśli spełnione są co najmniej 3:

1. **EMA alignment** — EMA21 > EMA50 > EMA200 (trend w górę) lub odwrotnie
2. **MACD** — histogram po stronie kierunku transakcji
3. **RSI 40–60** — cena nie jest wykupiona/wyprzedana przy wejściu
4. **Key level** — cena przy wsparciu/oporze lub po odbiciu od EMA

---

## Jak Claude podejmuje decyzję (ReAct)

Przy każdym scanie Claude przechodzi przez 5 kroków zanim wyda decyzję:

```
STEP 1 — H4 STRUCTURE: Analiza 4H — czy EMAs są ułożone trendownie?
STEP 2 — H1 ENTRY: Czy 1H potwierdza kierunek z H4?
STEP 3 — CONFLUENCE COUNT: Ile z 4 warunków jest spełnionych?
STEP 4 — RISK PARAMETERS: Kalkulacja entry/SL/TP
STEP 5 — NEWS CHECK: Czy warto wstrzymać się z powodu newsów?
```

Pełne rozumowanie Claude'a widać w dashboardzie w sekcji "LAST DECISIONS".

---

## Uczenie się (automatyczne)

Bot uczy się na własnym tradingu:

- **Kelly Criterion** — przeliczany co poniedziałek; dostosowuje wielkość pozycji do historycznej skuteczności
- **Skill Notes** — po 10 zamkniętych transakcjach Claude generuje notatki o wzorcach (co działało, co nie)
- **Rolling Stats** — win rate i avg R:R ostatnich 20 transakcji są przekazywane do każdej analizy

---

## Zarządzanie pozycjami (Trailing Stop)

Bot automatycznie zarządza KAŻDĄ otwartą pozycją (w tym ręcznie otwartymi):

- Po ruchu +1R → SL przesuwa się na break-even (+1 pip)
- Po ruchu +2R → SL przesuwa się jako trailing stop (1R za ceną)

Pozycje ręczne muszą mieć ustawiony Stop Loss żeby bot mógł je zarządzać.

---

## Blokady poniedziałkowe

Po weekendzie bot może zablokować trading na instrumentach z wysokim gap risk. Briefing jest generowany w niedzielę o 21:00 UTC. Jeśli instrument jest oznaczony jako `avoid_monday: true`, bot pomija go przez cały poniedziałek.

---

## Pliki i baza danych

```
MIDTRADE/
├── orchestrator.py          # główna pętla — uruchamiaj to
├── midtrade.log             # logi na żywo
├── .env                     # konfiguracja (klucze API, tryb)
├── memory/
│   └── journal.db           # baza SQLite z decyzjami i transakcjami
├── brain/
│   └── prompts/             # szablony promptów dla Claude AI
│       ├── system.md        # persona Claude'a jako tradera
│       ├── market_analysis.md  # główny prompt analizy
│       └── monday_briefing.md  # prompt weekendowy
├── knowledge_base/
│   └── learned/             # pliki .md z wyuczonymi wzorcami per instrument
└── tools/
    └── dashboard.py         # monitoring — uruchamiaj kiedy chcesz sprawdzić
```

---

## Typowe problemy

**"MT5 not connected"** — MetaTrader 5 musi być otwarty i zalogowany przed uruchomieniem bota.

**"ATR below minimum"** — rynek jest za spokojny, bot celowo pomija. Normalne zachowanie.

**"HOLD — confidence below threshold"** — Claude nie widzi wystarczająco mocnego sygnału. Normalne — lepiej nie handlować niż handlować w słabych warunkach.

**Wiele instancji orchestratora** — nigdy nie uruchamiaj dwóch okien z `orchestrator.py` jednocześnie. Jeśli to się stało, zamknij wszystkie terminale i uruchom ponownie.

---

## Zatrzymanie bota

Wejdź do okna terminala z orkiestratorem i naciśnij `Ctrl+C`.

---

*Wersja systemu: paper trading, 6 instrumentów, Claude claude-sonnet-4-6, OANDA TMS broker*
