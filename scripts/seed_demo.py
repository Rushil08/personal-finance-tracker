"""Fill a database with made-up demo data:  PORTFOLIO_DB=/tmp/demo.db python scripts/seed_demo.py"""
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd  # noqa: E402

from portfolio import db, importer, prices  # noqa: E402

c = db.connect()
me, dad = db.get_or_create_owner(c, "Me"), db.get_or_create_owner(c, "Father")
accts = {
    "Zerodha (shared)": db.get_or_create_account(c, "Zerodha (shared)", "Zerodha", me),
    "ICICI Direct (joint)": db.get_or_create_account(c, "ICICI Direct (joint)", "ICICI Direct", dad),
    "INDmoney": db.get_or_create_account(c, "INDmoney", "INDmoney", me),
    "INDmoney US": db.get_or_create_account(c, "INDmoney US", "INDmoney", me),
}
c.commit()
rows = [
    ("2023-04-10", "INFY", None, "Infosys", 20, 1380, "Me", "Zerodha (shared)", "INR"),
    ("2023-06-12", "HDFCBANK", None, "HDFC Bank", 30, 1620, "Father", "Zerodha (shared)", "INR"),
    ("2023-08-01", "ITC", None, "ITC", 200, 445, "Father", "ICICI Direct (joint)", "INR"),
    ("2024-01-15", "TCS", None, "TCS", 8, 3700, "Me", "INDmoney", "INR"),
    ("2023-05-05", None, "INF000000001", "Demo Flexi Cap Fund - Direct Growth", 310.5, 55.2, "Me", "INDmoney", "INR"),
    ("2023-09-20", "NVDA", None, "NVIDIA", 6, 175, "Me", "INDmoney US", "USD"),
    ("2024-03-11", "MSFT", None, "Microsoft", 4, 405, "Me", "INDmoney US", "USD"),
]
df = pd.DataFrame(rows, columns=["date", "symbol", "isin", "name", "qty", "price", "owner", "account", "currency"])
importer.run_import(c, df, importer.guess_mapping(list(df.columns)), importer.ImportOptions(), dry_run=False)
now = {"INFY": 1890, "HDFCBANK": 1745, "ITC": 412, "TCS": 4120, "NVDA": 248, "MSFT": 455}
for sym, p in now.items():
    c.execute("UPDATE securities SET last_price = ?, last_price_at = ? WHERE symbol = ?", (p, date.today().isoformat(), sym))
c.execute("UPDATE securities SET last_price = 78.4, last_price_at = ? WHERE isin = 'INF000000001'", (date.today().isoformat(),))
c.executemany("INSERT OR REPLACE INTO fx_rates VALUES ('USD', ?, ?)",
              [("2023-01-01", 82.5), ("2024-01-01", 83.2), (date.today().isoformat(), 85.1)])
c.commit()
# fake 90 days of history
random.seed(1)
base = {r["id"]: r["last_price"] for r in c.execute("SELECT id, last_price FROM securities")}
for i in range(90, -1, -3):
    f = 1 - 0.0012 * i + random.uniform(-0.015, 0.015)
    for sid, p in base.items():
        c.execute("UPDATE securities SET last_price = ? WHERE id = ?", (p * f, sid))
    prices.record_snapshot(c, (date.today() - timedelta(days=i)).isoformat())
for sid, p in base.items():
    c.execute("UPDATE securities SET last_price = ? WHERE id = ?", (p, sid))
c.commit()
db.set_meta(c, "last_refresh", "2999-01-01T00:00:00")
print("demo data written to", db.DEFAULT_DB)
