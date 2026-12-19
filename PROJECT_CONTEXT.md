# Project context: family portfolio dashboard

This file collects the background, decisions and research behind this project so that any person or LLM can
pick up the work without the original conversation. **Read it before changing anything.** Keep it up to date when
decisions change; `README.md` covers how to run and deploy.

Last updated: 2026-12-19

---

## 1. Goal

Replace a hand-maintained Google Sheet (buys and sells, priced with `GOOGLEFINANCE`) with a self-hosted
dashboard that:

- tracks Indian stocks, mutual funds and US stocks across every platform in one place
- is easy to keep up to date (file uploads or APIs instead of typing)
- records **who each holding belongs to**, since some accounts are shared within the family
- runs on a home server so two people (the owner and their father) can both use it

## 2. The investor's setup

| Platform | Holds | Notes |
|---|---|---|
| **INDmoney** | Indian stocks (INDstocks), mutual funds, US stocks | Main platform |
| **Zerodha Kite** | Indian stocks, demat mutual funds; US stocks via the *Kite US* beta | **Shared account**: some holdings belong to the father |
| **ICICI Direct** | Indian stocks | **Joint demat account** with the father. Who is first holder isn't recorded yet. |
| Various brokers over the years | Some mutual funds are held **in demat form** | These appear in the depository statement, not in CAMS |

- **Hosting:** a home server reachable over **Tailscale**. The father will need access too; the plan is to share
  just that node with his own Tailscale account.
- **Owners in the app:** "Me" and "Father" (renameable). Joint holdings currently get one owner per transaction;
  splitting by percentage is planned.

## 3. Decisions so far

| Topic | Decision | Why |
|---|---|---|
| Hosting | Docker on the home server, bound to `127.0.0.1`, published with `tailscale serve` (**never** `funnel`) | Private to the tailnet; no public exposure |
| Stack | Python, **Streamlit** + **SQLite** (one file) + pandas + plotly | Quickest way to a usable MVP; everything is rendered server-side |
| Auth | **None in the MVP** (Tailscale is the only gate). Later: **username + password** login | User preferred username/password over Tailscale identity headers as simpler |
| Access control | **Deferred** to after the MVP | User asked to ship the MVP first |
| Planned access model | Roles: admin (owner), member (father), optional viewer. Views filtered by owner; joint holdings counted at each person's share; unassigned lots visible only to the admin; audit log | Agreed in discussion, not built |
| Holdings model | Computed from **transactions** with **FIFO**, separately for each (owner, account, security) | Gives cost, realised P&L and XIRR; ownership stays separate within shared accounts |
| Identity of securities | **ISIN** first, then symbol + asset class, then name | ISIN is the same across every statement and broker |
| Currency | Everything is reported in INR. USD trades are costed at the USD→INR rate **on the trade date** and valued at today's rate | Includes currency gains |
| Shared Zerodha account | The account has a default owner; individual transactions are reassigned to the father on the Transactions page | Imports can't know whose shares they are |
| Selling in shared accounts | Each sell has an owner. If someone sells more than they hold, it's flagged as "oversold" | Catches sells assigned to the wrong owner |
| INDmoney API token | **Recommended option A**: paste a token generated on the dashboard when syncing; it isn't stored. **Waiting for the user to confirm.** | The token can place live trades, so storing the MPIN and TOTP secret on a home server is too risky for portfolio tracking |

## 4. Data sources: research findings

### 4.1 What covers what

| Source | Covers | Doesn't cover |
|---|---|---|
| **CDSL statement** (depository CAS) | Every demat account under the PAN, at both NSDL and CDSL: stocks, ETFs, bonds, demat MFs. Also lists non-demat MF folios. | **Purchase cost of stocks** (as far as known, only quantity and market value; check on a real statement). History older than the statement month. **Some MF folios are missing.** |
| **CAMS + KFintech detailed statement** | All non-demat MF folios linked to the PAN, across all fund houses, with **full transaction history** | MFs held in demat form |
| **INDmoney API** | Current holdings of INDstocks (Indian) and INDmoney US stocks, with average cost | MFs, any history (see 4.3) |
| **Zerodha Kite US export** | US stocks bought through Zerodha | — (format not seen yet) |
| **Broker tradebooks** (Zerodha Console, ICICI Direct) | Full trade history with prices | Only needed for Indian stock cost if the Google Sheet + manual entries aren't enough |
| **Google Sheet** (existing) | Past trades with prices | One-time import |

US stocks are held with US brokers, so they never appear in Indian statements.

### 4.2 Why MFs go missing from the CDSL statement

The depository matches MF folios to the PAN using CAMS/KFintech data. Folios get missed when:

1. the folio isn't linked to the PAN (old folio, KYC mismatch, a different email or mobile)
2. the investor is the **second holder**, because joint folios appear only in the **first holder's** statement (likely
   relevant to the father)
3. the purchase is recent (the statement reflects month-end)
4. it's a minor's or nominee folio under another PAN

**Fix:** use the CAMS + KFintech statement for all non-demat folios, and get the father's statements too.

### 4.3 How to request the CAMS statement

On camsonline.com → Statements, choose **"CAS - CAMS+KFintech"**. Not "CAS-CAMS", which covers only
CAMS-serviced fund houses.

| Option | Choose |
|---|---|
| Statement type | **Detailed** (includes transactions) |
| Period | Specific period, from before the first investment (e.g. 01-Jan-2000) to today |
| Folio listing | **Include zero-balance folios** (so funds that were fully sold count towards realised P&L) |
| Password | Chosen on the form; needed to open the PDF |

MF Central (mfcentral.com) offers an equivalent statement. The Python library `casparser` already parses the
CAMS/KFintech statement. How well it handles the CDSL statement is still unchecked.

### 4.4 INDmoney / INDstocks API (from their docs, dated 2026-12-15)

Docs: https://api-docs.indstocks.com/ (an LLM-friendly copy is at `/llms-full.md`). The API itself is free.

**Base URLs:**

| Use | URL |
|---|---|
| Indian stocks | `https://api.indstocks.com` |
| US stocks | `https://api.indmoney.com/global` |
| Token generation | `https://api.indmoney.com/generate/token` |

**Endpoints useful for tracking:**

| Segment | Endpoint | Returns | History |
|---|---|---|---|
| Indian | `GET /portfolio/holdings` | `symbol`, `isin`, `total_qty`, `avg_price`, plus T1/DP splits | Now only |
| Indian | `GET /trade-book?segment=EQUITY` | Fills: `quantity`, `price`, `trade_date`, `scrip_code` | **Today only** |
| Indian | `GET /order-book` | Orders | Today only |
| US | `GET /v1/portfolio?is_active=true` | `symbol`, `quantity`, `avg_price` (USD), `invested_amount`. Paginated: `limit` ≤ 10, `offset`/`next_offset`/`has_more`. `is_active=false` gives fully sold positions. | Now only |
| US | `GET /v1/orders` | Orders | Today only (New York date) |
| Both | `GET /funds`, `GET /v1/wallet` | Cash balances | Now only |

- **No statement or report endpoints:** no ledger, tax or capital-gains report, contract notes, or history download.
  **No mutual funds.**

**Authentication:**
- Header is `Authorization: <token>`. One token works for both Indian and US stocks.
- The token expires at **07:00 IST** each day.
- It can be generated on the website, or headlessly with `POST /generate/token`:
  - header `x-api-key: <Client ID>`, body `{mpin, totp}`
  - the response field is **`token`** (not `access_token`), and `expires_in` is an absolute Unix timestamp
- **Only one token is live at a time.** Generating a new one invalidates the old one, including tokens used by
  other tools such as Tradetron.
- Limits: one generation per 60 s; 5 wrong TOTP codes cause a 15-minute lockout. The server clock must be within
  about 30 s.

**Security:**
- The token is a **trading** token.
- Indian **order** endpoints need a whitelisted static IP (and a signed "API undertaking"). Read-only calls don't.
- **US orders need no static IP.** A leaked token or TOTP secret could place live US trades.
- Any client in this project must call **only the GET holdings/portfolio endpoints**.

**Rate limits:**

| Endpoint | Limit |
|---|---|
| Indian non-trading endpoints | 15 per second |
| US portfolio | 10 per minute |
| US wallet | 10 per minute |

### 4.5 Zerodha

- **Kite Connect API:** believed to have a free "personal" tier (since 2025) covering holdings and orders. **Not
  verified**, and it probably doesn't cover the Kite US beta.
- **Console reports:** Reports → Tradebook (full history) and Holdings (average cost), as CSV/XLSX.

### 4.6 Prices (in the app)

| What | Source |
|---|---|
| Indian stocks | Yahoo Finance via `yfinance` (`SYMBOL.NS` / `.BO`) |
| US stocks | Yahoo Finance via `yfinance` (plain ticker) |
| MF NAVs | AMFI's daily file `https://www.amfiindia.com/spages/NAVAll.txt`, looked up by ISIN or scheme code |
| USD→INR | Yahoo `USDINR=X`, with daily history stored so past trades use that day's rate |

## 5. Recommended update routine

| Step | When | Source |
|---|---|---|
| Import the Google Sheet | Once | Gives past trades with cost |
| Upload the CDSL statement and the CAMS + KFintech statement | Monthly | Stocks and funds |
| Upload US reports | Monthly | INDmoney US, Zerodha Kite US (or the INDmoney API sync, once built) |
| Add new Indian stock buys on the Transactions page | When trading | Because the CDSL statement has no cost; INDstocks holdings can come from the API instead |
| Get the father's CDSL and CAMS statements | Monthly | For holdings where he is first holder |

**Planned check:** the CDSL statement shows the true quantity held. Flag any stock where the recorded quantity
doesn't match.

## 6. What's built (MVP)

Location: this repository. Run instructions are in `README.md`.

```
app.py                  Streamlit entry point; sidebar: owner view selector, "Refresh prices", price issues
ui.py                   shared helpers: DB connection per session, INR formatting (lakh/crore), chart styling
app_pages/dashboard.py  KPIs (value, invested, unrealised/realised P&L, XIRR), allocation by asset class,
                        platform and owner, value over time (from daily snapshots), largest holdings
app_pages/holdings.py   per owner+account or combined per security; filters; "needs attention" list
app_pages/transactions.py  add a trade by hand; inline edit (reassign owner/account) and delete
app_pages/import_data.py   CSV/XLSX upload, header-row detection, column mapping (remembered per file
                        layout), defaults, dry-run preview, then commit; refreshes prices afterwards
app_pages/settings.py   owners, accounts (default owner), securities (price source/key, manual price),
                        AMFI fund-name search, DB backup download
portfolio/db.py         SQLite schema + helpers
portfolio/holdings.py   FIFO positions, FX lookup, valuation, XIRR (bisection)
portfolio/importer.py   generic column-mapped importer, dedup, snapshot mode
portfolio/prices.py     Yahoo / AMFI / FX fetching, daily snapshots, staleness check
portfolio/refresh.py    CLI for cron: python -m portfolio.refresh
portfolio/backup.py     CLI: python -m portfolio.backup /data/backups --keep 30 (online SQLite backup)
scripts/seed_demo.py    fills a DB with made-up demo data
tests/                  core logic tests + smoke test of every Streamlit page (AppTest)
Dockerfile, docker-compose.yml, .streamlit/config.toml
```

### Data model (SQLite)

| Table | Contents |
|---|---|
| `owners` | `id`, `name` |
| `accounts` | `id`, `name`, `platform`, `default_owner_id`, `notes` |
| `securities` | `id`, `symbol`, `isin` (unique), `name`, `asset_class` (`IN_EQUITY` / `IN_MF` / `US_EQUITY` / `OTHER`), `currency`, `price_source` (`yahoo` / `amfi` / `manual`), `price_key`, `last_price`, `last_price_at`, `price_error` |
| `transactions` | `trade_date`, `account_id`, `security_id`, `owner_id`, `type` (`BUY`/`SELL`), `quantity`, `price` and `fees` (in the security's currency), `fx_rate` (optional, INR per unit), `source` (`manual` / `import` / `snapshot`), `external_id`, `dedup_key` (unique), `notes` |
| `fx_rates` | `currency`, `date`, `rate` |
| `snapshots` | `date`, `owner_id`, `asset_class`, `value_inr`, `cost_inr` (written on each price refresh) |
| `amfi_schemes` | Cached AMFI NAV list |
| `meta` | Key/value: `last_refresh`, saved column mappings (`mapping:<header hash>`) |

### Import rules

**Dedup:**
- The dedup key is a hash of mode, account, security, date, type, quantity and price, or of account + external ID
  when there is one.
- Identical rows **within one file** get `#2`, `#3` suffixes. Two real fills at the same price are both kept, and
  re-uploading the file adds nothing.

**Snapshot mode:**
- Rows become BUYs dated on the snapshot date.
- Each upload **replaces** that account's previous snapshot rows.
- Don't mix snapshots and transactions for the same account, or holdings are counted twice.

**Asset class:** inferred from the ISIN (`INF…` → MF, `IN…` → Indian stock, `US…` → US stock), then from the
currency, then from the chosen default.

**Prices for new securities:**

| Asset class | Default pricing |
|---|---|
| Indian stock | `yahoo` with `SYMBOL.NS` |
| US stock | `yahoo` with the plain ticker |
| MF | `amfi` with the ISIN |
| Other | `manual` |

**Missing prices:** holdings without a price are carried **at cost** and flagged.

**Refresh behaviour:**
- Prices refresh automatically when older than `REFRESH_HOURS` (default 6), once per browser session, and from
  cron on the server.
- `last_refresh` is recorded only when every source succeeded, so a failed source is retried the next time.

### Status

- **19 tests pass**, covering FIFO, owner separation, FX, dedup, snapshot replacement, AMFI parsing, a mocked
  full refresh, and every page rendering.
- **Not yet verified:**
  - live Yahoo and AMFI fetching (only mocked responses were tested)
  - the visual layout in a real browser
  - the Docker image build on the server

## 7. Backlog (roughly in priority order)

1. **Readers for the CDSL and CAMS + KFintech PDF statements.** Needs real sample PDFs and their passwords. Try
   `casparser` first.
2. **Matching across sources** so nothing is counted twice:
   - non-demat folios come from the CAMS statement only (match on ISIN + folio number)
   - demat holdings come from the CDSL statement or the broker
   - each account has exactly one source of truth
3. **Quantity check against the CDSL statement**, flagging mismatches.
4. **INDmoney sync** (option A, pending confirmation):
   - paste a token; call `GET /portfolio/holdings` and `GET /global/v1/portfolio` (paginated)
   - store the results as account snapshots, dated the first day each holding was seen
   - optionally save the day's trade book as transactions
   - the client must call **only these GET endpoints**
5. **Import of the existing Google Sheet:** needs its column layout. The generic importer may already be enough.
6. **Parsers for Zerodha, ICICI Direct and Kite US exports:** need sample files.
7. **Joint holdings split by percentage** (e.g. the ICICI joint account at 50/50).
8. **Username/password login + access control** (see §3).
9. Corporate actions (splits and bonuses are currently entered as a BUY at price 0), dividends, backfilling value
   history from historical prices.

## 8. Open questions for the owner

- Confirm INDmoney option A (paste the token) over option B (store the MPIN + TOTP secret for automatic sync).
- Who is first holder on the ICICI Direct joint account, and what default split should it use?
- Should the father see the combined family view, or only his own holdings? Who may change ownership on
  shared and joint accounts? Is a viewer role needed?
- The server's OS, and whether Docker is installed.
- Does the CDSL statement show any cost or purchase value for stocks?
- Sample files: the Google Sheet export, the CDSL and CAMS statement PDFs (plus passwords), INDmoney US and Kite US
  exports, and Zerodha/ICICI exports if needed. These should go in a separate folder, not in this repository.

## 9. Notes for whoever works on this next

- Run the tests with `.venv/bin/python -m pytest -q tests` and keep them passing. Add a test for every new parser,
  using made-up or redacted sample data.
- Never commit real financial data, statements, passwords, PANs or tokens. `data/` and `.env` are gitignored.
- Propose changes to the data model before making them. Imports must stay idempotent.
