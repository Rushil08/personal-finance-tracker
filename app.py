"""Streamlit entry point:  streamlit run app.py"""
import streamlit as st

import ui
from portfolio import db, prices

st.set_page_config(page_title="Portfolio", page_icon="📈", layout="wide")

conn = ui.conn()

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.subheader("Portfolio")
    owners = ui.owners_df()
    options = ["Everyone"] + owners["name"].tolist()
    choice = st.selectbox("View", options, key="view_label")
    st.session_state.owner_ids = None if choice == "Everyone" else owners.loc[owners["name"] == choice, "id"].tolist()

    def do_refresh():
        with st.spinner("Fetching prices…"):
            st.session_state.last_report = prices.refresh_all(conn)

    if st.button("Refresh prices", icon=":material/refresh:", width="stretch"):
        do_refresh()
    elif not st.session_state.get("auto_refreshed"):
        st.session_state.auto_refreshed = True
        has_txns = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone()
        if has_txns and prices.is_stale(conn, ui.REFRESH_HOURS):
            do_refresh()

    last = db.get_meta(conn, "last_refresh")
    st.caption(f"Prices updated: {last.replace('T', ' ')[:16] if last else 'never'}")
    rep = st.session_state.get("last_report")
    if rep and (rep["errors"] or rep["failed"]):
        with st.expander(f"Price issues ({len(rep['errors']) + len(rep['failed'])})", icon=":material/warning:"):
            for e in rep["errors"] + rep["failed"]:
                st.caption(e)

pages = [
    st.Page("app_pages/dashboard.py", title="Dashboard", icon=":material/dashboard:", default=True),
    st.Page("app_pages/holdings.py", title="Holdings", icon=":material/table_view:"),
    st.Page("app_pages/transactions.py", title="Transactions", icon=":material/receipt_long:"),
    st.Page("app_pages/import_data.py", title="Import", icon=":material/upload_file:"),
    st.Page("app_pages/settings.py", title="Settings", icon=":material/settings:"),
]
st.navigation(pages).run()
