"""Smoke-test every page with Streamlit's AppTest against a seeded database."""
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from portfolio import db, importer, prices

APP = __import__("pathlib").Path(__file__).resolve().parent.parent / "app.py"
PAGES = ["app_pages/dashboard.py", "app_pages/holdings.py", "app_pages/transactions.py",
         "app_pages/import_data.py", "app_pages/settings.py"]


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    path = tmp_path / "ui.db"
    monkeypatch.setenv("PORTFOLIO_DB", str(path))
    monkeypatch.setattr(db, "DEFAULT_DB", path)
    c = db.connect(path)
    me, dad = db.get_or_create_owner(c, "Me"), db.get_or_create_owner(c, "Father")
    z = db.get_or_create_account(c, "Zerodha", "Zerodha", me)
    u = db.get_or_create_account(c, "INDmoney US", "INDmoney", me)
    c.commit()
    rows = pd.DataFrame([
        {"date": "2024-01-01", "symbol": "INFY", "qty": 10, "price": 1500, "owner": "Me"},
        {"date": "2024-01-01", "symbol": "TCS", "qty": 5, "price": 3500, "owner": "Father"},
        {"date": "2024-03-01", "isin": "INF000000001", "name": "Some Fund", "qty": 100, "price": 50, "owner": "Me"},
    ])
    importer.run_import(c, rows, importer.guess_mapping(list(rows.columns)),
                        importer.ImportOptions(default_account_id=z), dry_run=False)
    rows = pd.DataFrame([{"date": "2024-02-01", "symbol": "NVDA", "qty": 2, "price": 180, "currency": "USD"}])
    importer.run_import(c, rows, importer.guess_mapping(list(rows.columns)),
                        importer.ImportOptions(default_account_id=u), dry_run=False)
    c.executemany("INSERT INTO fx_rates VALUES ('USD', ?, ?)", [("2024-01-01", 83.0), ("2026-12-18", 85.0)])
    c.execute("UPDATE securities SET last_price = 1800 WHERE symbol = 'INFY'")
    c.execute("UPDATE securities SET last_price = 230 WHERE symbol = 'NVDA'")
    c.execute("UPDATE securities SET last_price = 60 WHERE isin = 'INF000000001'")
    c.commit()
    for d in ("2026-12-17", "2026-12-18"):
        prices.record_snapshot(c, d)
    db.set_meta(c, "last_refresh", "2999-01-01T00:00:00")  # keep the app from hitting the network
    return path


@pytest.mark.parametrize("page", PAGES)
def test_page_renders(seeded, page):
    at = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not at.exception, at.exception
    at.switch_page(page).run()
    assert not at.exception, at.exception


def test_owner_filter(seeded):
    at = AppTest.from_file(str(APP), default_timeout=30).run()
    at.selectbox(key="view_label").select("Father").run()
    assert not at.exception
    assert at.title[0].value == "Dashboard · Father"
    value = next(m for m in at.metric if m.label == "Current value").value
    assert value == "₹17,500"  # TCS at cost (no price), father only
