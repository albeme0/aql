# Delta #6: 6,000-Share Covered Option & High-Basis Wheel Engine (`src/strategies/options_wheel/`)

## Architectural Context for Antigravity (`agy`)

Review `AQL_BLUEPRINT.md` and the current `aql` repository (`aql.duckdb`, `src/downloader.py`, `src/ingest.py`, `src/base_strategy.py`, `src/strategies/options_vol.py`, and `app.py`).

We are integrating our **6,000-Share Zero-Assignment Covered Option & High-Basis Wheel Engine** into `aql`. All tested Python modules are provided in `src/strategies/options_wheel/` alongside the 20-check offline verification suite in `tests/test_strategy_invariants.py`.

### Critical Database & Price-Vector Boundaries (`aql.duckdb` + `options_brier_ledger.db`)

1. **Dual-Database Isolation (DuckDB Columnar Cache vs. SQLite WAL Transactional Ledger):**
   - **`aql.duckdb` (Read-Only Analytical Time-Series Brain):** Continue using `aql.duckdb` (`read_only=True` via zero-copy Polars `.pl()`) for 20-year historical OHLCV (`daily_prices`), `portfolio_assets`, and `macro_regimes` (`^VIX`, `TNX`).
   - **`data/options_brier_ledger.db` (Isolated SQLite WAL Transactional Ledger):** Keep the 6 transactional tables (`ticker_rules`, `positions`, `brier_ledger`, `escrow_ledger`, `portfolio_meta`, `alert_dispatch_log`) in their own lightweight SQLite `WAL` file (`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`). **Never** merge IRS Form 8949 cost-basis floors, `$50,000` Buyback Escrow entries, or live open option lots into `aql.duckdb`, because `ingest.py` opens `aql.duckdb` in single-writer `READ_WRITE` mode while Streamlit, the 24/7 Discord bot, and twice-daily Cron jobs need concurrent read/write transactional access and nightly `<5 MB` `.backup` snapshots.
2. **Respect AQL's Dual-Price Vector Rule (`close` vs. `adj_close` in `daily_prices`):**
   - Whenever wiring `MarketAnalytics` or `portfolio_manager.py` to query `aql.duckdb`:
     - Query **raw unadjusted `close`** when matching real-world option chain strikes, live spot vs. strike moneyness, and IRS § 1092 (`Strike >= Spot`) checks.
     - Query **`adj_close`** (or split-adjusted OHLC ratios) when computing 10-day/30-day Yang-Zhang Realized Volatility, 50-DMA extensions, 14-day Wilder RSI, and 5-year `vectorbt` parameter sweeps so historical stock splits (AMZN 20:1, TSLA 3:1, NFLX 10:1) never create phantom volatility spikes.

---

## Step-by-Step Implementation Tasks for Antigravity

### Task 1: Workspace Dependencies & Git-Ignore Guard (`pyproject.toml` & `.gitignore`)
1. Ensure `pyproject.toml` includes all required native `osx-arm64` dependencies via `uv`:
   ```bash
   uv add duckdb polars numpy pandas scipy vectorbt plotly streamlit yfinance discord.py google-genai
   uv add --dev pytest
   ```
2. Add `data/*.db`, `data/*.db-wal`, `data/*.db-shm`, and `options_brier_ledger.db*` to `.gitignore` so live tax-lot and Escrow ledgers are never committed to GitHub.
3. Run the offline invariant gate immediately before changing any imports:
   ```bash
   uv run pytest -v tests/test_strategy_invariants.py
   ```
   *(All 20 checks covering IRS § 1092 QCC `>30 DTE` & `Strike >= Spot`, 2026 Federal 23.8% + WA 7.0% `>$290k` progressive LTCG math, High-Basis Wheel `$0`-Escrow fork, 3-zone underwater cost-basis floor clamping, Form 8949 `put_strike - put_credit` persistence, rolling 20-trade Brier auto-tightening, and Naked Call Safety Guards must pass).*

---

### Task 2: Sync `portfolio_assets` & DuckDB Price Cache Adapter (`src/ingest.py` & `portfolio_regime_monitor.py`)
1. Ensure `MSFT`, `TSLA`, `AMZN`, `NFLX`, `ANET`, `ARM`, and `^VIX` are registered in `aql.duckdb`'s `portfolio_assets` table so `src/ingest.py` keeps their `daily_prices` (`open`, `high`, `low`, `close`, `adj_close`, `volume`) updated incrementally.
2. Add an optional DuckDB/Polars fast-path inside `MarketAnalytics.fetch_ticker_snapshot()` (and `_fetch_single_ticker_5yr_panel()` in `portfolio_manager.py`):
   - First attempt a `duckdb.connect("aql.duckdb", read_only=True)` Polars query on `daily_prices` when the latest bar date equals the current NYSE session, falling back seamlessly to `yfinance` intraday OHLC when intraday bars are newer or when running standalone.
   - Keep live option-chain pulls (`.options` and `.option_chain(exp)`) isolated inside `MarketAnalytics._fetch_atm_iv()`, `fetch_roll_surface_headless()`, and `pick_live_entry_call()`.
3. Re-run `uv run pytest -v tests/test_strategy_invariants.py` to confirm zero regressions.

---

### Task 3: Initialize the SQLite WAL Ledger & Run 5-Year Tier Calibration
1. Create `data/` if missing and set `OPTIONS_DB_PATH=data/options_brier_ledger.db` in `.env.example`.
2. Initialize the schema and seed the 6,000-share Low-Basis Core (`MSFT`, `TSLA`, `AMZN`, `NFLX`) + High-Basis Wheel (`ANET`, `ARM`) holdings:
   ```bash
   OPTIONS_DB_PATH=data/options_brier_ledger.db uv run src/strategies/options_wheel/portfolio_regime_monitor.py init
   OPTIONS_DB_PATH=data/options_brier_ledger.db uv run src/strategies/options_wheel/portfolio_manager.py init-book
   ```
3. Run the 5-year empirical tier & plateau calibrator to populate `tranche_slots_json` (`[5, 5, 2]`, `[5, 5]`, `[4, 4]`, `[3, 3]`), Hybrid `35/49/35/42` DTEs, and the dynamic 3.0% Core Escrow watermark:
   ```bash
   OPTIONS_DB_PATH=data/options_brier_ledger.db uv run src/strategies/options_wheel/portfolio_manager.py calibrate-tiers --years 5
   ```

---

### Task 4: Mount the 3 Options Tabs Into AQL's Main Streamlit Dashboard (`app.py`)
1. In AQL's root `app.py` (Delta #4), import and mount the three interactive options views alongside the Fundamental Screener and WFO tabs (or expose `src/strategies/options_wheel/app.py` as a multi-page Streamlit view):
   - `render_brier_calibration_tab(db_path)` — Live 4-Ticker VRP Radial Gauges, 10d/30d Yang-Zhang RV vs. 35d/49d ATM IV Term-Structure Bar (with Ghost-Earnings RV detector), Murphy Brier Reliability Curve, and Buyback Escrow Drawdown.
   - `render_tax_roll_evaluator_tab(db_path)` — Hollow-to-Filled Diamond Roll Trajectory, 30.8% Fed + WA LTCG Equivalence Bar, and High-Basis Wheel `0.25 Δ` Cash-Secured Put Re-Entry Solver.
   - `render_parameter_surface_tab(db_path)` — Interactive 2D `(Entry Delta × Min VRP)` 3×3 Plateau Heatmap.

---

### Task 5: Mac mini M4 Scheduling, Discord Agent & Nightly Backup Scripts (`scripts/`)
1. Add a helper shell script `scripts/backup_options_ledger.sh` performing an atomic online SQLite backup:
   ```bash
   sqlite3 "${OPTIONS_DB_PATH:-data/options_brier_ledger.db}" ".backup 'data/backups/options_brier_$(date +%Y%m%d).db'"
   ```
2. Verify dry-run execution of the twice-daily (`10:30 AM ET` & `3:00 PM ET`) intraday advisor:
   ```bash
   OPTIONS_DB_PATH=data/options_brier_ledger.db uv run src/strategies/options_wheel/daily_intraday_advisor.py --session manual --force --always-notify
   ```
3. Document the `CRON_TZ=America/New_York` schedule (`30 10 * * 1-5`, `00 15 * * 1-5`, `00 12 24 12 *`, and `30 11 * * 6`), Tailscale Streamlit binding (`--server.address <TAILSCALE_IP> --server.port 8501`), and `options_agent_bot.py` environment variables (`OPTIONS_WEBHOOK_URL`, `DISCORD_BOT_TOKEN`, `GEMINI_API_KEY`) in `README.md`.

---

## Prompt to Kick Off Execution in Antigravity

```text
Read @delta_options_wheel.md and inspect the files unpacked under src/strategies/options_wheel/ and tests/test_strategy_invariants.py. Execute Task 1 through Task 4 sequentially, running `uv run pytest -v tests/test_strategy_invariants.py` after each task to guarantee all 20 tax, IRS §1092 QCC, Wheel $0-Escrow, and cost-basis floor invariants stay green.
```
