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

def get_raw_prices(ticker: str, start_date: str, end_date: str = None) -> pd.DataFrame:
    """
    Dividend-UNadjusted daily OHLCV (yfinance auto_adjust=False; Close is split-adjusted as of
    download time). Returns columns [open, high, low, close, volume] indexed by date, or None.
    Rows with a missing Close are dropped rather than back/forward filled, so no prices are invented.
    """
    try:
        data = yf.download(ticker, start=start_date, end=end_date, auto_adjust=False,
                           progress=False, actions=False)
        if data is None or data.empty:
            return None
        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)
        required = ['Open', 'High', 'Low', 'Close', 'Volume']
        if not all(col in data.columns for col in required):
            return None
        df = data[required].copy().dropna(subset=['Close'])
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        df.index = pd.to_datetime(df.index).normalize()
        df.index.name = 'date'
        df.columns = [c.lower() for c in df.columns]
        df['volume'] = df['volume'].fillna(0).astype('int64')
        return df
    except Exception:
        return None

def get_corporate_actions(ticker: str) -> pd.DataFrame:
    """
    Dividends and splits for a ticker as a DataFrame [date, type, value].
    Handles tickers that pay no dividends (yfinance then omits the Dividends column).
    Returns an empty DataFrame if nothing is available.
    """
    empty = pd.DataFrame(columns=['date', 'type', 'value'])
    try:
        actions = yf.Ticker(ticker).actions
        if actions is None or actions.empty:
            return empty
        if actions.index.tz is not None:
            actions.index = actions.index.tz_localize(None)
        actions.index = pd.to_datetime(actions.index).normalize()
        rows = []
        for col, kind in (('Dividends', 'dividend'), ('Stock Splits', 'split')):
            if col in actions.columns:
                s = actions[col]
                s = s[s > 0]
                rows.extend((d.date(), kind, float(v)) for d, v in s.items())
        return pd.DataFrame(rows, columns=['date', 'type', 'value']) if rows else empty
    except Exception:
        return empty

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


def get_ticker_meta(ticker: str) -> dict:
    """
    Fetch company name, sector, market cap, dividend yield, and next earnings report date.
    Returns a dict with safe fallback defaults.
    """
    try:
        t = yf.Ticker(ticker)
        info = {}
        try:
            info = t.info or {}
        except Exception:
            pass
        fast = {}
        try:
            fast = t.fast_info or {}
        except Exception:
            pass

        next_earnings = None
        try:
            cal = t.calendar
            if isinstance(cal, dict) and 'Earnings Date' in cal:
                ed = cal['Earnings Date']
                val = ed[0] if isinstance(ed, list) and len(ed) > 0 else ed
                if hasattr(val, 'strftime'):
                    next_earnings = val.strftime('%Y-%m-%d')
                elif isinstance(val, str):
                    next_earnings = val
        except Exception:
            pass

        return {
            'ticker': ticker,
            'security_name': info.get('shortName') or info.get('longName') or ticker,
            'sector': info.get('sector', 'Unknown'),
            'market_cap': float(fast.get('marketCap') or info.get('marketCap', 0.0) or 0.0),
            'dividend_yield': float(info.get('dividendYield', 0.0) or 0.0),
            'next_earnings_date': next_earnings
        }
    except Exception as e:
        return {
            'ticker': ticker,
            'security_name': ticker,
            'sector': 'Unknown',
            'market_cap': 0.0,
            'dividend_yield': 0.0,
            'next_earnings_date': None
        }


def validate_ticker(ticker: str) -> tuple[bool, str]:
    """
    Strict validation that ticker is a valid, active symbol via yfinance:
    1. Checks format (1-10 uppercase chars: alphanumeric, dot, hyphen, caret, equals).
    2. Explicitly rejects spaces, commas, or emails (@).
    3. Performs a lightweight query to yfinance (fast_info / history) to confirm
       the symbol exists and has active market data.
    Returns (is_valid: bool, message: str).
    """
    if not ticker or not isinstance(ticker, str):
        return False, "Ticker symbol cannot be empty."

    ticker_clean = ticker.upper().strip()

    import re
    if not re.match(r"^[A-Z0-9\.\-\^=]{1,10}$", ticker_clean):
        return False, f"Invalid format for '{ticker}'. Symbol must be 1-10 characters (e.g. AAPL, BRK-B, SPY)."

    if "@" in ticker_clean or "," in ticker_clean or " " in ticker_clean:
        return False, f"Invalid ticker symbol '{ticker}'."

    import io
    from contextlib import redirect_stderr, redirect_stdout

    f = io.StringIO()
    with redirect_stderr(f), redirect_stdout(f):
        try:
            t = yf.Ticker(ticker_clean)
            # Check fast_info first (fastest, minimal overhead)
            if t.fast_info.get("currency") is not None or t.fast_info.get("timezone") is not None:
                return True, "Valid ticker"
            # Fallback to 5-day historical bar verification
            hist = t.history(period="5d")
            if hist is not None and not hist.empty:
                return True, "Valid ticker"
            return False, f"Symbol '{ticker_clean}' does not exist or has no market data on Yahoo Finance."
        except Exception:
            return False, f"Symbol '{ticker_clean}' not found on Yahoo Finance."
