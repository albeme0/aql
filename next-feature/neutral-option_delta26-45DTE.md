To evaluate candidates for a **Delta-Neutral Straddle or Strangle** strategy, we need to shift our focus entirely toward options mechanics.

Unlike the stock-trading scripts, a delta-neutral options engine needs two specific inputs:

1. **Historical/Realized Volatility ($RV$):** How much the stock *actually* moves.
2. **Implied Volatility ($IV$):** How much the options market is *pricing* it to move.

Our strategy edge relies on the **Implied Volatility Risk Premium (IVRP)**—the historical fact that options markets usually overestimate how wild a stock will actually behave. We want to find stocks where $IV > RV$, sell the over priced premium, and balance the stock delta to zero.

Because processing live options chains requires real-time data fields (like Greeks and specific expiration matrices), we can use `yfinance`'s built-in options methods to extract these metrics cleanly.

### Pre-requisites

Make sure you have `scipy` installed alongside your standard libraries, as we need it to calculate the exact Black-Scholes Greeks ($\Delta$, $\text{Vega}$, $\theta$) to choose our strikes:

```bash
pip install scipy

```

Here is the production-ready Python framework to screen for Delta-Neutral Strangle/Straddle candidates and pinpoint the exact optimal strikes and expirations.

```python
import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import scipy.stats as si
import warnings
warnings.filterwarnings('ignore')

# --- 1. Reusable Clean Financial Data Downloader ---
def get_clean_financial_data(ticker, start_date, end_date):
    """Downloads and prepares adjusted stock data from Yahoo Finance."""
    try:
        data = yf.download(ticker, start=start_date, end=end_date, progress=False)
        if data.empty:
            return None
        if isinstance(data.columns, pd.MultiIndex):
            if 'Adj Close' in data.columns.get_level_values(0):
                data = data['Adj Close'].to_frame(name='Close')
            elif 'Close' in data.columns.get_level_values(0):
                data = data['Close'].to_frame(name='Close')
        else:
            if 'Adj Close' in data.columns:
                data['Close'] = data['Adj Close']
                
        data = data[['Close']].copy()
        data = data.ffill().bfill()
        return data
    except Exception:
        return None

# --- 2. Black-Scholes Greek Calculator Engine ---
def calculate_option_delta(S, K, T, r, sigma, option_type="call"):
    """Calculates the exact Black-Scholes Delta for structural strike targeting."""
    if T <= 0 or sigma <= 0:
        return 0.5 if option_type == "call" else -0.5
    d1 = (np.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * np.sqrt(T))
    if option_type == "call":
        return float(si.norm.cdf(d1))
    else:
        return float(si.norm.cdf(d1) - 1)

# --- 3. Asset Screening & Optimization Engine ---
def evaluate_delta_neutral_candidates(tickers, target_dte=45, delta_target=0.16):
    """
    Evaluates a basket of stocks to find those with premium pricing edges (IV > RV)
    and extracts the optimal options chain matrix architecture.
    """
    end_date = datetime.now().strftime('%Y-%m-%d')
    start_date = (datetime.now() - timedelta(days=90)).strftime('%Y-%m-%d') # 90 days to capture recent RV
    risk_free_rate = 0.045 # Assume modern baseline 4.5% risk-free yield
    
    results = []
    
    print(f"📊 Scanning {len(tickers)} assets for Implied Volatility Risk Premiums...")
    
    for ticker in tickers:
        # A. Calculate Recent Realized Volatility
        df = get_clean_financial_data(ticker, start_date, end_date)
        if df is None or len(df) < 20:
            continue
            
        df['Returns'] = df['Close'].pct_change()
        realized_vol = df['Returns'].std() * np.sqrt(252) # Annualized RV
        current_price = float(df['Close'].iloc[-1])
        
        # B. Tap live options chains using yfinance Ticker extensions
        yf_ticker = yf.Ticker(ticker)
        try:
            expirations = yf_ticker.options
            if not expirations:
                continue
        except Exception:
            continue
            
        # Find the expiration date closest to our optimal structural target (e.g., 45 Days to Expiration)
        today = datetime.now()
        exp_dates = [datetime.strptime(e, "%Y-%m-%d") for e in expirations]
        dtes = [(e - today).days for e in exp_dates]
        
        # Filter for valid forward expirations
        valid_indices = [i for i, d in enumerate(dtes) if d >= 15]
        if not valid_indices:
            continue
            
        closest_idx = min(valid_indices, key=lambda i: abs(dtes[i] - target_dte))
        optimal_expiry_str = expirations[closest_idx]
        actual_dte = dtes[closest_idx]
        T = actual_dte / 365.25
        
        # C. Fetch Call and Put Matrices for the selected expiration
        opt_chain = yf_ticker.option_chain(optimal_expiry_str)
        calls = opt_chain.calls
        puts = opt_chain.puts
        
        if calls.empty or puts.empty:
            continue
            
        # D. Approximate Implied Volatility near At-The-Money (ATM)
        atm_call = calls.iloc[(calls['strike'] - current_price).abs().argsort()[:1]]
        implied_vol = float(atm_call['impliedVolatility'].values[0])
        
        # E. Core Edge Check: Is Implied Volatility overstating Realized Volatility?
        iv_rv_spread = implied_vol - realized_vol
        
        # F. Optimize Striking Targets based on the Delta-Neutral Target Rules
        # Target: ~16 Delta on each side for a Strangle (or 50 Delta for a Straddle)
        optimal_call_strike = None
        optimal_put_strike = None
        min_call_delta_diff = float('inf')
        min_put_delta_diff = float('inf')
        
        # Loop Calls to isolate the 16 Delta ceiling (~1 Standard Deviation Out-Of-The-Money)
        for _, row in calls.iterrows():
            strike = float(row['strike'])
            iv_strike = float(row['impliedVolatility']) if row['impliedVolatility'] > 0 else implied_vol
            delta = calculate_option_delta(current_price, strike, T, risk_free_rate, iv_strike, "call")
            
            diff = abs(delta - delta_target)
            if diff < min_call_delta_diff:
                min_call_delta_diff = diff
                optimal_call_strike = strike
                
        # Loop Puts to isolate the -16 Delta floor
        for _, row in puts.iterrows():
            strike = float(row['strike'])
            iv_strike = float(row['impliedVolatility']) if row['impliedVolatility'] > 0 else implied_vol
            delta = calculate_option_delta(current_price, strike, T, risk_free_rate, iv_strike, "put")
            
            diff = abs(delta - (-delta_target))
            if diff < min_put_delta_diff:
                min_put_delta_diff = diff
                optimal_put_strike = strike

        results.append({
            'Ticker': ticker,
            'Stock Price': round(current_price, 2),
            'Realized Vol (RV)%': round(realized_vol * 100, 1),
            'Implied Vol (IV)%': round(implied_vol * 100, 1),
            'IV-RV Edge%': round(iv_rv_spread * 100, 1),
            'Opt Expiry': optimal_expiry_str,
            'DTE': actual_dte,
            'Call Strike (OTM)': optimal_call_strike,
            'Put Strike (OTM)': optimal_put_strike
        })
        
    # Generate sorting profile matrix
    results_df = pd.DataFrame(results)
    if not results_df.empty:
        # Rank by premium edge: highest IV-RV spread wins (juiciest options to sell short)
        results_df = results_df.sort_values(by='IV-RV Edge%', ascending=False).reset_index(drop=True)
        
    return results_df

# --- Execution Matrix ---
if __name__ == "__main__":
    # Liquid options underlying basket
    options_basket = ["TSLA", "NVDA", "META", "AAPL", "AMD", "AMZN", "MSFT", "GOOGL"]
    
    # Run setup targeting a 45 DTE 1 Standard Deviation (16 Delta) Strangle setup
    ranked_options_df = evaluate_delta_neutral_candidates(options_basket, target_dte=45, delta_target=0.16)
    
    print("\n" + "="*95)
    print("🎯 DELTA-NEUTRAL STRANGLE SELECTION ENGINE (HIGHEST PREMIUM VOLATILITY EDGE FIRST)")
    print("="*95)
    if not ranked_options_df.empty:
        print(ranked_options_df.to_string(index=False))
    else:
        print("❌ Could not pull options parameters. Double-check market hours or data status connections.")
    print("="*95)
    print("\n💡 Strategy Implementation Rule:")
    print("  1. Look for a positive 'IV-RV Edge%'. If it's negative, the options are underpriced (do not sell).")
    print("  2. Selling the Call Strike and Put Strike simultaneously constructs a Delta-Neutral Strangle.")
    print("  3. Rebalance the underlying stock shares dynamically if the stock trends to lock Delta back at 0.")

```

---

### How this Architecture Chooses the Setup:

1. **Target Expiration (45 DTE):** The script optimizes around **45 days to expiration**. This is the standard quantitative sweet spot where options decay curves ($\theta$) start to accelerate rapidly, but before the directional risks of the final 14 days take over.
2. **OTM Range targeting via Greeks ($\pm 0.16$ Delta):** Instead of picking arbitrary percentages away from the stock price (like $\pm10\%$), the script uses the Black-Scholes formula to locate the **16 Delta** Call and Put. This automatically accounts for how expensive the stock is and places your options exactly $1$ standard deviation out-of-the-money.
3. **The Yield Filter (`IV-RV Edge%`):** This is your margin of safety. If a stock has an Implied Volatility of 50% but its actual Realized Volatility over the last quarter was only 35%, the market is overpaying for insurance. Selling this strangle gives you a highly structural probabilistic advantage.