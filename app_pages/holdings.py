import streamlit as st

import ui
from portfolio import holdings as H
from portfolio.db import ASSET_LABELS

conn = ui.conn()
st.title("Holdings")

df, flows = H.holdings(conn, ui.selected_owner_ids())
if df.empty:
    st.info("No holdings yet.", icon=":material/info:")
    st.stop()

df["asset"] = df["asset_class"].map(ASSET_LABELS)

f = st.columns([2, 2, 2, 3])
assets = f[0].multiselect("Asset class", sorted(df["asset"].unique()))
platforms = f[1].multiselect("Platform", sorted(df["platform"].unique()))
group = f[2].selectbox("Show", ["Per owner & account", "Combined per security"])
q = f[3].text_input("Search", placeholder="Name, symbol or ISIN")

if assets:
    df = df[df["asset"].isin(assets)]
if platforms:
    df = df[df["platform"].isin(platforms)]
if q:
    ql = q.lower()
    df = df[df[["security", "symbol", "isin"]].fillna("").apply(lambda r: ql in " ".join(r).lower(), axis=1)]

if group == "Combined per security":
    g = df.groupby(["security_id", "security", "symbol", "asset", "currency"], as_index=False, dropna=False).agg(
        qty=("qty", "sum"), cost_native=("cost_native", "sum"), cost_inr=("cost_inr", "sum"),
        value_inr=("value_inr", "sum"), realized_inr=("realized_inr", "sum"), price=("price", "first"),
        price_at=("price_at", "first"), owners=("owner", lambda x: ", ".join(sorted(set(x)))),
        accounts=("account", lambda x: ", ".join(sorted(set(x)))),
    )
    g["avg_cost"] = g["cost_native"] / g["qty"]
    g["pnl_inr"] = g["value_inr"] - g["cost_inr"]
    g["pnl_pct"] = g["value_inr"] / g["cost_inr"] - 1
    view = g.sort_values("value_inr", ascending=False)
    cols = ["security", "symbol", "asset", "owners", "accounts", "qty", "avg_cost", "price", "currency",
            "cost_inr", "value_inr", "pnl_inr", "pnl_pct", "price_at"]
else:
    view = df.sort_values("value_inr", ascending=False)
    cols = ["security", "symbol", "asset", "owner", "account", "qty", "avg_cost", "price", "currency",
            "cost_inr", "value_inr", "pnl_inr", "pnl_pct", "xirr", "price_at"]

money = lambda label: st.column_config.NumberColumn(label, format="localized")  # noqa: E731
st.dataframe(
    view[cols], hide_index=True, width="stretch", height=min(700, 38 * (len(view) + 1) + 4),
    column_config={
        "security": st.column_config.TextColumn("Holding", width="large"), "symbol": "Symbol",
        "asset": "Asset class", "owner": "Owner", "owners": "Owners", "account": "Account",
        "accounts": "Accounts",
        "qty": st.column_config.NumberColumn("Qty", format="%.4g"),
        "avg_cost": st.column_config.NumberColumn("Avg cost", format="%.2f"),
        "price": st.column_config.NumberColumn("Price", format="%.2f"), "currency": "Ccy",
        "cost_inr": money("Invested (₹)"), "value_inr": money("Value (₹)"), "pnl_inr": money("P&L (₹)"),
        "pnl_pct": st.column_config.NumberColumn("P&L %", format="percent"),
        "xirr": st.column_config.NumberColumn("XIRR", format="percent"),
        "price_at": "Price as of",
    },
)
s = H.summary(df, [])
st.caption(f"{len(view)} rows · value {ui.fmt_inr(s['value_inr'])} · invested {ui.fmt_inr(s['cost_inr'])} · "
           f"P&L {ui.fmt_inr(s['pnl_inr'], signed=True)}")

problems = df[(~df["priced"]) | (df["oversold_qty"] > H.EPS)]
if not problems.empty:
    st.subheader("Needs attention")
    problems = problems.assign(issue=[
        (f"Sold {r.oversold_qty:g} more units than bought. Check the owner or account on its sells."
         if r.oversold_qty > H.EPS else "")
        + ("" if r.priced else f" No price: {r.price_error or 'not refreshed yet'}")
        for r in problems.itertuples()
    ])
    st.dataframe(problems[["security", "owner", "account", "issue"]], hide_index=True, width="stretch")
