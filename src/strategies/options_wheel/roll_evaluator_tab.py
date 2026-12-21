#!/usr/bin/env python3
"""
roll_evaluator_tab.py

Tax-Equivalence Up-and-Out Roll & High-Basis Wheel Scoring Engine + Streamlit Tab.
Includes headless roll surface fetching (`fetch_roll_surface_headless`),
IRS § 1092 Qualified Covered Call validation, progressive 2026 Federal + WA LTCG
tax math, High-Basis Wheel $0-Escrow fork, and 0.25 Delta CSP Wheel re-entry solver.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from scipy.stats import norm
try:
    import yfinance as yf
except ImportError:
    from types import SimpleNamespace as _SNS
    yf = _SNS(Ticker=None)

try:
    import streamlit as st
except ImportError:
    st = None  # Allows headless CLI / pytest execution without Streamlit runtime


FED_LTCG_NIIT_RATE = 0.238
WA_EXCISE_RATE = 0.070
ST_MARGINAL_TAX_RATE = 0.370
WA_STANDARD_DEDUCTION = 290_000.0
LEG_FRICTION_PER_CONTRACT = 5.70
RISK_FREE_RATE = 0.042

DEFAULT_EFFECTIVE_BASIS: Dict[str, float] = {
    "MSFT": 55.00,
    "TSLA": 40.00,
    "AMZN": 48.00,
    "NFLX": 18.00,
    "ANET": 189.56,
    "ARM":  156.95,
}


def ensure_wheel_schema(db_path: str) -> None:
    """
    Idempotently migrates `options_brier_ledger.db` to include:
      - `ticker_rules.high_basis_wheel_ok` (0 = Low-Basis Core, 1 = High-Basis Wheel)
      - `ticker_rules.effective_cost_basis` (Minimum strike floor for STO Covered Calls)
      - `positions.option_type` ('CALL' or 'PUT')
    """
    if not Path(db_path).exists():
        return

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")

        rule_cols = {r[1] for r in conn.execute("PRAGMA table_info(ticker_rules)").fetchall()}
        if not rule_cols:
            return

        if "high_basis_wheel_ok" not in rule_cols:
            conn.execute("ALTER TABLE ticker_rules ADD COLUMN high_basis_wheel_ok INTEGER NOT NULL DEFAULT 0")

        if "effective_cost_basis" not in rule_cols:
            conn.execute("ALTER TABLE ticker_rules ADD COLUMN effective_cost_basis REAL NOT NULL DEFAULT 0.0")
            for tkr, basis_val in DEFAULT_EFFECTIVE_BASIS.items():
                conn.execute(
                    "UPDATE ticker_rules SET effective_cost_basis = ? WHERE ticker = ? AND effective_cost_basis <= 0.0",
                    (basis_val, tkr),
                )

        pos_cols = {r[1] for r in conn.execute("PRAGMA table_info(positions)").fetchall()}
        if pos_cols and "option_type" not in pos_cols:
            conn.execute("ALTER TABLE positions ADD COLUMN option_type TEXT NOT NULL DEFAULT 'CALL'")

        now_iso = datetime.utcnow().isoformat()
        expansion_seeds = [
            ("ANET", 1000, 8, 42, 0.20, 2.5, 1, now_iso, 1, DEFAULT_EFFECTIVE_BASIS["ANET"]),
            ("ARM",  1000, 6, 49, 0.16, 3.5, 1, now_iso, 1, DEFAULT_EFFECTIVE_BASIS["ARM"]),
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO ticker_rules (
                ticker, shares_owned, max_active_contracts, target_dte,
                max_entry_delta, min_vrp_pts, zero_hold_earnings,
                updated_at, high_basis_wheel_ok, effective_cost_basis
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            expansion_seeds,
        )


def bs_call_price_and_delta(
    spot: float,
    strike: float,
    t_years: float,
    iv: float,
    r: float = RISK_FREE_RATE,
    div_yield: float = 0.0,
) -> Tuple[float, float]:
    if t_years <= 0.0 or iv <= 0.0:
        intrinsic = max(0.0, spot - strike)
        return intrinsic, (1.0 if spot > strike else 0.0)

    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r - div_yield + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t

    disc_div = math.exp(-div_yield * t_years)
    disc_r = math.exp(-r * t_years)

    delta = disc_div * float(norm.cdf(d1))
    price = spot * disc_div * float(norm.cdf(d1)) - strike * disc_r * float(norm.cdf(d2))
    return price, delta


def bs_put_price_and_abs_delta(
    spot: float,
    strike: float,
    t_years: float,
    iv: float,
    r: float = RISK_FREE_RATE,
    div_yield: float = 0.0,
) -> Tuple[float, float]:
    if t_years <= 0.0 or iv <= 0.0:
        intrinsic = max(0.0, strike - spot)
        return intrinsic, (1.0 if strike > spot else 0.0)

    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r - div_yield + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t

    disc_div = math.exp(-div_yield * t_years)
    disc_r = math.exp(-r * t_years)

    abs_put_delta = disc_div * float(norm.cdf(-d1))
    put_price = strike * disc_r * float(norm.cdf(-d2)) - spot * disc_div * float(norm.cdf(-d1))
    return max(0.01, put_price), abs_put_delta


def compute_assignment_tax(
    realized_gain: float,
    ytd_ltcg_used: float = 290_000.0,
    include_wa_tax: bool = True,
    short_term_holding: bool = False,
) -> Tuple[float, float]:
    if realized_gain <= 0.0:
        return 0.0, 0.0

    if short_term_holding:
        tax = realized_gain * ST_MARGINAL_TAX_RATE
        return tax, ST_MARGINAL_TAX_RATE

    fed_tax = realized_gain * FED_LTCG_NIIT_RATE
    if not include_wa_tax:
        return fed_tax, FED_LTCG_NIIT_RATE

    remaining_wa_deduction = max(0.0, WA_STANDARD_DEDUCTION - ytd_ltcg_used)
    wa_taxable_gain = max(0.0, realized_gain - remaining_wa_deduction)
    wa_tax = wa_taxable_gain * WA_EXCISE_RATE

    total_tax = fed_tax + wa_tax
    return total_tax, (total_tax / realized_gain)


def is_qualified_covered_call(spot: float, new_strike: float, new_dte: int) -> bool:
    """IRS § 1092(c)(4) QCC invariant: strictly >30 DTE and OTM/ATM strike >= spot."""
    return new_dte > 30 and new_strike >= spot


def solve_wheel_csp_reentry(
    ticker: str,
    spot: float,
    contracts: int,
    assigned_call_strike: float,
    target_put_delta: float = 0.25,
    target_dte: int = 38,
    fallback_iv: float = 0.42,
    div_yield: float = 0.0,
) -> dict:
    today = date.today()
    best_put: Optional[dict] = None

    try:
        tk = yf.Ticker(ticker)
        exps = [e for e in (tk.options or []) if 28 <= (date.fromisoformat(e) - today).days <= 56]
        if exps:
            best_exp = min(exps, key=lambda e: abs((date.fromisoformat(e) - today).days - target_dte))
            dte = max(1, (date.fromisoformat(best_exp) - today).days)
            puts = tk.option_chain(best_exp).puts
            otm_puts = puts[puts["strike"] <= spot * 0.995].copy()

            best_dist = 999.0
            for _, row in otm_puts.iterrows():
                k = float(row["strike"])
                iv_k = float(row.get("impliedVolatility", 0.0))
                if iv_k <= 0.05:
                    iv_k = min(1.40, fallback_iv * (1.0 + 0.30 * max(0.0, (spot - k) / spot)))
                theo_p, abs_d = bs_put_price_and_abs_delta(spot, k, dte / 365.0, iv_k, div_yield=div_yield)
                if not (0.14 <= abs_d <= 0.34):
                    continue
                b, a, lp = float(row.get("bid", 0.0)), float(row.get("ask", 0.0)), float(row.get("lastPrice", 0.0))
                mid_p = 0.5 * (b + a) if (b > 0 and a > 0) else (lp if lp > 0.05 else theo_p)

                dist = abs(abs_d - target_put_delta)
                if dist < best_dist:
                    best_dist = dist
                    best_put = {
                        "expiration": best_exp,
                        "dte": dte,
                        "strike": k,
                        "abs_delta": round(abs_d, 3),
                        "iv": round(iv_k, 4),
                        "sto_put_mid": round(mid_p, 2),
                    }
    except Exception:
        best_put = None

    if best_put is None:
        dte = target_dte
        exp_str = (today + timedelta(days=dte)).isoformat()
        step = 5.0 if spot >= 150 else 2.5
        best_dist = 999.0
        for mult in np.linspace(0.80, 0.98, 19):
            k = round((spot * mult) / step) * step
            iv_k = min(1.40, fallback_iv * (1.0 + 0.30 * max(0.0, (spot - k) / spot)))
            theo_p, abs_d = bs_put_price_and_abs_delta(spot, k, dte / 365.0, iv_k, div_yield=div_yield)
            if abs(abs_d - target_put_delta) < best_dist:
                best_dist = abs(abs_d - target_put_delta)
                best_put = {
                    "expiration": exp_str,
                    "dte": dte,
                    "strike": float(k),
                    "abs_delta": round(abs_d, 3),
                    "iv": round(iv_k, 4),
                    "sto_put_mid": round(theo_p, 2),
                }

    assert best_put is not None
    shares = contracts * 100
    collateral_req = best_put["strike"] * shares
    assigned_cash_freed = assigned_call_strike * shares
    leg_fric = contracts * LEG_FRICTION_PER_CONTRACT
    net_put_credit = (best_put["sto_put_mid"] * shares) - leg_fric
    ann_csp_yield_pct = (net_put_credit / max(1.0, collateral_req)) * (365.0 / best_put["dte"]) * 100.0

    best_put.update(
        {
            "contracts": contracts,
            "net_put_credit_usd": round(net_put_credit, 0),
            "gtc_btc_45pct": round(best_put["sto_put_mid"] * 0.45, 2),
            "efx_reentry_basis": round(best_put["strike"] - best_put["sto_put_mid"], 2),
            "discount_vs_spot_pct": round(((spot - best_put["strike"]) / spot) * 100.0, 2),
            "cash_collateral_usd": round(collateral_req, 0),
            "freed_assignment_cash_usd": round(assigned_cash_freed, 0),
            "excess_cash_buffer_usd": round(assigned_cash_freed - collateral_req, 0),
            "ann_csp_yield_pct": round(ann_csp_yield_pct, 2),
        }
    )
    return best_put


def load_open_positions_rules_and_escrow(db_path: str) -> Tuple[pd.DataFrame, Dict[str, bool], float]:
    ensure_wheel_schema(db_path)
    path = Path(db_path)
    if not path.exists():
        return pd.DataFrame(), {"ANET": True, "ARM": True}, 0.0

    with sqlite3.connect(str(path)) as conn:
        open_df = pd.read_sql_query(
            "SELECT * FROM positions WHERE status = 'OPEN' AND COALESCE(option_type, 'CALL') = 'CALL' ORDER BY ticker ASC, expiration ASC",
            conn,
        )
        rules_rows = conn.execute("SELECT ticker, COALESCE(high_basis_wheel_ok, 0) FROM ticker_rules").fetchall()
        wheel_map = {str(r[0]): bool(r[1]) for r in rules_rows}
        row = conn.execute("SELECT COALESCE(SUM(delta_cash), 0.0) FROM escrow_ledger").fetchone()
        escrow_bal = float(row[0]) if row else 0.0

    wheel_map.setdefault("ANET", True)
    wheel_map.setdefault("ARM", True)
    return open_df, wheel_map, escrow_bal


def fetch_roll_surface_headless(
    ticker: str,
    cur_strike: float,
    cur_exp: str,
    min_add_days: int = 14,
    max_add_days: int = 75,
    fallback_iv: float = 0.38,
) -> Tuple[dict, pd.DataFrame]:
    """Pure Python roll surface builder safe for cron / Discord daemon / Streamlit."""
    today = date.today()
    cur_exp_dt = date.fromisoformat(cur_exp)
    cur_dte = max(0, (cur_exp_dt - today).days)

    spot = cur_strike * 1.03
    div_yield = 0.0089 if ticker == "MSFT" else 0.0
    base_iv = fallback_iv
    live_source = "Black-Scholes Fallback (Weekend / Offline)"
    raw_candidates: List[dict] = []
    cur_btc_mid: Optional[float] = None
    cur_iv = base_iv

    try:
        tk = yf.Ticker(ticker)
        hist = tk.history(period="1mo", interval="1d", auto_adjust=False)
        if not hist.empty:
            spot = float(hist["Close"].iloc[-1])
            log_ret = np.log(hist["Close"] / hist["Close"].shift(1)).dropna()
            if len(log_ret) > 10:
                base_iv = float(np.clip(log_ret.std() * np.sqrt(252) * 1.08, 0.18, 0.95))

        expirations = list(tk.options or [])
        if expirations:
            live_source = "yfinance Live Chain (with BS Mid-Quote Guard)"
            if cur_exp in expirations:
                c_df = tk.option_chain(cur_exp).calls
                match = c_df[np.isclose(c_df["strike"], cur_strike, atol=0.05)]
                if not match.empty:
                    r0 = match.iloc[0]
                    b, a, lp = float(r0.get("bid", 0)), float(r0.get("ask", 0)), float(r0.get("lastPrice", 0))
                    if float(r0.get("impliedVolatility", 0)) > 0.05:
                        cur_iv = float(r0["impliedVolatility"])
                    cur_btc_mid = 0.5 * (b + a) if (b > 0 and a > 0) else (lp if lp > 0 else None)

            for exp_str in expirations:
                exp_dt = date.fromisoformat(exp_str)
                days_added = (exp_dt - cur_exp_dt).days
                new_dte = (exp_dt - today).days
                if not (min_add_days <= days_added <= max_add_days) or new_dte < 21:
                    continue

                f_calls = tk.option_chain(exp_str).calls
                strike_floor = max(cur_strike, spot * 0.98)
                strike_ceil = spot * (1.32 if ticker in ("TSLA", "ARM") else 1.22)
                sub = f_calls[(f_calls["strike"] >= strike_floor) & (f_calls["strike"] <= strike_ceil)]

                for _, row in sub.iterrows():
                    k = float(row["strike"])
                    iv_k = float(row.get("impliedVolatility", 0.0))
                    if iv_k <= 0.05:
                        iv_k = max(0.15, base_iv * (1.0 - 0.25 * max(0.0, (k - spot) / spot)))
                    theo_p, delta_k = bs_call_price_and_delta(
                        spot, k, max(new_dte / 365.0, 1 / 365.0), iv_k, div_yield=div_yield
                    )
                    b, a, lp = float(row.get("bid", 0)), float(row.get("ask", 0)), float(row.get("lastPrice", 0))
                    sto_mid = 0.5 * (b + a) if (b > 0 and a > 0) else (lp if lp > 0.05 else theo_p)
                    raw_candidates.append(
                        {
                            "new_exp": exp_str,
                            "new_dte": new_dte,
                            "days_added": days_added,
                            "new_strike": k,
                            "sto_credit_per_sh": round(sto_mid, 2),
                            "new_iv": round(iv_k, 4),
                            "new_delta": round(delta_k, 4),
                        }
                    )
    except Exception:
        pass

    theo_btc, cur_delta = bs_call_price_and_delta(
        spot, cur_strike, max(cur_dte / 365.0, 1 / 365.0), cur_iv, div_yield=div_yield
    )
    btc_mark = round(cur_btc_mid if cur_btc_mid is not None else theo_btc, 2)

    if not raw_candidates:
        step = 5.0 if spot >= 150 else 2.5
        base_k = math.ceil(max(cur_strike, spot) / step) * step
        for add_d in [21, 28, 35, 42, 56]:
            exp_dt = cur_exp_dt + timedelta(days=add_d)
            new_dte = max(31, (exp_dt - today).days)
            for j in range(0, 8):
                k = base_k + j * step
                iv_k = max(0.16, base_iv * (1.0 - 0.22 * max(0.0, (k - spot) / spot)))
                p_k, d_k = bs_call_price_and_delta(spot, k, new_dte / 365.0, iv_k, div_yield=div_yield)
                raw_candidates.append(
                    {
                        "new_exp": exp_dt.isoformat(),
                        "new_dte": new_dte,
                        "days_added": add_d,
                        "new_strike": k,
                        "sto_credit_per_sh": round(p_k, 2),
                        "new_iv": round(iv_k, 4),
                        "new_delta": round(d_k, 4),
                    }
                )

    cur_meta = {
        "spot": round(spot, 2),
        "cur_dte": cur_dte,
        "btc_mark": btc_mark,
        "cur_delta": round(cur_delta, 4),
        "cur_iv": round(cur_iv, 4),
        "div_yield": div_yield,
        "source": live_source,
    }
    return cur_meta, pd.DataFrame(raw_candidates)


if st is not None:
    fetch_live_or_synthetic_roll_surface = st.cache_data(ttl=180, show_spinner=False)(fetch_roll_surface_headless)
else:
    fetch_live_or_synthetic_roll_surface = fetch_roll_surface_headless


def score_roll_candidates(
    cand_df: pd.DataFrame,
    spot: float,
    cur_strike: float,
    entry_credit_per_sh: float,
    btc_debit_per_sh: float,
    contracts: int,
    cost_basis: float,
    st_tax_rate: float,
    ytd_ltcg_used: float,
    include_wa_tax: bool,
    target_max_delta: float,
    high_basis_wheel_ok: bool = False,
    short_term_shares: bool = False,
) -> Tuple[dict, pd.DataFrame]:
    shares = contracts * 100
    one_leg_friction = contracts * LEG_FRICTION_PER_CONTRACT
    two_leg_friction = 2.0 * one_leg_friction

    equity_gain_on_assign = max(0.0, (cur_strike - cost_basis) * shares)
    option_premium_gain = entry_credit_per_sh * shares
    assignment_tax_hit, eff_assign_tax_rate = compute_assignment_tax(
        equity_gain_on_assign,
        ytd_ltcg_used=ytd_ltcg_used,
        include_wa_tax=include_wa_tax,
        short_term_holding=short_term_shares,
    )
    net_cycle_profit_if_assigned = (
        ((cur_strike - cost_basis) + entry_credit_per_sh) * shares
        - assignment_tax_hit
        - (option_premium_gain * st_tax_rate)
    )
    itm_forfeited_equity = max(0.0, (spot - cur_strike) * shares)

    btc_realized_pnl_gross = (entry_credit_per_sh - btc_debit_per_sh) * shares - one_leg_friction
    btc_st_tax_shield = -btc_realized_pnl_gross * st_tax_rate if btc_realized_pnl_gross < 0 else 0.0
    outright_btc_cash_outlay = max(0.0, (btc_debit_per_sh - entry_credit_per_sh) * shares + one_leg_friction)
    outright_btc_net_economic_cost = outright_btc_cash_outlay - btc_st_tax_shield

    tier2_max_debit_cap = 0.0 if high_basis_wheel_ok else (1.5 * (entry_credit_per_sh * shares))

    df = cand_df.copy()
    df = df[(df["new_delta"] >= 0.06) & (df["new_delta"] <= 0.36)].copy()
    if df.empty:
        df = cand_df.copy()

    df["strike_lift"] = df["new_strike"] - cur_strike
    df["upside_unlocked_usd"] = df["strike_lift"] * shares
    df["gross_roll_per_sh"] = df["sto_credit_per_sh"] - btc_debit_per_sh
    df["net_roll_cash_usd"] = (df["gross_roll_per_sh"] * shares) - two_leg_friction

    df["after_tax_roll_cost_usd"] = np.where(
        df["net_roll_cash_usd"] >= 0,
        0.0,
        np.maximum(0.0, -df["net_roll_cash_usd"] - btc_st_tax_shield),
    )
    df["tax_advantage_vs_assign_usd"] = assignment_tax_hit - df["after_tax_roll_cost_usd"]
    df["ann_roll_yield_pct"] = (
        ((df["net_roll_cash_usd"] + np.maximum(0.0, df["upside_unlocked_usd"] * 0.25)) / (spot * shares))
        * (365.0 / np.maximum(1, df["days_added"]))
        * 100.0
    )
    df["qcc_compliant"] = [
        is_qualified_covered_call(spot, float(k), int(d))
        for k, d in zip(df["new_strike"], df["new_dte"])
    ]

    tiers: List[str] = []
    scores: List[float] = []
    for _, r in df.iterrows():
        qcc = bool(r["qcc_compliant"])
        net_cash = float(r["net_roll_cash_usd"])
        nd = float(r["new_delta"])
        lift = float(r["strike_lift"])

        if not qcc:
            tiers.append("DISQUALIFIED (§1092 Straddle Risk)")
            scores.append(-1e9)
            continue

        below_basis = high_basis_wheel_ok and (float(r["new_strike"]) < cost_basis)
        if below_basis:
            tiers.append(f"BLOCKED (Strike ${r['new_strike']:g} < Basis ${cost_basis:.2f})")
            scores.append(-1e9)
            continue

        if high_basis_wheel_ok:
            if net_cash >= 0.0 and lift > 0.0 and nd <= max(0.24, target_max_delta + 0.03):
                tier = "TIER 1: Free Net-Credit Roll (Wheel Bonus)"
                bonus = 25_000.0
            else:
                tier = "SKIP DEBIT ROLL → Allow Assignment + 0.25Δ CSP Wheel"
                bonus = -50_000.0
        else:
            if net_cash >= 0.0 and nd <= max(0.22, target_max_delta + 0.02):
                tier = "TIER 1: Net Credit Up-and-Out"
                bonus = 25_000.0
            elif net_cash < 0.0 and abs(net_cash) <= tier2_max_debit_cap and nd <= 0.25:
                tier = "TIER 2: Escrow Debit Rescue (<=1.5x Cap)"
                bonus = 10_000.0
            elif abs(net_cash) > tier2_max_debit_cap:
                tier = "EXCEEDS 1.5x CAP (Prefer Tier-3 Outright BTC)"
                bonus = -25_000.0
            else:
                tier = "HIGH DELTA (>0.25 Δ Re-Pin Risk)"
                bonus = -5_000.0

        delta_penalty = abs(nd - target_max_delta) * 40_000.0
        duration_penalty = float(r["days_added"]) * 85.0
        composite = bonus + net_cash + (lift * contracts * 18.0) - delta_penalty - duration_penalty
        tiers.append(tier)
        scores.append(composite)

    df["tier_verdict"] = tiers
    df["rank_score"] = scores
    df = df.sort_values("rank_score", ascending=False).reset_index(drop=True)

    qcc_credit_rolls = df[(df["qcc_compliant"]) & (df["net_roll_cash_usd"] >= 0.0) & (df["strike_lift"] > 0.0) & (df["new_strike"] >= cost_basis)]
    recommend_wheel_assignment = bool(high_basis_wheel_ok and qcc_credit_rolls.empty)

    summary = {
        "shares": shares,
        "high_basis_wheel_ok": high_basis_wheel_ok,
        "recommend_wheel_assignment": recommend_wheel_assignment,
        "assigned_gain": equity_gain_on_assign,
        "assignment_tax_hit": assignment_tax_hit,
        "eff_ltcg_rate": eff_assign_tax_rate,
        "net_cycle_profit_if_assigned": net_cycle_profit_if_assigned,
        "itm_forfeited_equity": itm_forfeited_equity,
        "total_assignment_damage": assignment_tax_hit + itm_forfeited_equity,
        "btc_realized_pnl_gross": btc_realized_pnl_gross,
        "btc_st_tax_shield": btc_st_tax_shield,
        "outright_btc_cash_outlay": outright_btc_cash_outlay,
        "outright_btc_net_economic_cost": outright_btc_net_economic_cost,
        "tier2_max_debit_cap": tier2_max_debit_cap,
        "two_leg_friction": two_leg_friction,
    }
    return summary, df


def build_roll_trajectory_figure(
    ticker: str,
    spot: float,
    cur_strike: float,
    cur_exp: str,
    btc_mark: float,
    scored_df: pd.DataFrame,
    csp_ticket: Optional[dict] = None,
) -> go.Figure:
    fig = go.Figure()
    fig.add_hline(y=spot, line_dash="dash", line_color="#38bdf8", annotation_text=f"{ticker} Spot ${spot:,.2f}", annotation_position="bottom left")
    is_wheel_assign = csp_ticket is not None
    fig.add_trace(
        go.Scatter(
            x=[cur_exp],
            y=[cur_strike],
            mode="markers+text",
            text=[f"LET ASSIGNED @ ${cur_strike:g} ($0 Escrow)" if is_wheel_assign else f"BTC ${cur_strike:g}C (-${btc_mark:.2f})"],
            textposition="top right" if is_wheel_assign else "bottom right",
            marker={"symbol": "star" if is_wheel_assign else "diamond-open", "size": 19, "color": "#facc15" if is_wheel_assign else "#ef4444", "line": {"width": 2.5}},
            name="Allow Assignment (Wheel)" if is_wheel_assign else "Buy-to-Close (Hollow Diamond)",
        )
    )
    if csp_ticket is not None:
        fig.add_trace(go.Scatter(x=[cur_exp, csp_ticket["expiration"]], y=[cur_strike, csp_ticket["strike"]], mode="lines", line={"color": "#a855f7", "width": 2.5, "dash": "dashdot"}, name="Wheel Flip Vector"))
        fig.add_trace(go.Scatter(x=[csp_ticket["expiration"]], y=[csp_ticket["strike"]], mode="markers+text", text=[f"STO ${csp_ticket['strike']:g}P (+${csp_ticket['sto_put_mid']:.2f})"], textposition="bottom right", marker={"symbol": "diamond", "size": 20, "color": "#a855f7"}, name="STO 0.25Δ CSP"))

    valid = scored_df[scored_df["qcc_compliant"]].head(16)
    if not valid.empty:
        if not is_wheel_assign:
            top_pick = valid.iloc[0]
            fig.add_trace(go.Scatter(x=[cur_exp, top_pick["new_exp"]], y=[cur_strike, top_pick["new_strike"]], mode="lines", line={"color": "#10b981", "width": 2.5, "dash": "dot"}, name="Optimal Call Roll Vector"))
        fig.add_trace(
            go.Scatter(
                x=valid["new_exp"],
                y=valid["new_strike"],
                mode="markers",
                marker={"symbol": "diamond", "size": 13, "color": valid["net_roll_cash_usd"], "colorscale": "RdYlGn", "cmid": 0.0, "showscale": True},
                name="Call Roll Candidates",
            )
        )
    fig.update_layout(title=f"{ticker} Roll vs. 0.25Δ Wheel Re-Entry Surface", xaxis_title="Expiration Date", yaxis_title="Strike Price ($)", height=440)
    return fig


def build_tax_equivalence_bar_figure(summary: dict, best_roll: Optional[pd.Series], csp_ticket: Optional[dict] = None) -> go.Figure:
    if summary["high_basis_wheel_ok"] and csp_ticket is not None:
        wheel_combo_cash = summary["net_cycle_profit_if_assigned"] + csp_ticket["net_put_credit_usd"]
        best_debit_roll_drain = -float(best_roll["net_roll_cash_usd"]) if best_roll is not None else -summary["outright_btc_net_economic_cost"]
        categories = ["1. Debit Roll (Escrow Drain)", "2. Outright BTC", f"3. Wheel Assign + STO ${csp_ticket['strike']:g}P ★"]
        values = [-abs(best_debit_roll_drain), -summary["outright_btc_net_economic_cost"], wheel_combo_cash]
        colors = ["#ef4444", "#f59e0b", "#a855f7"]
    else:
        categories = ["1. Allow Assignment (Fed+WA LTCG)", "2. Tier-3 Outright BTC"]
        values = [summary["assignment_tax_hit"], summary["outright_btc_net_economic_cost"]]
        colors = ["#ef4444", "#f59e0b"]
        if best_roll is not None:
            rn = float(best_roll["net_roll_cash_usd"])
            rc = float(best_roll["after_tax_roll_cost_usd"])
            categories.append(f"3. Optimal Roll (${best_roll['new_strike']:g}C)")
            values.append(-rn if rn >= 0 else rc)
            colors.append("#10b981")
    fig = go.Figure(go.Bar(x=categories, y=values, marker_color=colors))
    fig.update_layout(title="Tax-Equivalence & Wheel Cash Outcome Comparison", height=440)
    return fig


def render_tax_roll_evaluator_tab(default_db_path: str = "options_brier_ledger.db") -> None:
    if st is None:
        raise RuntimeError("Streamlit is required to render UI tabs.")
    st.subheader("Tax-Equivalence Roll & High-Basis Wheel Evaluator")
    open_df, wheel_map, escrow_bal = load_open_positions_rules_and_escrow(default_db_path)

    top_c1, top_c2, top_c3, top_c4 = st.columns([2.3, 1.3, 1.1, 1.3])
    with top_c1:
        mode_options = ["Manual / What-If Tranche Stress-Test"]
        if not open_df.empty:
            pos_labels = [
                f"DB #{r['id']}: {r['ticker']} {r['contracts']}x {r['expiration']} ${r['strike']:g}C (Basis ${r['share_cost_basis']:g})"
                for _, r in open_df.iterrows()
            ]
            mode_options = pos_labels + mode_options
        selected_source = st.selectbox("Select Threatened Tranche", options=mode_options, key="roll_src_select")

    default_tkr, default_strike, default_contracts, default_entry_credit, default_basis = "ANET", 195.0, 4, 4.20, 186.0
    default_exp = (date.today() + timedelta(days=14)).isoformat()

    if not open_df.empty and selected_source.startswith("DB #"):
        sel_id = int(selected_source.split("#")[1].split(":")[0])
        row = open_df[open_df["id"] == sel_id].iloc[0]
        default_tkr, default_strike, default_exp = str(row["ticker"]), float(row["strike"]), str(row["expiration"])
        default_contracts, default_entry_credit, default_basis = int(row["contracts"]), float(row["entry_credit_per_share"]), float(row["share_cost_basis"])

    ticker_list = ["MSFT", "TSLA", "AMZN", "NFLX", "ANET", "ARM", "NVDA", "AVGO", "LLY", "GS"]
    in1, in2, in3, in4, in5, in6 = st.columns(6)
    with in1:
        ticker = st.selectbox("Ticker", options=ticker_list, index=ticker_list.index(default_tkr) if default_tkr in ticker_list else 0, key="roll_tkr")
    with in2:
        cur_strike = st.number_input("Current Strike ($)", value=default_strike, step=2.5, key="roll_k")
    with in3:
        cur_exp = st.text_input("Current Exp (YYYY-MM-DD)", value=default_exp, key="roll_exp")
    with in4:
        contracts = st.number_input("Contracts", min_value=1, max_value=25, value=default_contracts, key="roll_c")
    with in5:
        entry_credit = st.number_input("Orig Credit ($/sh)", min_value=0.05, value=default_entry_credit, step=0.25, key="roll_cred")
    with in6:
        cost_basis = st.number_input("Share Cost Basis ($)", min_value=0.0, value=default_basis, step=5.0, key="roll_basis")

    is_default_wheel = wheel_map.get(ticker, ticker in ("ANET", "ARM", "NVDA", "AVGO", "LLY", "GS"))
    with top_c2:
        high_basis_wheel_ok = st.toggle("High-Basis Wheel Sleeve", value=is_default_wheel, key=f"wheel_tog_{ticker}")
    with top_c3:
        include_wa_tax = st.toggle("7% WA Excise", value=not high_basis_wheel_ok, key="roll_wa_toggle")
    with top_c4:
        ytd_ltcg_used = st.number_input("YTD Realized LTCG ($)", min_value=0.0, max_value=2_000_000.0, value=290_000.0, step=25_000.0, key="roll_ytd")

    cur_meta, raw_cand_df = fetch_live_or_synthetic_roll_surface(ticker=ticker, cur_strike=cur_strike, cur_exp=cur_exp)
    spot_override = st.number_input(f"Live / Stress-Test {ticker} Spot ($)", min_value=1.0, value=float(cur_meta["spot"]), step=2.0)
    btc_override = float(cur_meta["btc_mark"])
    target_deltas = {"TSLA": 0.12, "MSFT": 0.20, "AMZN": 0.18, "NFLX": 0.16, "ANET": 0.20, "ARM": 0.16}
    target_delta = target_deltas.get(ticker, 0.18)

    summary, scored_df = score_roll_candidates(
        cand_df=raw_cand_df,
        spot=spot_override,
        cur_strike=cur_strike,
        entry_credit_per_sh=entry_credit,
        btc_debit_per_sh=btc_override,
        contracts=int(contracts),
        cost_basis=cost_basis,
        st_tax_rate=ST_MARGINAL_TAX_RATE,
        ytd_ltcg_used=ytd_ltcg_used,
        include_wa_tax=include_wa_tax,
        target_max_delta=target_delta,
        high_basis_wheel_ok=high_basis_wheel_ok,
        short_term_shares=high_basis_wheel_ok,
    )
    qcc_valid = scored_df[scored_df["qcc_compliant"]]
    best_roll = qcc_valid.iloc[0] if not qcc_valid.empty else None
    csp_ticket = (
        solve_wheel_csp_reentry(ticker, spot_override, int(contracts), cur_strike, 0.25, 42, cur_meta["cur_iv"], cur_meta["div_yield"])
        if summary["recommend_wheel_assignment"]
        else None
    )

    ch1, ch2 = st.columns([1.45, 1.0])
    with ch1:
        st.plotly_chart(build_roll_trajectory_figure(ticker, spot_override, cur_strike, cur_exp, btc_override, scored_df, csp_ticket), width="stretch", key="roll_traj_fig")
    with ch2:
        st.plotly_chart(build_tax_equivalence_bar_figure(summary, best_roll, csp_ticket), width="stretch", key="roll_tax_bar_fig")
    st.dataframe(scored_df.head(12), hide_index=True, width="stretch")


if __name__ == "__main__":
    if st is not None:
        st.set_page_config(page_title="Roll & High-Basis Wheel Evaluator", layout="wide")
        render_tax_roll_evaluator_tab()
