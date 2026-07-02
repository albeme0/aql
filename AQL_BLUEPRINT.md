# Alb Quant Lab (AQL) - Architectural Blueprint & Roadmap

## 1. Core Objective
Design a robust, reliable, and modular data architecture to evolve the AQL. The system must synthesize high-speed local processing (M1 Max, DuckDB, Polars) with enterprise-grade pipeline design.

## 2. The 7-Point Target Architecture
1. **Dynamic Asset Universe:** Maintain lists of stocks, indices, and ETFs to be analyzed.
2. **Technical Data (10-20 yrs):** Historical prices and technical indicators for backtesting (Bollinger Bands, RSI, etc.).
3. **Fundamental Data (5-10 yrs):** Historical quarterly financial data (EBIT, FCF, P/E) for company analysis and ranking (e.g., Warren Buffet criteria).
4. **Strategy Formulation:** A modular library of investment strategies to be formulated, tested, and ranked.
5. **Extensive Backtesting:** Run Walk-Forward Optimization (WFO) to recursively find optimal setups and times to invest.
6. **Derivatives:** Run similar trading strategies on options (Delta-Neutral Strangles based on Implied Volatility).
7. **Interactive UI:** A Streamlit dashboard to visualize the process, screeners, and equity curves.

## 3. The Implementation Roadmap (The 5 Deltas)
The current repository has a strong Polars/DuckDB foundation, but lacks the following modules. Implement these one by one:

* **Delta 1: Fundamental Data Ingestion & Screening**
  * Need: Ingestion pipeline for SEC/10-K data (5-10 years quarterly).
  * Task: Create the `fundamentals` DuckDB table. Build a fundamental screener module applying checklist filters (e.g., Operating Profit Margin > 20%, 5-yr Earnings Growth > 10%, P/FCF < 40).
* **Delta 2: Macro Regime Integration**
  * Need: A circuit-breaker system based on macro proxies.
  * Task: Create a `macro_regimes` DuckDB schema (tracking TIPS/IEF, XLE, TNX). Update `BaseStrategy` to include a master filter to halt/alter trading based on these regimes.
* **Delta 3: Walk-Forward Optimization (WFO) Engine**
  * Need: High-speed optimization for strategies.
  * Task: Integrate the `vectorbt` optimization engine. Build an adapter class so it reads directly from `aql.duckdb` and interfaces cleanly with `BaseStrategy`.
* **Delta 4: Interactive Visualization (UI)**
  * Need: A frontend to tie the lab together.
  * Task: Build `app.py` using Streamlit. Connect it to DuckDB to render interactive tabs for the Fundamental Screener, Strategy Selection, and Plotly-based Backtest Results.
* **Delta 5: Options Data Pipeline**
  * Need: Derivatives pricing to feed `src/strategies/options_vol.py`.
  * Task: Add a dedicated options data fetcher to `src/ingest.py` to pull options chain data (Greeks, Implied Volatility, Expirations) alongside the raw `close` data.