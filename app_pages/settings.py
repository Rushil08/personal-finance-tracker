import sqlite3
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

import ui
from portfolio import prices
from portfolio.db import ASSET_CLASSES, PRICE_SOURCES

conn = ui.conn()
st.title("Settings")

tab_owners, tab_accounts, tab_secs, tab_mf, tab_backup = st.tabs(
    ["Owners", "Accounts", "Securities", "Mutual fund lookup", "Backup"])


def save_rows(table: str, original: pd.DataFrame, edited: pd.DataFrame, cols: list[str]):
    """Apply adds, edits and deletes from a dynamic data_editor."""
    orig_ids = set(original["id"].dropna().astype(int))
    kept_ids = set(edited["id"].dropna().astype(int))
    try:
        for tid in orig_ids - kept_ids:
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (tid,))
        for row in edited.to_dict("records"):
            values = [None if (isinstance(row[c], float) and pd.isna(row[c])) else row[c] for c in cols]
            if pd.isna(row.get("id")):
                if any(v not in (None, "") for v in values):
                    conn.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                                 values)
            else:
                conn.execute(f"UPDATE {table} SET {','.join(c + '=?' for c in cols)} WHERE id=?",
                             values + [int(row["id"])])
        conn.commit()
        st.toast("Saved", icon=":material/check:")
        return True
    except sqlite3.IntegrityError as e:
        conn.rollback()
        msg = str(e)
        if "FOREIGN KEY" in msg:
            msg = "Can't delete something that transactions still refer to. Reassign or delete those transactions first."
        elif "UNIQUE" in msg:
            msg = "That name or ISIN already exists."
        elif "NOT NULL" in msg:
            msg = "A required field is empty."
        st.error(msg)
        return False


# ------------------------------------------------------------------ owners
with tab_owners:
    st.caption("The people holdings belong to. Add a row for each person.")
    owners = ui.owners_df()
    ed = st.data_editor(owners, num_rows="dynamic", hide_index=True, key="owners_ed",
                        column_config={"id": None, "name": st.column_config.TextColumn("Name", required=True)})
    if st.button("Save owners"):
        if save_rows("owners", owners, ed, ["name"]):
            st.rerun()

# ------------------------------------------------------------------ accounts
with tab_accounts:
    st.caption("One row per demat account, MF folio group or broker login. The **default owner** is "
               "used for imported rows that don't name an owner. For an account you share, pick whoever "
               "owns most of it and reassign the rest on the Transactions page.")
    owners = ui.owners_df()
    acc = ui.accounts_df()[["id", "name", "platform", "default_owner", "notes"]]
    ed = st.data_editor(
        acc, num_rows="dynamic", hide_index=True, key="acc_ed", width="stretch",
        column_config={
            "id": None,
            "name": st.column_config.TextColumn("Account name", required=True, help="e.g. Zerodha (shared)"),
            "platform": st.column_config.SelectboxColumn(
                "Platform", required=True,
                options=["INDmoney", "Zerodha", "Zerodha Kite US", "ICICI Direct", "CAMS / KFintech", "Other"]),
            "default_owner": st.column_config.SelectboxColumn("Default owner", options=owners["name"].tolist()),
            "notes": "Notes",
        },
    )
    if st.button("Save accounts"):
        oid = dict(zip(owners["name"], owners["id"]))
        ed = ed.assign(default_owner_id=ed["default_owner"].map(oid))
        if save_rows("accounts", acc, ed, ["name", "platform", "default_owner_id", "notes"]):
            st.rerun()

# ------------------------------------------------------------------ securities
with tab_secs:
    st.caption(
        "How each holding is priced. **yahoo**: the price key is a Yahoo Finance ticker (`INFY.NS` for NSE, "
        "`INFY.BO` for BSE, `NVDA` for US). **amfi**: the price key is the fund's ISIN or AMFI scheme code (use "
        "the lookup tab). **manual**: type the price in *Last price* yourself."
    )
    secs = pd.read_sql_query(
        """SELECT id, name, symbol, isin, asset_class, currency, price_source, price_key, last_price,
                  last_price_at, price_error FROM securities ORDER BY asset_class, name""", conn)
    only_problems = st.toggle("Only show securities with price problems")
    shown = secs[secs["price_error"].notna() | secs["last_price"].isna()] if only_problems else secs
    ed = st.data_editor(
        shown, hide_index=True, key="sec_ed", width="stretch", disabled=["last_price_at", "price_error"],
        column_config={
            "id": None, "name": st.column_config.TextColumn("Name", required=True), "symbol": "Symbol", "isin": "ISIN",
            "asset_class": st.column_config.SelectboxColumn("Asset class", options=ASSET_CLASSES, required=True),
            "currency": st.column_config.SelectboxColumn("Ccy", options=["INR", "USD"], required=True),
            "price_source": st.column_config.SelectboxColumn("Price source", options=PRICE_SOURCES, required=True),
            "price_key": "Price key",
            "last_price": st.column_config.NumberColumn("Last price", format="%.4f"),
            "last_price_at": "As of", "price_error": "Last error",
        },
    )
    if st.button("Save securities"):
        if save_rows("securities", shown, ed,
                     ["name", "symbol", "isin", "asset_class", "currency", "price_source", "price_key", "last_price"]):
            st.rerun()

# ------------------------------------------------------------------ AMFI lookup
with tab_mf:
    n = conn.execute("SELECT COUNT(*) c FROM amfi_schemes").fetchone()["c"]
    c = st.columns([3, 1])
    c[0].caption(f"Searches AMFI's daily NAV list ({n:,} schemes cached). Copy the ISIN into the security's "
                 "*Price key* and set the price source to **amfi**.")
    if c[1].button("Update scheme list", disabled=False):
        try:
            with st.spinner("Downloading from AMFI…"):
                st.toast(f"Loaded {prices.refresh_amfi(conn):,} schemes", icon=":material/check:")
        except Exception as e:
            st.error(f"Couldn't download the AMFI list: {e}")
    q = st.text_input("Fund name", placeholder="e.g. parag parikh flexi direct growth")
    if q:
        res = prices.amfi_search(conn, q)
        if res.empty:
            st.caption("No matches." + (" The scheme list is empty, so click *Update scheme list* first." if not n else ""))
        else:
            st.dataframe(res, hide_index=True, width="stretch")

# ------------------------------------------------------------------ backup
with tab_backup:
    st.caption("Download a full copy of the database. On the server, nightly backups are also set up (see README).")
    if st.button("Prepare backup"):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "portfolio-backup.db"
            with sqlite3.connect(target) as dst:
                conn.backup(dst)
            st.session_state.backup_bytes = target.read_bytes()
    if st.session_state.get("backup_bytes"):
        st.download_button("Download portfolio-backup.db", st.session_state.backup_bytes, "portfolio-backup.db",
                           "application/octet-stream", icon=":material/download:")
