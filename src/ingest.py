import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import duckdb
import yaml
import logging
from datetime import datetime, timedelta
import yfinance as yf
from downloader import get_clean_financial_data, get_fundamental_data, get_macro_data

def fill_missing_historical_prices(con, ticker: str, target_start_date_str: str):
    """
    Checks if the ticker has daily prices starting from target_start_date_str.
    If the earliest date in the database is later than target_start_date_str,
    downloads and inserts the missing historical prices.
    """
    try:
        target_start_date = datetime.strptime(target_start_date_str, '%Y-%m-%d').date()
    except Exception as e:
        logging.error(f"Invalid target_start_date format: {target_start_date_str}. Error: {e}")
        return

    try:
        # Check the minimum date in database for this ticker
        min_date_res = con.execute(
            "SELECT MIN(date) FROM daily_prices WHERE ticker = ?", (ticker,)
        ).fetchone()[0]
    except Exception as e:
        logging.error(f"Error querying MIN(date) for ticker {ticker}: {e}")
        return

    if min_date_res is not None and min_date_res > target_start_date:
        # Calculate the end date for historical fetch (up to the day before min_date_res)
        # Note: yfinance end date is exclusive, so fetching up to min_date_res will cover the days before it
        historical_end_date_str = min_date_res.strftime('%Y-%m-%d')
        print(f"  🔍 Detected missing historical prices for {ticker} between {target_start_date_str} and {historical_end_date_str}.")
        logging.info(f"Filling missing historical prices for {ticker} from {target_start_date_str} to {historical_end_date_str}")
        
        raw_df = get_clean_financial_data(ticker, target_start_date_str, historical_end_date_str)
        if raw_df is not None and not raw_df.empty:
            df_clean = raw_df.reset_index()
            df_clean.columns = ['date', 'open', 'high', 'low', 'close', 'adj_close', 'volume']
            df_clean['ticker'] = ticker
            df_clean = df_clean[['ticker', 'date', 'open', 'high', 'low', 'close', 'adj_close', 'volume']]
            try:
                con.execute("INSERT OR IGNORE INTO daily_prices SELECT * FROM df_clean")
                print(f"  ✅ Filled missing historical prices for {ticker}.")
                logging.info(f"Successfully filled missing historical prices for {ticker}.")
            except Exception as e:
                logging.error(f"Error inserting historical prices for {ticker}: {e}")
            print(f"  ⚠️ No historical data found for {ticker} in the missing range.")
            logging.warning(f"No historical data found for {ticker} from {target_start_date_str} to {historical_end_date_str}")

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
    
    # Fallback to existing tickers in database if config portfolio is empty
    if not tickers:
        try:
            db_tickers = [row[0] for row in con.execute("SELECT DISTINCT ticker FROM daily_prices").fetchall()]
            if db_tickers:
                tickers = db_tickers
            else:
                tickers = ["AMZN", "TSLA", "MSFT", "NVDA", "META", "AAPL", "ARM", "GOOGL", "NFLX" ]
        except Exception:
            tickers = ["AMZN", "TSLA", "NVDA", "META", "AAPL", "ARM", "MSFT", "GOOGL", "NFLX" ]
    
    # Schema validation check for legacy tables missing adj_close column
    try:
        columns_info = con.execute("PRAGMA table_info('daily_prices')").fetchall()
        if columns_info:
            column_names = [col[1] for col in columns_info]
            if 'adj_close' not in column_names:
                print("⚠️ Outdated database schema detected (missing 'adj_close'). Dropping daily_prices table...")
                con.execute("DROP TABLE daily_prices")
    except Exception as e:
        logging.warning(f"Error checking table schema: {e}")

    # Ensure daily_prices table exists with both close and adj_close (Constraint 2)
    con.execute("""
        CREATE TABLE IF NOT EXISTS daily_prices (
            ticker VARCHAR, date DATE, open DOUBLE, high DOUBLE, 
            low DOUBLE, close DOUBLE, adj_close DOUBLE, volume BIGINT,
            PRIMARY KEY (ticker, date)
        );
    """)
    
    # Ensure portfolio table exists (to replace baskets with a table representation)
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
            notes VARCHAR
        );
    """)
    
    # Delta 1: Fundamental Data Schema
    con.execute("""
        CREATE TABLE IF NOT EXISTS fundamentals (
            ticker VARCHAR,
            date DATE,
            operating_margin DOUBLE,
            eps_growth_5yr DOUBLE,
            pe_ratio DOUBLE,
            p_fcf DOUBLE,
            div_yield DOUBLE,
            div_to_fcf DOUBLE,
            current_ratio DOUBLE,
            PRIMARY KEY (ticker, date)
        );
    """)
    
    # Delta 2: Macro Regime Schema
    con.execute("""
        CREATE TABLE IF NOT EXISTS macro_regimes (
            date DATE PRIMARY KEY,
            vix_close DOUBLE,
            tnx_yield DOUBLE,
            tips_ief_ratio DOUBLE,
            xle_close DOUBLE,
            spy_close DOUBLE
        )
    """)
    print("✅ Macro Regimes table verified.")
    
    print(f"🔄 Syncing dual-price vectors to {db_path}...")
    for t in tickers:
        # Check and fill missing historical data first
        fill_missing_historical_prices(con, t, config["downloader_start_date"])
        
        last_date_res = con.execute(f"SELECT MAX(date) FROM daily_prices WHERE ticker = '{t}'").fetchone()[0]
        start_date = (last_date_res + timedelta(days=1)).strftime('%Y-%m-%d') if last_date_res else config["downloader_start_date"]
        end_date = datetime.now().strftime('%Y-%m-%d')
        
        if start_date < end_date:
            raw_df = get_clean_financial_data(t, start_date, end_date)
            if raw_df is not None and not raw_df.empty:
                df_clean = raw_df.reset_index()
                df_clean.columns = ['date', 'open', 'high', 'low', 'close', 'adj_close', 'volume']
                df_clean['ticker'] = t
                df_clean = df_clean[['ticker', 'date', 'open', 'high', 'low', 'close', 'adj_close', 'volume']]
                con.execute("INSERT OR IGNORE INTO daily_prices SELECT * FROM df_clean")
                print(f"  ✅ Ticker {t} daily prices synchronized up to current dates.")
        else:
            print(f"  ✅ Ticker {t} daily prices are already up to date.")
            
        # Delta 1: Sync fundamentals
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
    initial_capital = config["backtest"]["initial_capital"]
    
    for item in portfolio_items:
        t = item["ticker"]
        # Fetch metadata using yfinance
        ticker_obj = yf.Ticker(t)
        
        market_cap = None
        try:
            market_cap = ticker_obj.fast_info.get("marketCap", None)
        except Exception:
            pass
        if market_cap is None:
            try:
                market_cap = ticker_obj.info.get("marketCap", None)
            except Exception:
                pass
                
        dividend_yield = None
        try:
            dividend_yield = ticker_obj.info.get("dividendYield", None)
        except Exception:
            pass
        if dividend_yield is None:
            dividend_yield = 0.0
            
        # Get latest close price from daily_prices table
        current_unit_cost = None
        try:
            res = con.execute(f"SELECT close FROM daily_prices WHERE ticker = '{t}' ORDER BY date DESC LIMIT 1").fetchone()
            if res:
                current_unit_cost = res[0]
        except Exception:
            pass
        if current_unit_cost is None:
            try:
                current_unit_cost = ticker_obj.fast_info.get("lastPrice", None)
            except Exception:
                pass
                
        avg_unit_cost = float(item.get("avg_unit_cost", 0.0))
        portfolio_pct = float(item.get("portfolio_pct", 0.0))
        traded = bool(item.get("traded", False))
        
        current_market_value = 0.0
        if traded and avg_unit_cost > 0 and current_unit_cost is not None:
            shares = (initial_capital * portfolio_pct) / avg_unit_cost
            current_market_value = shares * current_unit_cost
            
        con.execute("""
            INSERT INTO portfolio (
                ticker, security_name, sector, market_cap, dividend_yield,
                portfolio_pct, target_strike_price, avg_unit_cost, current_unit_cost,
                current_market_value, traded, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (ticker) DO UPDATE SET
                security_name = EXCLUDED.security_name,
                sector = EXCLUDED.sector,
                market_cap = EXCLUDED.market_cap,
                dividend_yield = EXCLUDED.dividend_yield,
                portfolio_pct = EXCLUDED.portfolio_pct,
                target_strike_price = EXCLUDED.target_strike_price,
                avg_unit_cost = EXCLUDED.avg_unit_cost,
                current_unit_cost = EXCLUDED.current_unit_cost,
                current_market_value = EXCLUDED.current_market_value,
                traded = EXCLUDED.traded,
                notes = EXCLUDED.notes
        """, (
            t,
            item.get("security_name"),
            item.get("sector"),
            market_cap,
            dividend_yield,
            portfolio_pct,
            item.get("target_strike_price"),
            avg_unit_cost,
            current_unit_cost,
            current_market_value,
            traded,
            item.get("notes")
        ))
        print(f"  ✅ Metadata updated for ticker {t}.")
        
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
