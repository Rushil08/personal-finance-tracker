"""SQLite storage. One file, schema created on first connect."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB = Path(os.environ.get("PORTFOLIO_DB", Path(__file__).resolve().parent.parent / "data" / "portfolio.db"))

ASSET_CLASSES = ["IN_EQUITY", "IN_MF", "US_EQUITY", "OTHER"]
ASSET_LABELS = {
    "IN_EQUITY": "Indian stocks",
    "IN_MF": "Mutual funds",
    "US_EQUITY": "US stocks",
    "OTHER": "Other",
}
PRICE_SOURCES = ["yahoo", "amfi", "manual"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS owners (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);

CREATE TABLE IF NOT EXISTS accounts (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE COLLATE NOCASE,
    platform         TEXT NOT NULL,
    default_owner_id INTEGER REFERENCES owners(id),
    notes            TEXT
);

CREATE TABLE IF NOT EXISTS securities (
    id            INTEGER PRIMARY KEY,
    symbol        TEXT,
    isin          TEXT,
    name          TEXT NOT NULL,
    asset_class   TEXT NOT NULL,
    currency      TEXT NOT NULL DEFAULT 'INR',
    price_source  TEXT NOT NULL DEFAULT 'manual',
    price_key     TEXT,          -- Yahoo ticker, or ISIN / AMFI scheme code
    last_price    REAL,
    last_price_at TEXT,
    price_error   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_securities_isin ON securities(isin) WHERE isin IS NOT NULL;

CREATE TABLE IF NOT EXISTS transactions (
    id          INTEGER PRIMARY KEY,
    trade_date  TEXT NOT NULL,                       -- YYYY-MM-DD
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    security_id INTEGER NOT NULL REFERENCES securities(id),
    owner_id    INTEGER NOT NULL REFERENCES owners(id),
    type        TEXT NOT NULL CHECK (type IN ('BUY', 'SELL')),
    quantity    REAL NOT NULL CHECK (quantity > 0),
    price       REAL NOT NULL CHECK (price >= 0),    -- per unit, security currency
    fees        REAL NOT NULL DEFAULT 0,             -- security currency
    fx_rate     REAL,                                -- INR per 1 unit of security currency on trade date
    source      TEXT NOT NULL DEFAULT 'manual',      -- manual | import | snapshot
    external_id TEXT,
    dedup_key   TEXT UNIQUE,
    notes       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_txn_security ON transactions(security_id);

CREATE TABLE IF NOT EXISTS fx_rates (
    currency TEXT NOT NULL,
    date     TEXT NOT NULL,
    rate     REAL NOT NULL,      -- INR per 1 unit
    PRIMARY KEY (currency, date)
);

CREATE TABLE IF NOT EXISTS snapshots (
    date        TEXT NOT NULL,
    owner_id    INTEGER NOT NULL,
    asset_class TEXT NOT NULL,
    value_inr   REAL NOT NULL,
    cost_inr    REAL NOT NULL,
    PRIMARY KEY (date, owner_id, asset_class)
);

CREATE TABLE IF NOT EXISTS amfi_schemes (
    scheme_code TEXT PRIMARY KEY,
    isin_growth TEXT,
    isin_reinv  TEXT,
    name        TEXT,
    nav         REAL,
    nav_date    TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(path or DEFAULT_DB)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    conn.commit()


def get_or_create_owner(conn, name: str) -> int:
    name = name.strip()
    row = conn.execute("SELECT id FROM owners WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute("INSERT INTO owners(name) VALUES (?)", (name,))
    return cur.lastrowid


def get_or_create_account(conn, name: str, platform: str | None = None, default_owner_id: int | None = None) -> int:
    name = name.strip()
    row = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO accounts(name, platform, default_owner_id) VALUES (?, ?, ?)",
        (name, platform or name, default_owner_id),
    )
    return cur.lastrowid


def default_price_config(asset_class: str, symbol: str | None, isin: str | None) -> tuple[str, str | None]:
    """Best guess at how to price a newly created security."""
    if asset_class == "IN_MF":
        return "amfi", isin or symbol
    if asset_class == "IN_EQUITY" and symbol:
        sym = symbol.strip().upper()
        return "yahoo", sym if "." in sym else f"{sym}.NS"
    if asset_class == "US_EQUITY" and symbol:
        return "yahoo", symbol.strip().upper()
    return "manual", None
