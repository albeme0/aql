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

def get_macro_data(start_date="2010-01-01"):
    """Downloads macro proxies and calculates regime indicators."""
    print("Fetching macro regime data...")
    tickers = ["^VIX", "^TNX", "TIPS", "IEF", "XLE", "SPY"]
    
    try:
        # Download adjusted close prices
        data = yf.download(tickers, start=start_date, auto_adjust=True, progress=False)
        if data.empty:
            return None
            
        if 'Close' in data.columns:
            close_df = data['Close']
        else:
            close_df = data
            
        # Forward fill missing days (e.g., bond market closed but equities open)
        close_df = close_df.ffill().dropna()
        
        # Calculate derived metrics
        df = pd.DataFrame(index=close_df.index)
        df['vix_close'] = close_df['^VIX']
        df['tnx_yield'] = close_df['^TNX']
        df['tips_ief_ratio'] = close_df['TIPS'] / close_df['IEF'] # Inflation expectations proxy
        df['xle_close'] = close_df['XLE'] # Energy shock proxy
        df['spy_close'] = close_df['SPY'] # Broad market proxy
        
        # Reset index to make Date a column for DuckDB ingestion
        df = df.reset_index()
        df.rename(columns={'Date': 'date'}, inplace=True)
        
        return df
    except Exception as e:
        print(f"❌ Error downloading macro data: {e}")
        return None
