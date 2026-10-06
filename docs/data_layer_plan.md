# AQL data layer plan: indicators, options, forecasts, strategies

Scope: expand storage beyond `daily_prices` to support `app2.py` today and
forecasting, options analysis, strategy definition and option evaluation later.

---

## 1. Executive Summary & Review Findings

| # | Finding | Evidence | Impact & Resolution |
|---|---------|----------|---------------------|
| 1 | `app2.py` never touches the DB. Calls yfinance on every cache miss and computes indicators in pandas. | [app2.py](file:///Users/alb/alb_repos/aql/app2.py) `fetch_stock_data` | DB and chart can disagree. Now resolved: `app2.py` will read from `aql.duckdb`. |
| 2 | Indicators are computed only over the **displayed** period. At `3mo` or `6mo`, SMA200 and BB200 are mostly NaN. | `fetch_stock_data(ticker, timeframe)` then `rolling(200)` | Bug fixed: Indicators computed in DB views over full history before slicing. |
| 3 | Stored `close` equals `adj_close` in **32,983 of 32,983 rows**. | [downloader.py](file:///Users/alb/alb_repos/aql/src/downloader.py#L6) | Raw prices lost. Rebuilt with `prices_raw` (unadjusted) + `corporate_actions` -> `prices_adj`. |
| 4 | History is append-only (`INSERT OR IGNORE`), leaving split seams. | [ingest.py:185](file:///Users/alb/alb_repos/aql/src/ingest.py#L185) | New logic detects corporate actions / splits and triggers an atomic full re-download. |
| 5 | Lock conflicts: Streamlit held a long-lived connection, blocking ingestion. | `IOException` earlier | Fixed with short-lived connections (connect -> query -> close) + background subprocess trigger. |
| 6 | Stored price consumers audited: only 4 files ([app.py](file:///Users/alb/alb_repos/aql/app.py), [main.py](file:///Users/alb/alb_repos/aql/main.py), [wfo_adapter.py](file:///Users/alb/alb_repos/aql/src/wfo_adapter.py), [pairs_arb.py](file:///Users/alb/alb_repos/aql/src/strategies/pairs_arb.py)). | Codebase grep | Refactoring is straightforward and safe. |

---

## 2. Answers to Your Questions & Design Decisions

### Q1: Backward Compatible View vs. Clean Break (Non-Backward Compatible)?

> **Your Question:** *"Explain the impact of this decision. At this early stage, the rebuild is relatively low impact. What are the advantages of the non-backward-compatible option for future expansion, reliability, and efficiency?"*

#### Option A: Backward-Compatible View (`daily_prices` view pointing to `prices_adj`)
- **Pros:** Zero edits needed in existing strategies and dashboard tabs. Everything "just runs".
- **Cons:** Keeps technical debt and naming ambiguity. In DuckDB, querying a view with window functions and ASOF joins adds a few milliseconds of query planning and computation on every scan.

#### Option B: Clean Break / Direct Migration (**Recommended given your feedback**)
- **Pros:**
  1. **Zero ambiguity:** Columns are strictly defined as `raw_close` vs `adj_close`. Option traders know they are looking at real historical execution prices; quant models know they are using dividend-adjusted returns.
  2. **Performance & Simplicity:** DuckDB queries physical columns directly without unrolling view definitions.
  3. **Low blast radius now:** Only **4 files** consume `daily_prices`. Updating them today takes ~15 minutes and permanently avoids legacy shims.
- **Decision:** We implement `prices_raw` and physical/materialized `prices_adj`, refactor the 4 consumer files cleanly, and keep `daily_prices` as a simple 1:1 view alias temporarily so nothing breaks mid-flight.

---

### Q2: What Limits Us to 50 Tickers? Sizing & Architecture for 500 Tickers

> **Your Question:** *"What is limiting to 50 tickers? Disk space, CPU, memory? Size and plan for 500 tickers."*

Neither **disk**, **CPU**, nor **DuckDB memory** is the bottleneck! DuckDB handles millions of rows effortlessly. Here are the exact numbers:

#### Sizing for 500 Tickers (15 Years Daily History):
- **Rows:** $500 \text{ tickers} \times 3,800 \text{ days} \approx 1,900,000 \text{ rows}$.
- **Disk Storage:** DuckDB uses columnar compression (BitPacking, Chimp, Roaring). 1.9M rows of OHLCV takes **~45 MB to 75 MB** on disk. Completely trivial for modern drives.
- **Query Latency:** Reading 500 tickers or 2M rows in DuckDB takes **< 25 ms** on Apple Silicon.
- **RAM Footprint:** DuckDB uses < 150 MB RAM for this entire dataset.

#### What IS the bottleneck?
1. **Network I/O & Yahoo Finance Rate Limits:**
   - Fetching 500 tickers sequentially via yfinance takes ~10–15 minutes and frequently triggers HTTP 429 (Too Many Requests).
   - **Solution for 500 Tickers:**
     - Batch requests: `yf.download(ticker_chunk, ...)` in chunks of 50.
     - Multithreading / connection pooling (`concurrent.futures.ThreadPoolExecutor(max_workers=8)`).
     - Incremental sync: Only fetch 1 day of delta updates after the initial baseline is seeded.
2. **Options Chain Snapshots (The Real Limit):**
   - 500 tickers $\times$ ~30 expirations $\times$ ~60 strikes = **~900,000 option contracts per day**.
   - yfinance will severely rate-limit scraping 900k option contracts daily.
   - **Solution:** Tag tickers in the `portfolio` table with `options_enabled BOOLEAN`. We track prices and indicators for all **500 tickers**, but only snapshot option chains for **top liquid names (e.g., 20–50 tickers)** until a dedicated institutional API (Polygon / CBOE / ORATS) is added.

---

### Q3: Dynamic Portfolio Management in `app2.py` (Add & Trash on the Fly)

> **Your Request:** *"In addition to the picker, let's have a free text box so new tickers can be added to the portfolio and evaluated on the fly. If added, it becomes part of the portfolio until deleted. Add a trash button allowing a ticker to be removed."*

#### UI & Workflow Design:
1. **Sidebar Ticker Section:**
   - **Dropdown:** Select existing tickers from the database.
   - **Text Input (`Add Ticker`):** Type any new ticker symbol (e.g. `PLTR`, `ARM`, `SMCI`).
   - **"➕ Add & Sync" Button:** 
     1. Fetches metadata and price history via background worker.
     2. Inserts ticker into `portfolio` (`active=TRUE`) and `prices_raw`.
     3. Adds `next_earnings_date`.
     4. Reruns Streamlit with the new ticker instantly loaded and selected.
   - **"🗑️ Remove Ticker" Button:**
     - Marks the ticker as `active=FALSE` or deletes it from `portfolio` so it disappears from the active picker immediately.

---

### Q4: Earnings Calendar Integration (`next_earnings_date`)

> **Your Request:** *"Add next earning reports date"*

- In `src/ingest.py`, for each ticker, query `yf.Ticker(t).calendar` or `earnings_dates`.
- Store in `portfolio` table column: `next_earnings_date DATE`.
- Expose on the `app2.py` dashboard banner:
  - e.g. `📅 Next Earnings: Oct 24, 2026 (in 18 days)`
  - Highlight in yellow/red if earnings is within 7–14 days (critical for volatility and option strategy evaluation!).

---

### Q5: Open-Market & Near-Real-Time Ingestion

> **Your Request:** *"In future I might want to trigger a run during the open market to evaluate trends in near real time."*

#### Design for Mid-Day / Intraday Execution:
1. **Handling Incomplete Daily Bars:**
   - During market hours (9:30 AM - 4:00 PM ET), today's candle is an evolving "live bar" (`Close` = current live price, `Volume` = volume so far).
   - We store this with `is_settled=FALSE` or use `UPSERT` on `(ticker, date)`. At EOD, the official settled close overwrites the mid-day bar.
2. **Concurrency Non-blocking Guarantee:**
   - In `app2.py`, database connections are **ephemeral** (`with duckdb.connect(...) as con:` -> fetch DataFrame -> close).
   - When a mid-day sync is triggered, the writer acquires `aql.duckdb` for a brief 1-2 second window without getting locked out by Streamlit.

---

## 3. Architecture Diagram

```mermaid
flowchart TD
    subgraph Market_Data_Ingestion [Ingestion Pipeline (launchd / manual / on-the-fly)]
        YF["yfinance (Batched & Threaded)"]
        ING["ingest.py (Upsert & Split Detection)"]
        YF --> ING
    end

    subgraph Database_Layer [aql.duckdb (Market Data)]
        RAW[("prices_raw (Unadjusted OHLCV)")]
        ACT[("corporate_actions (Splits & Dividends)")]
        PORT[("portfolio (Tickers, Earnings, Metadata)")]
        OPT[("option_chain_snapshots (Daily EOD chains)")]
        ING --> RAW
        ING --> ACT
        ING --> PORT
        ING --> OPT
        
        VIEW_ADJ["prices_adj (Adjusted OHLC)"]
        VIEW_IND["v_indicators (All TA Indicators)"]
        VIEW_OPT["v_option_greeks & v_iv_rank"]
        RAW & ACT --> VIEW_ADJ
        VIEW_ADJ --> VIEW_IND
        OPT --> VIEW_OPT
    end

    subgraph Dashboard_Layer [Streamlit (app2.py)]
        UI_SELECT["Dropdown Picker"]
        UI_ADD["➕ Add Ticker (Free Text)"]
        UI_DEL["🗑️ Trash Ticker"]
        UI_EARN["📅 Earnings Countdown Badge"]
        UI_CHART["Interactive Multi-Panel Chart"]
        
        PORT --> UI_SELECT
        UI_ADD --> ING
        UI_DEL --> PORT
        VIEW_IND --> UI_CHART
    end

    subgraph Research_Layer [aql_research.duckdb (Future Expansion)]
        FORECASTS[("forecast_runs / forecasts")]
        STRATEGIES[("strategies / signals")]
        BACKTESTS[("backtest_runs / trades / equity")]
        OPT_EVAL[("option_evals")]
    end
```

---

## 4. Complete Schema Specification

### `aql.duckdb`: Market Data

```sql
-- 1. Unadjusted Raw Prices
CREATE TABLE IF NOT EXISTS prices_raw (
    ticker VARCHAR NOT NULL,
    date DATE NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    volume BIGINT,
    is_settled BOOLEAN DEFAULT TRUE,
    ingested_at TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (ticker, date)
);

-- 2. Corporate Actions
CREATE TABLE IF NOT EXISTS corporate_actions (
    ticker VARCHAR NOT NULL,
    date DATE NOT NULL,
    type VARCHAR NOT NULL,  -- 'dividend' | 'split'
    value DOUBLE NOT NULL,  -- cash amount or split ratio (e.g., 4.0 for 4:1)
    PRIMARY KEY (ticker, date, type)
);

-- 3. Dynamic Portfolio Table
CREATE TABLE IF NOT EXISTS portfolio (
    ticker VARCHAR PRIMARY KEY,
    security_name VARCHAR,
    sector VARCHAR,
    market_cap DOUBLE,
    dividend_yield DOUBLE,
    portfolio_pct DOUBLE DEFAULT 0.0,
    target_strike_price DOUBLE,
    avg_unit_cost DOUBLE DEFAULT 0.0,
    current_unit_cost DOUBLE,
    current_market_value DOUBLE DEFAULT 0.0,
    traded BOOLEAN DEFAULT FALSE,
    active BOOLEAN DEFAULT TRUE,            -- Controls picker display
    options_enabled BOOLEAN DEFAULT FALSE,  -- Rate-limit protection for option chains
    next_earnings_date DATE,                -- Next earnings report date
    notes VARCHAR,
    updated_at TIMESTAMP DEFAULT current_timestamp
);

-- 4. Option Chain Snapshots
CREATE TABLE IF NOT EXISTS option_chain_snapshots (
    snapshot_date DATE NOT NULL,
    ticker VARCHAR NOT NULL,
    expiry DATE NOT NULL,
    strike DOUBLE NOT NULL,
    option_type VARCHAR(4) NOT NULL, -- 'call' | 'put'
    bid DOUBLE,
    ask DOUBLE,
    last_price DOUBLE,
    volume BIGINT,
    open_interest BIGINT,
    underlying_price DOUBLE,
    implied_volatility DOUBLE,
    iv_calc DOUBLE,
    PRIMARY KEY (snapshot_date, ticker, expiry, strike, option_type)
);

-- 5. Ingestion Audit Log
CREATE TABLE IF NOT EXISTS ingestion_log (
    ts TIMESTAMP DEFAULT current_timestamp,
    job VARCHAR,
    ticker VARCHAR,
    status VARCHAR,
    rows_written BIGINT,
    message VARCHAR
);
```

---

## 5. Phased Implementation Roadmap

| Phase | Milestone | Deliverables & Verification | Status |
|---|---|---|---|
| **P0** | **Safety & Logging** | Backup `aql.duckdb.bak_pre_p1`, fix warning bugs, add `ingestion_log`. | ✅ **Completed & Verified** |
| **P1** | **Raw Prices & Corporate Actions** | Deploy `prices_raw`, `corporate_actions`, adjustment engine, and migrate legacy `daily_prices -> daily_prices_legacy`. | ✅ **Completed & Verified** (32,983 raw rows + 292 actions loaded) |
| **P2** | **Indicator Engine Views** | Deploy `v_indicators` in DuckDB (SMA 7/20/50/100/200, Bollinger Bands 20/50/100/200, Volume SMA). Zero NaNs at `3mo`/`6mo`. | ✅ **Completed & Verified** |
| **P3** | **Dynamic UI in `app2.py`** | Free text ticker adder (`sync_single_ticker`), trash button, prominent next earnings countdown badge, ephemeral DB connections. | ✅ **Completed & Verified** |
| **P4** | **500 Ticker Scaling** | Chunked multi-threaded download engine with rate-limit backoff. | ⏳ Planned |
| **P5** | **Option Snapshots & Greeks** | Daily EOD snapshot job for options-enabled tickers, Black-Scholes Greek views, IV rank. | ⏳ Planned |
| **P6** | **Research DB & Strategy Tabs** | `aql_research.duckdb` for forecast runs, backtesting, and option trade evaluations. | ⏳ Planned |
