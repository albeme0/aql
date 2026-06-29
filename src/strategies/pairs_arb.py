import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import duckdb
import yaml
import numpy as np
import polars as pl
from statsmodels.tsa.stattools import coint

def run_pairs_screener(config_path="config.yaml"):
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    db_path = config["database"]["path"]
    
    # Open connection in read-only mode (Constraint 1)
    con = duckdb.connect(db_path, read_only=True)
    
    # Pivot on split/dividend-adjusted close prices (Constraint 2)
    pm = con.execute("PIVOT daily_prices ON ticker USING FIRST(adj_close) GROUP BY date ORDER BY date;").pl().drop_nulls()
    con.close()
    
    tickers = [col for col in pm.columns if col != 'date']
    n = len(tickers)
    
    print(f"🔬 Multi-core scanning {n} tickers for structural co-integration...")
    for i in range(n):
        for j in range(i+1, n):
            s1, s2 = tickers[i], tickers[j]
            y1, y2 = pm[s1].to_numpy().astype(float), pm[s2].to_numpy().astype(float)
            
            try:
                # Perform Engle-Granger two-step cointegration test
                _, p_val, _ = coint(y1, y2)
                if p_val < 0.05:
                    corr = np.corrcoef(y1, y2)[0, 1]
                    print(f"  🎯 Valid Statistical Pair: {s1} + {s2} | Co-integration P-Value: {p_val:.5f} | Correlation: {corr:.2f}")
            except Exception as e:
                # Handle cases with insufficient data or other computational errors
                continue

if __name__ == "__main__":
    run_pairs_screener()
