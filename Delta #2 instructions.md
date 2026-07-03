Delta #2 - instructions for Antigravity

Here is the complete content for your delta#2.md file. You can save this to your repository root and pass it to Antigravity (agy) to implement the macro circuit breakers.

Markdown
# Implementation Guide: Delta 2 - Macro Regime Integration

## Objective
Implement Delta 2 for the Alb Quant Lab (aql) architecture. The goal is to build a "circuit breaker" system that monitors broad market conditions (Volatility, Inflation expectations, Interest rates, and Sector shocks) and uses them to dynamically halt or alter trading in your strategies.

Please execute the following three tasks to update the database schema, build the macro data downloader, and integrate the Master Filter into the base strategy.

---

### Task 1: Database Schema Update (`src/ingest.py`)
Update the database initialization function to include the `macro_regimes` table.

**Instructions:**
Inject the following SQL execution block into the existing database setup logic within `src/ingest.py`.

```python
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
Task 2: Macro Data Downloader (src/downloader.py & src/ingest.py)
We need to fetch specific proxy ETFs and Indices (^VIX, ^TNX, TIPS, IEF, XLE, SPY), calculate relative metrics (like the TIPS/IEF inflation expectation ratio), and store them.

Instructions for src/downloader.py:
Add a new function get_macro_data(start_date) to download and align these specific tickers.

Python
import yfinance as yf
import pandas as pd

def get_macro_data(start_date="2010-01-01"):
    """Downloads macro proxies and calculates regime indicators."""
    print("Fetching macro regime data...")
    tickers = ["^VIX", "^TNX", "TIPS", "IEF", "XLE", "SPY"]
    
    try:
        # Download adjusted close prices
        data = yf.download(tickers, start=start_date, auto_adjust=True)['Close']
        if data.empty:
            return None
            
        # Forward fill missing days (e.g., bond market closed but equities open)
        data = data.ffill().dropna()
        
        # Calculate derived metrics
        df = pd.DataFrame(index=data.index)
        df['vix_close'] = data['^VIX']
        df['tnx_yield'] = data['^TNX']
        df['tips_ief_ratio'] = data['TIPS'] / data['IEF'] # Inflation expectations proxy
        df['xle_close'] = data['XLE'] # Energy shock proxy
        df['spy_close'] = data['SPY'] # Broad market proxy
        
        # Reset index to make Date a column for DuckDB ingestion
        df = df.reset_index()
        df.rename(columns={'Date': 'date'}, inplace=True)
        
        return df
    except Exception as e:
        print(f"❌ Error downloading macro data: {e}")
        return None
Instructions for src/ingest.py:
Add the execution logic to ingest this dataframe into the macro_regimes table using DuckDB's INSERT OR REPLACE or standard Pandas append.

Python
from src.downloader import get_macro_data

def update_macro_regimes(con):
    """Fetches and updates the macro_regimes table in DuckDB."""
    # Find the last updated date to minimize download size
    result = con.execute("SELECT MAX(date) FROM macro_regimes").fetchone()[0]
    start_date = result.strftime('%Y-%m-%d') if result else "2010-01-01"
    
    df = get_macro_data(start_date=start_date)
    if df is not None and not df.empty:
        con.execute("INSERT OR REPLACE INTO macro_regimes SELECT * FROM df")
        print(f"✅ Macro regimes updated up to {df['date'].max().strftime('%Y-%m-%d')}")
Task 3: The BaseStrategy Master Filter (src/strategies/base.py)
Update your strategy Object-Oriented base class (usually src/strategies/base.py or src/strategies/base_strategy.py) to include the macro check.

Instructions:
Add the check_macro_regime() method to the base class. Strategies will call this on any given trade_date to see if the environment is safe for execution.

Python
import duckdb

class BaseStrategy:
    def __init__(self, db_path="aql.duckdb"):
        self.db_path = db_path
        
    def check_macro_regime(self, trade_date, max_vix=30.0, require_spy_uptrend=False):
        """
        Master Filter: Checks if the macro environment permits trading on a given date.
        Returns True if safe to trade, False if circuit breakers are triggered.
        """
        con = duckdb.connect(self.db_path, read_only=True)
        
        # Pull the macro data for the requested date (or the most recent prior trading day)
        query = f"""
            SELECT vix_close, spy_close, tips_ief_ratio 
            FROM macro_regimes 
            WHERE date <= '{trade_date}' 
            ORDER BY date DESC 
            LIMIT 200
        """
        df = con.execute(query).df()
        con.close()
        
        if df.empty:
            return True # Default to allow if no macro data exists
            
        current_vix = df['vix_close'].iloc[0]
        
        # 1. Volatility Circuit Breaker
        if current_vix > max_vix:
            return False
            
        # 2. Trend Circuit Breaker (Optional: Price > 200 SMA)
        if require_spy_uptrend and len(df) == 200:
            current_spy = df['spy_close'].iloc[0]
            spy_sma_200 = df['spy_close'].mean()
            if current_spy < spy_sma_200:
                return False
                
        # Future expansion: Add logic for rapid spikes in TNX or TIPS/IEF ratio
        
        return True

***