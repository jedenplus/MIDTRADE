"""Verify broker symbol mapping against live MT5 symbol availability."""

from __future__ import annotations

from difflib import get_close_matches
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Config
from execution.mt5_client import MT5Client, MT5Error

LOGGER = logging.getLogger(__name__)

SYMBOL_ALIASES: dict[str, list[str]] = {
    "US500": ["SPX500", "US500.cash", "NAS100"],
    "USOIL": ["OIL.WTI", "USOil", "WTICOUSD", "CL.NYMEX"],
    "XAUUSD": ["XAU/USD", "GOLD"],
    "EURUSD": ["EUR/USD"],
    "USDJPY": ["USD/JPY"],
}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
    config = Config()
    client = MT5Client(config)
    print(
        f'Broker: {config.BROKER.name} | Terminal: {config.MT5_PATH or "<default terminal path>"}'
    )
    print("Connecting to MT5...")
    try:
        client.connect()
    except MT5Error as error:
        LOGGER.error("MT5 connect failed: %s", error)
        return

    try:
        import MetaTrader5 as mt5

        raw_symbols = _get_available_symbols()
        print("")
        suggestions: dict[str, str] = {}
        for instrument in config.INSTRUMENTS:
            logical = str(instrument["symbol"])
            mapped = config.resolve_symbol(logical)
            if mapped in raw_symbols:
                tick = mt5.symbol_info_tick(mapped)
                bid_text = f"bid={tick.bid}" if tick else "bid=n/a"
                print(f'{logical:8} -> "{mapped}" [OK]   {bid_text}')
                continue
            print(f'{logical:8} -> "{mapped}" [FAIL] symbol not found')
            alias_hit = _try_aliases(logical, raw_symbols)
            if alias_hit:
                tick = mt5.symbol_info_tick(alias_hit)
                bid_text = f"bid={tick.bid}" if tick else "bid=n/a"
                print(f'{logical:8} -> trying "{alias_hit}"... [OK]   {bid_text}')
                suggestions[logical] = alias_hit
                continue
            candidates = get_close_matches(logical, raw_symbols, n=3, cutoff=0.4)
            print(f"       close matches: {', '.join(candidates) if candidates else 'none'}")
        print("")
        if suggestions:
            print('Suggested symbol_map corrections:')
            for logical, candidate in suggestions.items():
                print(f'  "{logical}": "{candidate}"')
        else:
            print("No symbol map changes suggested.")
    finally:
        client.disconnect()


def _get_available_symbols() -> list[str]:
    import MetaTrader5 as mt5

    entries = mt5.symbols_get()
    if entries is None:
        return []
    return sorted(str(entry.name) for entry in entries)


def _try_aliases(logical: str, available_symbols: list[str]) -> str | None:
    for alias in SYMBOL_ALIASES.get(logical, []):
        if alias in available_symbols:
            return alias
    return None


if __name__ == "__main__":
    main()
