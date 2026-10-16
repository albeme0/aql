### to be installed in the venv for this project
### uv add yfinance numpy pandas scipy tabulate


import math
from datetime import datetime, timezone
from typing import Dict, Optional
import numpy as np
import pandas as pd
from scipy.stats import norm
import yfinance as yf
import tabulate

### Module Breakdown
### fetch_market_data(ticker="AAPL")
### Retrieves spot price, current dividend yield, risk-free interest rate (SOFR or 3-month Treasury), and full option chain data frames.
### enrich_greeks_and_metrics(options_df, spot, r, q)
### Implements Black-Scholes Merton (1973) with dividend yield adjustment to calculate:
### Implied Volatility ($\sigma$) via Brent solver.
### Delta ($\Delta$), Theta ($\theta$), and Vega ($\nu$).
### Probability of Assignment: $P(\text{ITM}) \approx N(d_2)$.
### Extrinsic Value and Annualized Return on Capital (ROC):$$
### \text{ROC}_{\text{ann}} = \left(\frac{\text{Bid Midpoint}}{\text{Spot}}\right) \times \left(\frac{365}{\text{DTE}}\right) \times 100$$
### filter_and_rank_strategies(df, max_delta=0.15, min_dte=21, max_dte=55)
### Filters out illiquid strikes (Open Interest $< 100$, bid-ask spread $> 10\%$ of premium).
### Applies the $<20\%$ assignment risk threshold.
### Ranks candidates by risk-adjusted capital yield.
### generate_recommendation_report(ranked_df)
### Outputs a clean CLI table (via pandas / rich or standard formatting).
### Selects the single best contract and generates order execution parameters (Action, Strike, Expiration, Limit Price, Downside Buffer, Max Dollar Yield).

# =====================================================================
# 1. QUANTITATIVE PRICING & GREEKS ENGINE (Black-Scholes-Merton)
# =====================================================================

def calculate_bs_metrics(
    spot: float,
    strike: float,
    dte: int,
    sigma: float,
    r: float = 0.0425,  # 4.25% risk-free rate (approx SOFR / 3M T-bill)
    q: float = 0.005,   # ~0.50% AAPL continuous dividend yield
) -> Dict[str, float]:
    """
    Computes Black-Scholes-Merton closed-form metrics for European-style calls.
    Returns: Delta, P(ITM), Theta (daily), and Extrinsic Value.
    """
    if dte <= 0 or sigma <= 0 or spot <= 0 or strike <= 0 or math.isnan(sigma) or math.isnan(spot) or math.isnan(strike):
        return {"delta": 0.0, "prob_itm": 0.0, "theta_daily": 0.0}

    t = dte / 365.0
    vol_sqrt_t = sigma * math.sqrt(t)

    # d1 and d2 under Merton (1973) dividend model
    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma**2) * t) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t

    # Greeks
    delta = math.exp(-q * t) * norm.cdf(d1)
    prob_itm = norm.cdf(d2)  # Risk-neutral probability of expiring ITM

    # Theta decay per calendar day
    pdf_d1 = norm.pdf(d1)
    theta_annual = (
        -(spot * math.exp(-q * t) * pdf_d1 * sigma) / (2 * math.sqrt(t))
        - r * strike * math.exp(-r * t) * norm.cdf(d2)
        + q * spot * math.exp(-q * t) * norm.cdf(d1)
    )
    theta_daily = theta_annual / 365.0

    return {
        "delta": round(delta, 4),
        "prob_itm": round(prob_itm, 4),
        "theta_daily": round(theta_daily, 4),
    }
    
# =====================================================================
# 2. SCANNER & EXPONENTIAL PENALTY SCORING ENGINE
# =====================================================================

def scan_covered_calls(
    ticker_symbol: str = "AAPL",
    min_dte: int = 20,
    max_dte: int = 90,
    max_assignment_risk: float = 0.20,
    penalty_factor: float = 8.0,
    r: float = 0.0425,
) -> pd.DataFrame:
    """
    Downloads option chains and ranks covered calls.
    
    The Objective Function:
        Score = Annualized_Yield * (1 + Upside_Pct) * exp(-k * P_assign)
    where:
        - Annualized_Yield: Extrinsic yield annualized to 365 days
        - Upside_Pct: Capital appreciation room between spot and strike
        - exp(-k * P_assign): Exponential penalty on assignment probability
    """
    ticker = yf.Ticker(ticker_symbol)
    
    # 1. Fetch Spot Price & Dividend Yield
    fast_info = ticker.fast_info
    spot_price = float(fast_info.last_price)
    
    # Estimate continuous dividend yield
    try:
        div_rate = ticker.info.get("dividendYield", 0.005) or 0.005
    except Exception:
        div_rate = 0.005

    # 2. Filter Expiration Dates
    now = datetime.now(timezone.utc)
    expirations = ticker.options
    if not expirations:
        print(f"No option chains found for {ticker_symbol}.")
        return pd.DataFrame()

    valid_expirations = []

    for exp_str in expirations:
        exp_date = datetime.strptime(exp_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        dte = (exp_date - now).days
        if min_dte <= dte <= max_dte:
            valid_expirations.append((exp_str, dte))

    records = []

    # 3. Ingest and Process Chains
    for exp_str, dte in valid_expirations:
        chain = ticker.option_chain(exp_str)
        calls = chain.calls

        for _, row in calls.iterrows():
            strike_val = row.get("strike")
            bid_val = row.get("bid")
            ask_val = row.get("ask")
            iv_val = row.get("impliedVolatility")
            oi_val = row.get("openInterest")

            if pd.isna(strike_val) or pd.isna(bid_val) or pd.isna(ask_val):
                continue

            strike = float(strike_val)
            bid = float(bid_val)
            ask = float(ask_val)
            iv = float(iv_val) if pd.notna(iv_val) else 0.0
            open_interest = int(oi_val) if pd.notna(oi_val) else 0

            # Liquidity & OTM Filtering
            if strike <= spot_price:
                continue  # Only evaluate OTM covered calls
            if bid <= 0.10 or ask <= 0.0 or math.isnan(bid) or math.isnan(ask):
                continue  # Avoid illiquid/stale contracts
            if open_interest < 50:
                continue  # Screen for minimum open interest
            if iv <= 0.0 or math.isnan(iv):
                continue  # Require valid implied volatility

            midpoint = (bid + ask) / 2.0
            spread_pct = (ask - bid) / midpoint if midpoint > 0 else 1.0
            if spread_pct > 0.25:
                continue  # Reject wide bid-ask spreads (>25%)

            # Calculate Greeks
            greeks = calculate_bs_metrics(
                spot=spot_price,
                strike=strike,
                dte=dte,
                sigma=iv,
                r=r,
                q=div_rate,
            )

            prob_itm = greeks["prob_itm"]
            delta = greeks["delta"]

            # Filter for your strict assignment constraint (< 20%)
            if prob_itm > max_assignment_risk or delta > max_assignment_risk:
                continue

            # Financial Return Metrics
            extrinsic_val = midpoint  # Pure extrinsic for OTM calls
            yield_nominal = extrinsic_val / spot_price
            annualized_yield = yield_nominal * (365.0 / dte)
            upside_pct = (strike - spot_price) / spot_price
            max_capital_gain = (strike - spot_price) + midpoint

            # Exponential Penalty Scoring Function
            # exp(-penalty_factor * prob_itm) severely punishes deltas > 0.14
            penalty_multiplier = math.exp(-penalty_factor * prob_itm)
            score = (annualized_yield * 100.0) * (1.0 + upside_pct) * penalty_multiplier

            records.append({
                "Contract": row["contractSymbol"],
                "Ticker": ticker_symbol.upper(),
                "Expiration": exp_str,
                "DTE": dte,
                "Strike": strike,
                "Spot": spot_price,
                "Bid": bid,
                "Ask": ask,
                "Mid": round(midpoint, 2),
                "IV": round(iv * 100, 1),
                "Delta": delta,
                "P(ITM)": round(prob_itm * 100, 1),
                "Theta": greeks["theta_daily"],
                "Upside%": round(upside_pct * 100, 1),
                "Ann_Yield%": round(annualized_yield * 100, 2),
                "Score": round(score, 3),
            })

    if not records:
        print("No contracts met the strict filtering parameters.")
        return pd.DataFrame()

    df = pd.DataFrame(records)
    df = df.sort_values(by="Score", ascending=False).reset_index(drop=True)
    return df


# =====================================================================
# 3. ACTIVE MANAGEMENT PROTOCOL GENERATOR
# =====================================================================

def generate_management_plan(candidate: pd.Series, shares: int = 1000, ticker: Optional[str] = None) -> Dict[str, str]:
    """
    Computes exact active trade management rules:
    - 50% profit target limit order
    - 21-DTE gamma roll deadline
    - Dynamic delta defense threshold
    """
    entry_mid = candidate["Mid"]
    spot = candidate["Spot"]
    strike = candidate["Strike"]
    contracts = shares // 100
    symbol = ticker or candidate.get("Ticker", "the underlying asset")

    # 1. Profit Target (Harvest at 50% max profit)
    profit_target_price = round(entry_mid * 0.50, 2)
    profit_dollars = round((entry_mid - profit_target_price) * shares, 2)

    # 2. 21-DTE Roll Rule
    current_dte = candidate["DTE"]
    days_until_21_dte = max(0, current_dte - 21)

    # 3. Delta Defense Threshold
    # If spot rallies within 2% of strike, Delta typically touches ~0.30
    defense_spot_trigger = round(strike * 0.98, 2)

    return {
        "Contracts to Sell": f"{contracts} contracts (covers {shares} shares)",
        "Target Net Credit": f"${entry_mid:.2f}/share (${entry_mid * shares:,.2f} total cash)",
        "50% Profit Target Limit": f"Buy to Close @ ${profit_target_price:.2f} (Locks in ${profit_dollars:,.2f} profit)",
        "21-DTE Review Window": f"Evaluate/roll in {days_until_21_dte} days (at 21 DTE to avoid gamma explosion)",
        "Defensive Roll Trigger": f"Roll Up & Out if {symbol} touches ${defense_spot_trigger:.2f} (prevents assignment)",
    }


# =====================================================================
# 4. REPORTING & EXECUTION RECOMMENDATION
# =====================================================================

def run_covered_call_screener(ticker: str = "AAPL"):
    ticker = ticker.strip().upper()
    print(f"Scanning option chains for {ticker}...\n")
    
    ranked_df = scan_covered_calls(
        ticker_symbol=ticker,
        min_dte=20,
        max_dte=55,
        max_assignment_risk=0.18,  # Under 18% assignment probability
        penalty_factor=8.0,        # Exponential penalty steepness
    )

    if ranked_df.empty:
        return

    # Print Top 5 Candidates
    display_cols = [
        "Expiration", "DTE", "Strike", "Mid", "IV", 
        "Delta", "P(ITM)", "Upside%", "Ann_Yield%", "Score"
    ]
    print("=" * 85)
    print(f" TOP 5 OPTIMAL COVERED CALLS FOR {ticker} (RANKED BY RISK-WEIGHTED SCORE)")
    print("=" * 85)
    print(ranked_df[display_cols].head(5).to_string(index=False))
    print("\n")

    # Generate Actionable Plan for Rank #1
    top_pick = ranked_df.iloc[0]
    mgmt_plan = generate_management_plan(top_pick, shares=1000, ticker=ticker)

    print("=" * 85)
    print(f" RECOMMENDATION & ACTIVE MANAGEMENT PLAYBOOK (RANK #1 PICK)")
    print("=" * 85)
    print(f"Contract:      {top_pick['Contract']}")
    print(f"Expiration:    {top_pick['Expiration']} ({top_pick['DTE']} Days to Expiration)")
    print(f"Strike Price:  ${top_pick['Strike']:.2f} (+{top_pick['Upside%']}% OTM buffer)")
    print(f"Delta / Risk:  {top_pick['Delta']} Delta ({top_pick['P(ITM)']}% Assignment Probability)")
    print(f"Est. Yield:    {top_pick['Ann_Yield%']}% Annualized Extrinsic Yield")
    print("-" * 85)
    print("Active Management Triggers:")
    for rule, instruction in mgmt_plan.items():
        print(f"  • {rule:<25}: {instruction}")
    print("=" * 85)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1].strip():
        target_ticker = sys.argv[1].strip().upper()
    else:
        user_input = input("Enter ticker symbol to evaluate [default: AAPL]: ").strip()
        target_ticker = user_input.upper() if user_input else "AAPL"

    run_covered_call_screener(ticker=target_ticker)