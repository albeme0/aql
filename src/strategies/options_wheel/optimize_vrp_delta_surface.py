#!/usr/bin/env python3
"""
optimize_vrp_delta_surface.py

2D `(Entry Delta x Min VRP)` Parameter Surface Optimizer with 3x3 Neighborhood
Plateau Smoothing (`scipy.ndimage.uniform_filter`) and Streamlit Interactive Tab.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import os
import sqlite3
from typing import Dict, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from scipy.ndimage import uniform_filter

from backtest_vbt_covered_calls import (
    LEG_FRICTION_PER_CONTRACT,
    fetch_5yr_backtest_dataset,
    solve_otm_strike_for_delta,
)

try:
    import streamlit as st
except ImportError:
    st = None


DELTA_GRID = np.array([0.08, 0.10, 0.12, 0.14, 0.16, 0.18, 0.20, 0.22, 0.24])
VRP_GRID = np.array([-2.0, -1.0, 0.0, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0])


def run_2d_surface_sweep_for_ticker(
    ticker: str,
    panel: pd.DataFrame,
    target_dte: int = 35,
    contracts: int = 10,
    wheel_ok: bool = False,
) -> Tuple[dict, np.ndarray, np.ndarray]:
    closes = panel["Close"].to_numpy(dtype=float)
    ivs = panel["ATM_IV"].to_numpy(dtype=float)
    vrps = panel["VRP_PTS"].to_numpy(dtype=float)
    fridays = np.where(panel.index.weekday == 4)[0]

    cache: Dict[Tuple[int, float], Tuple[float, float]] = {}
    for fi in fridays:
        for dv in DELTA_GRID:
            k, p, _ = solve_otm_strike_for_delta(closes[fi], float(dv), target_dte, ivs[fi], 0.0)
            cache[(int(fi), float(dv))] = (k, p)

    raw_net = np.zeros((len(VRP_GRID), len(DELTA_GRID)), dtype=float)
    n_years = max(1.0, (panel.index[-1] - panel.index[0]).days / 365.25)

    for ri, vg in enumerate(VRP_GRID):
        for ci, dv in enumerate(DELTA_GRID):
            gross_c, rescue_d, fric_c, free_idx = 0.0, 0.0, 0.0, 0
            for fi in fridays:
                if fi < free_idx or vrps[fi] < vg:
                    continue
                k, p = cache[(int(fi), float(dv))]
                exp_i = min(len(closes) - 1, fi + int(target_dte * 5 / 7))
                gross_c += p * contracts * 100.0
                fric_c += contracts * LEG_FRICTION_PER_CONTRACT
                max_s = float(np.max(closes[fi : exp_i + 1]))
                if max_s >= k * 1.015:
                    if not wheel_ok:
                        overshoot = max(0.0, closes[exp_i] - k) + 0.35 * max(0.0, max_s - k)
                        rescue_d += overshoot * contracts * 100.0
                        fric_c += contracts * LEG_FRICTION_PER_CONTRACT
                    free_idx = exp_i + 5
                else:
                    fric_c += contracts * LEG_FRICTION_PER_CONTRACT
                    free_idx = fi + max(10, int(target_dte * 0.38))
            raw_net[ri, ci] = (gross_c - rescue_d - fric_c - (0.50 * rescue_d if not wheel_ok else 0.0)) / n_years

    smoothed = uniform_filter(raw_net, size=3, mode="nearest")
    br, bc = divmod(int(np.argmax(smoothed)), smoothed.shape[1])
    opt = {
        "ticker": ticker,
        "opt_min_vrp": float(VRP_GRID[br]),
        "opt_max_delta": float(DELTA_GRID[bc]),
        "plateau_annual_score_usd": round(float(smoothed[br, bc]), 0),
    }
    return opt, raw_net, smoothed


def apply_optima_to_sqlite(db_path: str, optima: Dict[str, dict]) -> None:
    now_iso = datetime.utcnow().isoformat()
    with sqlite3.connect(db_path) as conn:
        for tkr, o in optima.items():
            conn.execute(
                "UPDATE ticker_rules SET max_entry_delta = ?, min_vrp_pts = ?, updated_at = ? WHERE ticker = ?",
                (o["opt_max_delta"], o["opt_min_vrp"], now_iso, tkr),
            )


def render_parameter_surface_tab(default_db_path: str = "options_brier_ledger.db") -> None:
    if st is None:
        return
    st.subheader("2D (Entry Delta × Min VRP) Plateau Surface Optimizer")
    c1, c2, c3 = st.columns([1.5, 1.2, 1.5])
    with c1:
        tkr = st.selectbox("Select Ticker Surface", ["MSFT", "TSLA", "AMZN", "NFLX", "ANET", "ARM"], key="surf_tkr")
    with c2:
        yrs = st.slider("Backtest Lookback (Years)", 2, 5, 5, key="surf_yrs")
    with c3:
        dte = st.selectbox("Cycle Tenor (DTE)", [35, 42, 49], index=0 if tkr in ("MSFT", "AMZN") else (1 if tkr in ("NFLX", "ANET") else 2), key="surf_dte")

    if st.button("Run 108-Cell 3×3 Plateau Sweep", type="primary", key="surf_run_btn"):
        with st.spinner(f"Simulating {yrs}Y split-adjusted surface for {tkr}..."):
            panels = fetch_5yr_backtest_dataset(tickers=(tkr,), years=yrs)
            opt, _, smoothed = run_2d_surface_sweep_for_ticker(tkr, panels[tkr], target_dte=dte, wheel_ok=tkr in ("ANET", "ARM"))
        st.success(f"Plateau Winner for **{tkr}** ({dte} DTE): **Max Entry Δ `{opt['opt_max_delta']:.2f}`** | **Min VRP Gate `{opt['opt_min_vrp']:+.1f} pts`**")
        fig = go.Figure(
            data=go.Heatmap(
                z=smoothed,
                x=[f"{d:.2f} Δ" for d in DELTA_GRID],
                y=[f"{v:+.1f}p" for v in VRP_GRID],
                colorscale="Viridis",
                colorbar={"title": "Plateau Utility ($/yr)"},
            )
        )
        fig.update_layout(title=f"{tkr} 3×3 Smoothed Plateau Utility Heatmap", xaxis_title="Max Entry Delta", yaxis_title="Min VRP Gate (Vol Pts)", height=460)
        st.plotly_chart(fig, width="stretch", key="surf_heatmap_fig")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="2D (Entry Delta x Min VRP) Plateau Surface Optimizer")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--apply-db", action="store_true")
    ap.add_argument("--db", default=os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db"))
    args = ap.parse_args()

    panels = fetch_5yr_backtest_dataset(years=args.years)
    dtes = {"MSFT": 35, "TSLA": 49, "AMZN": 35, "NFLX": 42}
    optima = {}
    for tkr, panel in panels.items():
        opt, _, _ = run_2d_surface_sweep_for_ticker(tkr, panel, target_dte=dtes.get(tkr, 35))
        optima[tkr] = opt
        print(opt)
    if args.apply_db:
        apply_optima_to_sqlite(args.db, optima)
