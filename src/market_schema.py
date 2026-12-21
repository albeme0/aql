"""
Market-data schema for aql.duckdb (written only by ingestion jobs).

Layering (see data_layer_plan.md):
    prices_raw          table  dividend-UNadjusted OHLCV as downloaded (split-adjusted by yfinance)
    corporate_actions   table  dividends and splits, drives adjustment + split reloads
    prices_adj          view   adds adj_factor and adjusted OHLC derived from the two tables above
    daily_prices        view   backward-compatible shape: close = real close, adj_close = adjusted
    ingestion_log       table  one row per job step, for observability
"""
import logging


def _object_type(con, name):
    row = con.execute(
        "SELECT table_type FROM information_schema.tables WHERE table_name = ?", [name]
    ).fetchone()
    return row[0] if row else None


def ensure_market_schema(con):
    """Create tables and views; migrate a legacy `daily_prices` table out of the way."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS prices_raw (
            ticker VARCHAR NOT NULL,
            date DATE NOT NULL,
            open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
            volume BIGINT,
            ingested_at TIMESTAMP DEFAULT current_timestamp,
            PRIMARY KEY (ticker, date)
        );
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS corporate_actions (
            ticker VARCHAR NOT NULL,
            date DATE NOT NULL,
            type VARCHAR NOT NULL,      -- 'dividend' | 'split'
            value DOUBLE NOT NULL,      -- cash per share | split ratio (e.g. 4.0 for 4:1)
            PRIMARY KEY (ticker, date, type)
        );
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS ingestion_log (
            ts TIMESTAMP DEFAULT current_timestamp,
            job VARCHAR,
            ticker VARCHAR,
            status VARCHAR,
            rows_written BIGINT,
            message VARCHAR
        );
    """)

    # Portfolio table with active flag, options flag, and earnings date
    con.execute("""
        CREATE TABLE IF NOT EXISTS portfolio (
            ticker VARCHAR PRIMARY KEY,
            security_name VARCHAR,
            sector VARCHAR,
            market_cap DOUBLE,
            dividend_yield DOUBLE,
            portfolio_pct DOUBLE,
            target_strike_price DOUBLE,
            avg_unit_cost DOUBLE,
            current_unit_cost DOUBLE,
            current_market_value DOUBLE,
            traded BOOLEAN,
            notes VARCHAR,
            active BOOLEAN DEFAULT TRUE,
            options_enabled BOOLEAN DEFAULT FALSE,
            next_earnings_date DATE,
            updated_at TIMESTAMP DEFAULT current_timestamp
        );
    """)
    # Add columns if portfolio was already created with older schema
    con.execute("ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS active BOOLEAN DEFAULT TRUE;")
    con.execute("ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS options_enabled BOOLEAN DEFAULT FALSE;")
    con.execute("ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS next_earnings_date DATE;")
    con.execute("ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT current_timestamp;")

    # Canonical asset registry (`portfolio_assets`) keeping Core, Wheel, and ^VIX tracked for incremental ingestion
    con.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_assets (
            ticker VARCHAR PRIMARY KEY,
            asset_class VARCHAR DEFAULT 'EQUITY',
            sleeve_policy VARCHAR DEFAULT 'CORE',
            active BOOLEAN DEFAULT TRUE,
            options_enabled BOOLEAN DEFAULT FALSE,
            updated_at TIMESTAMP DEFAULT current_timestamp
        );
    """)
    options_wheel_seeds = [
        ("MSFT", "EQUITY", "LOW_BASIS_CORE", True, True),
        ("TSLA", "EQUITY", "LOW_BASIS_CORE", True, True),
        ("AMZN", "EQUITY", "LOW_BASIS_CORE", True, True),
        ("NFLX", "EQUITY", "LOW_BASIS_CORE", True, True),
        ("ANET", "EQUITY", "HIGH_BASIS_WHEEL", True, True),
        ("ARM",  "EQUITY", "HIGH_BASIS_WHEEL", True, True),
        ("^VIX", "INDEX",  "VOL_BENCHMARK", True, False),
    ]
    for sym, a_cls, policy, is_act, opt_en in options_wheel_seeds:
        con.execute(
            """
            INSERT INTO portfolio_assets (ticker, asset_class, sleeve_policy, active, options_enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, now())
            ON CONFLICT (ticker) DO UPDATE SET
                asset_class = EXCLUDED.asset_class,
                sleeve_policy = EXCLUDED.sleeve_policy,
                active = TRUE,
                options_enabled = EXCLUDED.options_enabled,
                updated_at = now()
            """,
            [sym, a_cls, policy, is_act, opt_en],
        )
        con.execute(
            """
            INSERT INTO portfolio (ticker, security_name, active, options_enabled, updated_at)
            VALUES (?, ?, TRUE, ?, now())
            ON CONFLICT (ticker) DO UPDATE SET
                active = TRUE,
                options_enabled = EXCLUDED.options_enabled OR COALESCE(portfolio.options_enabled, FALSE),
                updated_at = now()
            """,
            [sym, sym, opt_en],
        )

    # The legacy table stored prices already adjusted at download time (close == adj_close),
    # so it cannot be converted in place. Keep it for reference and rebuild from yfinance.
    if _object_type(con, "daily_prices") == "BASE TABLE":
        if _object_type(con, "daily_prices_legacy"):
            raise RuntimeError(
                "Both daily_prices (table) and daily_prices_legacy exist; resolve manually."
            )
        con.execute("ALTER TABLE daily_prices RENAME TO daily_prices_legacy")
        print("⚙️ Migrated legacy daily_prices -> daily_prices_legacy. Prices will be re-downloaded.")
        logging.info("Renamed legacy daily_prices table to daily_prices_legacy")

    # adj_factor(t) = product over dividends with ex_date > t of (1 - div / close_before_ex_date).
    # This reproduces Yahoo's Adj Close (validated to <0.0001% on AAPL/NVDA).
    con.execute("""
        CREATE OR REPLACE VIEW prices_adj AS
        WITH div_factor AS (
            SELECT a.ticker, a.date AS ex_date,
                   SUM(LN(1 - a.value / p.close)) AS ln_f
            FROM corporate_actions a
            ASOF JOIN prices_raw p
              ON a.ticker = p.ticker AND a.date > p.date
            WHERE a.type = 'dividend' AND p.close > 0
            GROUP BY a.ticker, a.date
        ),
        with_ln AS (
            SELECT r.*, COALESCE(d.ln_f, 0.0) AS ln_f
            FROM prices_raw r
            LEFT JOIN div_factor d ON d.ticker = r.ticker AND d.ex_date = r.date
        )
        SELECT
            ticker, date, open, high, low, close, volume,
            adj_factor,
            open  * adj_factor AS adj_open,
            high  * adj_factor AS adj_high,
            low   * adj_factor AS adj_low,
            close * adj_factor AS adj_close
        FROM (
            SELECT *,
                   EXP(COALESCE(SUM(ln_f) OVER (
                       PARTITION BY ticker ORDER BY date
                       ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING), 0.0)) AS adj_factor
            FROM with_ln
        )
    """)
    con.execute("""
        CREATE OR REPLACE VIEW daily_prices AS
        SELECT ticker, date, open, high, low, close, adj_close, volume
        FROM prices_adj
    """)

    # Fast indicator view: computes moving averages and Bollinger Bands over full history
    # so queries filtered to 3mo/6mo have zero NaN lead-in for SMA50/100/200.
    con.execute("""
        CREATE OR REPLACE VIEW v_indicators AS
        WITH base AS (
            SELECT
                ticker, date, open, high, low, close, volume,
                adj_factor, adj_open, adj_high, adj_low, adj_close,
                AVG(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) AS sma_7,
                AVG(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sma_20,
                AVG(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 49 PRECEDING AND CURRENT ROW) AS sma_50,
                AVG(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 99 PRECEDING AND CURRENT ROW) AS sma_100,
                AVG(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 199 PRECEDING AND CURRENT ROW) AS sma_200,
                STDDEV_SAMP(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS std_20,
                STDDEV_SAMP(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 49 PRECEDING AND CURRENT ROW) AS std_50,
                STDDEV_SAMP(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 99 PRECEDING AND CURRENT ROW) AS std_100,
                STDDEV_SAMP(adj_close) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 199 PRECEDING AND CURRENT ROW) AS std_200,
                AVG(volume) OVER (PARTITION BY ticker ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS vol_sma_20
            FROM prices_adj
        )
        SELECT
            ticker, date, open, high, low, close, volume,
            adj_factor, adj_open, adj_high, adj_low, adj_close,
            sma_7, sma_20, sma_50, sma_100, sma_200,
            sma_20 AS bb_mid_20,
            sma_20 + 2.0 * std_20 AS bb_upper_20_2,
            sma_20 - 2.0 * std_20 AS bb_lower_20_2,
            sma_20 + 3.0 * std_20 AS bb_upper_20_3,
            sma_20 - 3.0 * std_20 AS bb_lower_20_3,
            sma_50 AS bb_mid_50,
            sma_50 + 2.0 * std_50 AS bb_upper_50_2,
            sma_50 - 2.0 * std_50 AS bb_lower_50_2,
            sma_100 AS bb_mid_100,
            sma_100 + 2.0 * std_100 AS bb_upper_100_2,
            sma_100 - 2.0 * std_100 AS bb_lower_100_2,
            sma_200 AS bb_mid_200,
            sma_200 + 2.0 * std_200 AS bb_upper_200_2,
            sma_200 - 2.0 * std_200 AS bb_lower_200_2,
            vol_sma_20
        FROM base
    """)


def log_run(con, job, ticker, status, rows_written=0, message=""):
    """Append one row to ingestion_log. Never raises: logging must not break ingestion."""
    try:
        con.execute(
            "INSERT INTO ingestion_log (job, ticker, status, rows_written, message) VALUES (?, ?, ?, ?, ?)",
            [job, ticker, status, int(rows_written), message],
        )
    except Exception as e:  # pragma: no cover
        logging.warning(f"ingestion_log write failed: {e}")

