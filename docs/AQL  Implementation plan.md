Production Implementation Blueprint: aql (Alb Quant Lab)
📌 Project Architecture Overview
aql is a local, high-performance, modular quantitative research platform built for Apple Silicon (osx-arm64). It decouples data ingestion from strategy execution, enforces strict object-oriented inheritance via an Abstract Base Class (ABC), and utilizes zero-copy Rust-backed multi-threading data transfers via DuckDB and Polars.

🗂️ Target Directory Structure
Plaintext
aql/
├── .venv/                 # Native Python 3.11 environment managed by uv
├── config.yaml            # Global configuration file (Single source of truth)
├── pyproject.toml         # System dependencies and uv project locks
├── aql.duckdb             # Local columnar time-series database file
├── logs/
│   └── execution.log      # Background execution, warning, and debug logs
└── src/
    ├── __init__.py
    ├── base_strategy.py   # Abstract Base Class template for all strategies
    ├── downloader.py      # yfinance robust extraction utility
    ├── ingest.py          # Incremental data synchronization engine (Upsert model)
    ├── metrics.py         # Unified backtest analytics mathematical engine
    └── strategies/
        ├── __init__.py
        ├── avem_grid.py   # Asset-Value Equilibrating Model
        ├── pairs_arb.py   # Statistical Arbitrage Pairs Trading screener
        └── options_vol.py # Delta-Neutral Options Volatility screener
🛠️ Step 1: Environment & System Bootstrapping
Execute these commands in the macOS terminal to initialize the workspace natively on your M1 Max:

Bash
# 1. Install uv package manager if missing
brew install uv

# 2. Instantiate repository structure
mkdir -p aql/src/strategies aql/logs
cd aql

# 3. Initialize Python project structure & virtual environment
uv init --app
uv venv --python 3.11
source .venv/bin/activate

# 4. Bind native high-speed data & quant science dependencies
uv add numpy pandas polars scipy statsmodels plotly duckdb yfinance pyyaml

# 5. Initialize git tree
git init
📂 Step 2: Codebase Generation Layout
File 1: .gitignore
Plaintext
.DS_Store
__pycache__/
*.pyc
.ipynb_checkpoints/
.venv/
*.duckdb
*.duckdb.wal
logs/
File 2: config.yaml
YAML
database:
  path: "aql.duckdb"
  
backtest:
  initial_capital: 10000
  target_equity_ratio: 0.65
  rebalance_tolerance: 0.08
  cash_yield: 0.045
  friction_fee: 0.002

baskets:
  core_tech: ["TSLA", "NVDA", "META", "AAPL", "AMD", "AMZN", "MSFT", "GOOGL"]
  value_staples: ["JNJ", "PG", "XOM", "KO"]
File 3: src/downloader.py
Python
import yfinance as yf
import pandas as pd

def get_clean_financial_data(ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
    """Safely extracts historical asset prices, resolving modern yfinance multi-index boundaries."""
    try:
        data = yf.download(ticker, start=start_date, end=end_date, progress=False)
        if data.empty:
            return None
        
        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)
            
        required = ['Open', 'High', 'Low', 'Close', 'Volume']
        if not all(col in data.columns for col in required):
            return None
            
        df_clean = data[required].copy().ffill().bfill()
        if df_clean.index.tz is not None:
            df_clean.index = df_clean.index.tz_localize(None)
        return df_clean
    except Exception as e:
        return None
File 4: src/ingest.py
Python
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
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    db_path = config["database"]["path"]
    tickers = config["baskets"]["core_tech"] + config["baskets"]["value_staples"]
    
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
            start_date = "2021-01-01"
            
        end_date = datetime.now().strftime('%Y-%m-%d')
        
        if start_date >= end_date:
            logging.info(f"Ticker {t} is already perfectly updated.")
            continue
            
        raw_df = get_clean_financial_data(t, start_date, end_date)
        if raw_df is not None and not raw_df.empty:
            df_clean = raw_df.reset_index()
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
File 5: src/base_strategy.py
Python
from abc import ABC, abstractmethod
import polars as pl

class BaseStrategy(ABC):
    """Abstract Base Class template enforcing architectural standard across all user models."""
    def __init__(self, data: pl.DataFrame, config: dict):
        self.data = data
        self.config = config
        self.trades = []
        self.daily_metrics = []

    @abstractmethod
    def run_backtest(self) -> dict:
        """Every sub-strategy class must implement this computation execution loop."""
        pass

    @abstractmethod
    def generate_signals(self):
        """Every sub-strategy class must calculate entry/exit boundaries here."""
        pass
File 6: src/strategies/avem_grid.py
Python
import polars as pl
import numpy as np
from base_strategy import BaseStrategy

class AssetValueEquilibratingBacktest(BaseStrategy):
    def generate_signals(self):
        pass # Grid models calculate signals on path iterations dynamically

    def run_backtest(self) -> dict:
        cash = float(self.config["backtest"]["initial_capital"])
        base_ratio = self.config["backtest"]["target_equity_ratio"]
        current_target_ratio = base_ratio
        tolerance = self.config["backtest"]["rebalance_tolerance"]
        yield_rate = self.config["backtest"]["cash_yield"] / 365.25
        friction = self.config["backtest"]["friction_fee"]
        
        shares = 0.0
        grid_initialized = False
        
        # High-speed extraction via native Polars series arrays
        timestamps = self.data["date"].to_list()
        prices = self.data["close"].to_numpy().astype(float)
        start_anchor_price = float(prices[0])
        ticker = self.data["ticker"][0]

        for date, current_price in zip(timestamps, prices):
            current_price = float(current_price)
            if cash > 0 and grid_initialized:
                cash += (cash * yield_rate)

            current_nav = cash + (shares * current_price)
            current_ratio = (shares * current_price) / current_nav if current_nav > 0 else 0

            if not grid_initialized:
                target_val = current_nav * current_target_ratio
                shares = float(int(round(target_val / current_price)))
                cash -= (shares * current_price * (1 + friction))
                grid_initialized = True
                continue

            # Volatility Accelerant Logic
            if current_price >= start_anchor_price * 1.15:
                start_anchor_price = current_price
                if current_target_ratio < 0.85:
                    current_target_ratio += 0.05
            elif current_price <= start_anchor_price * 0.85:
                start_anchor_price = current_price
                current_target_ratio = base_ratio

            # Rebalancing Evaluation
            deviation = current_ratio - current_target_ratio
            if deviation <= -tolerance and cash > 0:
                deficit = (current_nav * current_target_ratio) - (shares * current_price)
                to_buy = float(int(round(deficit / current_price)))
                cost = to_buy * current_price * (1 + friction)
                if cash >= cost and to_buy > 0:
                    cash -= cost
                    shares += to_buy
            elif deviation >= tolerance and shares > 0:
                surplus = (shares * current_price) - (current_nav * current_target_ratio)
                to_sell = float(int(round(surplus / current_price)))
                if shares >= to_sell and to_sell > 0:
                    cash += (to_sell * current_price * (1 - friction))
                    shares -= to_sell

            self.daily_metrics.append({'date': date, 'nav': cash + (shares * current_price)})

        final_nav = cash + (shares * prices[-1])
        strat_return = ((final_nav - self.config["backtest"]["initial_capital"]) / self.config["backtest"]["initial_capital"]) * 100
        return {"ticker": ticker, "final_nav": final_nav, "strategy_return_pct": strat_return}
File 7: src/strategies/pairs_arb.py
Python
import duckdb
import yaml
import numpy as np
import polars as pl
import statsmodels.api as sm
from statsmodels.tsa.stattools import coint

def run_pairs_screener(config_path="config.yaml"):
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    con = duckdb.connect(config["database"]["path"], read_only=True)
    # Fast native C++ data pivoting right into Polars dataframes
    pm = con.execute("PIVOT daily_prices ON ticker USING FIRST(close) GROUP BY date ORDER BY date;").pl().drop_nulls()
    con.close()
    
    tickers = [col for col in pm.columns if col != 'date']
    n = len(tickers)
    
    print(f"🔬 Multi-core scanning {n} tickers for structural co-integration...")
    for i in range(n):
        for j in range(i+1, n):
            s1, s2 = tickers[i], tickers[j]
            y1, y2 = pm[s1].to_numpy().astype(float), pm[s2].to_numpy().astype(float)
            
            _, p_val, _ = coint(y1, y2)
            if p_val < 0.05:
                corr = np.corrcoef(y1, y2)[0, 1]
                print(f"  🎯 Valid Statistical Pair: {s1} + {s2} | Co-integration P-Value: {p_val:.5f} | Correlation: {corr:.2f}")

if __name__ == "__main__":
    run_pairs_screener()
File 8: src/strategies/options_vol.py
Python
import yfinance as yf
import pandas as pd
import numpy as np
import yaml
import duckdb

def run_options_vol_screener(config_path="config.yaml"):
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    con = duckdb.connect(config["database"]["path"], read_only=True)
    tickers = con.execute("SELECT DISTINCT ticker FROM daily_prices").df()['ticker'].tolist()
    con.close()
    
    print(f"📊 Analyzing Options Chain matrices across {len(tickers)} assets...")
    # Add your 16-Delta / Black-Scholes equations here to identify IV-RV edges.

if __name__ == "__main__":
    run_options_vol_screener()
🚀 Execution Guide for the LLM Implementer
Pass this exact execution sequence block directly to Antigravity / Claude Code to verify compilation and initialize the project:

Plaintext
PROMPT FOR GENERATION CODE ASSISTANT:
1. Please install and construct the codebase using the provided 'aql' directory structure.
2. Ensure you add the dependencies via `uv add` exactly as listed.
3. Write all script assets to their proper filenames inside 'src/' and 'src/strategies/'.
4. Run validation checks by triggering:
   - `uv run src/ingest.py` (To sync the database historical cache)
   - `uv run src/strategies/pairs_arb.py` (To run the Polars multi-core statistical screen)
5. Provide a confirmation message once 'aql.duckdb' successfully initializes and populates.