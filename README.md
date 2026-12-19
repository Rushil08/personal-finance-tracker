# Portfolio dashboard

A self-hosted tracker for family investments: Indian stocks, mutual funds and US stocks across INDmoney,
Zerodha, ICICI Direct and anything else. Each buy and sell is tagged with **who it belongs to**, prices refresh
automatically, and the dashboard can show everyone or one person.

- **Import** any CSV/XLSX (Google Sheet export, broker tradebook, holdings statement) by mapping its columns once.
  The mapping is remembered for files with the same layout, and re-uploading a file never creates duplicates.
- **Prices**: Yahoo Finance for stocks (`INFY.NS`, `NVDA`), AMFI's daily NAV file for mutual funds (by ISIN),
  and Yahoo for USD→INR. US holdings are costed at the FX rate on the trade date and valued at today's rate,
  so currency gains are included.
- **Holdings** are calculated from transactions with FIFO, separately for each owner + account + security, giving
  invested amount, value, unrealised and realised P&L, and XIRR.
- **Shared accounts**: give the account a default owner and reassign individual transactions on the
  Transactions page. If someone has sold more units than they hold, the app flags it (it usually means a
  sell was assigned to the wrong owner).

## Run locally

```bash
uv venv .venv && uv pip install --python .venv -r requirements.txt -r requirements-dev.txt
.venv/bin/streamlit run app.py              # http://localhost:8501, data in ./data/portfolio.db
.venv/bin/python -m pytest -q tests         # tests
```

Try it with made-up data first:

```bash
PORTFOLIO_DB=/tmp/demo.db .venv/bin/python scripts/seed_demo.py
PORTFOLIO_DB=/tmp/demo.db .venv/bin/streamlit run app.py
```

## Deploy on the home server (Docker + Tailscale)

```bash
# copy this folder to the server, then:
mkdir -p data                                   # must exist and be yours before the first start
printf 'PUID=%s\nPGID=%s\n' "$(id -u)" "$(id -g)" > .env   # container runs as you
docker compose up -d --build
```

The container listens only on `127.0.0.1:8501`. To make it available on your tailnet over HTTPS:

```bash
sudo tailscale serve --bg 8501
tailscale serve status                          # shows https://<server>.<tailnet>.ts.net
```

Don't use `tailscale funnel`, which would put the app on the public internet. The app has no login yet.

**Your father's access**: share just the server node with his Tailscale account (Tailscale admin console →
Machines → the server → Share). He can then reach this server and nothing else on your network.

**Scheduled refresh and backups** (host crontab, `crontab -e`):

```cron
# prices at 09:30, 16:00 (after Indian close) and 07:30 (after US close), IST
30 9,16 * * *  docker exec portfolio python -m portfolio.refresh  >/dev/null
30 7    * * *  docker exec portfolio python -m portfolio.refresh  >/dev/null
# nightly backup into ./data/backups, keeps the last 30
15 2    * * *  docker exec portfolio python -m portfolio.backup /data/backups --keep 30
```

The app also refreshes by itself when someone opens it and prices are more than `REFRESH_HOURS` (default 6) old.
Backups sit on the same disk, so copy `data/backups` somewhere else as well (NAS, cloud drive).

**Updating**: `git pull` (or copy the files), then `docker compose up -d --build`. The data in `./data` is kept.

## First-time setup

1. **Settings → Owners**: add everyone, e.g. `Me` and `Father`.
2. **Settings → Accounts**: one row per account with its default owner, e.g.
   `Zerodha (shared)` → Me, `ICICI Direct (joint)` → whoever you choose, `INDmoney`, `INDmoney US`.
3. **Import** your Google Sheet (File → Download → CSV). Map the columns; if the sheet has an account or owner
   column, map it too, otherwise pick defaults. Check the preview, then import.
4. **Settings → Securities**: fix anything flagged "no price". Indian stocks need a Yahoo ticker (`SYMBOL.NS`),
   US stocks the plain ticker, and mutual funds their ISIN (find it in **Settings → Mutual fund lookup**).
5. **Transactions**: in shared accounts, reassign holdings that belong to the other person.

### Ongoing updates

- **Transactions mode** (preferred): upload tradebooks or transaction exports. Only new rows are added.
- **Holdings snapshot mode**: for exports that only list quantity and average cost. Each upload replaces that
  account's previous snapshot. Use one mode per account, not both, or the holdings are counted twice.
- Or add single trades by hand on the Transactions page.

## Layout

```
app.py                  Streamlit entry point, sidebar (owner view, refresh)
ui.py                   shared UI helpers, INR formatting, chart styling
app_pages/              dashboard, holdings, transactions, import, settings
portfolio/db.py         SQLite schema and helpers
portfolio/holdings.py   FIFO positions, valuation, XIRR
portfolio/importer.py   column-mapped CSV/XLSX import with dedup and dry-run preview
portfolio/prices.py     Yahoo / AMFI / FX fetching, daily snapshots
portfolio/refresh.py    CLI for cron
portfolio/backup.py     CLI for online SQLite backups
```

## Not yet handled

- **Ready-made parsers** for CAS PDFs (CAMS/KFintech, NSDL/CDSL) and for each broker's export format. These need
  real sample files. Until then, broker CSV/XLSX exports work through column mapping.
- **Avoiding double counting across sources**: for example, the same demat MF appearing in both a CAS and a
  broker export. For now, import each account from a single source.
- **Joint holdings split by percentage**: currently each transaction has exactly one owner.
- **Login and role-based access control (RBAC)**: planned. Until then, anyone who can reach the server can see
  and edit everything.
- **Corporate actions**: enter splits and bonus shares as a BUY at price 0, adjusting as needed. Dividends
  aren't tracked yet.
- **Value-over-time history** starts from the first price refresh. It isn't backfilled from historical prices.

See [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) for background, decisions, data-source research and the backlog.
