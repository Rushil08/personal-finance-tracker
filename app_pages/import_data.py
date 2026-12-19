import hashlib
import json
from datetime import date

import pandas as pd
import streamlit as st

import ui
from portfolio import db, importer, prices
from portfolio.db import ASSET_CLASSES, ASSET_LABELS

conn = ui.conn()
st.title("Import")

st.markdown(
    "Upload a CSV or Excel file: your Google Sheet export, a broker tradebook, or a holdings statement. "
    "You map the columns once and the app remembers the mapping for files with the same layout. "
    "**Re-uploading a file is safe**, because rows that were already imported are skipped."
)
st.download_button("Download a blank template", importer.template_csv(), "portfolio-template.csv", "text/csv",
                   icon=":material/download:")

mode = st.radio(
    "What does the file contain?",
    ["transactions", "snapshot"], horizontal=True,
    format_func={"transactions": "Transactions (buys and sells)",
                 "snapshot": "Holdings snapshot (quantity and average cost)"}.get,
    help="A snapshot replaces the previous snapshot for the same account. Don't mix snapshots and "
         "transactions for the same account, or the holdings will be counted twice.",
)
up = st.file_uploader("File", type=["csv", "xlsx", "xls", "txt"])
if not up:
    st.stop()

data = up.getvalue()
sheet = 0
if up.name.lower().endswith((".xlsx", ".xls")):
    sheets = importer.excel_sheets(data)
    if len(sheets) > 1:
        sheet = st.selectbox("Sheet", sheets)

try:
    raw = importer.read_raw(data, up.name, sheet)
except Exception as e:
    st.error(f"Could not read the file: {e}")
    st.stop()

detected = importer.detect_header_row(raw)
header_row = st.number_input("Header row (the row with the column names)", min_value=1,
                             max_value=max(1, len(raw)), value=detected + 1) - 1
df = importer.apply_header(raw, header_row)
st.caption(f"{len(df)} data rows")
st.dataframe(df.head(8), hide_index=True, width="stretch")

# ------------------------------------------------------------------ mapping
columns = list(df.columns)
sig = hashlib.sha1(json.dumps(sorted(columns)).encode()).hexdigest()[:16]
saved = json.loads(db.get_meta(conn, f"mapping:{sig}", "null") or "null")
guess = saved["mapping"] if saved else importer.guess_mapping(columns)
if saved:
    st.success("Using the column mapping saved from the last import of a file with this layout.",
               icon=":material/bookmark:")

st.subheader("Map columns")
NONE = "—"
mapping = {}
grid = st.columns(4)
for i, (field, (label, required, _)) in enumerate(importer.FIELDS.items()):
    opts = [NONE] + columns
    default = guess.get(field)
    mapping[field] = grid[i % 4].selectbox(
        label + (" *" if required else ""), opts,
        index=opts.index(default) if default in opts else 0, key=f"map_{sig}_{field}",
    )
mapping = {k: (None if v == NONE else v) for k, v in mapping.items()}

# ------------------------------------------------------------------ defaults
st.subheader("Defaults for anything the file doesn't say")
owners = ui.owners_df()
accounts = ui.accounts_df()
prev = (saved or {}).get("defaults", {})

c = st.columns(3)
acct_opts = [None] + accounts["id"].tolist()
acct_label = dict(zip(accounts["id"], accounts["name"] + " (" + accounts["platform"] + ")"))
default_account_id = c[0].selectbox(
    "Account", acct_opts, format_func=lambda i: "— (from file)" if i is None else acct_label[i],
    index=acct_opts.index(prev.get("account_id")) if prev.get("account_id") in acct_opts else 0,
    help="Used when no account column is mapped. Add accounts in Settings.",
)
owner_opts = [None] + owners["id"].tolist()
owner_label = dict(zip(owners["id"], owners["name"]))
default_owner_id = c[1].selectbox(
    "Owner", owner_opts, format_func=lambda i: "Account's default owner" if i is None else owner_label[i],
    index=owner_opts.index(prev.get("owner_id")) if prev.get("owner_id") in owner_opts else 0,
)
ac_opts = [None] + ASSET_CLASSES
default_ac = c[2].selectbox(
    "Asset class", ac_opts, format_func=lambda a: "Detect (from ISIN / currency)" if a is None else ASSET_LABELS[a],
    index=ac_opts.index(prev.get("asset_class")) if prev.get("asset_class") in ac_opts else 0,
)
c = st.columns(3)
ccy_opts = [None, "INR", "USD"]
default_ccy = c[0].selectbox("Currency", ccy_opts, format_func=lambda x: x or "Detect (USD for US stocks)",
                             index=ccy_opts.index(prev.get("currency")) if prev.get("currency") in ccy_opts else 0)
dayfirst = c[1].toggle("Dates are day-first (15/04/2024)", value=prev.get("dayfirst", True))
snapshot_date = None
if mode == "snapshot":
    snapshot_date = c[2].date_input("Snapshot date (if no date column)", value=date.today(), format="DD/MM/YYYY")
else:
    default_type = c[2].selectbox("Type when there's no Buy/Sell column", ["BUY", "SELL"])

opts = importer.ImportOptions(
    mode=mode, dayfirst=dayfirst, default_account_id=default_account_id, default_owner_id=default_owner_id,
    default_asset_class=default_ac, default_currency=default_ccy,
    default_type="BUY" if mode == "snapshot" else default_type,
    snapshot_date=snapshot_date.isoformat() if snapshot_date else None,
)

missing = [importer.FIELDS[f][0] for f, (_, req, _) in importer.FIELDS.items() if req and not mapping[f]]
if not (mapping["symbol"] or mapping["isin"] or mapping["name"]):
    missing.append("Symbol, ISIN or Name")
if not (mapping["price"] or mapping["amount"]):
    missing.append("Price or Amount")
if mode == "transactions" and not mapping["trade_date"]:
    missing.append("Date")
if missing:
    st.warning("Map these first: " + ", ".join(missing), icon=":material/warning:")
    st.stop()

# ------------------------------------------------------------------ preview / commit
try:
    res = importer.run_import(conn, df, mapping, opts, dry_run=True)
except Exception as e:
    st.error(f"Import failed: {e}")
    st.stop()

st.subheader("Preview")
m = st.columns(4)
m[0].metric("New rows", res["inserted"])
m[1].metric("Already imported", res["duplicates"])
m[2].metric("Rows with problems", len(res["errors"]))
if mode == "snapshot":
    m[3].metric("Old snapshot rows replaced", res["replaced_snapshot_rows"])
for what, key in (("accounts", "new_accounts"), ("owners", "new_owners"), ("securities", "new_securities")):
    if res[key]:
        st.info(f"Will create {len(res[key])} new {what}: " + ", ".join(sorted(set(map(str, res[key]))))[:1500],
                icon=":material/add_circle:")
if res["errors"]:
    with st.expander(f"{len(res['errors'])} rows will be skipped", expanded=len(res["errors"]) < 20,
                     icon=":material/error:"):
        st.dataframe(pd.DataFrame(res["errors"], columns=["Row", "Problem"]), hide_index=True, width="stretch")
if res["preview"]:
    with st.expander("Rows to import"):
        pv = pd.DataFrame(res["preview"])
        pv["asset_class"] = pv["asset_class"].map(ASSET_LABELS)
        st.dataframe(pv, hide_index=True, width="stretch")

if res["inserted"] or res["replaced_snapshot_rows"]:
    if st.button(f"Import {res['inserted']} rows", type="primary", icon=":material/upload:"):
        final = importer.run_import(conn, df, mapping, opts, dry_run=False)
        db.set_meta(conn, f"mapping:{sig}", json.dumps({"mapping": mapping, "defaults": {
            "account_id": default_account_id, "owner_id": default_owner_id, "asset_class": default_ac,
            "currency": default_ccy, "dayfirst": dayfirst}}))
        st.success(f"Imported {final['inserted']} rows.", icon=":material/check_circle:")
        with st.spinner("Fetching prices for the new holdings…"):
            st.session_state.last_report = prices.refresh_all(conn)
else:
    st.caption("Nothing new to import.")
