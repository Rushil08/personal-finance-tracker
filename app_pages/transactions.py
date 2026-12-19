from datetime import date

import pandas as pd
import streamlit as st

import ui
from portfolio import db, holdings as H
from portfolio.db import ASSET_CLASSES, ASSET_LABELS

conn = ui.conn()
st.title("Transactions")

owners = ui.owners_df()
accounts = ui.accounts_df()
if owners.empty or accounts.empty:
    st.info("Add at least one owner and one account in **Settings** first.", icon=":material/info:")
    st.stop()

owner_names = owners["name"].tolist()
account_names = accounts["name"].tolist()
owner_id = dict(zip(owners["name"], owners["id"]))
account_id = dict(zip(accounts["name"], accounts["id"]))

# ------------------------------------------------------------------ add
with st.expander("Add a transaction", icon=":material/add:"):
    secs = pd.read_sql_query("SELECT id, name, symbol, asset_class, currency FROM securities ORDER BY name", conn)
    sec_labels = {r.id: f"{r.name}" + (f" ({r.symbol})" if r.symbol else "") for r in secs.itertuples()}
    NEW = -1
    c = st.columns(3)
    sec_choice = c[0].selectbox("Security", [NEW] + list(sec_labels),
                                format_func=lambda i: "➕ New security…" if i == NEW else sec_labels[i])
    acct = c[1].selectbox("Account", account_names)
    acct_default = accounts.set_index("name").loc[acct, "default_owner"]
    own = c[2].selectbox("Owner", owner_names,
                         index=owner_names.index(acct_default) if acct_default in owner_names else 0)
    if sec_choice == NEW:
        n = st.columns(5)
        new_name = n[0].text_input("Name")
        new_symbol = n[1].text_input("Symbol", help="NSE symbol (e.g. INFY) or US ticker (e.g. NVDA)")
        new_isin = n[2].text_input("ISIN", help="Needed for mutual fund NAVs")
        new_ac = n[3].selectbox("Asset class", ASSET_CLASSES, format_func=ASSET_LABELS.get)
        new_ccy = n[4].selectbox("Currency", ["INR", "USD"], index=1 if new_ac == "US_EQUITY" else 0)
        currency = new_ccy
    else:
        currency = secs.set_index("id").loc[sec_choice, "currency"]
    t = st.columns(6)
    trade_date = t[0].date_input("Date", value=date.today(), format="DD/MM/YYYY")
    typ = t[1].selectbox("Type", ["BUY", "SELL"])
    qty = t[2].number_input("Quantity", min_value=0.0, step=1.0, format="%.4f")
    price = t[3].number_input(f"Price ({currency})", min_value=0.0, step=1.0, format="%.4f")
    fees = t[4].number_input(f"Fees ({currency})", min_value=0.0, step=1.0)
    fx = t[5].number_input("USD→INR on that day", min_value=0.0, step=0.01, disabled=currency == "INR",
                           help="Leave 0 to use the stored rate for that date")
    notes = st.text_input("Notes")
    if st.button("Add transaction", type="primary"):
        if qty <= 0:
            st.error("Quantity must be more than 0.")
        elif sec_choice == NEW and not (new_name or new_symbol or new_isin):
            st.error("Give the new security a name, symbol or ISIN.")
        else:
            if sec_choice == NEW:
                isin = new_isin.strip().upper() or None
                existing = conn.execute("SELECT id FROM securities WHERE isin = ?", (isin,)).fetchone() if isin else None
                if existing:
                    sec_id = existing["id"]
                else:
                    src, key = db.default_price_config(new_ac, new_symbol or None, isin)
                    sec_id = conn.execute(
                        """INSERT INTO securities(symbol, isin, name, asset_class, currency, price_source, price_key)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (new_symbol.strip().upper() or None, isin, new_name.strip() or new_symbol or isin,
                         new_ac, new_ccy, src, key),
                    ).lastrowid
            else:
                sec_id = int(sec_choice)
            conn.execute(
                """INSERT INTO transactions(trade_date, account_id, security_id, owner_id, type, quantity, price,
                                            fees, fx_rate, source, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?)""",
                (trade_date.isoformat(), account_id[acct], sec_id, owner_id[own], typ, qty, price, fees,
                 fx or None, notes or None),
            )
            conn.commit()
            st.toast("Transaction added", icon=":material/check:")
            st.rerun()

# ------------------------------------------------------------------ list / edit
txns = H.load_transactions(conn, ui.selected_owner_ids())
if txns.empty:
    st.caption("No transactions yet.")
    st.stop()

f = st.columns([3, 2, 2, 2])
q = f[0].text_input("Search", placeholder="Name, symbol, ISIN or notes")
accts = f[1].multiselect("Account", sorted(txns["account"].unique()))
types = f[2].multiselect("Type", ["BUY", "SELL"])
sources = f[3].multiselect("Source", sorted(txns["source"].unique()))
view = txns
if q:
    ql = q.lower()
    view = view[view[["security", "symbol", "isin", "notes"]].fillna("").apply(
        lambda r: ql in " ".join(r).lower(), axis=1)]
if accts:
    view = view[view["account"].isin(accts)]
if types:
    view = view[view["type"].isin(types)]
if sources:
    view = view[view["source"].isin(sources)]

view = view.sort_values(["trade_date", "id"], ascending=False).reset_index(drop=True)
view["trade_date"] = pd.to_datetime(view["trade_date"]).dt.date
view.insert(0, "delete", False)
editable = ["delete", "trade_date", "owner", "account", "type", "quantity", "price", "fees", "fx_rate", "notes"]
shown = ["delete", "trade_date", "security", "symbol", "owner", "account", "type", "quantity", "price", "fees",
         "currency", "fx_rate", "source", "notes"]

st.caption("Edit cells directly (for example to reassign a holding to another owner), then save. "
           "Tick **Delete** to remove rows.")
edited = st.data_editor(
    view[shown + ["id"]], hide_index=True, width="stretch", key="txn_editor",
    disabled=[c for c in shown if c not in editable] + ["id"],
    column_order=shown,
    column_config={
        "delete": st.column_config.CheckboxColumn("Delete", width="small"),
        "trade_date": st.column_config.DateColumn("Date", format="DD/MM/YYYY"),
        "security": st.column_config.TextColumn("Holding", width="medium"),
        "owner": st.column_config.SelectboxColumn("Owner", options=owner_names, required=True),
        "account": st.column_config.SelectboxColumn("Account", options=account_names, required=True),
        "type": st.column_config.SelectboxColumn("Type", options=["BUY", "SELL"], required=True),
        "quantity": st.column_config.NumberColumn("Qty", min_value=0.0, format="%.4f"),
        "price": st.column_config.NumberColumn("Price", min_value=0.0, format="%.4f"),
        "fees": st.column_config.NumberColumn("Fees", min_value=0.0, format="%.2f"),
        "fx_rate": st.column_config.NumberColumn("FX", help="INR per unit on trade date (USD only)"),
        "currency": "Ccy", "source": "Source", "notes": "Notes",
    },
)

def differs(a, b) -> bool:
    if pd.isna(a) and pd.isna(b):
        return False
    return a != b


orig = view.set_index("id")
new = edited.set_index("id")
to_delete = new.index[new["delete"]].tolist()
changed = [
    (tid, row) for tid, row in new.iterrows()
    if tid not in to_delete and any(differs(orig.loc[tid, c], row[c]) for c in editable if c != "delete")
]

if to_delete or changed:
    label = f"Save changes ({len(changed)} edited, {len(to_delete)} deleted)"
    if st.button(label, type="primary"):
        for tid, row in changed:
            conn.execute(
                """UPDATE transactions SET trade_date=?, owner_id=?, account_id=?, type=?, quantity=?, price=?,
                   fees=?, fx_rate=?, notes=? WHERE id=?""",
                (pd.Timestamp(row["trade_date"]).date().isoformat(), owner_id[row["owner"]],
                 account_id[row["account"]], row["type"], float(row["quantity"]), float(row["price"]),
                 float(row["fees"] or 0), None if pd.isna(row["fx_rate"]) else float(row["fx_rate"]),
                 row["notes"] if isinstance(row["notes"], str) and row["notes"] else None, int(tid)),
            )
        if to_delete:
            conn.executemany("DELETE FROM transactions WHERE id = ?", [(int(t),) for t in to_delete])
        conn.commit()
        del st.session_state["txn_editor"]
        st.toast("Saved", icon=":material/check:")
        st.rerun()
