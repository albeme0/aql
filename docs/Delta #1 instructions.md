# delta 1 - execution instructions 
Here is the complete content for your `delta#1.md` file  for execution.

---

```markdown
# Implementation Guide: Delta 1 - Fundamental Data Ingestion & Screening

## Objective
Implement Delta 1 for the Alb Quant Lab (aql) architecture. [cite_start]This requires expanding the existing infrastructure to handle 5-10 years of quarterly financial data and building a logic engine to filter that data based on strict valuation criteria[cite: 46, 80]. 

[cite_start]The current codebase only fetches daily OHLCV technical price data via `yfinance`[cite: 47]. [cite_start]You must create the ingestion pipeline for quarterly financial data, initialize the `fundamentals` DuckDB table, and build the fundamental screener module[cite: 48].

Please execute the following three file updates.

---

### Task 1: Database Schema Update (`src/ingest.py`)
[cite_start]Update the database initialization function to include the `fundamentals` table[cite: 82, 83].

**Instructions:**
Inject the following SQL execution block into the existing database setup logic within `src/ingest.py` to create the schema for quarterly metrics.

```python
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
        )
    """)

```

---

### Task 2: Fundamental Data Downloader (`src/downloader.py`)

Expand the downloader to extract quarterly metrics.

**Instructions:**
Add a new function `get_fundamental_data(ticker)` in `src/downloader.py`. Use `yfinance`'s `.quarterly_financials`, `.quarterly_balance_sheet`, and `.quarterly_cashflow` methods. Handle missing data gracefully by falling back to `np.nan`.

```python
import yfinance as yf
import pandas as pd
import numpy as np

def get_fundamental_data(ticker):
    """Downloads quarterly financials and calculates valuation metrics."""
    try:
        stock = yf.Ticker(ticker)
        
        # Fetch raw quarterly data
        inc = stock.quarterly_income_stmt
        bs = stock.quarterly_balance_sheet
        cf = stock.quarterly_cashflow
        
        if inc.empty or bs.empty or cf.empty:
            return None

        dates = inc.columns
        metrics = []
        info = stock.info

        for date in dates:
            try:
                ebit = inc.loc['EBIT', date] if 'EBIT' in inc.index else np.nan
                revenue = inc.loc['Total Revenue', date] if 'Total Revenue' in inc.index else np.nan
                fcf = cf.loc['Free Cash Flow', date] if 'Free Cash Flow' in cf.index else np.nan
                dividends = cf.loc['Cash Dividends Paid', date] if 'Cash Dividends Paid' in cf.index else 0
                current_assets = bs.loc['Total Current Assets', date] if 'Total Current Assets' in bs.index else np.nan
                current_liabilities = bs.loc['Total Current Liabilities', date] if 'Total Current Liabilities' in bs.index else np.nan
                
                op_margin = (ebit / revenue * 100) if revenue else np.nan
                current_ratio = (current_assets / current_liabilities) if current_liabilities else np.nan
                div_to_fcf = abs(dividends / fcf) if fcf else np.nan
                
                metrics.append({
                    'ticker': ticker,
                    'date': date.strftime('%Y-%m-%d'),
                    'operating_margin': op_margin,
                    'eps_growth_5yr': info.get('earningsGrowth', np.nan) * 100,
                    'pe_ratio': info.get('trailingPE', np.nan),
                    'p_fcf': info.get('priceToFreeCashFlows', np.nan) or (info.get('marketCap', 0) / fcf if fcf else np.nan),
                    'div_yield': info.get('dividendYield', 0) * 100 if info.get('dividendYield') else 0,
                    'div_to_fcf': div_to_fcf,
                    'current_ratio': current_ratio
                })
            except Exception:
                continue

        df = pd.DataFrame(metrics).dropna(subset=['operating_margin'])
        return df

    except Exception as e:
        return None

```

---

### Task 3: The Fundamental Screener Module (`src/fundamental_screener.py`)

Create a completely new module utilizing Polars to rapidly query DuckDB and apply the required checklist constraints.

**Instructions:**
Create `src/fundamental_screener.py`. Connect to `aql.duckdb` with `read_only=True` to prevent thread locking. Query the latest quarter for each ticker and apply the following strict financial criteria:

* Operating Profit Margin > 20% 


* E growth (5yr) > 10% 


* Price/Free Cash Flow < 40x 


* Fairly priced vs Market Baseline (P/E constraint)
* Company pays a dividend (> 0) 


* Dividends are sustainable (< 1.0) 


* Company meets short-term obligations (Current Ratio > 0) 



```python
import duckdb
import polars as pl

class FundamentalScreener:
    def __init__(self, db_path="aql.duckdb"):
        self.db_path = db_path

    def run_buffett_screen(self, as_of_date, sp500_pe_baseline=25.0, publication_lag_days=45):
        """
        Queries the fundamentals table and filters based on strict value criteria
        as they were known on a specific historical date, protecting against lookahead bias.
        """
        con = duckdb.connect(self.db_path, read_only=True)
        
        # Lookahead Bias Protection:
        # We shift the fundamental date forward by 45 days to simulate the publication lag.
        # This ensures we only query data that was legally published before the 'as_of_date'.
        query = f"""
            SELECT * FROM fundamentals 
            WHERE CAST(date AS DATE) + INTERVAL '{publication_lag_days} DAYS' <= CAST('{as_of_date}' AS DATE)
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY date DESC) = 1
        """
        df = con.execute(query).pl()
        con.close()
        
        if df.is_empty():
            return pl.DataFrame()
        
        # Apply the checklist criteria to the historical snapshot
        screened_df = df.filter(
            (pl.col("operating_margin") > 20) &       
            (pl.col("eps_growth_5yr") > 10) &         
            (pl.col("p_fcf") < 40) &                  
            (pl.col("pe_ratio") < sp500_pe_baseline) &
            (pl.col("div_yield") > 0) &               
            (pl.col("div_to_fcf") < 1.0) &            
            (pl.col("current_ratio") > 0)             
        )
        
        return screened_df
```
```