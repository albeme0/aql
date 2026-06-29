import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd
from datetime import datetime
import yfinance as yf
import yaml
import duckdb

def analyze_cash_secured_puts(ticker_symbol, target_strike=200):
    """
    Fetches the live options chain for a given ticker, analyzes cash-secured puts
    at a specific strike price across all expirations, and evaluates ROI and Risk.
    """
    ticker = yf.Ticker(ticker_symbol)
    
    # 1. Fetch current underlying spot price
    try:
        spot_price = ticker.history(period="1d")["Close"].iloc[-1]
    except Exception as e:
        print(f"Error fetching spot price for {ticker_symbol}: {e}")
        return None
        
    print(f"Analyzing {ticker_symbol} | Current Spot Price: ${spot_price:.2f} | Target Strike: ${target_strike}")
    print("-" * 80)
    
    try:
        expirations = ticker.options
    except Exception:
        print(f"Failed to fetch options list for {ticker_symbol}")
        return None
        
    if not expirations:
        print("No option chains found for this ticker.")
        return None

    all_puts = []
    today = datetime.now().date()

    # 2. Iterate through all expiration dates to find matching puts
    for exp_str in expirations:
        try:
            opt_chain = ticker.option_chain(exp_str)
            puts = opt_chain.puts
            
            # Filter specifically for our target strike
            target_put = puts[puts['strike'] == target_strike]
            
            if not target_put.empty:
                put_data = target_put.iloc[0].to_dict()
                
                # Calculate Days to Expiration (DTE)
                exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
                dte = (exp_date - today).days
                
                if dte <= 0:
                    continue  # Skip expiring/expired options
                
                put_data['expiration'] = exp_str
                put_data['dte'] = dte
                all_puts.append(put_data)
        except Exception:
            continue  # Gracefully skip if a specific date fails to download
            
    if not all_puts:
        print(f"No Put options found exactly matching Strike ${target_strike}.")
        return None

    df = pd.DataFrame(all_puts)

    # 3. Use Mid-price (Bid/Ask average) for accurate real-time execution estimates
    # If bid/ask is zero (out of market hours), fallback to lastPrice
    df['mid_price'] = (df['bid'] + df['ask']) / 2
    df['estimated_premium'] = np.where(df['mid_price'] > 0, df['mid_price'], df['lastPrice'])
    
    # Remove junk data with no premium values
    df = df[df['estimated_premium'] > 0]

    if df.empty:
        print(f"No valid premium data found for Strike ${target_strike}.")
        return None

    # 4. Quantitative Analysis Calculations
    df['absolute_roi'] = (df['estimated_premium'] / target_strike) * 100
    df['annualized_roi'] = df['absolute_roi'] * (365 / df['dte'])
    df['break_even'] = target_strike - df['estimated_premium']
    df['safety_margin_pct'] = ((spot_price - df['break_even']) / spot_price) * 100

    # 5. Risk Assessment Logic (40% time risk + 60% IV risk)
    df['risk_score'] = (df['dte'] * 0.4) + (df['impliedVolatility'] * 100 * 0.6)
    
    # Efficiency Score = Annualized Return adjusted by our Risk metrics
    df['efficiency_score'] = df['annualized_roi'] / (df['risk_score'] + 1)

    # 6. Extract Top 3 Recommended Contracts
    top_3 = df.sort_values(by='efficiency_score', ascending=False).head(3)

    # Clean up output presentation DataFrame
    output_cols = [
        'expiration', 'dte', 'estimated_premium', 'break_even', 
        'absolute_roi', 'annualized_roi', 'impliedVolatility', 'risk_score'
    ]
    
    summary_df = top_3[output_cols].copy()
    summary_df['absolute_roi'] = summary_df['absolute_roi'].map('{:.2f}%'.format)
    summary_df['annualized_roi'] = summary_df['annualized_roi'].map('{:.2f}%'.format)
    summary_df['impliedVolatility'] = (summary_df['impliedVolatility'] * 100).map('{:.2f}%'.format)
    summary_df['estimated_premium'] = summary_df['estimated_premium'].map('${:.2f}'.format)
    summary_df['break_even'] = summary_df['break_even'].map('${:.2f}'.format)
    summary_df['risk_score'] = summary_df['risk_score'].map('{:.1f}'.format)
    
    return summary_df.reset_index(drop=True)

def run_options_vol_screener(config_path="config.yaml"):
    """
    Runs the options volatility / cash secured puts screener.
    It reads parameters from config.yaml, connects to the database (read-only),
    and screens contracts for configured targets.
    """
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    db_path = config["database"]["path"]
    
    # 1. Strict concurrency check (Constraint 1: connect read-only)
    con = duckdb.connect(db_path, read_only=True)
    
    # Try to load target from config to avoid hardcoding (Constraint 0)
    opt_config = config.get("options_analysis", {})
    target_ticker = opt_config.get("ticker", "GLW")
    target_strike_val = opt_config.get("target_strike", 200.0)
    
    # We can also check if we can query portfolio table
    portfolio_tickers = []
    try:
        portfolio_tickers = con.execute("SELECT ticker, target_strike_price FROM portfolio WHERE target_strike_price > 0").fetchall()
    except Exception:
        pass
    con.close()
    
    print("\n--- RUNNING OPTIONS VOLATILITY / CASH-SECURED PUTS SCREENER ---")
    
    # First: Run for the configured options_analysis target (GLW $200)
    print(f"Targeting specific configured asset: {target_ticker} at strike ${target_strike_val}")
    results = analyze_cash_secured_puts(target_ticker, target_strike=target_strike_val)
    if results is not None:
        print("\nTOP 3 RECOMMENDED OPTIONS BY PREMIUM EFFICIENCY & RISK:")
        print(results.to_string())
    else:
        print("No results found.")
        
    # Second: Run for all monitored portfolio tickers
    if portfolio_tickers:
        print("\nScanning portfolio monitoring list for options opportunities:")
        for t, strike in portfolio_tickers:
            if t == target_ticker:
                continue # Already scanned
            print(f"\nScanning {t} for strike ${strike}...")
            res = analyze_cash_secured_puts(t, target_strike=strike)
            if res is not None:
                print(f"TOP RECOMMENDED CONTRACTS FOR {t}:")
                print(res.to_string())
            else:
                print(f"No suitable contracts found for {t} at strike ${strike}")

if __name__ == "__main__":
    run_options_vol_screener()
