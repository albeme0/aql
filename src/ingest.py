import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import duckdb
import yaml
import logging
from datetime import datetime, timedelta, time as dt_time
from zoneinfo import ZoneInfo
import yfinance as yf
from downloader import (
    get_raw_prices, get_corporate_actions, get_fundamental_data,
    get_macro_data, get_ticker_meta, validate_ticker
)
from market_schema import ensure_market_schema, log_run

OPTIONS_WHEEL_ASSETS = ("MSFT", "TSLA", "AMZN", "NFLX", "ANET", "ARM", "^VIX")
ET_TZ = ZoneInfo("America/New_York")


def _ingest_exclusive_end_date() -> str:
    """
    Returns the exclusive `end` date for `yf.download`:
      - Before 4:15 PM ET on weekdays: excludes today's partial intraday bar.
      - After 4:15 PM ET or on weekends: includes today's settled EOD bar.
    """
    now_et = datetime.now(ET_TZ)
    if now_et.weekday() >= 5 or now_et.time() >= dt_time(16, 15):
        return (now_et.date() + timedelta(days=1)).strftime("%Y-%m-%d")
    return now_et.date().strftime("%Y-%m-%d")


def _known_tickers(con):
    """Union active tickers across `portfolio_assets`, `portfolio`, and stored price tables."""
    tracked = set(OPTIONS_WHEEL_ASSETS)
    for query in (
        "SELECT DISTINCT ticker FROM portfolio_assets WHERE COALESCE(active, TRUE) = TRUE",
        "SELECT DISTINCT ticker FROM portfolio WHERE COALESCE(active, TRUE) = TRUE",
        "SELECT DISTINCT ticker FROM prices_raw",
        "SELECT DISTINCT ticker FROM daily_prices_legacy",
    ):
        try:
            for row in con.execute(query).fetchall():
                if row and row[0]:
                    tracked.add(str(row[0]).upper().strip())
        except Exception:
            continue
    return sorted(tracked)

def _insert_prices(con, ticker, df):
    """Insert a raw-price frame (indexed by date) for one ticker. Returns rows added."""
    frame = df.reset_index()
    frame['ticker'] = ticker
    frame = frame[['ticker', 'date', 'open', 'high', 'low', 'close', 'volume']]
    before = con.execute("SELECT COUNT(*) FROM prices_raw WHERE ticker = ?", [ticker]).fetchone()[0]
    con.execute(
        "INSERT OR IGNORE INTO prices_raw (ticker, date, open, high, low, close, volume) SELECT * FROM frame"
    )
    after = con.execute("SELECT COUNT(*) FROM prices_raw WHERE ticker = ?", [ticker]).fetchone()[0]
    return after - before

def _insert_actions(con, ticker, actions):
    if actions is None or actions.empty:
        return
    frame = actions.copy()
    frame['ticker'] = ticker
    frame = frame[['ticker', 'date', 'type', 'value']]
    con.execute("INSERT OR IGNORE INTO corporate_actions SELECT * FROM frame")

def sync_ticker_prices(con, ticker: str, start_date_str: str) -> int:
    """
    Sync raw daily prices and corporate actions for one ticker. Returns rows added.

    - First sync (no rows): full download from start_date_str.
    - New split detected in yfinance: yfinance re-bases ALL history on a split, so we atomically
      replace the ticker's prices and actions with a fresh full download.
    - Otherwise: append only new bars (today's partial bar is excluded) and any new dividends.
    """
    actions = get_corporate_actions(ticker)
    new_splits = set()
    if not actions.empty:
        known = {
            (r[0], round(r[1], 6)) for r in con.execute(
                "SELECT date, value FROM corporate_actions WHERE ticker = ? AND type = 'split'", [ticker]
            ).fetchall()
        }
        fetched = {
            (r.date, round(r.value, 6)) for r in actions[actions['type'] == 'split'].itertuples()
        }
        new_splits = fetched - known

    last_date = con.execute("SELECT MAX(date) FROM prices_raw WHERE ticker = ?", [ticker]).fetchone()[0]
    end_date = _ingest_exclusive_end_date()

    # A ticker with no stored rows is a first sync; stored history plus a *new* split needs a
    # full reload because yfinance re-bases all history on a split.
    needs_reload = last_date is None or bool(new_splits)

    if needs_reload:
        reason = "first sync" if last_date is None else f"new split(s) {sorted(str(d) for d, _ in new_splits)}"
        print(f"  🔄 Full price download for {ticker} ({reason}).")
        full = get_raw_prices(ticker, start_date_str, end_date)
        if full is None or full.empty:
            msg = f"No price data returned for {ticker}; existing data left untouched."
            print(f"  ⚠️ {msg}")
            logging.warning(msg)
            log_run(con, "ingest_prices", ticker, "no_data", 0, msg)
            return 0
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute("DELETE FROM prices_raw WHERE ticker = ?", [ticker])
            con.execute("DELETE FROM corporate_actions WHERE ticker = ?", [ticker])
            added = _insert_prices(con, ticker, full)
            _insert_actions(con, ticker, actions)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        print(f"  ✅ Ticker {ticker}: {added} price rows loaded, {len(actions)} corporate actions.")
        logging.info(f"Full reload for {ticker}: {reason}")
        log_run(con, "ingest_prices", ticker, "reload", added, reason)
        return added

    start_date = (last_date + timedelta(days=1)).strftime('%Y-%m-%d')
    added = 0
    if start_date < end_date:
        fresh = get_raw_prices(ticker, start_date, end_date)
        if fresh is not None and not fresh.empty:
            added = _insert_prices(con, ticker, fresh)
            print(f"  ✅ Ticker {ticker}: {added} new price rows.")
        else:
            print(f"  ✅ Ticker {ticker} daily prices are already up to date.")
    else:
        print(f"  ✅ Ticker {ticker} daily prices are already up to date.")
    _insert_actions(con, ticker, actions)
    log_run(con, "ingest_prices", ticker, "ok", added, "")
    return added

def sync_single_ticker(con, ticker: str, start_date_str: str = "2010-01-01") -> dict:
    """Sync a single ticker on the fly: prices, corporate actions, and metadata."""
    ticker = ticker.upper().strip()
    is_valid, validation_msg = validate_ticker(ticker)
    if not is_valid:
        logging.warning(f"Rejected invalid ticker '{ticker}': {validation_msg}")
        return {"ticker": ticker, "rows_added": 0, "meta": {}, "error": validation_msg, "valid": False}

    rows = sync_ticker_prices(con, ticker, start_date_str)
    meta = get_ticker_meta(ticker)
    
    current_unit_cost = None
    try:
        res = con.execute("SELECT close FROM daily_prices WHERE ticker = ? ORDER BY date DESC LIMIT 1", [ticker]).fetchone()
        if res:
            current_unit_cost = res[0]
    except Exception:
        pass

    if rows > 0 or meta.get("security_name"):
        con.execute("""
            INSERT INTO portfolio (
                ticker, security_name, sector, market_cap, dividend_yield,
                current_unit_cost, active, next_earnings_date, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, TRUE, ?, now())
            ON CONFLICT (ticker) DO UPDATE SET
                security_name = COALESCE(EXCLUDED.security_name, portfolio.security_name),
                sector = COALESCE(EXCLUDED.sector, portfolio.sector),
                market_cap = COALESCE(EXCLUDED.market_cap, portfolio.market_cap),
                dividend_yield = COALESCE(EXCLUDED.dividend_yield, portfolio.dividend_yield),
                current_unit_cost = COALESCE(EXCLUDED.current_unit_cost, portfolio.current_unit_cost),
                active = TRUE,
                next_earnings_date = COALESCE(EXCLUDED.next_earnings_date, portfolio.next_earnings_date),
                updated_at = now()
        """, (
            ticker,
            meta.get("security_name"),
            meta.get("sector"),
            meta.get("market_cap"),
            meta.get("dividend_yield"),
            current_unit_cost,
            meta.get("next_earnings_date")
        ))
        try:
            con.execute(
                """
                INSERT INTO portfolio_assets (ticker, asset_class, active, updated_at)
                VALUES (?, ?, TRUE, now())
                ON CONFLICT (ticker) DO UPDATE SET active = TRUE, updated_at = now()
                """,
                (ticker, "INDEX" if ticker.startswith("^") else "EQUITY"),
            )
        except Exception:
            pass
    return {"ticker": ticker, "rows_added": rows, "meta": meta}


def update_macro_regimes(con):
    """Fetches and updates the macro_regimes table in DuckDB."""
    try:
        result = con.execute("SELECT MAX(date) FROM macro_regimes").fetchone()[0]
    except Exception:
        result = None
        
    if result:
        if isinstance(result, str):
            start_date = result
        else:
            start_date = result.strftime('%Y-%m-%d')
    else:
        start_date = "2010-01-01"
        
    df = get_macro_data(start_date=start_date)
    if df is not None and not df.empty:
        con.execute("INSERT OR REPLACE INTO macro_regimes SELECT * FROM df")
        max_date = df['date'].max()
        max_date_str = max_date.strftime('%Y-%m-%d') if hasattr(max_date, 'strftime') else str(max_date)
        print(f"✅ Macro regimes updated up to {max_date_str}")

def run_upsert_pipeline(config_path="config.yaml"):
    os.makedirs('logs', exist_ok=True)
    logging.basicConfig(filename='logs/execution.log', level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
    db_path = config["database"]["path"]
    
    # Load tickers from portfolio config
    portfolio_items = config.get("portfolio", [])
    tickers = [item["ticker"] for item in portfolio_items]
    
    con = duckdb.connect(db_path, config={'access_mode': 'READ_WRITE'})
    
    # Create/migrate tables and views first so the ticker fallback below can see legacy data.
    ensure_market_schema(con)

    # Fallback to existing tickers in the database if the config portfolio is empty,
    # and always guarantee OPTIONS_WHEEL_ASSETS remain tracked.
    if not tickers:
        tickers = _known_tickers(con)
    else:
        tickers = sorted(set(tickers) | set(_known_tickers(con)))

    # Filter out any corrupt or invalid tickers
    tickers = [t for t in tickers if validate_ticker(t)[0]]

    print(f"🔄 Syncing dual-price vectors to {db_path}...")
    for t in tickers:
        # Sync raw prices + corporate actions (full reload on new splits)
        try:
            sync_ticker_prices(con, t, config["downloader_start_date"])
        except Exception as e:
            logging.error(f"Error syncing prices for {t}: {e}")
            print(f"  ❌ Error syncing prices for {t}: {e}")
            log_run(con, "ingest_prices", t, "error", 0, str(e))

        # Sync fundamentals (skip market indices like ^VIX)
        if not t.startswith("^"):
            print(f"  🔄 Syncing fundamentals for {t}...")
            try:
                df_fund = get_fundamental_data(t)
                if df_fund is not None and not df_fund.empty:
                    con.execute("INSERT OR IGNORE INTO fundamentals SELECT * FROM df_fund")
                    print(f"  ✅ Ticker {t} fundamentals synchronized.")
                else:
                    print(f"  ⚠️ No fundamentals found for {t}.")
            except Exception as e:
                logging.error(f"Error syncing fundamentals for {t}: {e}")
                print(f"  ❌ Error syncing fundamentals for {t}: {e}")

    print(f"📊 Syncing portfolio metadata table in {db_path}...")
    initial_capital = config.get("backtest", {}).get("initial_capital", 10000)

    for t in tickers:
        meta = get_ticker_meta(t)

        # Get latest close price from daily_prices table
        current_unit_cost = None
        try:
            res = con.execute("SELECT close FROM daily_prices WHERE ticker = ? ORDER BY date DESC LIMIT 1", [t]).fetchone()
            if res:
                current_unit_cost = res[0]
        except Exception:
            pass
            
        con.execute("""
            INSERT INTO portfolio (
                ticker, security_name, sector, market_cap, dividend_yield,
                current_unit_cost, active, next_earnings_date, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, TRUE, ?, now())
            ON CONFLICT (ticker) DO UPDATE SET
                security_name = COALESCE(EXCLUDED.security_name, portfolio.security_name),
                sector = COALESCE(EXCLUDED.sector, portfolio.sector),
                market_cap = COALESCE(EXCLUDED.market_cap, portfolio.market_cap),
                dividend_yield = COALESCE(EXCLUDED.dividend_yield, portfolio.dividend_yield),
                current_unit_cost = COALESCE(EXCLUDED.current_unit_cost, portfolio.current_unit_cost),
                active = TRUE,
                next_earnings_date = COALESCE(EXCLUDED.next_earnings_date, portfolio.next_earnings_date),
                updated_at = now()
        """, (
            t,
            meta.get("security_name"),
            meta.get("sector"),
            meta.get("market_cap"),
            meta.get("dividend_yield"),
            current_unit_cost,
            meta.get("next_earnings_date")
        ))
        print(f"  ✅ Metadata updated for ticker {t} (Next Earnings: {meta.get('next_earnings_date')}).")

        
    # Delta 2: Sync macro regimes
    print("🔄 Syncing macro regimes...")
    try:
        update_macro_regimes(con)
    except Exception as e:
        logging.error(f"Error syncing macro regimes: {e}")
        print(f"  ❌ Error syncing macro regimes: {e}")
        
    con.close()
    print("🚀 Ingestion Sync Loop Finished.")

if __name__ == "__main__":
    run_upsert_pipeline()
