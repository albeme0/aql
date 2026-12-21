#!/usr/bin/env python3
"""
app.py

Unified Streamlit Entrypoint mounting all 3 Covered Option & High-Basis Wheel tabs
for Alb Quant Lab (AQL):
  Tab 1: Live VRP Desk Gauges, Brier Calibration & Buyback Escrow Telemetry
  Tab 2: Tax-Equivalence Up-and-Out Roll & High-Basis Wheel Evaluator
  Tab 3: 2D (Entry Delta x Min VRP) VectorBT Plateau Surface Optimizer
"""

from __future__ import annotations

import os
try:
    import streamlit as st
except ImportError:
    st = None

from brier_dashboard_tab import render_brier_calibration_tab
from optimize_vrp_delta_surface import render_parameter_surface_tab
from portfolio_manager import ensure_portfolio_manager_schema, list_portfolio_holdings
from roll_evaluator_tab import render_tax_roll_evaluator_tab


def render_options_wheel_suite(db_path: str = "data/options_brier_ledger.db") -> None:
    ensure_portfolio_manager_schema(db_path)

    with st.sidebar:
        st.markdown("### 6,000-Share Core + Wheel Book")
        holdings_df = list_portfolio_holdings(db_path, verbose=False)
        if not holdings_df.empty:
            st.dataframe(holdings_df[["ticker", "policy", "shares_owned", "tier_slots", "dte"]], hide_index=True, width="stretch")

    tab_vrp, tab_roll, tab_surf = st.tabs(
        [
            "📡 Live VRP, Brier & Escrow",
            "🔄 Tax-Equivalence Roll & Wheel",
            "🏔️ 2D Delta × VRP Surface",
        ]
    )
    with tab_vrp:
        render_brier_calibration_tab(default_db_path=db_path)
    with tab_roll:
        render_tax_roll_evaluator_tab(default_db_path=db_path)
    with tab_surf:
        render_parameter_surface_tab(default_db_path=db_path)


if __name__ == "__main__":
    st.set_page_config(page_title="AQL — Covered Option & Wheel Engine", layout="wide")
    render_options_wheel_suite(os.getenv("OPTIONS_DB_PATH", "data/options_brier_ledger.db"))
