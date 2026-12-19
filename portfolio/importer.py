"""Generic CSV/XLSX import with column mapping.

Works for any broker export or spreadsheet: the user maps columns once in the UI.
Broker-specific parsers (CAS PDFs etc.) can later produce the same normalised rows.
"""
from __future__ import annotations

import hashlib
import io
import re
from collections import Counter
from dataclasses import dataclass

import pandas as pd

from . import db

# field -> (label, required, header aliases used for auto-mapping)
FIELDS: dict[str, tuple[str, bool, list[str]]] = {
    "trade_date": ("Date", False, ["date", "trade date", "transaction date", "order date", "buy date",
                                   "purchase date", "execution date", "order execution time", "trade_date"]),
    "type": ("Buy / Sell", False, ["type", "trade type", "transaction type", "side", "action", "buy/sell",
                                   "trade_type", "order type"]),
    "quantity": ("Quantity / units", True, ["quantity", "qty", "units", "shares", "no. of shares", "qty.",
                                            "quantity available", "balance units"]),
    "price": ("Price per unit", False, ["price", "rate", "avg price", "average price", "buy price", "nav",
                                        "avg. cost", "average cost", "trade price", "avg cost", "buy avg",
                                        "purchase price", "average buy price"]),
    "amount": ("Total amount (used if no price)", False, ["amount", "invested", "investment", "total",
                                                          "invested amount", "buy value", "total cost"]),
    "symbol": ("Symbol / ticker", False, ["symbol", "ticker", "tradingsymbol", "scrip", "instrument",
                                          "stock symbol", "trading symbol"]),
    "isin": ("ISIN", False, ["isin", "isin code"]),
    "name": ("Name", False, ["name", "company", "scheme", "scheme name", "fund", "fund name", "security",
                             "stock name", "company name", "stock", "security name"]),
    "asset_class": ("Asset class", False, ["asset class", "asset type", "category", "segment", "asset"]),
    "currency": ("Currency", False, ["currency", "ccy"]),
    "fees": ("Fees / charges", False, ["fees", "charges", "brokerage", "commission", "total charges"]),
    "account": ("Account / broker", False, ["account", "broker", "platform", "demat"]),
    "owner": ("Owner", False, ["owner", "holder", "belongs to", "whose"]),
    "external_id": ("Trade / order ID", False, ["trade id", "order id", "transaction id", "trade_id",
                                                "order_id", "reference", "ref no"]),
    "fx_rate": ("FX rate (INR per unit)", False, ["fx", "fx rate", "exchange rate", "usdinr", "usd inr"]),
    "notes": ("Notes", False, ["notes", "remarks", "comment", "comments"]),
}

TYPE_MAP = {
    "buy": "BUY", "b": "BUY", "purchase": "BUY", "sip": "BUY", "bought": "BUY", "switch in": "BUY",
    "bonus": "BUY", "allotment": "BUY", "transfer in": "BUY",
    "sell": "SELL", "s": "SELL", "sold": "SELL", "redeem": "SELL", "redemption": "SELL",
    "switch out": "SELL", "transfer out": "SELL",
}

ASSET_MAP = {
    "in_equity": "IN_EQUITY", "equity": "IN_EQUITY", "stock": "IN_EQUITY", "stocks": "IN_EQUITY",
    "eq": "IN_EQUITY", "indian stock": "IN_EQUITY", "indian stocks": "IN_EQUITY", "etf": "IN_EQUITY",
    "in_mf": "IN_MF", "mf": "IN_MF", "mutual fund": "IN_MF", "mutual funds": "IN_MF", "fund": "IN_MF",
    "us_equity": "US_EQUITY", "us": "US_EQUITY", "us stock": "US_EQUITY", "us stocks": "US_EQUITY",
    "us equity": "US_EQUITY", "other": "OTHER",
}


@dataclass
class ImportOptions:
    mode: str = "transactions"            # "transactions" | "snapshot"
    dayfirst: bool = True
    default_account_id: int | None = None
    default_owner_id: int | None = None   # None -> account's default owner
    default_asset_class: str | None = None  # None -> infer from ISIN / currency
    default_currency: str | None = None
    default_type: str = "BUY"
    snapshot_date: str | None = None      # used when no date column in snapshot mode


# ------------------------------------------------------------------ file reading

def _norm_header(h) -> str:
    return re.sub(r"\s+", " ", str(h)).strip().lower()


ALL_ALIASES = {a for _, _, aliases in FIELDS.values() for a in aliases}


def detect_header_row(raw: pd.DataFrame, max_scan: int = 40) -> int:
    """Broker exports often have preamble rows; find the row that looks like a header."""
    best, best_score = 0, 0
    for i in range(min(max_scan, len(raw))):
        cells = [_norm_header(c) for c in raw.iloc[i].tolist() if pd.notna(c) and str(c).strip()]
        score = sum(c in ALL_ALIASES for c in cells)
        if score > best_score:
            best, best_score = i, score
    return best if best_score >= 2 else 0


def read_raw(data: bytes, filename: str, sheet: str | int | None = 0) -> pd.DataFrame:
    """Read the file with no header, as strings, so we can pick the header row."""
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm", ".xls")):
        return pd.read_excel(io.BytesIO(data), sheet_name=sheet, header=None, dtype=object)
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return pd.read_csv(io.StringIO(text), header=None, dtype=object, sep=None, engine="python",
                       skip_blank_lines=False)


def excel_sheets(data: bytes) -> list[str]:
    return pd.ExcelFile(io.BytesIO(data)).sheet_names


def apply_header(raw: pd.DataFrame, header_row: int) -> pd.DataFrame:
    header = []
    seen = Counter()
    for i, h in enumerate(raw.iloc[header_row].tolist()):
        h = str(h).strip() if pd.notna(h) and str(h).strip() else f"column_{i + 1}"
        seen[h] += 1
        header.append(h if seen[h] == 1 else f"{h} ({seen[h]})")
    df = raw.iloc[header_row + 1:].copy()
    df.columns = header
    df = df.dropna(how="all")
    # drop columns that are entirely empty
    df = df.loc[:, df.notna().any()]
    return df.reset_index(drop=True)


def guess_mapping(columns: list[str]) -> dict[str, str | None]:
    norm = {c: _norm_header(c) for c in columns}
    mapping: dict[str, str | None] = {}
    used = set()
    for field, (_, _, aliases) in FIELDS.items():
        mapping[field] = None
        for alias in aliases:  # aliases are in priority order
            hit = next((c for c, n in norm.items() if n == alias and c not in used), None)
            if hit:
                mapping[field] = hit
                used.add(hit)
                break
    return mapping


# --------------------------------------------------------------- normalisation

def parse_number(v) -> float | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s or s in ("-", "--", "NA", "N/A", "nan"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^\d.\-eE]", "", s)
    if not s or s in ("-", "."):
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return -n if neg else n


def parse_date(v, dayfirst: bool) -> str | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, (int, float)) and 20000 < v < 80000:  # Excel serial date
        return (pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(v))).date().isoformat()
    s = str(v).strip()
    if not s:
        return None
    # ISO dates are unambiguous; don't let dayfirst flip them.
    iso = re.match(r"^\d{4}-\d{2}-\d{2}", s)
    ts = pd.to_datetime(s[:10] if iso else s, dayfirst=dayfirst and not iso, errors="coerce")
    return None if pd.isna(ts) else ts.date().isoformat()


def clean_str(v) -> str | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return s or None


def infer_asset_class(explicit: str | None, isin: str | None, currency: str | None, default: str | None) -> str:
    if explicit:
        key = explicit.strip().lower()
        if key in ASSET_MAP:
            return ASSET_MAP[key]
        if "mutual" in key or key.endswith(" mf"):
            return "IN_MF"
        if key.startswith("us"):
            return "US_EQUITY"
    if isin:
        if isin.upper().startswith("INF"):
            return "IN_MF"
        if isin.upper().startswith("IN"):
            return "IN_EQUITY"
        if isin.upper().startswith("US"):
            return "US_EQUITY"
    if currency and currency.upper() == "USD":
        return "US_EQUITY"
    return default or "IN_EQUITY"


# ------------------------------------------------------------------ resolution

def resolve_security(conn, asset_class, currency, symbol, isin, name, created: list) -> int:
    if isin:
        row = conn.execute("SELECT id FROM securities WHERE isin = ?", (isin,)).fetchone()
        if row:
            return row["id"]
    if symbol:
        row = conn.execute(
            "SELECT id FROM securities WHERE UPPER(symbol) = UPPER(?) AND asset_class = ?", (symbol, asset_class)
        ).fetchone()
        if row:
            if isin:
                conn.execute("UPDATE securities SET isin = COALESCE(isin, ?) WHERE id = ?", (isin, row["id"]))
            return row["id"]
    if name:
        row = conn.execute(
            "SELECT id FROM securities WHERE UPPER(name) = UPPER(?) AND asset_class = ?", (name, asset_class)
        ).fetchone()
        if row:
            return row["id"]
    source, key = db.default_price_config(asset_class, symbol, isin)
    cur = conn.execute(
        """INSERT INTO securities(symbol, isin, name, asset_class, currency, price_source, price_key)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (symbol.upper() if symbol else None, isin, name or symbol or isin, asset_class, currency, source, key),
    )
    created.append(name or symbol or isin)
    return cur.lastrowid


def make_dedup_key(mode, account_id, security_id, trade_date, typ, qty, price, external_id) -> str:
    if external_id:
        raw = f"ext|{account_id}|{external_id}"
    else:
        raw = f"{mode}|{account_id}|{security_id}|{trade_date}|{typ}|{qty:.6f}|{price:.6f}"
    return hashlib.sha1(raw.encode()).hexdigest()


# ---------------------------------------------------------------------- import

def run_import(conn, df: pd.DataFrame, mapping: dict[str, str | None], opts: ImportOptions,
               dry_run: bool = True) -> dict:
    """Import rows. With dry_run=True everything is rolled back and only the report is returned."""
    res = {"rows": len(df), "inserted": 0, "duplicates": 0, "errors": [], "new_accounts": [],
           "new_owners": [], "new_securities": [], "replaced_snapshot_rows": 0, "preview": []}
    conn.commit()  # start from a clean transaction boundary

    def col(row, field):
        c = mapping.get(field)
        return row.get(c) if c else None

    accounts = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM accounts")}
    acct_by_name = {a["name"].lower(): a["id"] for a in accounts.values()}
    owner_by_name = {r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM owners")}
    seen_keys: Counter = Counter()
    snapshot_cleared: set[int] = set()

    try:
        for i, row in enumerate(df.to_dict("records")):
            line = i + 1
            try:
                # --- account
                acct_name = clean_str(col(row, "account"))
                if acct_name:
                    account_id = acct_by_name.get(acct_name.lower())
                    if account_id is None:
                        account_id = db.get_or_create_account(conn, acct_name, acct_name, opts.default_owner_id)
                        acct_by_name[acct_name.lower()] = account_id
                        accounts[account_id] = {"id": account_id, "default_owner_id": opts.default_owner_id}
                        res["new_accounts"].append(acct_name)
                else:
                    account_id = opts.default_account_id
                if account_id is None:
                    raise ValueError("no account (map an account column or pick a default account)")

                # --- owner
                owner_name = clean_str(col(row, "owner"))
                if owner_name:
                    owner_id = owner_by_name.get(owner_name.lower())
                    if owner_id is None:
                        owner_id = db.get_or_create_owner(conn, owner_name)
                        owner_by_name[owner_name.lower()] = owner_id
                        res["new_owners"].append(owner_name)
                else:
                    owner_id = opts.default_owner_id or accounts[account_id].get("default_owner_id")
                if owner_id is None:
                    raise ValueError("no owner (map an owner column, pick a default owner, or set the account's default owner)")

                # --- security
                isin = clean_str(col(row, "isin"))
                isin = isin.upper() if isin and re.fullmatch(r"[A-Za-z]{2}[A-Za-z0-9]{9}\d", isin) else None
                symbol = clean_str(col(row, "symbol"))
                name = clean_str(col(row, "name"))
                if not (isin or symbol or name):
                    raise ValueError("no symbol, ISIN or name")
                currency = (clean_str(col(row, "currency")) or "").upper() or None
                asset_class = infer_asset_class(clean_str(col(row, "asset_class")), isin, currency,
                                                opts.default_asset_class)
                currency = currency or opts.default_currency or ("USD" if asset_class == "US_EQUITY" else "INR")
                security_id = resolve_security(conn, asset_class, currency, symbol, isin, name, res["new_securities"])

                # --- numbers
                qty = parse_number(col(row, "quantity"))
                if qty is None or qty == 0:
                    raise ValueError("quantity missing or zero")
                raw_type = clean_str(col(row, "type"))
                if opts.mode == "snapshot":
                    typ = "BUY"
                elif raw_type:
                    typ = TYPE_MAP.get(raw_type.lower()) or TYPE_MAP.get(raw_type.lower().split()[0])
                    if typ is None:
                        raise ValueError(f"unknown transaction type {raw_type!r}")
                else:
                    typ = "SELL" if qty < 0 else opts.default_type
                qty = abs(qty)

                price = parse_number(col(row, "price"))
                amount = parse_number(col(row, "amount"))
                if price is None and amount is not None:
                    price = abs(amount) / qty
                if price is None:
                    raise ValueError("no price (map a price or amount column)")
                price = abs(price)
                fees = abs(parse_number(col(row, "fees")) or 0.0)
                fx_rate = parse_number(col(row, "fx_rate"))

                trade_date = parse_date(col(row, "trade_date"), opts.dayfirst)
                if trade_date is None:
                    if opts.mode == "snapshot" and opts.snapshot_date:
                        trade_date = opts.snapshot_date
                    else:
                        raise ValueError(f"bad or missing date {col(row, 'trade_date')!r}")

                external_id = clean_str(col(row, "external_id"))
                notes = clean_str(col(row, "notes"))

                # --- snapshot mode replaces this account's previous snapshot
                if opts.mode == "snapshot" and account_id not in snapshot_cleared:
                    cur = conn.execute("DELETE FROM transactions WHERE source = 'snapshot' AND account_id = ?",
                                       (account_id,))
                    res["replaced_snapshot_rows"] += cur.rowcount
                    snapshot_cleared.add(account_id)

                # identical rows inside one file are real (e.g. two fills at the same price)
                base = make_dedup_key(opts.mode, account_id, security_id, trade_date, typ, qty, price, external_id)
                seen_keys[base] += 1
                key = base if seen_keys[base] == 1 else f"{base}#{seen_keys[base]}"

                cur = conn.execute(
                    """INSERT INTO transactions(trade_date, account_id, security_id, owner_id, type, quantity, price,
                                                fees, fx_rate, source, external_id, dedup_key, notes)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(dedup_key) DO NOTHING""",
                    (trade_date, account_id, security_id, owner_id, typ, qty, price, fees, fx_rate,
                     "snapshot" if opts.mode == "snapshot" else "import", external_id, key, notes),
                )
                if cur.rowcount:
                    res["inserted"] += 1
                    if len(res["preview"]) < 200:
                        res["preview"].append({"line": line, "date": trade_date, "type": typ,
                                               "security": name or symbol or isin, "asset_class": asset_class,
                                               "qty": qty, "price": price, "currency": currency})
                else:
                    res["duplicates"] += 1
            except ValueError as e:
                res["errors"].append((line, str(e)))
    except Exception:
        conn.rollback()
        raise

    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    return res


def template_csv() -> str:
    return (
        "date,type,symbol,isin,name,asset_class,quantity,price,fees,currency,account,owner,notes\n"
        "2024-04-15,BUY,INFY,INE009A01021,Infosys,IN_EQUITY,10,1420.5,15,INR,Zerodha,Me,\n"
        "2024-05-02,BUY,,,Example Flexi Cap Fund - Direct Growth,IN_MF,25.312,1580.2,0,INR,INDmoney,Me,SIP\n"
        "2024-06-10,BUY,NVDA,,NVIDIA Corp,US_EQUITY,2,195.3,0,USD,INDmoney US,Me,\n"
    )
