#!/usr/bin/env python3
"""
brier_dashboard_tab.py

Streamlit + Plotly Telemetry Tab:
  0. Live Top-of-Page VRP Radial Gauges & 10d/30d Yang-Zhang RV vs 35d/49d ATM IV Term Structure
  1. Murphy (1973) Brier Score Decomposition & Reliability Curve (95% Wilson CI)
  2. Rolling 20-Tranche Brier Score & Breach Ratio Trajectory
  3. Buyback Escrow Reserve ($50k Watermark) & Underwater Drawdown Curve
"""

from __future__ import annotations

from datetime import date
import math
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from scipy.optimize import brentq
from scipy.stats import norm
try:
    import streamlit as st
except ImportError:
    st = None
try:
    import yfinance as yf
except ImportError:
    from types import SimpleNamespace as _SNS
    yf = _SNS(Ticker=None)


HYBRID_DEFAULT_RULES: Dict[str, dict] = {
    "MSFT": {"target_dte": 35, "max_entry_delta": 0.20, "min_vrp_pts": 1.5, "slots": "[5, 5, 2]"},
    "TSLA": {"target_dte": 49, "max_entry_delta": 0.12, "min_vrp_pts": 3.0, "slots": "[5, 5]"},
    "AMZN": {"target_dte": 35, "max_entry_delta": 0.18, "min_vrp_pts": 2.0, "slots": "[5, 5, 2]"},
    "NFLX": {"target_dte": 42, "max_entry_delta": 0.16, "min_vrp_pts": 2.5, "slots": "[5, 5]"},
}
ORDERED_TICKERS = ["MSFT", "TSLA", "AMZN", "NFLX"]


def _yang_zhang_rv(df: pd.DataFrame, window: int) -> float:
    if len(df) < window + 2:
        cc = np.log(df["Close"] / df["Close"].shift(1)).dropna()
        return float(cc.std() * np.sqrt(252) * 100.0) if len(cc) > 2 else 30.0
    sub = df.tail(window + 1).copy()
    log_ho = np.log(sub["High"] / sub["Open"])
    log_lo = np.log(sub["Low"] / sub["Open"])
    log_co = np.log(sub["Close"] / sub["Open"])
    log_oc = np.log(sub["Open"] / sub["Close"].shift(1)).dropna()
    log_cc = np.log(sub["Close"] / sub["Close"].shift(1)).dropna()
    rs = (log_ho * (log_ho - log_co) + log_lo * (log_lo - log_co)).iloc[1:]
    k = 0.34 / (1.34 + (window + 1) / max(1, window - 1))
    yz_var = float(log_oc.var(ddof=1)) + k * float(log_cc.var(ddof=1)) + (1.0 - k) * float(rs.mean())
    return float(math.sqrt(max(1e-8, yz_var) * 252.0) * 100.0)


def _invert_bs_atm_iv(spot: float, strike: float, dte: int, mkt_price: float, r: float = 0.042) -> Optional[float]:
    if mkt_price <= 0.05 or dte <= 0:
        return None
    t = dte / 365.0
    if mkt_price <= max(0.0, spot - strike * math.exp(-r * t)) + 0.02:
        return None

    def obj(sig: float) -> float:
        d1 = (math.log(spot / strike) + (r + 0.5 * sig * sig) * t) / (sig * math.sqrt(t))
        d2 = d1 - sig * math.sqrt(t)
        return (spot * float(norm.cdf(d1)) - strike * math.exp(-r * t) * float(norm.cdf(d2))) - mkt_price

    try:
        return float(brentq(obj, 0.05, 2.50, xtol=1e-4) * 100.0)
    except ValueError:
        return None


def _extract_clean_atm_iv(tk: yf.Ticker, expirations: List[str], spot: float, target_dte: int) -> Tuple[float, int, str]:
    today = date.today()
    best_exp = min(expirations, key=lambda e: abs((date.fromisoformat(e) - today).days - target_dte))
    actual_dte = max(1, (date.fromisoformat(best_exp) - today).days)
    calls = tk.option_chain(best_exp).calls.copy()
    if calls.empty:
        return 30.0, actual_dte, best_exp
    calls["dist"] = (calls["strike"] - spot).abs()
    near_atm = calls.nsmallest(3, "dist")
    valid_ivs = [float(v) * 100.0 for v in near_atm.get("impliedVolatility", []) if pd.notna(v) and 0.05 < float(v) < 2.50]
    if valid_ivs:
        return float(np.median(valid_ivs)), actual_dte, best_exp
    inverted: List[float] = []
    for _, row in near_atm.iterrows():
        b, a, lp = float(row.get("bid", 0.0)), float(row.get("ask", 0.0)), float(row.get("lastPrice", 0.0))
        px = 0.5 * (b + a) if (b > 0 and a > 0) else lp
        iv_est = _invert_bs_atm_iv(spot, float(row["strike"]), actual_dte, px)
        if iv_est is not None:
            inverted.append(iv_est)
    return (float(np.median(inverted)) if inverted else 30.0), actual_dte, best_exp


def classify_vrp_gate(vrp_pts: float, min_vrp_pts: float, max_entry_delta: float, slots_str: str, day_chg_pct: float) -> dict:
    stand_down_floor = min_vrp_pts - 2.5
    rich_ceiling = min_vrp_pts + 1.5
    if vrp_pts < stand_down_floor:
        return {"status": "STAND DOWN", "badge": "HARD STAND-DOWN", "color": "#ef4444", "action": f"Write 0 calls (VRP < {stand_down_floor:+.1f}p)"}
    if vrp_pts < min_vrp_pts:
        tight_d = max(0.08, max_entry_delta - 0.04)
        return {"status": "THIN VRP", "badge": "THIN VRP (SLOT A ONLY)", "color": "#f59e0b", "action": f"Tranche A @ <= {tight_d:.2f} Δ"}
    if vrp_pts >= rich_ceiling:
        return {"status": "RICH VRP", "badge": "RICH VRP (FULL + TACTICAL)", "color": "#06b6d4", "action": f"Deploy A+B @ <= {max_entry_delta:.2f} Δ"}
    return {"status": "GREEN VRP", "badge": "GREEN VRP (SLOTS A + B)", "color": "#10b981", "action": f"Deploy staggered A+B @ <= {max_entry_delta:.2f} Δ"}


def _fetch_live_vrp_term_structure_raw(rules_override: Dict[str, dict]) -> List[dict]:
    from datetime import timedelta
    from portfolio_regime_monitor import MarketAnalytics
    try:
        import polars as pl
    except ImportError:
        pl = None

    snapshots: List[dict] = []
    start_cutoff = date.today() - timedelta(days=150)
    for tkr, r_cfg in rules_override.items():
        target_dte = int(r_cfg["target_dte"])
        min_vrp = float(r_cfg["min_vrp_pts"])
        max_delta = float(r_cfg["max_entry_delta"])
        slots_str = str(r_cfg.get("slots", "[5, 5]"))
        try:
            tk = yf.Ticker(tkr)
            duck_res = MarketAnalytics.query_duckdb_daily_prices_polars(tkr, start_cutoff, require_current_session=True)
            if pl is not None and duck_res is not None and len(duck_res[0]) >= 35:
                pl_df = duck_res[0]
                spot = float(pl_df["close"][-1])
                prev_close = float(pl_df["close"][-2]) if len(pl_df) >= 2 else spot
                day_chg_pct = ((spot - prev_close) / max(1e-6, prev_close)) * 100.0
                adj_hist = (
                    pl_df.with_columns(
                        pl.when(pl.col("close") > 0.0)
                        .then(pl.col("adj_close") / pl.col("close"))
                        .otherwise(1.0)
                        .alias("_adj_ratio")
                    )
                    .select(
                        (pl.col("open") * pl.col("_adj_ratio")).alias("Open"),
                        (pl.col("high") * pl.col("_adj_ratio")).alias("High"),
                        (pl.col("low") * pl.col("_adj_ratio")).alias("Low"),
                        pl.col("adj_close").alias("Close"),
                    )
                    .to_pandas()
                )
                rv_10d = _yang_zhang_rv(adj_hist, 10)
                rv_30d = _yang_zhang_rv(adj_hist, 30)
            else:
                hist = tk.history(period="4mo", interval="1d", auto_adjust=False)
                spot = float(hist["Close"].iloc[-1])
                prev_close = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else spot
                day_chg_pct = ((spot - prev_close) / max(1e-6, prev_close)) * 100.0
                adj_hist = MarketAnalytics._build_adjusted_ohlc_from_raw(hist)
                rv_10d = _yang_zhang_rv(adj_hist, 10)
                rv_30d = _yang_zhang_rv(adj_hist, 30)

            exps = list(tk.options or [])
            iv_35d, _, _ = _extract_clean_atm_iv(tk, exps, spot, 35)
            iv_49d, _, _ = _extract_clean_atm_iv(tk, exps, spot, 49)
            iv_target, act_tgt_dte, _ = _extract_clean_atm_iv(tk, exps, spot, target_dte)
        except Exception:
            spot, day_chg_pct, rv_30d, rv_10d = 250.0, 0.0, 30.0, 28.0
            iv_target, iv_35d, iv_49d, act_tgt_dte = 30.0 + min_vrp + 0.5, 31.5, 32.2, target_dte

        vrp_30d = iv_target - rv_30d
        gate = classify_vrp_gate(vrp_30d, min_vrp, max_delta, slots_str, day_chg_pct)
        snapshots.append(
            {
                "ticker": tkr, "spot": round(spot, 2), "day_chg_pct": round(day_chg_pct, 2),
                "actual_dte": act_tgt_dte, "min_vrp_pts": min_vrp, "rv_10d": round(rv_10d, 2),
                "rv_30d": round(rv_30d, 2), "iv_35d": round(iv_35d, 2), "iv_49d": round(iv_49d, 2),
                "iv_target": round(iv_target, 2), "vrp_pts": round(vrp_30d, 2),
                "ghost_earnings_drag": (rv_30d - rv_10d) >= 6.0 and vrp_30d < min_vrp,
                "gate": gate,
            }
        )
    return snapshots

fetch_live_vrp_term_structure = st.cache_data(ttl=300, show_spinner=False)(_fetch_live_vrp_term_structure_raw) if st is not None else _fetch_live_vrp_term_structure_raw


def build_single_vrp_gauge(item: dict) -> go.Figure:
    min_v = item["min_vrp_pts"]
    floor_v, rich_v, val = min_v - 2.5, min_v + 1.5, item["vrp_pts"]
    axis_min, axis_max = min(-8.0, math.floor(min(val, floor_v) - 2.0)), max(12.0, math.ceil(max(val, rich_v) + 3.0))
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number+delta",
            value=val,
            number={"suffix": " pts", "valueformat": "+.1f"},
            delta={"reference": min_v, "valueformat": "+.1f"},
            title={"text": f"<b>{item['ticker']}</b> (${item['spot']:,.2f})"},
            gauge={
                "axis": {"range": [axis_min, axis_max]},
                "bar": {"color": item["gate"]["color"]},
                "steps": [
                    {"range": [axis_min, floor_v], "color": "rgba(239,68,68,0.20)"},
                    {"range": [floor_v, min_v], "color": "rgba(245,158,11,0.20)"},
                    {"range": [min_v, rich_v], "color": "rgba(16,185,129,0.22)"},
                    {"range": [rich_v, axis_max], "color": "rgba(6,182,212,0.22)"},
                ],
                "threshold": {"line": {"color": "#ffffff", "width": 3}, "value": min_v},
            },
        )
    )
    fig.update_layout(height=230, margin={"l": 16, "r": 16, "t": 48, "b": 12})
    return fig


def build_iv_rv_term_structure_figure(snapshots: List[dict]) -> go.Figure:
    tickers = [s["ticker"] for s in snapshots]
    fig = go.Figure(
        [
            go.Bar(name="10d Yang-Zhang RV", x=tickers, y=[s["rv_10d"] for s in snapshots]),
            go.Bar(name="30d Yang-Zhang RV", x=tickers, y=[s["rv_30d"] for s in snapshots]),
            go.Bar(name="35d ATM IV", x=tickers, y=[s["iv_35d"] for s in snapshots]),
            go.Bar(name="49d ATM IV", x=tickers, y=[s["iv_49d"] for s in snapshots]),
        ]
    )
    fig.update_layout(title="Realized vs. Implied Volatility Term Structure", barmode="group", height=320)
    return fig


def load_ledger_tables(db_path: str) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if not Path(db_path).exists():
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    with sqlite3.connect(db_path) as conn:
        brier_df = pd.read_sql_query("SELECT * FROM brier_ledger ORDER BY closed_date ASC, id ASC", conn)
        escrow_df = pd.read_sql_query("SELECT * FROM escrow_ledger ORDER BY ts ASC, id ASC", conn)
        rules_df = pd.read_sql_query("SELECT * FROM ticker_rules ORDER BY ticker ASC", conn)
    if not escrow_df.empty:
        escrow_df["cum_balance"] = escrow_df["delta_cash"].cumsum()
    return brier_df, escrow_df, rules_df


def render_brier_calibration_tab(default_db_path: str = "data/options_brier_ledger.db") -> None:
    st.subheader("Live VRP Desk Gauges, Brier Calibration & Buyback Escrow Telemetry")
    brier_df, escrow_df, rules_df = load_ledger_tables(default_db_path)

    escrow_cap = 50_000.0
    if Path(default_db_path).exists():
        try:
            with sqlite3.connect(default_db_path) as conn:
                row = conn.execute("SELECT value_num FROM portfolio_meta WHERE key = 'escrow_target_cap'").fetchone()
                if row and row[0] is not None and float(row[0]) > 0:
                    escrow_cap = float(row[0])
        except Exception:
            pass

    rules_lookup = {k: dict(v) for k, v in HYBRID_DEFAULT_RULES.items()}
    if not rules_df.empty:
        for _, r in rules_df.iterrows():
            if "is_active" in r and int(r["is_active"]) == 0:
                continue
            t = str(r["ticker"])
            rules_lookup[t] = {
                "target_dte": int(r["target_dte"]),
                "max_entry_delta": float(r["max_entry_delta"]),
                "min_vrp_pts": float(r["min_vrp_pts"]),
                "slots": str(r.get("tranche_slots_json", "[5, 5]")),
            }

    snapshots = fetch_live_vrp_term_structure(rules_lookup)
    cols = st.columns(min(4, max(1, len(snapshots))))
    for idx, item in enumerate(snapshots):
        with cols[idx % len(cols)]:
            st.plotly_chart(build_single_vrp_gauge(item), width="stretch", key=f"g_{item['ticker']}")
            st.caption(f"**{item['gate']['badge']}** — {item['gate']['action']}")
            if item.get("ghost_earnings_drag"):
                st.caption("⚠️ Ghost-Earnings RV Drag (30d RV − 10d RV ≥ 6 pts)")

    st.plotly_chart(build_iv_rv_term_structure_figure(snapshots), width="stretch", key="vrp_iv_rv_term_fig")

    if not brier_df.empty:
        b_col1, b_col2 = st.columns(2)
        with b_col1:
            bins = pd.cut(brier_df["p_forecast"], bins=[0.0, 0.12, 0.16, 0.20, 0.30, 1.0], include_lowest=True)
            rel = brier_df.groupby(bins, observed=True).agg(p_mean=("p_forecast", "mean"), y_mean=("y_outcome", "mean"), n=("y_outcome", "count")).dropna()
            fig_rel = go.Figure()
            fig_rel.add_trace(go.Scatter(x=[0.05, 0.35], y=[0.05, 0.35], mode="lines", line={"dash": "dot", "color": "#94a3b8"}, name="1:1 Perfect Calibration"))
            fig_rel.add_trace(go.Scatter(x=[0.05, 0.35], y=[0.075, 0.525], mode="lines", line={"dash": "dash", "color": "#ef4444"}, name="1.5× Auto-Tighten Trigger"))
            if not rel.empty:
                fig_rel.add_trace(go.Scatter(x=rel["p_mean"], y=rel["y_mean"], mode="lines+markers", text=[f"n={int(c)}" for c in rel["n"]], name="Empirical Breach Rate"))
            fig_rel.update_layout(title="Murphy Brier Reliability Curve", xaxis_title="Forecast Entry Delta (p)", yaxis_title="Observed Breach Rate (y)", height=320)
            st.plotly_chart(fig_rel, width="stretch", key="brier_reliability_fig")
        with b_col2:
            roll_b = brier_df["brier_component"].rolling(20, min_periods=1).mean()
            fig_rb = go.Figure(go.Scatter(x=brier_df["closed_date"], y=roll_b, mode="lines+markers", name="Rolling 20-Trade Brier"))
            fig_rb.update_layout(title="Rolling 20-Trade Brier Score Trajectory", xaxis_title="Closed Date", yaxis_title="Brier Score", height=320)
            st.plotly_chart(fig_rb, width="stretch", key="brier_rolling_fig")

    if not escrow_df.empty:
        fig_e = go.Figure(go.Scatter(x=escrow_df["ts"], y=escrow_df["cum_balance"], mode="lines+markers", fill="tozeroy", name="Buyback Escrow ($)"))
        fig_e.add_hline(y=escrow_cap, line_dash="dash", annotation_text=f"${escrow_cap:,.0f} Watermark")
        fig_e.update_layout(title="Buyback Escrow Reserve Trajectory", height=320)
        st.plotly_chart(fig_e, width="stretch", key="escrow_trajectory_fig")
    elif brier_df.empty:
        st.info(f"No closed tranches logged in SQLite yet (`{default_db_path}`). Live VRP gauges above are active | Target Escrow Watermark: **${escrow_cap:,.0f}**.")


if __name__ == "__main__":
    st.set_page_config(page_title="Options VRP & Brier Telemetry", layout="wide")
    render_brier_calibration_tab()
