"""Price, NAV and FX fetching. Everything is cached in the DB."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from . import db
from .holdings import holdings

log = logging.getLogger(__name__)

AMFI_URL = "https://www.amfiindia.com/spages/NAVAll.txt"
FX_TICKERS = {"USD": "USDINR=X"}
HTTP_TIMEOUT = 30


# ------------------------------------------------------------------------- AMFI

def parse_amfi(text: str) -> list[dict]:
    """Parse AMFI NAVAll.txt.

    Data lines look like:
    Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date
    """
    out = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) != 6 or not parts[0].isdigit():
            continue
        code, isin1, isin2, name, nav, nav_date = parts
        try:
            nav_val = float(nav.replace(",", ""))
        except ValueError:
            continue
        try:
            nav_iso = datetime.strptime(nav_date, "%d-%b-%Y").date().isoformat()
        except ValueError:
            nav_iso = nav_date
        clean = lambda x: x if x and x not in ("-", "") and len(x) == 12 else None  # noqa: E731
        out.append({
            "scheme_code": code, "isin_growth": clean(isin1), "isin_reinv": clean(isin2),
            "name": name, "nav": nav_val, "nav_date": nav_iso,
        })
    return out


def refresh_amfi(conn) -> int:
    resp = requests.get(AMFI_URL, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()
    rows = parse_amfi(resp.text)
    if not rows:
        raise RuntimeError("AMFI file had no parsable rows")
    conn.executemany(
        """INSERT INTO amfi_schemes(scheme_code, isin_growth, isin_reinv, name, nav, nav_date)
           VALUES (:scheme_code, :isin_growth, :isin_reinv, :name, :nav, :nav_date)
           ON CONFLICT(scheme_code) DO UPDATE SET isin_growth=excluded.isin_growth,
             isin_reinv=excluded.isin_reinv, name=excluded.name, nav=excluded.nav, nav_date=excluded.nav_date""",
        rows,
    )
    conn.commit()
    return len(rows)


def amfi_lookup(conn, key: str):
    """Find a scheme by ISIN (either column) or scheme code."""
    return conn.execute(
        "SELECT * FROM amfi_schemes WHERE isin_growth = ? OR isin_reinv = ? OR scheme_code = ? LIMIT 1",
        (key, key, key),
    ).fetchone()


def amfi_search(conn, text: str, limit: int = 25) -> pd.DataFrame:
    terms = [t for t in text.split() if t]
    if not terms:
        return pd.DataFrame()
    where = " AND ".join("name LIKE ?" for _ in terms)
    return pd.read_sql_query(
        f"SELECT scheme_code, isin_growth, isin_reinv, name, nav, nav_date FROM amfi_schemes WHERE {where} LIMIT ?",
        conn, params=[f"%{t}%" for t in terms] + [limit],
    )


# ------------------------------------------------------------------------ Yahoo

def _yahoo_closes(tickers: list[str], **kwargs) -> pd.DataFrame:
    import yfinance as yf

    data = yf.download(tickers, progress=False, auto_adjust=False, threads=True, **kwargs)
    if data is None or data.empty:
        return pd.DataFrame()
    close = data["Close"]
    if isinstance(close, pd.Series):
        close = close.to_frame(tickers[0])
    return close


def fetch_yahoo_prices(tickers: list[str]) -> dict[str, tuple[float, str]]:
    """Latest close per ticker -> (price, date)."""
    if not tickers:
        return {}
    close = _yahoo_closes(tickers, period="7d", interval="1d")
    out = {}
    for t in tickers:
        if t not in close:
            continue
        s = close[t].dropna()
        if not s.empty:
            out[t] = (float(s.iloc[-1]), pd.Timestamp(s.index[-1]).date().isoformat())
    return out


# --------------------------------------------------------------------------- FX

def refresh_fx(conn, currencies: set[str]) -> None:
    """Store daily FX history from the earliest trade date in each currency up to today."""
    for cur in sorted(currencies - {"INR"}):
        ticker = FX_TICKERS.get(cur, f"{cur}INR=X")
        first = conn.execute(
            """SELECT MIN(t.trade_date) d FROM transactions t JOIN securities s ON s.id = t.security_id
               WHERE s.currency = ?""", (cur,),
        ).fetchone()["d"]
        have = conn.execute("SELECT MIN(date) lo, MAX(date) hi FROM fx_rates WHERE currency = ?", (cur,)).fetchone()
        start = first or date.today().isoformat()
        if have["lo"] and have["lo"] <= start:
            start = have["hi"]  # only fetch what we don't have
        start_d = date.fromisoformat(start) - timedelta(days=7)
        close = _yahoo_closes([ticker], start=start_d.isoformat(), end=(date.today() + timedelta(days=1)).isoformat())
        if close.empty or ticker not in close:
            raise RuntimeError(f"No FX data for {ticker}")
        s = close[ticker].dropna()
        conn.executemany(
            "INSERT OR REPLACE INTO fx_rates(currency, date, rate) VALUES (?, ?, ?)",
            [(cur, pd.Timestamp(d).date().isoformat(), float(v)) for d, v in s.items()],
        )
    conn.commit()


# ---------------------------------------------------------------------- refresh

def refresh_all(conn) -> dict:
    """Refresh every price source, then record today's snapshot. Returns a report."""
    report = {"updated": 0, "failed": [], "errors": []}
    now = datetime.now().isoformat(timespec="seconds")
    secs = [dict(r) for r in conn.execute(
        "SELECT * FROM securities WHERE id IN (SELECT DISTINCT security_id FROM transactions)"
    )]

    def ok(sec_id, price, as_of):
        conn.execute(
            "UPDATE securities SET last_price=?, last_price_at=?, price_error=NULL WHERE id=?",
            (price, as_of or now, sec_id),
        )
        report["updated"] += 1

    def fail(sec, msg):
        conn.execute("UPDATE securities SET price_error=? WHERE id=?", (msg, sec["id"]))
        report["failed"].append(f"{sec['name']}: {msg}")

    # FX first, so valuations use fresh rates.
    try:
        refresh_fx(conn, {s["currency"] for s in secs})
    except Exception as e:  # network, Yahoo hiccups
        report["errors"].append(f"FX: {e}")

    # Mutual funds via AMFI
    mf = [s for s in secs if s["price_source"] == "amfi"]
    if mf:
        try:
            refresh_amfi(conn)
            for s in mf:
                hit = amfi_lookup(conn, s["price_key"] or s["isin"] or "")
                if hit:
                    ok(s["id"], hit["nav"], hit["nav_date"])
                else:
                    fail(s, f"not found in AMFI NAV file (key {s['price_key'] or s['isin']!r})")
        except Exception as e:
            report["errors"].append(f"AMFI: {e}")

    # Stocks via Yahoo
    yh = [s for s in secs if s["price_source"] == "yahoo"]
    if yh:
        try:
            prices = fetch_yahoo_prices(sorted({s["price_key"] for s in yh if s["price_key"]}))
            for s in yh:
                if s["price_key"] in prices:
                    ok(s["id"], *prices[s["price_key"]])
                else:
                    fail(s, f"no Yahoo price for {s['price_key']!r}")
        except Exception as e:
            report["errors"].append(f"Yahoo: {e}")

    conn.commit()
    record_snapshot(conn)
    if not report["errors"]:  # a failed source should be retried next time, not in REFRESH_HOURS
        db.set_meta(conn, "last_refresh", now)
    return report


def record_snapshot(conn, day: str | None = None) -> None:
    day = day or date.today().isoformat()
    df, _ = holdings(conn)
    conn.execute("DELETE FROM snapshots WHERE date = ?", (day,))
    if not df.empty:
        agg = df.groupby(["owner_id", "asset_class"])[["value_inr", "cost_inr"]].sum().reset_index()
        conn.executemany(
            "INSERT INTO snapshots(date, owner_id, asset_class, value_inr, cost_inr) VALUES (?, ?, ?, ?, ?)",
            [(day, int(r.owner_id), r.asset_class, float(r.value_inr), float(r.cost_inr)) for r in agg.itertuples()],
        )
    conn.commit()


def is_stale(conn, hours: float) -> bool:
    last = db.get_meta(conn, "last_refresh")
    if not last:
        return True
    return datetime.now() - datetime.fromisoformat(last) > timedelta(hours=hours)
