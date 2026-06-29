import yfinance as yf
import pandas as pd

def get_clean_financial_data(ticker: str, start_date: str, end_date: str) -> pd.DataFrame:
    """
    Safely extracts historical asset prices. 
    Prioritizes 'Adj Close' to ensure splits/dividends are mathematically accounted for.
    """
    try:
        data = yf.download(ticker, start=start_date, end=end_date, progress=False)
        if data.empty:
            return None
        
        # Flatten multi-index headers if present in modern yfinance outputs
        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)
            
        # Determine if Adj Close is available, otherwise fall back to standard Close
        close_col = 'Adj Close' if 'Adj Close' in data.columns else 'Close'
        
        required = ['Open', 'High', 'Low', close_col, 'Volume']
        if not all(col in data.columns for col in required):
            return None
            
        # Extract and uniformly rename to standard OHLCV
        df_clean = data[required].copy()
        df_clean = df_clean.rename(columns={close_col: 'Close'})
        
        df_clean = df_clean.ffill().bfill()
        if df_clean.index.tz is not None:
            df_clean.index = df_clean.index.tz_localize(None)
            
        return df_clean
    except Exception as e:
        return None

