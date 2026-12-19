import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ui
from portfolio import holdings as H
from portfolio.db import ASSET_LABELS

conn = ui.conn()
owner_ids = ui.selected_owner_ids()

st.title("Dashboard" if ui.view_label() == "Everyone" else f"Dashboard · {ui.view_label()}")

df, flows = H.holdings(conn, owner_ids)
if df.empty:
    st.info("No holdings yet. Start with **Settings** (owners and accounts), then **Import** a file "
            "or add transactions by hand.", icon=":material/info:")
    st.stop()

s = H.summary(df, flows)

# ------------------------------------------------------------------ headline
k = st.columns(5)
k[0].metric("Current value", ui.fmt_inr(s["value_inr"], compact=True), help=ui.fmt_inr(s["value_inr"]))
k[1].metric("Invested", ui.fmt_inr(s["cost_inr"], compact=True), help="Cost of units still held (FIFO)")
k[2].metric("Unrealised P&L", ui.fmt_inr(s["pnl_inr"], compact=True, signed=True),
            delta=ui.fmt_pct(s["pnl_pct"]) if s["pnl_pct"] is not None else None)
k[3].metric("Realised P&L", ui.fmt_inr(s["realized_inr"], compact=True, signed=True))
k[4].metric("XIRR", ui.fmt_pct(s["xirr"]) if s["xirr"] is not None else "—",
            help="Annualised return on all buys and sells plus the current value")

if s["unpriced"]:
    st.warning(f"{s['unpriced']} holding(s) have no price yet and are shown at cost. "
               "Check their price settings in **Settings → Securities**.", icon=":material/warning:")
if s["oversold"]:
    st.warning(f"{s['oversold']} holding(s) have more units sold than bought. This usually means a sell "
               "was assigned to the wrong owner or account. See **Holdings**.", icon=":material/warning:")

# ------------------------------------------------------------------ allocation
d = df.assign(asset=df["asset_class"].map(ASSET_LABELS))
left, right = st.columns(2)
with left:
    st.subheader("By asset class")
    st.plotly_chart(ui.bar_breakdown(d, "asset"), width="stretch", config={"displayModeBar": False})
with right:
    st.subheader("By platform")
    st.plotly_chart(ui.bar_breakdown(d, "platform"), width="stretch", config={"displayModeBar": False})

if owner_ids is None and d["owner"].nunique() > 1:
    st.subheader("By owner")
    st.plotly_chart(ui.bar_breakdown(d, "owner"), width="stretch", config={"displayModeBar": False})

# ------------------------------------------------------------------ history
st.subheader("Value over time")
sql = "SELECT date, SUM(value_inr) AS value, SUM(cost_inr) AS invested FROM snapshots"
params = []
if owner_ids:
    sql += f" WHERE owner_id IN ({','.join('?' * len(owner_ids))})"
    params = owner_ids
hist = pd.read_sql_query(sql + " GROUP BY date ORDER BY date", conn, params=params)
if len(hist) < 2:
    st.caption("History builds up from each daily price refresh, so this chart fills in over the next few days.")
else:
    c = ui.colors()
    hist["date"] = pd.to_datetime(hist["date"])
    fig = go.Figure()
    for col, name, color in (("value", "Value", c["s1"]), ("invested", "Invested", c["s2"])):
        fig.add_trace(go.Scatter(
            x=hist["date"], y=hist[col], name=name, mode="lines", line=dict(color=color, width=2),
            customdata=[ui.fmt_inr(v) for v in hist[col]],
            hovertemplate=f"{name}: %{{customdata}}<extra></extra>",
        ))
        fig.add_annotation(x=hist["date"].iloc[-1], y=hist[col].iloc[-1], text=name, showarrow=False,
                           xanchor="left", xshift=6, font=dict(color=c["text2"]))
    ui.style(fig, 340)
    fig.update_layout(hovermode="x unified", margin=dict(r=80))
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(showgrid=True, gridcolor=c["grid"], tickprefix="₹")
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

# ------------------------------------------------------------------ top holdings
st.subheader("Largest holdings")
top = (df.groupby(["security", "asset_class"], as_index=False)[["value_inr", "cost_inr"]].sum()
       .sort_values("value_inr", ascending=False).head(10))
top["weight"] = top["value_inr"] / s["value_inr"] if s["value_inr"] else 0
top["pnl_pct"] = top["value_inr"] / top["cost_inr"] - 1
top["asset_class"] = top["asset_class"].map(ASSET_LABELS)
st.dataframe(
    top[["security", "asset_class", "value_inr", "weight", "pnl_pct"]],
    hide_index=True, width="stretch",
    column_config={
        "security": "Holding", "asset_class": "Asset class",
        "value_inr": st.column_config.NumberColumn("Value (₹)", format="localized"),
        "weight": st.column_config.ProgressColumn("Weight", format="percent", min_value=0, max_value=1),
        "pnl_pct": st.column_config.NumberColumn("P&L", format="percent"),
    },
)
