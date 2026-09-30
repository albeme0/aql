import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd
from datetime import datetime
import yfinance as yf
import yaml
import duckdb
from scipy.stats import norm
from scipy.optimize import brentq


def bs_call_price(spot: float, strike: float, T: float, r: float, sigma: float) -> float:
    """Calculates standard Black-Scholes call option price."""
    d1 = (np.log(spot / strike) + (r + 0.5 * sigma**2) * T) / (sigma * np.sqrt(T))
    d2 = d1 - sigma * np.sqrt(T)
    return spot * norm.cdf(d1) - strike * np.exp(-r * T) * norm.cdf(d2)


def calculate_call_greeks(
    spot: float, 
    strike: float, 
    dte: int, 
    market_price: float, 
    reported_iv: float = 0.25, 
    r: float = 0.045
) -> dict:
    """
    Calculates Black-Scholes Call Delta, Implied Volatility, and Probability of Remaining Unassigned.
    Inverts the Black-Scholes formula using the actual option market price for robust results
    when exchange IV is zero, distorted, or unavailable out of hours.

    Parameters:
        spot (float): Current price of underlying stock.
        strike (float): Strike price of the call option.
        dte (int): Days to expiration.
        market_price (float): Mid or last traded price of the call option.
        reported_iv (float): Broker/exchange reported IV if available.
        r (float): Annualized risk-free interest rate (e.g. 0.045 for 4.5%).

    Returns:
        dict: {
            'delta': float (Call Delta, ~0.15 target),
            'prob_unassigned': float (Probability stock expires below strike, ~0.85),
            'iv': float (Implied volatility as decimal)
        }
    """
    if dte <= 0 or spot <= 0 or strike <= 0:
        return {'delta': 0.0, 'prob_unassigned': 1.0, 'iv': 0.0}

    T = max(dte, 1) / 365.0

    # Invert Black-Scholes to find true implied volatility from market price
    intrinsic_value = max(0.0, spot - strike * np.exp(-r * T))
    sigma = None
    if market_price > intrinsic_value and market_price < spot:
        try:
            sigma = brentq(lambda sig: bs_call_price(spot, strike, T, r, sig) - market_price, 0.01, 3.0)
        except Exception:
            sigma = None

    if sigma is None or np.isnan(sigma) or sigma <= 0.01:
        # Fallback to reported IV if valid, else reasonable default (25%)
        sigma = reported_iv if (reported_iv and reported_iv > 0.05 and reported_iv < 3.0) else 0.25

    d1 = (np.log(spot / strike) + (r + 0.5 * sigma**2) * T) / (sigma * np.sqrt(T))
    d2 = d1 - sigma * np.sqrt(T)

    # Call Delta: N(d1)
    call_delta = float(norm.cdf(d1))

    # Probability of remaining unassigned (Probability S_T < K at expiry): N(-d2) = 1 - N(d2)
    prob_unassigned = float(norm.cdf(-d2))

    return {
        'delta': call_delta,
        'prob_unassigned': prob_unassigned,
        'iv': sigma
    }


def evaluate_covered_call_d15_dte45(
    ticker_symbol: str,
    target_delta: float = 0.15,
    min_delta: float = 0.10,
    max_delta: float = 0.18,
    target_dte: int = 45,
    min_dte: int = 40,
    max_dte: int = 60,
    risk_free_rate: float = 0.045
) -> pd.DataFrame:
    """
    Evaluates Covered Call opportunities targeting:
      - Goal: Maximum repeatable annual income while leaving an ~85% probability the shares remain unassigned.
      - Delta: Target 0.15 Delta (between 0.10 and 0.18).
      - DTE: Target 45 days out (between 40 and 60 days).

    Parameters:
        ticker_symbol (str): Underlying stock ticker (e.g. 'AAPL', 'MSFT').
        target_delta (float): Ideal Delta target (default 0.15).
        min_delta (float): Minimum acceptable Delta (default 0.10).
        max_delta (float): Maximum acceptable Delta (default 0.18).
        target_dte (int): Ideal Days to Expiration (default 45).
        min_dte (int): Minimum Days to Expiration (default 40).
        max_dte (int): Maximum Days to Expiration (default 60).
        risk_free_rate (float): Annualized risk-free rate for Black-Scholes.

    Returns:
        pd.DataFrame: Ranked candidates with yields, prob of unassignment, and greeks.
    """
    ticker = yf.Ticker(ticker_symbol)

    # 1. Fetch current spot price
    try:
        spot_hist = ticker.history(period="5d")
        if spot_hist.empty:
            print(f"⚠️ No price history found for {ticker_symbol}")
            return None
        spot_price = float(spot_hist["Close"].iloc[-1])
    except Exception as e:
        print(f"❌ Error fetching spot price for {ticker_symbol}: {e}")
        return None

    # 2. Fetch available expirations
    try:
        expirations = ticker.options
    except Exception as e:
        print(f"❌ Failed to fetch option chains for {ticker_symbol}: {e}")
        return None

    if not expirations:
        print(f"⚠️ No options chains available for {ticker_symbol}.")
        return None

    today = datetime.now().date()
    eligible_contracts = []

    # 3. Filter expirations within the DTE window [min_dte, max_dte]
    valid_expirations = []
    for exp_str in expirations:
        exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
        dte = (exp_date - today).days
        if min_dte <= dte <= max_dte:
            valid_expirations.append((exp_str, dte))

    # Graceful fallback: if no expirations strictly in [40, 60], pick nearest expiration >= 25 DTE
    if not valid_expirations:
        all_dtes = [(exp_str, (datetime.strptime(exp_str, "%Y-%m-%d").date() - today).days) for exp_str in expirations]
        future_dtes = [item for item in all_dtes if item[1] >= 25]
        if future_dtes:
            closest_exp = min(future_dtes, key=lambda x: abs(x[1] - target_dte))
            print(f"ℹ️ No chains strictly between {min_dte}-{max_dte} DTE. Using nearest expiration: {closest_exp[0]} ({closest_exp[1]} DTE)")
            valid_expirations.append(closest_exp)
        else:
            print(f"⚠️ No suitable expirations found for {ticker_symbol}.")
            return None

    # 4. Scan Call options for each eligible expiration
    for exp_str, dte in valid_expirations:
        try:
            chain = ticker.option_chain(exp_str)
            calls = chain.calls
        except Exception:
            continue

        if calls.empty:
            continue

        # Look for Out-Of-The-Money (OTM) Calls (strike >= spot)
        otm_calls = calls[calls['strike'] >= spot_price].copy()
        if otm_calls.empty:
            continue

        for _, row in otm_calls.iterrows():
            strike = float(row['strike'])
            bid = float(row.get('bid', 0.0) or 0.0)
            ask = float(row.get('ask', 0.0) or 0.0)
            last_price = float(row.get('lastPrice', 0.0) or 0.0)
            raw_iv = float(row.get('impliedVolatility', 0.0) or 0.0)

            # Execution pricing: Mid-price with lastPrice fallback
            mid_price = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else last_price
            if mid_price <= 0.05:
                continue

            # Compute Black-Scholes Delta and Probability of Remaining Unassigned
            greeks = calculate_call_greeks(
                spot=spot_price,
                strike=strike,
                dte=dte,
                market_price=mid_price,
                reported_iv=raw_iv,
                r=risk_free_rate
            )
            delta = greeks['delta']
            prob_unassigned = greeks['prob_unassigned']
            calc_iv = greeks['iv']

            # Filter for target Delta band [min_delta, max_delta] (10 to 18 Delta)
            if min_delta <= delta <= max_delta:
                # Key Covered Call Metrics
                premium = mid_price
                static_yield = (premium / spot_price) * 100.0            # Unconditional cash yield if stock stays flat
                annualized_income = static_yield * (365.0 / dte)        # Repeatable annualized yield from premium alone
                upside_to_strike = ((strike - spot_price) / spot_price) * 100.0  # Capital gain if called away
                max_return_if_assigned = static_yield + upside_to_strike        # Total max return if assigned
                annualized_max_return = max_return_if_assigned * (365.0 / dte)
                breakeven = spot_price - premium

                # Efficiency Score:
                # Prioritizes maximum repeatable annual income, with slight penalty for distance from 15D and 45DTE
                delta_distance = abs(delta - target_delta)
                dte_distance = abs(dte - target_dte)
                efficiency_score = annualized_income / (1.0 + 8.0 * delta_distance + 0.01 * dte_distance)

                eligible_contracts.append({
                    'ticker': ticker_symbol,
                    'spot_price': round(spot_price, 2),
                    'expiration': exp_str,
                    'dte': dte,
                    'strike': strike,
                    'bid': round(bid, 2),
                    'ask': round(ask, 2),
                    'mid_premium': round(premium, 2),
                    'delta': round(delta, 3),
                    'prob_unassigned_pct': round(prob_unassigned * 100.0, 1),
                    'static_yield_pct': round(static_yield, 2),
                    'annualized_income_pct': round(annualized_income, 2),
                    'upside_potential_pct': round(upside_to_strike, 2),
                    'max_return_pct': round(max_return_if_assigned, 2),
                    'annualized_max_pct': round(annualized_max_return, 2),
                    'breakeven': round(breakeven, 2),
                    'iv_pct': round(calc_iv * 100.0, 1),
                    'efficiency_score': round(efficiency_score, 2)
                })

    if not eligible_contracts:
        print(f"⚠️ No contracts found matching Delta [{min_delta:.2f}-{max_delta:.2f}] and DTE [{min_dte}-{max_dte}].")
        return None

    df_results = pd.DataFrame(eligible_contracts)
    # Sort primarily by efficiency score
    df_results = df_results.sort_values(by='efficiency_score', ascending=False).reset_index(drop=True)
    return df_results


def run_covered_call_screener(config_path="config.yaml", target_ticker: str = None):
    """
    Runs the Covered Call 15 Delta / 45 DTE screener across configured or portfolio tickers.
    """
    config = {}
    if os.path.exists(config_path):
        with open(config_path, "r") as f:
            config = yaml.safe_load(f)

    db_path = config.get("database", {}).get("path", "aql.duckdb")
    risk_free = config.get("backtest", {}).get("cash_yield", 0.045)

    tickers_to_scan = []
    if target_ticker:
        tickers_to_scan = [target_ticker.upper()]
    else:
        # Check portfolio config
        portfolio_items = config.get("portfolio", [])
        if portfolio_items:
            tickers_to_scan = [item["ticker"] for item in portfolio_items]

        # Or read from portfolio table in DuckDB (in read_only mode)
        if not tickers_to_scan and os.path.exists(db_path):
            try:
                con = duckdb.connect(db_path, read_only=True)
                rows = con.execute("SELECT DISTINCT ticker FROM portfolio").fetchall()
                tickers_to_scan = [r[0] for r in rows if r[0]]
                con.close()
            except Exception:
                pass

        # Fallback watchlist
        if not tickers_to_scan:
            tickers_to_scan = ["AAPL", "NVDA", "MSFT", "GOOGL", "AMZN"]

    print("\n" + "=" * 88)
    print("🎯 COVERED CALL SCREENER: TARGET 15 DELTA | 45 DTE (~85% UNASSIGNED PROBABILITY)")
    print("=" * 88)
    print(f"Filters: Delta [0.10 - 0.18] | DTE [40 - 60] | Risk-Free Rate: {risk_free * 100:.1f}%\n")

    summary_list = []
    for ticker in tickers_to_scan:
        print(f"🔍 Screening Covered Calls for {ticker}...")
        df = evaluate_covered_call_d15_dte45(
            ticker_symbol=ticker,
            target_delta=0.15,
            min_delta=0.10,
            max_delta=0.18,
            target_dte=45,
            min_dte=40,
            max_dte=60,
            risk_free_rate=risk_free
        )

        if df is not None and not df.empty:
            best = df.iloc[0]
            summary_list.append(best)
            print(f"  ✅ Top Contract for {ticker}: Exp {best['expiration']} ({best['dte']} DTE) | Strike ${best['strike']}")
            print(f"     Delta: {best['delta']} | Prob Unassigned: {best['prob_unassigned_pct']}% | Premium: ${best['mid_premium']}")
            print(f"     Annualized Income: {best['annualized_income_pct']}% | Max Return: {best['max_return_pct']}% (Ann: {best['annualized_max_pct']}%)")
        else:
            print(f"  ❌ No suitable 15D/45DTE contracts found for {ticker}.")

    if summary_list:
        summary_df = pd.DataFrame(summary_list)[[
            'ticker', 'spot_price', 'expiration', 'dte', 'strike', 
            'mid_premium', 'delta', 'prob_unassigned_pct', 
            'static_yield_pct', 'annualized_income_pct', 'max_return_pct'
        ]]
        print("\n" + "=" * 88)
        print("🏆 SUMMARY: BEST COVERED CALL CANDIDATES (TARGET 15 DELTA / 45 DTE)")
        print("=" * 88)
        print(summary_df.to_string(index=False))
        return summary_df

    return None


if __name__ == "__main__":
    ticker_arg = sys.argv[1] if len(sys.argv) > 1 else None
    run_covered_call_screener(target_ticker=ticker_arg)
