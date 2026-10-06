Delta #3 - instructions
# Implementation Guide: Delta 3 - Pairs Cointegration Trading System

Here is the complete content for your delta#3.md file. You can save this to your repository root and pass it to Antigravity (agy) to implement the Walk-Forward Optimization (WFO) integration.

Markdown
# Implementation Guide: Delta 3 - Walk-Forward Optimization (WFO) Engine

## Objective
Implement Delta 3 for the Alb Quant Lab (aql) architecture. The goal is to integrate the `vectorbt` engine for high-speed parameter optimization and Walk-Forward Optimization (WFO). This will rigorously test strategies in rolling in-sample (training) and out-of-sample (testing) windows to maximize the Sortino Ratio while preventing curve-fitting and lookahead bias.

Please execute the following three tasks to build the data adapter, the WFO engine, and link the parameter space to the base strategy.

---

### Task 1: VectorBT Data Adapter (`src/wfo_adapter.py`)
`vectorbt` is extremely fast because it relies on C-speed NumPy arrays and multidimensional Pandas DataFrames [cite: 1.1.2]. We need an adapter to pull data efficiently from DuckDB and pivot it into the exact format `vectorbt` expects.

**Instructions:**
Create `src/wfo_adapter.py`. This class will connect to DuckDB, query the `daily_prices` table, and pivot the data so tickers act as columns and dates serve as the index.

```python
import duckdb
import pandas as pd

class DuckDBVectorBTAdapter:
    def __init__(self, db_path="aql.duckdb"):
        self.db_path = db_path

    def get_prices(self, tickers, start_date, end_date, price_col="adj_close"):
        """
        Pulls time-series data from DuckDB and pivots it for vectorbt compatibility.
        Returns a Pandas DataFrame with dates as index and tickers as columns.
        """
        con = duckdb.connect(self.db_path, read_only=True)
        
        tickers_str = ", ".join([f"'{t}'" for t in tickers])
        query = f"""
            SELECT date, ticker, {price_col} as price
            FROM daily_prices
            WHERE ticker IN ({tickers_str})
              AND date >= '{start_date}'
              AND date <= '{end_date}'
            ORDER BY date
        """
        df = con.execute(query).df()
        con.close()
        
        if df.empty:
            return pd.DataFrame()
            
        # Pivot the DataFrame for vectorbt multidimensional arrays
        vbt_df = df.pivot(index='date', columns='ticker', values='price')
        vbt_df.index = pd.to_datetime(vbt_df.index)
        return vbt_df
Task 2: The Walk-Forward Engine (src/wfo_engine.py)
Build the core engine that creates the In-Sample (IS) and Out-Of-Sample (OOS) rolling windows and executes the vectorized grid search.

Instructions:
Create src/wfo_engine.py. This script will use vectorbt to run a grid search (using a Moving Average crossover as the structural example) and extract the target performance metric across thousands of parameter combinations instantly.

Python
import vectorbt as vbt
import numpy as np

class WalkForwardOptimizer:
    def __init__(self, price_data):
        self.price_data = price_data

    def create_splits(self, total_window_len=500, oos_len=100):
        """
        Splits data into rolling In-Sample (IS) and Out-of-Sample (OOS) windows.
        Example: 500-day window total, reserving the last 100 days for OOS testing.
        """
        split_wrapper, split_indices = vbt.Splitter.from_rolling(
            self.price_data.index,
            window_len=total_window_len,
            set_lens=(oos_len,),
            left_to_right=False
        )
        return split_wrapper, split_indices

    def optimize_ma_crossover(self, fast_windows, slow_windows, metric='sortino_ratio'):
        """
        Vectorized grid search for technical strategies.
        Evaluates all parameter combinations concurrently.
        """
        # Run combinations
        fast_ma = vbt.MA.run(self.price_data, window=fast_windows, per_column=True)
        slow_ma = vbt.MA.run(self.price_data, window=slow_windows, per_column=True)
        
        # Generate Signals
        entries = fast_ma.ma_crossed_above(slow_ma)
        exits = fast_ma.ma_crossed_below(slow_ma)
        
        # Build multi-dimensional portfolio
        pf = vbt.Portfolio.from_signals(
            self.price_data, 
            entries, 
            exits, 
            freq='1D',
            direction='both' # long and short
        )
        
        # Extract target metric for the optimization surface
        if metric == 'sortino_ratio':
            results = pf.sortino_ratio()
        elif metric == 'total_return':
            results = pf.total_return()
        else:
            results = pf.sharpe_ratio()
            
        return results, pf
Task 3: Base Strategy Parameter Grid (src/strategies/base.py)
To keep the OOP architecture unified, the WFO engine needs to know what parameters it is allowed to test for each specific strategy model.

Instructions:
Add a method get_optimization_grid() to your BaseStrategy class. This enforces that every new trading algorithm you write inherently defines its own optimization space, allowing the WalkForwardOptimizer to test it dynamically.

Python
    # Add this to the BaseStrategy class in src/strategies/base.py
    def get_optimization_grid(self):
        """
        Defines the parameter search space for Walk-Forward Optimization.
        Must be overridden by child strategy classes.
        Example return for a child class: 
        {'fast_window': np.arange(10, 50, 5), 'slow_window': np.arange(50, 200, 10)}
        """
        raise NotImplementedError("Strategy must define its parameter grid for WFO.")

***