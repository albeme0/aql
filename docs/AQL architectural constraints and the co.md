# AQL architectural constraints and the core source files

Please build out the 'aql' (Alb Quant Lab) development environment natively for my M1 Max Mac using the 'uv' package manager. 

Below are the architectural constraints and the core source files. You must create the folder layout, install the native arm64 dependencies using `uv add`, and fill the source code files exactly as provided.

### SECTION 1: THE SYSTEM ARCHITECTURE CONSTRAINTS
0. NO Hardcoded variables in the code - All Parameters need to be defined in config.yaml and referenced there  
1. CONCURRENCY & THREAD LOCKING: Every research script ('pairs_arb.py', 'options_vol.py', etc.) must open DuckDB connections using `read_only=True`. The ingestion file ('ingest.py') must connect using `access_mode: 'READ_WRITE'` and explicitly close the connection when finished.
2. DUAL-PRICE VECTORS: The database table schema must store BOTH unadjusted `close` (for options strike tracking) and split/dividend-adjusted `adj_close` (for stock math).
3. LIQUIDITY CONSTRAINT: All stock backtests must limit individual rebalance orders to a maximum of 1% of that day's total market volume (`MAX_VOLUME_PARTICIPATION = 0.01`).
4. LOOKAHEAD BIAS PROTECTION: Rebalance signals are calculated at Day T Close using `adj_close`, but execution must occur at Day T+1 Open using the `open` price vector.

---

### SECTION 2: FILE INFRASTRUCTURE PRODUCTION CODE

### File 1: config.yaml
database:
  path: "aql.duckdb"
backtest:
  initial_capital: 10000
  target_equity_ratio: 0.65
  rebalance_tolerance: 0.08
  cash_yield: 0.045
  friction_fee: 0.002
baskets:
  core_tech: [ "AMZN", "MSFT", "TSLA", "NVDA" ,"ARM", "PLTR", "NLST", "AAPL", "NFLX" , "AMD", "GOOGL"]
  value_staples: ["JNJ", "PG", "XOM", "KO"]

### File 2: .gitignore
.DS_Store
__pycache__/
*.pyc
.venv/
*.duckdb
*.duckdb.wal
logs/

### File 3: src/downloader.py
import yfinance as yf
import pandas as pd

def get_clean_financial_data(ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
    try:
        data = yf.download(ticker, start=start_date, end=end_date, progress=False)
        if data.empty: return None
        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)
        if 'Adj Close' not in data.columns and 'Close' in data.columns:
            data['Adj Close'] = data['Close']
        required = ['Open', 'High', 'Low', 'Close', 'Adj Close', 'Volume']
        if not all(col in data.columns for col in required): return None
        df_clean = data[required].copy().ffill().bfill()
        if df_clean.index.tz is not None:
            df_clean.index = df_clean.index.tz_localize(None)
        return df_clean
    except Exception:
        return None

### File 4: src/ingest.py
import duckdb
import yaml
import logging
from datetime import datetime, timedelta
from downloader import get_clean_financial_data

logging.basicConfig(filename='logs/execution.log', level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

def run_upsert_pipeline(config_path="config.yaml"):
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
    db_path = config["database"]["path"]
    tickers = config["baskets"]["core_tech"] + config["baskets"]["value_staples"]
    
    con = duckdb.connect(db_path, config={'access_mode': 'READ_WRITE'})
    con.execute("""
        CREATE TABLE IF NOT EXISTS daily_prices (
            ticker VARCHAR, date DATE, open DOUBLE, high DOUBLE, 
            low DOUBLE, close DOUBLE, adj_close DOUBLE, volume BIGINT,
            PRIMARY KEY (ticker, date)
        );
    """)
    
    print(f"🔄 Syncing dual-price vectors to {db_path}...")
    for t in tickers:
        last_date_res = con.execute(f"SELECT MAX(date) FROM daily_prices WHERE ticker = '{t}'").fetchone()[0]
        start_date = (last_date_res + timedelta(days=1)).strftime('%Y-%m-%d') if last_date_res else config["downloader_start_date"]
        end_date = datetime.now().strftime('%Y-%m-%d')
        
        if start_date >= end_date: continue
            
        raw_df = get_clean_financial_data(t, start_date, end_date)
        if raw_df is not None and not raw_df.empty:
            df_clean = raw_df.reset_index()
            df_clean.columns = ['date', 'open', 'high', 'low', 'close', 'adj_close', 'volume']
            df_clean['ticker'] = t
            df_clean = df_clean[['ticker', 'date', 'open', 'high', 'low', 'close', 'adj_close', 'volume']]
            con.execute("INSERT OR IGNORE INTO daily_prices SELECT * FROM df_clean")
            print(f"  ✅ Ticker {t} synchronized up to current dates.")
    con.close()
    print("🚀 Ingestion Sync Loop Finished.")

if __name__ == "__main__":
    run_upsert_pipeline()

### File 5: src/base_strategy.py
from abc import ABC, abstractmethod
import polars as pl

class BaseStrategy(ABC):
    def __init__(self, data: pl.DataFrame, config: dict):
        self.data = data
        self.config = config
        self.trades = []
        self.daily_metrics = []

    @abstractmethod
    def run_backtest(self) -> dict: pass

    @abstractmethod
    def generate_signals(self): pass

### File 6: src/strategies/avem_grid.py
import polars as pl
import numpy as np
import logging
from base_strategy import BaseStrategy

class AssetValueEquilibratingBacktest(BaseStrategy):
    def generate_signals(self): pass

    def run_backtest(self) -> dict:
        cash = float(self.config["backtest"]["initial_capital"])
        base_ratio = self.config["backtest"]["target_equity_ratio"]
        current_target_ratio = base_ratio
        tolerance = self.config["backtest"]["rebalance_tolerance"]
        yield_rate = self.config["backtest"]["cash_yield"] / 365.25
        friction = self.config["backtest"]["friction_fee"]
        
        MAX_VOLUME_PARTICIPATION = 0.01 
        shares = 0.0
        grid_initialized = False
        pending_action, pending_shares = None, 0.0

        timestamps = self.data["date"].to_list()
        open_prices = self.data["open"].to_numpy().astype(float)
        close_prices = self.data["adj_close"].to_numpy().astype(float)
        market_volumes = self.data["volume"].to_numpy().astype(float)
        
        start_anchor_price = float(close_prices[0])
        ticker = self.data["ticker"][0]

        for i in range(len(timestamps)):
            date = timestamps[i]
            current_open = float(open_prices[i])
            current_close = float(close_prices[i])
            daily_market_volume = float(market_volumes[i])
            
            # Phase 1: Execute Pending orders at morning Open
            if pending_action is not None:
                max_allowed_shares = daily_market_volume * MAX_VOLUME_PARTICIPATION
                executed_shares = min(pending_shares, max_allowed_shares)
                
                if pending_action == 'BUY' and cash > 0:
                    cost = executed_shares * current_open * (1 + friction)
                    if cash < cost:
                        executed_shares = float(int(round(cash / (current_open * (1 + friction)))) )
                        cost = executed_shares * current_open * (1 + friction)
                    if executed_shares > 0:
                        cash -= cost
                        shares += executed_shares
                elif pending_action == 'SELL' and shares > 0:
                    executed_shares = min(executed_shares, shares)
                    if executed_shares > 0:
                        cash += (executed_shares * current_open * (1 - friction))
                        shares -= executed_shares
                pending_action, pending_shares = None, 0.0

            if cash > 0 and grid_initialized:
                cash += (cash * yield_rate)

            current_nav = cash + (shares * current_close)
            current_ratio = (shares * current_close) / current_nav if current_nav > 0 else 0

            if not grid_initialized:
                target_val = current_nav * current_target_ratio
                initial_shares = float(int(round(target_val / current_open)))
                max_init = daily_market_volume * MAX_VOLUME_PARTICIPATION
                shares = min(initial_shares, float(int(max_init)))
                cash -= (shares * current_open * (1 + friction))
                grid_initialized = True
                start_anchor_price = current_close
                continue

            if current_close >= start_anchor_price * 1.15:
                start_anchor_price = current_close
                if current_target_ratio < 0.85: current_target_ratio += 0.05
            elif current_close <= start_anchor_price * 0.85:
                start_anchor_price = current_close
                current_target_ratio = base_ratio

            # Signal Generation for Tomorrow morning
            deviation = current_ratio - current_target_ratio
            if deviation <= -tolerance:
                deficit = (current_nav * current_target_ratio) - (shares * current_close)
                pending_shares = float(int(round(deficit / current_close)))
                if pending_shares > 0: pending_action = 'BUY'
            elif deviation >= tolerance:
                surplus = (shares * current_close) - (current_nav * current_target_ratio)
                pending_shares = float(int(round(surplus / current_close)))
                if pending_shares > 0: pending_action = 'SELL'

            self.daily_metrics.append({'date': date, 'nav': cash + (shares * current_close)})

        final_nav = cash + (shares * close_prices[-1])
        strat_return = ((final_nav - self.config["backtest"]["initial_capital"]) / self.config["backtest"]["initial_capital"]) * 100
        return {"ticker": ticker, "final_nav": final_nav, "strategy_return_pct": strat_return}

### File 7: src/strategies/pairs_arb.py
import duckdb
import yaml
import numpy as np
import polars as pl
from models import coint # placeholder indicator matching statsmodels structures

def run_pairs_screener(config_path="config.yaml"):
    with open(config_path, "r") as f: config = yaml.safe_load(f)
    con = duckdb.connect(config["database"]["path"], read_only=True)
    pm = con.execute("PIVOT daily_prices ON ticker USING FIRST(adj_close) GROUP BY date ORDER BY date;").pl().drop_nulls()
    con.close()
    
    # Ready to write stat arbitrage regression calculations on 'pm' dataframe matrix.
    print("🚀 Ready to run high speed pairs analysis matrix on Polars dataframes.")

if __name__ == "__main__":
    pass

---

### EXECUTION ROADMAP STEPS
1. Set up the terminal project root using `uv init --app`.
2. Install all dependencies concurrently using `uv add numpy pandas polars scipy statsmodels plotly duckdb yfinance pyyaml`.
3. Generate the file tree exactly as labeled above.
4. Run `uv run src/ingest.py` to seed and update the local 'aql.duckdb' file.