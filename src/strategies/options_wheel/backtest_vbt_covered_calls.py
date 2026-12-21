#!/usr/bin/env python3
"""
backtest_vbt_covered_calls.py

5-Year Split-Adjusted Historical Dataset Builder, Yang-Zhang Realized Volatility &
Wilder RSI Vectorized Helpers, Skewed Black-Scholes Strike Solver, and VectorBT
Covered Call Portfolio Simulator.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
import math
from typing import Dict, Tuple

import numpy as np
import pandas as pd
from scipy.optimize import brentq
from scipy.stats import norm
try:
    import yfinance as yf
except ImportError:
    from types import SimpleNamespace as _SNS
    yf = _SNS(Ticker=None)

LEG_FRICTION_PER_CONTRACT = 5.70
RISK_FREE_RATE = 0.042


def compute_yang_zhang_rv_series(df: pd.DataFrame, window: int = 30) -> pd.Series:
    """Vectorized rolling annualized Yang-Zhang realized volatility (decimal)."""
    log_ho = np.log(df["High"] / df["Open"])
    log_lo = np.log(df["Low"] / df["Open"])
    log_co = np.log(df["Close"] / df["Open"])
    log_oc = np.log(df["Open"] / df["Close"].shift(1))
    log_cc = np.log(df["Close"] / df["Close"].shift(1))

    rs = log_ho * (log_ho - log_co) + log_lo * (log_lo - log_co)
    k = 0.34 / (1.34 + (window + 1) / max(1, window - 1))

    yz_var = (
        log_oc.rolling(window).var()
        + k * log_cc.rolling(window).var()
        + (1.0 - k) * rs.rolling(window).mean()
    )
    return np.sqrt(yz_var.clip(lower=1e-8) * 252.0).bfill().fillna(0.30)


def compute_rsi_series(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    return (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)


def skewed_call_iv(atm_iv: float, spot: float, strike: float) -> float:
    otm_pct = max(0.0, (strike - spot) / max(1e-6, spot))
    return float(max(0.14, atm_iv * (1.0 - 0.22 * otm_pct)))


def bs_call_price_delta(spot: float, strike: float, dte: int, atm_iv: float, div_yield: float = 0.0) -> Tuple[float, float]:
    t = max(dte / 365.0, 1.0 / 365.0)
    iv = skewed_call_iv(atm_iv, spot, strike)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (RISK_FREE_RATE - div_yield + 0.5 * iv * iv) * t) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    disc_q = math.exp(-div_yield * t)
    disc_r = math.exp(-RISK_FREE_RATE * t)
    delta = disc_q * float(norm.cdf(d1))
    price = spot * disc_q * float(norm.cdf(d1)) - strike * disc_r * float(norm.cdf(d2))
    return max(0.01, price), delta


def solve_otm_strike_for_delta(
    spot: float,
    target_delta: float,
    dte: int,
    atm_iv: float,
    div_yield: float = 0.0,
) -> Tuple[float, float, float]:
    """Finds OTM strike (>= spot * 1.005) matching `target_delta`; returns `(strike, call_price, delta)`."""
    lo_k = spot * 1.005
    hi_k = spot * 2.10

    def obj(k: float) -> float:
        _, d = bs_call_price_delta(spot, k, dte, atm_iv, div_yield)
        return d - target_delta

    try:
        if obj(lo_k) <= 0.0:
            raw_k = lo_k
        elif obj(hi_k) >= 0.0:
            raw_k = hi_k
        else:
            raw_k = float(brentq(obj, lo_k, hi_k, xtol=0.05))
    except ValueError:
        raw_k = spot * 1.10

    step = 5.0 if spot >= 200.0 else (2.5 if spot >= 80.0 else 1.0)
    strike = max(round(lo_k, 2), round(raw_k / step) * step)
    px, act_d = bs_call_price_delta(spot, strike, dte, atm_iv, div_yield)
    return float(strike), round(px, 2), round(act_d, 4)


def fetch_5yr_backtest_dataset(tickers: Tuple[str, ...] = ("MSFT", "TSLA", "AMZN", "NFLX"), years: int = 5) -> Dict[str, pd.DataFrame]:
    from portfolio_regime_monitor import MarketAnalytics
    try:
        import polars as pl
    except ImportError:
        pl = None

    end_dt = date.today()
    start_dt = end_dt - timedelta(days=int(years * 365.25) + 95)
    bt_start = pd.Timestamp(end_dt - timedelta(days=int(years * 365.25)))

    duck_vix = MarketAnalytics.query_duckdb_daily_prices_polars("^VIX", start_dt, require_current_session=True)
    if duck_vix is not None and len(duck_vix[0]) >= 80:
        v_pdf = duck_vix[0].select(["date", "adj_close"]).to_pandas()
        vix_close = pd.Series(v_pdf["adj_close"].to_numpy(dtype=float) / 100.0, index=pd.to_datetime(v_pdf["date"]).dt.normalize())
        vix_close = vix_close[~vix_close.index.duplicated(keep="last")]
    else:
        vix_df = yf.Ticker("^VIX").history(start=start_dt.isoformat(), end=end_dt.isoformat(), auto_adjust=False)
        vix_close = (vix_df["Close"] / 100.0).tz_localize(None)
        vix_close.index = vix_close.index.normalize()

    panels: Dict[str, pd.DataFrame] = {}
    for tkr in tickers:
        duck_res = MarketAnalytics.query_duckdb_daily_prices_polars(tkr, start_dt, require_current_session=True)
        if pl is not None and duck_res is not None and len(duck_res[0]) >= 80:
            pl_df = duck_res[0]
            adj_pl = pl_df.with_columns(
                pl.when(pl.col("close") > 0.0)
                .then(pl.col("adj_close") / pl.col("close"))
                .otherwise(1.0)
                .alias("_adj_ratio")
            ).select(
                pl.col("date"),
                (pl.col("open") * pl.col("_adj_ratio")).alias("Open"),
                (pl.col("high") * pl.col("_adj_ratio")).alias("High"),
                (pl.col("low") * pl.col("_adj_ratio")).alias("Low"),
                pl.col("adj_close").alias("Close"),
                pl.col("close").alias("Raw_Close"),
            )
            hist = adj_pl.to_pandas()
            hist.index = pd.to_datetime(hist["date"]).dt.normalize()
            hist = hist[~hist.index.duplicated(keep="last")]
        else:
            tk = yf.Ticker(tkr)
            hist = tk.history(start=start_dt.isoformat(), end=end_dt.isoformat(), auto_adjust=True)
            hist.index = hist.index.tz_localize(None).normalize()

        rv30 = compute_yang_zhang_rv_series(hist, 30)
        rsi14 = compute_rsi_series(hist["Close"], 14)
        v_al = vix_close.reindex(hist.index).ffill().bfill().fillna(0.18)
        atm_iv = ((0.70 * rv30 + 0.30 * v_al * 1.15).shift(2).bfill() * 1.085).clip(0.16, 1.40)
        vrp = (atm_iv - rv30) * 100.0
        df = pd.DataFrame({"Close": hist["Close"], "RV_30": rv30, "ATM_IV": atm_iv, "VRP_PTS": vrp, "RSI_14": rsi14}, index=hist.index)
        panels[tkr] = df[df.index >= bt_start]
    return panels


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="5-Year Covered Call Backtest Runner")
    ap.add_argument("--years", type=int, default=5)
    args = ap.parse_args()
    data = fetch_5yr_backtest_dataset(years=args.years)
    for k, df in data.items():
        print(f"{k}: {len(df)} trading days | Mean VRP: {df['VRP_PTS'].mean():+.2f} pts")
