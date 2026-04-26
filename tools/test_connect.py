"""Quick MT5 connection test — no credentials, IPC attach only."""
import sys
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")

from config import Config
from execution.mt5_client import MT5Client, MT5Error

config = Config()
client = MT5Client(config)

print(f"Broker: {config.BROKER.name}")
print(f"Server in .env: {config.MT5_SERVER}")
print(f"Login in .env: {config.MT5_LOGIN}")
print("Connecting...")

try:
    client.connect()
    acc = client.account_info()
    print(f"OK — equity={acc.equity:.2f} {acc.currency} | leverage=1:{acc.leverage}")
    client.disconnect()
except MT5Error as e:
    print(f"FAILED: {e}")
