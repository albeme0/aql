# Analyze_cash_secured_puts
Here is a professional, production-grade Python script designed to act as your modular screening engine. 
It utilizes `yfinance` to pull live data, filters for cash-secured puts targeting your exact $200 acquisition price,
handles annualized metrics dynamically, and factors in risk via a composite score.

### Prerequisites

Make sure you have `yfinance`, `pandas`, and `numpy` installed:

```bash
pip install yfinance pandas numpy

```

### The Code

```python
import numpy as np
import pandas as pd
from datetime import datetime
import yfinance as yf

def analyze_cash_secured_puts(ticker_symbol, target_strike=200):
    """
    Fetches the live options chain for a given ticker, analyzes cash-secured puts
    at a specific strike price across all expirations, and evaluates ROI and Risk.
    """
    ticker = yf.Ticker(ticker_symbol)
    
    # 1. Fetch current underlying spot price
    try:
        # Fetching latest close or fast_info price
        spot_price = ticker.history(period="1d")["Close"].iloc[-1]
    except Exception as e:
        print(f"Error fetching spot price for {ticker_symbol}: {e}")
        return None
        
    print(f"Analyzing {ticker_symbol} | Current Spot Price: ${spot_price:.2f} | Target Strike: ${target_strike}")
    print("-" * 80)
    
    expirations = ticker.options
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

    # 4. Quantitative Analysis Calculations
    df['absolute_roi'] = (df['estimated_premium'] / target_strike) * 100
    df['annualized_roi'] = df['absolute_roi'] * (365 / df['dte'])
    df['break_even'] = target_strike - df['estimated_premium']
    df['safety_margin_pct'] = ((spot_price - df['break_even']) / spot_price) * 100

    # 5. Risk Assessment Logic
    # Risk increases with duration (Time/Macro risk) and higher Implied Volatility (IV)
    # Vega sensitivity scales up our vulnerability to a sudden contraction in premium pricing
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

# --- Execution ---
if __name__ == "__main__":
    ticker = "GLW"
    target_strike_price = 200
    
    results = analyze_cash_secured_puts(ticker, target_strike=target_strike_price)
    
    if results is not None:
        print("\nTOP 3 RECOMMENDED OPTIONS BY PREMIUM EFFICIENCY & RISK:")
        print(results.to_string())

```

### Architecture Details: How the Script Replicates the Analysis

* **The Mid-Price Correction:** Options data from `yfinance` can capture stale `lastPrice` values during fast-moving market hours. The script dynamically creates a `mid_price` column using $(\text{Bid} + \text{Ask}) / 2$ to verify you are getting real-time market valuations.
* **Annualization Mechanism:** The script replicates the exact math we did manually. It isolates `dte` (Days to Expiration) dynamically based on today's system date and prints out the exact `annualized_roi` to find structural edge.
* **The Composite Risk Engine:** It weights risk proportionally. It applies a $40\%$ weight to time duration (longer time = more macro uncertainty) and a $60\%$ weight to the contract's explicit Implied Volatility (`impliedVolatility`), ensuring you don't accidentally take on hyper-extended contracts without being compensated via premium yield. Use this output to instantly isolate the sweet spot on the chain.