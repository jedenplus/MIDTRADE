"""Debug raw responses from Truth Social and DuckDuckGo."""
import sys
sys.path.insert(0, r"C:\Users\win\Documents\Claude\Projects\MIDTRADE")
import requests

print("=== Truth Social RSS raw ===")
try:
    r = requests.get("https://truthsocial.com/@realDonaldTrump.rss",
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    print(f"status={r.status_code} content-type={r.headers.get('content-type','?')}")
    print(r.text[:500])
except Exception as e:
    print(f"FAILED: {e}")

print()
print("=== DuckDuckGo raw snippets ===")
try:
    r = requests.post("https://html.duckduckgo.com/html/",
                      data={"q": "Gold XAU price forecast 2026-04"},
                      headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                      timeout=15)
    print(f"status={r.status_code}")
    # extract result snippets only
    import re
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', r.text, re.DOTALL)
    snippets = [re.sub(r'<[^>]+>', '', s).strip() for s in snippets]
    for s in snippets[:5]:
        print(f"  - {s[:150]}")
except Exception as e:
    print(f"FAILED: {e}")
