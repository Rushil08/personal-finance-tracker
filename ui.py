"""Shared Streamlit helpers: connection, owner filter, formatting, chart styling."""
from __future__ import annotations

import os
import sqlite3

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from portfolio import db

REFRESH_HOURS = float(os.environ.get("REFRESH_HOURS", "6"))

# Reference palette (dataviz skill), light / dark steps.
PALETTE = {
    "light": {"s1": "#2a78d6", "s2": "#eb6834", "s3": "#1baf7a", "text2": "#52514e", "grid": "#e6e5e1",
              "good": "#0ca30c", "critical": "#d03b3b"},
    "dark": {"s1": "#3987e5", "s2": "#d95926", "s3": "#199e70", "text2": "#c3c2b7", "grid": "#383835",
             "good": "#0ca30c", "critical": "#d03b3b"},
}


def conn() -> sqlite3.Connection:
    if "conn" not in st.session_state:
        st.session_state.conn = db.connect()
    return st.session_state.conn


def owners_df() -> pd.DataFrame:
    return pd.read_sql_query("SELECT id, name FROM owners ORDER BY id", conn())


def accounts_df() -> pd.DataFrame:
    return pd.read_sql_query(
        """SELECT a.id, a.name, a.platform, a.default_owner_id, o.name AS default_owner, a.notes
           FROM accounts a LEFT JOIN owners o ON o.id = a.default_owner_id ORDER BY a.name""",
        conn(),
    )


def selected_owner_ids() -> list[int] | None:
    """None means everyone."""
    return st.session_state.get("owner_ids")


def view_label() -> str:
    return st.session_state.get("view_label", "Everyone")


# ------------------------------------------------------------------ formatting

def fmt_inr(x, compact: bool = False, signed: bool = False) -> str:
    if x is None or pd.isna(x):
        return "—"
    sign = "-" if x < 0 else ("+" if signed and x > 0 else "")
    x = abs(float(x))
    if compact:
        if x >= 1e7:
            return f"{sign}₹{x / 1e7:.2f} Cr"
        if x >= 1e5:
            return f"{sign}₹{x / 1e5:.2f} L"
    s = f"{x:,.0f}"
    # Indian grouping: last 3 digits, then pairs
    digits = s.replace(",", "")
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}₹{s}"


def fmt_pct(x, signed: bool = True) -> str:
    if x is None or pd.isna(x):
        return "—"
    return f"{x * 100:+.2f}%" if signed else f"{x * 100:.2f}%"


# ---------------------------------------------------------------------- charts

def colors() -> dict:
    theme = getattr(getattr(st.context, "theme", None), "type", None)
    return PALETTE["dark" if theme == "dark" else "light"]


def style(fig: go.Figure, height: int = 320) -> go.Figure:
    c = colors()
    fig.update_layout(
        height=height, margin=dict(l=8, r=24, t=8, b=8),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=c["text2"], size=13), hoverlabel=dict(font_size=13),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None),
        bargap=0.35,
    )
    fig.update_xaxes(showgrid=True, gridcolor=c["grid"], zeroline=False, linecolor=c["grid"])
    fig.update_yaxes(showgrid=False, zeroline=False, linecolor=c["grid"])
    return fig


def bar_breakdown(df: pd.DataFrame, label_col: str, value_col: str = "value_inr", height: int | None = None):
    """Horizontal bar: one series, sorted, direct value labels."""
    c = colors()
    total = df[value_col].sum()
    d = df.groupby(label_col, as_index=False)[value_col].sum().sort_values(value_col)
    d["pct"] = d[value_col] / total if total else 0
    d["label"] = [f"{fmt_inr(v, compact=True)}  ·  {p * 100:.1f}%" for v, p in zip(d[value_col], d["pct"])]
    fig = go.Figure(go.Bar(
        x=d[value_col], y=d[label_col], orientation="h", marker_color=c["s1"], marker_cornerradius=4,
        text=d["label"], textposition="outside", cliponaxis=False,
        hovertemplate="%{y}<br>%{text}<extra></extra>",
    ))
    style(fig, height or max(140, 56 * len(d) + 40))
    fig.update_xaxes(showticklabels=False, showgrid=False, range=[0, d[value_col].max() * 1.45 if len(d) else 1])
    return fig
