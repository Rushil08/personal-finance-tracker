from datetime import date

import pandas as pd
import pytest

from portfolio import db, holdings, importer, prices


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    me = db.get_or_create_owner(c, "Me")
    dad = db.get_or_create_owner(c, "Father")
    db.get_or_create_account(c, "Zerodha", "Zerodha", me)
    db.get_or_create_account(c, "INDmoney US", "INDmoney", me)
    c.commit()
    return c


def owner(conn, name):
    return conn.execute("SELECT id FROM owners WHERE name = ?", (name,)).fetchone()["id"]


def acct(conn, name):
    return conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()["id"]


def do_import(conn, rows, dry_run=False, **opts):
    df = pd.DataFrame(rows)
    mapping = importer.guess_mapping(list(df.columns))
    return importer.run_import(conn, df, mapping, importer.ImportOptions(**opts), dry_run=dry_run)


# ------------------------------------------------------------------ xirr / fifo

def test_xirr_simple_doubling():
    r = holdings.xirr([("2021-01-01", -100), ("2022-01-01", 200)])
    assert r == pytest.approx(1.0, rel=1e-3)


def test_xirr_none_without_both_signs():
    assert holdings.xirr([("2020-01-01", -100)]) is None


def test_fifo_and_realized(conn):
    z = acct(conn, "Zerodha")
    do_import(conn, [
        {"date": "2024-01-01", "type": "buy", "symbol": "INFY", "qty": 10, "price": 100},
        {"date": "2024-02-01", "type": "buy", "symbol": "INFY", "qty": 10, "price": 200},
        {"date": "2024-03-01", "type": "sell", "symbol": "INFY", "qty": 15, "price": 300},
    ], default_account_id=z)
    df, flows = holdings.holdings(conn)
    row = df.iloc[0]
    assert row["qty"] == 5
    assert row["cost_inr"] == pytest.approx(5 * 200)          # FIFO: remaining lot is the 200 one
    assert row["realized_inr"] == pytest.approx(10 * 200 + 5 * 100)
    assert not row["priced"]                                   # no price yet -> carried at cost


def test_owners_are_separate_positions(conn):
    z = acct(conn, "Zerodha")
    do_import(conn, [
        {"date": "2024-01-01", "type": "buy", "symbol": "TCS", "qty": 5, "price": 3000, "owner": "Me"},
        {"date": "2024-01-01", "type": "buy", "symbol": "TCS", "qty": 3, "price": 3000, "owner": "Father"},
        {"date": "2024-06-01", "type": "sell", "symbol": "TCS", "qty": 4, "price": 3500, "owner": "Father"},
    ], default_account_id=z)
    df, _ = holdings.holdings(conn)
    by_owner = df.set_index("owner")
    assert by_owner.loc["Me", "qty"] == 5
    assert by_owner.loc["Father", "oversold_qty"] == 1        # father sold more than he held -> flagged
    only_me, _ = holdings.holdings(conn, owner_ids=[owner(conn, "Me")])
    assert list(only_me["owner"]) == ["Me"]


def test_usd_valuation_uses_fx(conn):
    u = acct(conn, "INDmoney US")
    conn.executemany("INSERT INTO fx_rates VALUES ('USD', ?, ?)", [("2024-01-01", 80.0), ("2024-12-01", 85.0)])
    do_import(conn, [{"date": "2024-01-02", "type": "buy", "symbol": "NVDA", "qty": 2, "price": 100,
                      "currency": "USD"}], default_account_id=u)
    conn.execute("UPDATE securities SET last_price = 150")
    conn.commit()
    df, _ = holdings.holdings(conn)
    row = df.iloc[0]
    assert row["asset_class"] == "US_EQUITY"
    assert row["cost_inr"] == pytest.approx(2 * 100 * 80)       # FX on trade date
    assert row["value_inr"] == pytest.approx(2 * 150 * 85)      # latest FX


# ---------------------------------------------------------------------- import

def test_reimport_is_idempotent_but_keeps_identical_fills(conn):
    z = acct(conn, "Zerodha")
    rows = [
        {"date": "15/04/2024", "type": "B", "symbol": "INFY", "qty": "1,000", "price": "₹1,420.50"},
        {"date": "15/04/2024", "type": "B", "symbol": "INFY", "qty": "1,000", "price": "₹1,420.50"},
    ]
    r1 = do_import(conn, rows, default_account_id=z)
    r2 = do_import(conn, rows, default_account_id=z)
    assert (r1["inserted"], r1["duplicates"]) == (2, 0)
    assert (r2["inserted"], r2["duplicates"]) == (0, 2)
    t = conn.execute("SELECT * FROM transactions").fetchall()
    assert t[0]["trade_date"] == "2024-04-15" and t[0]["quantity"] == 1000 and t[0]["price"] == 1420.5


def test_dry_run_writes_nothing(conn):
    r = do_import(conn, [{"date": "2024-01-01", "symbol": "X", "qty": 1, "price": 1, "account": "New Broker"}],
                  dry_run=True, default_owner_id=owner(conn, "Me"))
    assert r["inserted"] == 1 and r["new_accounts"] == ["New Broker"]
    assert conn.execute("SELECT COUNT(*) c FROM transactions").fetchone()["c"] == 0
    assert conn.execute("SELECT COUNT(*) c FROM accounts WHERE name='New Broker'").fetchone()["c"] == 0


def test_isin_inference_and_security_reuse(conn):
    z = acct(conn, "Zerodha")
    do_import(conn, [
        {"date": "2024-01-01", "isin": "INF000000001", "name": "Some Fund", "units": 10, "amount": 1000},
        {"date": "2024-02-01", "isin": "INF000000001", "name": "Some Fund - Growth", "units": 5, "amount": 600},
    ], default_account_id=z)
    secs = conn.execute("SELECT * FROM securities").fetchall()
    assert len(secs) == 1
    assert secs[0]["asset_class"] == "IN_MF" and secs[0]["price_source"] == "amfi"
    assert conn.execute("SELECT price FROM transactions ORDER BY trade_date").fetchall()[1]["price"] == 120


def test_snapshot_replaces_previous_snapshot(conn):
    z = acct(conn, "Zerodha")
    snap = lambda q: [{"symbol": "INFY", "qty": q, "avg price": 1500}]  # noqa: E731
    do_import(conn, snap(10), mode="snapshot", default_account_id=z, snapshot_date="2024-01-01")
    r = do_import(conn, snap(12), mode="snapshot", default_account_id=z, snapshot_date="2024-02-01")
    assert r["replaced_snapshot_rows"] == 1
    df, _ = holdings.holdings(conn)
    assert df.iloc[0]["qty"] == 12


def test_errors_are_reported_per_row(conn):
    z = acct(conn, "Zerodha")
    r = do_import(conn, [
        {"date": "garbage", "symbol": "A", "qty": 1, "price": 1},
        {"date": "2024-01-01", "symbol": "B", "qty": 0, "price": 1},
        {"date": "2024-01-01", "symbol": "C", "qty": 1, "price": 1, "type": "dividend"},
        {"date": "2024-01-01", "symbol": "D", "qty": 1, "price": 1},
    ], default_account_id=z)
    assert r["inserted"] == 1
    assert [e[0] for e in r["errors"]] == [1, 2, 3]


def test_header_detection_with_preamble():
    raw = pd.DataFrame([
        ["Client ID", "AB1234", None, None],
        [None, None, None, None],
        ["Symbol", "ISIN", "Quantity Available", "Average Price"],
        ["INFY", "INE009A01021", "10", "1500"],
    ])
    assert importer.detect_header_row(raw) == 2
    df = importer.apply_header(raw, 2)
    m = importer.guess_mapping(list(df.columns))
    assert m["symbol"] == "Symbol" and m["quantity"] == "Quantity Available" and m["price"] == "Average Price"


# ---------------------------------------------------------------------- prices

AMFI_SAMPLE = """Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date

Open Ended Schemes(Equity Scheme - Flexi Cap Fund)

Some AMC Mutual Fund

118955;INF000000001;-;Some Flexi Cap Fund - Direct Plan - Growth;1890.1234;18-Dec-2026
100001;INF000000002;INF000000003;Other Fund - IDCW;N.A.;18-Dec-2026
"""


def test_parse_amfi():
    rows = prices.parse_amfi(AMFI_SAMPLE)
    assert len(rows) == 1
    assert rows[0] == {"scheme_code": "118955", "isin_growth": "INF000000001", "isin_reinv": None,
                       "name": "Some Flexi Cap Fund - Direct Plan - Growth", "nav": 1890.1234,
                       "nav_date": "2026-12-18"}


def test_refresh_all_with_mocked_sources(conn, monkeypatch):
    z, u = acct(conn, "Zerodha"), acct(conn, "INDmoney US")
    do_import(conn, [{"date": "2024-01-01", "isin": "INF000000001", "name": "Some Fund", "qty": 10, "price": 1000},
                     {"date": "2024-01-01", "symbol": "INFY", "qty": 1, "price": 1500},
                     {"date": "2024-01-01", "symbol": "NOPE", "qty": 1, "price": 1}], default_account_id=z)
    do_import(conn, [{"date": "2024-01-01", "symbol": "NVDA", "qty": 1, "price": 100, "currency": "USD"}],
              default_account_id=u)

    class Resp:
        text = AMFI_SAMPLE
        def raise_for_status(self): pass

    monkeypatch.setattr(prices.requests, "get", lambda *a, **k: Resp())

    def fake_closes(tickers, **kw):
        idx = pd.to_datetime(["2026-12-17", "2026-12-18"])
        data = {"INFY.NS": [1600, 1650], "NVDA": [200, 210], "USDINR=X": [84.0, 85.0]}
        return pd.DataFrame({t: data[t] for t in tickers if t in data}, index=idx)

    monkeypatch.setattr(prices, "_yahoo_closes", fake_closes)
    rep = prices.refresh_all(conn)
    assert rep["errors"] == []
    assert rep["updated"] == 3 and len(rep["failed"]) == 1 and "NOPE" in rep["failed"][0]
    df, flows = holdings.holdings(conn)
    v = df.set_index("security")["value_inr"]
    assert v["Some Fund"] == pytest.approx(18901.234)
    assert v["NVDA"] == pytest.approx(210 * 85)
    snap = conn.execute("SELECT SUM(value_inr) s FROM snapshots WHERE date = ?", (date.today().isoformat(),)).fetchone()
    assert snap["s"] == pytest.approx(df["value_inr"].sum())
    s = holdings.summary(df, flows)
    assert s["unpriced"] == 1 and s["xirr"] is not None
