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
