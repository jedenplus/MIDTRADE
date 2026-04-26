"""Find BTCUSD symbol name in OANDA TMS MT5."""
import sys
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")
import MetaTrader5 as mt5

ok = mt5.initialize()
print(f"init: {ok}")
if not ok:
    print(mt5.last_error())
    sys.exit(1)

symbols = mt5.symbols_get()
btc_names = [s.name for s in symbols if "BTC" in s.name.upper() or "BITCOIN" in s.name.upper()]
print(f"BTC-related symbols: {btc_names}")

# also check current tick if available
for name in btc_names:
    tick = mt5.symbol_info_tick(name)
    if tick:
        print(f"  {name}: bid={tick.bid:.2f} ask={tick.ask:.2f}")
    else:
        info = mt5.symbol_info(name)
        print(f"  {name}: visible={info.visible if info else 'N/A'}")

mt5.shutdown()
