# AQL Architecture and Pipeline Design

Designing a robust, modular, and scalable data architecture for the Alb Quant Lab (aql) requires synthesizing high-speed local processing with enterprise-grade pipeline design. Given your M1 Max hardware (32-core, 32GB unified memory), we will build a vectorized, zero-copy architecture that heavily leverages native Apple Silicon performance.

Here is the comprehensive architectural blueprint to satisfy your 7 requirements.

### 1. Core Technology Stack

To avoid the overhead of heavy local servers while maximizing I/O and parallel processing, the foundation relies on serverless and compiled Python/Rust components.

* 
**Environment Management:** `uv` (Rust-based) for lightning-fast, isolated dependency resolution.


* **Database (The Brain):** `DuckDB`. A local, serverless columnar engine optimized for time-series analytics. It integrates directly with unified memory.


* **Data Processing:** `Polars`. A multi-threaded DataFrame library that reads data from DuckDB via zero-copy memory transfers, utilizing all 32 M1 cores.


* **Backtesting Engine:** `vectorbt`. An incredibly fast, numpy-based vectorized backtester ideal for Walk-Forward Optimization (WFO).


* **User Interface:** `Streamlit`. A Python-native frontend framework for rapid prototyping and interactive dashboarding.



---

### 2. Database Schema & Data Layer

Your single source of truth will be `aql.duckdb`, stored locally. We will separate data into highly specific tables to prevent contamination between different quantitative models.

* 
**Table: portfolio_assets (The Universe):** A CRUD-managed table mapping tickers to their respective asset classes (e.g., `core_tech`, `indices`, `value_staples`). Your ingestion engines will query this table dynamically to know what to download.


* **Table: daily_prices (Technical Data):** Stores ~20 years of OHLCV data. **Crucial setup:** This table must store both `adj_close` (split/dividend-adjusted for stock backtests) and `close` (raw, unadjusted prices for accurate options strike matching).


* 
**Table: fundamentals (Fundamental Data):** Stores 5-10 years of quarterly metrics (EBIT, FCF, P/E, EPS growth) to run value assessments like the Warren Buffet criteria.


* 
**Table: macro_regimes (Context Data):** Stores daily market proxies (e.g., TIPS/IEF for inflation, XLE for energy, TNX for rates) to act as strategy circuit breakers.



---

### 3. Decoupled Ingestion Pipeline

Data ingestion must be completely separated from analysis to prevent API rate limits and execution bottlenecks.

* 
**Upsert Pattern:** The `ingest.py` script will query DuckDB for the `MAX(date)` of each ticker and only download the missing days forward.


* 
**Thread Safety:** While the ingestion script uses a write-lock with a timeout, all strategy and UI read-connections will be initialized with `read_only=True`. This allows you to run multiple backtests and dashboard queries simultaneously while data updates in the background.



---

### 4. Modular Strategy & Backtesting Engine

Instead of hardcoding rules, we will use an Object-Oriented Programming (OOP) approach.

* 
**Abstract Base Class (ABC):** All strategies inherit from a `BaseStrategy` class. This enforces structural rules across all models.


* 
**Built-in Guardrails:** The base class will automatically enforce lookahead bias protection (signals generated on Day $T$ close execute on Day $T+1$ open) and liquidity volume limits (capping trades at 1% of the daily traded volume).


* 
**Walk-Forward Optimization (WFO):** Using `vectorbt`, strategies will be tested in rolling in-sample/out-of-sample windows. The optimizer will search for the parameters that maximize the Sortino Ratio.


* 
**Macro Regime Filtering:** Before executing, strategies will read the `macro_regimes` data to determine if the environment is favorable (e.g., turning off trend-following if VIX > 30).



---

### 5. Fundamental & Derivatives Modules

* **Fundamental Screener:** A dedicated module will query the `fundamentals` table to rank the universe. It will programmatically apply checklist filters (e.g., Operating Profit Margin > 20%, 5-yr Earnings Growth > 10%, P/FCF < 40).


* **Options Volatility Engine:** This module isolates non-directional trades, such as Delta-Neutral Strangles. It queries the raw `close` data and screens for Implied Volatility (IV) vs. Realized Volatility (RV) risk premiums, targeting 45 DTE (Days to Expiration) and specific Delta strikes.



---

### 6. Interactive Visualization (UI)

To tie the laboratory together without building complex web stacks, we will use Streamlit.

* 
**Architecture:** A single `app.py` script serves as the dashboard. It connects directly to your local `aql.duckdb`.


* **Features:** You will build interactive tabs using `st.tabs`. One tab for the Fundamental Screener (displaying filtered Pandas DataFrames), one for Strategy Selection (using `st.selectbox` to pick a strategy and ticker), and one for Backtest Results (using Plotly Express to render the equity curves and drawdown charts interactively).



---

To ensure we build the foundation exactly as you envision, which ingestion pipeline would you like to tackle first: the daily market pricing (OHLCV) or the quarterly fundamentals (SEC/10-K data)?