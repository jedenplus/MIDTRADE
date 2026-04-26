import sys
sys.path.insert(0, ".")
import MetaTrader5 as mt5
from config import Config

c = Config()
print(f"Login: {c.MT5_LOGIN}, Server: {c.MT5_SERVER}")
r = mt5.initialize(login=int(c.MT5_LOGIN), password=c.MT5_PASSWORD, server=c.MT5_SERVER)
print(f"init: {r}, error: {mt5.last_error()}")
if r:
    info = mt5.account_info()
    print(f"Account: {info.name}, Balance: {info.balance} {info.currency}")
    # Quick data test
    import datetime, pytz
    rates = mt5.copy_rates_from("EURUSD", mt5.TIMEFRAME_H1,
                                 datetime.datetime(2024, 1, 1, tzinfo=pytz.utc), 5)
    print(f"EURUSD H1 sample rows: {len(rates) if rates is not None else 'None'}")
    mt5.shutdown()
