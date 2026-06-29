import duckdb
import yaml
import numpy as np
import polars as pl
import statsmodels.api as sm
from statsmodels.tsa.stattools import coint

def run_pairs_screener(config_path="config.yaml"):
    """Pivots historical database prices into a Polars DataFrame and runs a cointegration scan.

    Queries all tickers and close prices, reshapes the data using a DuckDB PIVOT,
    and runs pairwise Engle-Granger two-step cointegration tests on the assets.
    Pairs with a p-value < 0.05 are flagged as statistically significant.

    Args:
        config_path: The filesystem path to the YAML configuration file.
    """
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
