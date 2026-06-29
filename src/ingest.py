import duckdb
import yaml
import logging
from datetime import datetime, timedelta
from downloader import get_clean_financial_data

logging.basicConfig(
    filename='logs/execution.log', level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

def run_upsert_pipeline(config_path="config.yaml"):
    """Runs the incremental database upsert pipeline for configured stock ticker baskets.

    Loads the database and basket configs from the YAML file, opens a DuckDB
    connection, ensures the `daily_prices` table is created, and fetches/appends
    new data since the last downloaded date for each ticker.

    Args:
        config_path: The filesystem path to the YAML configuration file.
    """
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    db_path = config["database"]["path"]
    tickers = config["baskets"]["core_tech"] + config["baskets"]["value_staples"]
    downloader_start_date = str(config["downloader_start_date"])

    
    con = duckdb.connect(db_path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS daily_prices (
            ticker VARCHAR, date DATE, open DOUBLE, high DOUBLE, 
            low DOUBLE, close DOUBLE, volume BIGINT,
            PRIMARY KEY (ticker, date)
        );
    """)
    
    print(f"🔄 Syncing tickers to {db_path}...")
    for t in tickers:
        # Check database for latest date (Incremental Upsert Framework)
        last_date_res = con.execute(f"SELECT MAX(date) FROM daily_prices WHERE ticker = '{t}'").fetchone()[0]
        
        if last_date_res:
            start_date = (last_date_res + timedelta(days=1)).strftime('%Y-%m-%d')
        else:
            start_date = downloader_start_date
            
        end_date = datetime.now().strftime('%Y-%m-%d')
        
        if start_date >= end_date:
            logging.info(f"Ticker {t} is already perfectly updated.")
            continue
            
        raw_df = get_clean_financial_data(t, start_date, end_date)
        if raw_df is not None and not raw_df.empty:
            df_clean = raw_df.reset_index()
            # The 'close' column here is now strictly verified as the Adjusted Close data
            df_clean.columns = ['date', 'open', 'high', 'low', 'close', 'volume']
            df_clean['ticker'] = t
            df_clean = df_clean[['ticker', 'date', 'open', 'high', 'low', 'close', 'volume']]
            
            con.execute("INSERT OR IGNORE INTO daily_prices SELECT * FROM df_clean")
            logging.info(f"Successfully appended {len(df_clean)} rows for {t}")
            print(f"  ✅ Ticker {t} updated from {start_date} -> {end_date}")
            
    con.close()
    print("🚀 Database Synchronization Completed Successfully.")

if __name__ == "__main__":
    run_upsert_pipeline()
