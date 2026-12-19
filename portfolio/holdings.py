"""Turn transactions into positions (FIFO), value them, and compute returns."""
from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

EPS = 1e-9


# --------------------------------------------------------------------------- FX

class FxTable:
    """INR rate lookups. Uses the closest known rate on or before a date."""

    def __init__(self, conn):
        self._dates: dict[str, list[str]] = defaultdict(list)
        self._rates: dict[str, list[float]] = defaultdict(list)
        for r in conn.execute("SELECT currency, date, rate FROM fx_rates ORDER BY currency, date"):
            self._dates[r["currency"]].append(r["date"])
            self._rates[r["currency"]].append(r["rate"])

    def latest(self, currency: str) -> float | None:
        if currency == "INR":
            return 1.0
        rates = self._rates.get(currency)
        return rates[-1] if rates else None

    def on(self, currency: str, day: str) -> float | None:
        if currency == "INR":
            return 1.0
        dates = self._dates.get(currency)
        if not dates:
            return None
        i = bisect.bisect_right(dates, day) - 1
        return self._rates[currency][max(i, 0)]


# ------------------------------------------------------------------ transactions

def load_transactions(conn, owner_ids: list[int] | None = None) -> pd.DataFrame:
    sql = """
        SELECT t.*, o.name AS owner, a.name AS account, a.platform,
               s.name AS security, s.symbol, s.isin, s.asset_class, s.currency
        FROM transactions t
        JOIN owners o     ON o.id = t.owner_id
        JOIN accounts a   ON a.id = t.account_id
        JOIN securities s ON s.id = t.security_id
    """
    params: list = []
    if owner_ids:
        sql += f" WHERE t.owner_id IN ({','.join('?' * len(owner_ids))})"
        params = list(owner_ids)
    sql += " ORDER BY t.trade_date, t.id"
    return pd.read_sql_query(sql, conn, params=params)


def txn_fx(row, fx: FxTable) -> float:
    """INR per unit of currency for this transaction."""
    if row["currency"] == "INR":
        return 1.0
    if pd.notna(row.get("fx_rate")) and row["fx_rate"]:
        return float(row["fx_rate"])
    rate = fx.on(row["currency"], row["trade_date"]) or fx.latest(row["currency"])
    return float(rate) if rate else float("nan")


# ------------------------------------------------------------------------- FIFO

@dataclass
class Position:
    qty: float = 0.0
    cost_native: float = 0.0
    cost_inr: float = 0.0
    realized_inr: float = 0.0
    oversold_qty: float = 0.0
    first_date: str | None = None
    lots: list = field(default_factory=list)  # [qty, unit_cost_native, unit_cost_inr]
    flows: list = field(default_factory=list)  # (date, inr amount) investor perspective


def build_positions(txns: pd.DataFrame, fx: FxTable) -> dict[tuple, Position]:
    """FIFO per (owner, account, security)."""
    positions: dict[tuple, Position] = {}
    for row in txns.to_dict("records"):
        key = (row["owner_id"], row["account_id"], row["security_id"])
        pos = positions.setdefault(key, Position())
        rate = txn_fx(row, fx)
        qty, price, fees = float(row["quantity"]), float(row["price"]), float(row["fees"] or 0)
        if row["type"] == "BUY":
            gross = qty * price + fees
            pos.lots.append([qty, gross / qty, gross * rate / qty])
            pos.flows.append((row["trade_date"], -gross * rate))
            pos.first_date = pos.first_date or row["trade_date"]
        else:
            net = qty * price - fees
            unit_proceeds_inr = net * rate / qty
            pos.flows.append((row["trade_date"], net * rate))
            remaining = qty
            while remaining > EPS and pos.lots:
                lot = pos.lots[0]
                take = min(lot[0], remaining)
                pos.realized_inr += take * (unit_proceeds_inr - lot[2])
                lot[0] -= take
                remaining -= take
                if lot[0] <= EPS:
                    pos.lots.pop(0)
            if remaining > EPS:
                # Sold more than this owner holds in this account: usually a mis-assigned owner.
                pos.oversold_qty += remaining
                pos.realized_inr += remaining * unit_proceeds_inr
    for pos in positions.values():
        pos.qty = sum(l[0] for l in pos.lots)
        pos.cost_native = sum(l[0] * l[1] for l in pos.lots)
        pos.cost_inr = sum(l[0] * l[2] for l in pos.lots)
    return positions


# ------------------------------------------------------------------------- XIRR

def xirr(flows: list[tuple[str | date, float]]) -> float | None:
    """Annualised money-weighted return. None if not computable."""
    flows = [(pd.Timestamp(d).date(), a) for d, a in flows if a == a and abs(a) > EPS]
    if not flows or not any(a < 0 for _, a in flows) or not any(a > 0 for _, a in flows):
        return None
    t0 = min(d for d, _ in flows)
    years = [((d - t0).days / 365.0, a) for d, a in flows]
    if max(y for y, _ in years) < 1 / 365:
        return None

    def npv(r):
        return sum(a / (1 + r) ** y for y, a in years)

    lo, hi = -0.9999, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7:
            break
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return mid


# ---------------------------------------------------------------------- holdings

def holdings(conn, owner_ids: list[int] | None = None, include_closed: bool = False):
    """Return (holdings DataFrame, portfolio cash flows for XIRR)."""
    fx = FxTable(conn)
    txns = load_transactions(conn, owner_ids)
    cols = [
        "owner_id", "owner", "account_id", "account", "platform", "security_id", "security", "symbol",
        "isin", "asset_class", "currency", "qty", "avg_cost", "cost_native", "cost_inr", "price",
        "price_at", "price_error", "value_native", "value_inr", "pnl_inr", "pnl_pct", "realized_inr",
        "xirr", "oversold_qty", "priced",
    ]
    if txns.empty:
        return pd.DataFrame(columns=cols), []

    positions = build_positions(txns, fx)
    sec = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM securities")}
    owners = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM owners")}
    accts = {r["id"]: dict(r) for r in conn.execute("SELECT id, name, platform FROM accounts")}
    today = date.today().isoformat()

    rows, all_flows = [], []
    for (owner_id, account_id, security_id), pos in positions.items():
        s = sec[security_id]
        if pos.qty <= EPS and not include_closed and pos.realized_inr == 0:
            continue
        price = s["last_price"]
        rate_now = fx.latest(s["currency"])
        priced = price is not None and rate_now is not None
        if priced:
            value_native = pos.qty * price
            value_inr = value_native * rate_now
        else:
            # No price yet: carry at cost so totals stay meaningful; flagged in the UI.
            value_native, value_inr = pos.cost_native, pos.cost_inr
        flows = list(pos.flows)
        if pos.qty > EPS:
            flows.append((today, value_inr))
        all_flows.extend(flows)
        rows.append({
            "owner_id": owner_id, "owner": owners[owner_id],
            "account_id": account_id, "account": accts[account_id]["name"], "platform": accts[account_id]["platform"],
            "security_id": security_id, "security": s["name"], "symbol": s["symbol"], "isin": s["isin"],
            "asset_class": s["asset_class"], "currency": s["currency"],
            "qty": pos.qty,
            "avg_cost": pos.cost_native / pos.qty if pos.qty > EPS else None,
            "cost_native": pos.cost_native, "cost_inr": pos.cost_inr,
            "price": price, "price_at": s["last_price_at"], "price_error": s["price_error"],
            "value_native": value_native, "value_inr": value_inr,
            "pnl_inr": value_inr - pos.cost_inr,
            "pnl_pct": (value_inr / pos.cost_inr - 1) if pos.cost_inr > EPS else None,
            "realized_inr": pos.realized_inr,
            "xirr": xirr(flows) if priced else None,
            "oversold_qty": pos.oversold_qty,
            "priced": priced,
        })
    df = pd.DataFrame(rows, columns=cols)
    if not include_closed:
        # Closed positions leave the table but their realised P&L stays in the totals.
        # Oversold positions stay visible so the warning is not lost.
        open_mask = (df["qty"] > EPS) | (df["oversold_qty"] > EPS)
        realized_closed = float(df.loc[~open_mask, "realized_inr"].sum())
        df = df[open_mask].reset_index(drop=True)
        df.attrs["realized_closed_inr"] = realized_closed
    return df, all_flows


def summary(df: pd.DataFrame, flows) -> dict:
    value = float(df["value_inr"].sum()) if not df.empty else 0.0
    cost = float(df["cost_inr"].sum()) if not df.empty else 0.0
    realized = (float(df["realized_inr"].sum()) if not df.empty else 0.0) + df.attrs.get("realized_closed_inr", 0.0)
    return {
        "value_inr": value,
        "cost_inr": cost,
        "pnl_inr": value - cost,
        "pnl_pct": (value / cost - 1) if cost > EPS else None,
        "realized_inr": realized,
        "xirr": xirr(flows),
        "unpriced": int((~df["priced"]).sum()) if not df.empty else 0,
        "oversold": int((df["oversold_qty"] > EPS).sum()) if not df.empty else 0,
    }
