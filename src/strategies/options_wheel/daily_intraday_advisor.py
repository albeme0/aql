#!/usr/bin/env python3
"""
daily_intraday_advisor.py

Twice-daily scheduled options monitor & idle-tranche recommender
(10:30 AM ET = Open+1h, and 3:00 PM ET = Close-1h).

Consolidates:
  - Dynamic SQLite `[Tier A, Tier B, Tier C]` tranche loading (`load_dynamic_tranche_slots`)
  - Low-Basis Core Tier-1/2/3 Escrow defense vs. High-Basis Wheel `$0-Escrow` assignment + `0.25 Δ` CSP re-entry
  - Hard 3-Zone Underwater Cost-Basis Floor Guard (`strike >= effective_cost_basis`, `delta >= 0.08`, `mid >= $0.25/sh`)
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time
import json
import logging
import os
import sqlite3
from typing import Dict, List, Optional, Tuple
import urllib.request
from zoneinfo import ZoneInfo

import numpy as np
try:
    import yfinance as yf
except ImportError:
    from types import SimpleNamespace as _SNS
    yf = _SNS(Ticker=None)

from portfolio_regime_monitor import CalibrationLedger, MarketAnalytics, TickerRule
from options_agent_bot import solve_top_roll_for_tranche
from portfolio_manager import ensure_portfolio_manager_schema
from roll_evaluator_tab import (
    DEFAULT_EFFECTIVE_BASIS,
    bs_call_price_and_delta,
    bs_put_price_and_abs_delta,
    ensure_wheel_schema,
    solve_wheel_csp_reentry,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("intraday_advisor")

ET_TZ = ZoneInfo("America/New_York")
PT_TZ = ZoneInfo("America/Los_Angeles")

MASTER_TRANCHE_SLOTS: Dict[str, List[int]] = {
    "MSFT": [5, 5, 2],
    "TSLA": [5, 5],
    "AMZN": [5, 5, 2],
    "NFLX": [5, 5],
    "ANET": [4, 4],
    "ARM":  [3, 3],
}

SLOT_LABELS = {0: "Tranche A (Core)", 1: "Tranche B (Green-VRP)", 2: "Tranche C (Tactical +2c)"}

MIN_BASIS_CLAMP_DELTA = 0.08
MIN_STO_CREDIT_PER_SHARE = 0.25
MIN_ANNUALIZED_CALL_YIELD = 3.50

NYSE_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}
NYSE_EARLY_CLOSES = {"2026-11-27", "2026-12-24", "2027-11-26"}


def is_us_market_session_valid(now_et: datetime, force: bool = False) -> Tuple[bool, str]:
    if force:
        return True, "FORCED_MANUAL_RUN"
    if now_et.weekday() >= 5:
        return False, "WEEKEND_CLOSED"
    iso_d = now_et.date().isoformat()
    if iso_d in NYSE_HOLIDAYS:
        return False, f"NYSE_HOLIDAY ({iso_d})"
    if iso_d in NYSE_EARLY_CLOSES:
        if now_et.time() > time(13, 15):
            return False, f"AFTER_EARLY_CLOSE ({iso_d} closed 1:00 PM ET)"
        return True, "EARLY_CLOSE_DAY (Closes 1:00 PM ET / 10:00 AM PT)"
    return True, "REGULAR_SESSION (9:30 AM - 4:00 PM ET)"


def load_wheel_flags(db_path: str) -> Dict[str, bool]:
    ensure_wheel_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT ticker, COALESCE(high_basis_wheel_ok, 0) FROM ticker_rules").fetchall()
    flags = {str(r[0]): bool(r[1]) for r in rows}
    flags.setdefault("ANET", True)
    flags.setdefault("ARM", True)
    return flags


def load_dynamic_tranche_slots(db_path: str) -> Dict[str, List[int]]:
    """Loads calibrated `[Tier A, Tier B, Tier C]` contract slots per active stock from SQLite."""
    ensure_portfolio_manager_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT ticker, tranche_slots_json FROM ticker_rules WHERE COALESCE(is_active, 1) = 1 AND shares_owned >= 100"
        ).fetchall()
    dynamic = {
        str(tkr): [int(c) for c in json.loads(slots_json)]
        for tkr, slots_json in rows
        if slots_json and json.loads(slots_json)
    }
    return dynamic if dynamic else dict(MASTER_TRANCHE_SLOTS)


def resolve_ticker_cost_bases(db_path: str) -> Dict[str, float]:
    """
    Resolves authoritative share cost basis per ticker (including Form 8949
    `put_strike - put_credit` persistence after `PUT_ASSIGNED_WHEEL`).
    """
    ensure_wheel_schema(db_path)
    bases: Dict[str, float] = dict(DEFAULT_EFFECTIVE_BASIS)

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        for r in conn.execute("SELECT ticker, COALESCE(effective_cost_basis, 0.0) AS b FROM ticker_rules").fetchall():
            if float(r["b"]) > 0.0:
                bases[str(r["ticker"])] = float(r["b"])

        pos_rows = conn.execute(
            """
            SELECT ticker, share_cost_basis
            FROM positions
            WHERE COALESCE(option_type, 'CALL') = 'CALL' AND share_cost_basis > 0
              AND id IN (SELECT MAX(id) FROM positions WHERE COALESCE(option_type, 'CALL') = 'CALL' GROUP BY ticker)
            """
        ).fetchall()
        for r in pos_rows:
            bases[str(r["ticker"])] = max(bases.get(str(r["ticker"]), 0.0), float(r["share_cost_basis"]))

        put_assign_rows = conn.execute(
            """
            SELECT p.ticker, (p.strike - p.entry_credit_per_share) AS efx_basis
            FROM brier_ledger b
            JOIN positions p ON b.position_id = p.id
            WHERE COALESCE(p.option_type, 'CALL') = 'PUT'
              AND UPPER(b.exit_reason) LIKE '%ASSIGN%'
              AND b.id IN (
                  SELECT MAX(b2.id)
                  FROM brier_ledger b2
                  JOIN positions p2 ON b2.position_id = p2.id
                  WHERE COALESCE(p2.option_type, 'CALL') = 'PUT' AND UPPER(b2.exit_reason) LIKE '%ASSIGN%'
                  GROUP BY p2.ticker
              )
            """
        ).fetchall()
        for r in put_assign_rows:
            tkr = str(r["ticker"])
            efx = round(float(r["efx_basis"]), 2)
            if efx > 0.0:
                bases[tkr] = efx
                conn.execute("UPDATE ticker_rules SET effective_cost_basis = ? WHERE ticker = ?", (efx, tkr))

    return bases


def fetch_intraday_context(ticker: str) -> dict:
    base_snap = MarketAnalytics.fetch_ticker_snapshot(ticker)
    if "day_chg_pct" in base_snap and "rsi_14" in base_snap:
        return base_snap

    tk = yf.Ticker(ticker)
    hist = tk.history(period="3mo", interval="1d", auto_adjust=False)

    close = hist["Close"]
    prev_close = float(close.iloc[-2]) if len(close) >= 2 else base_snap["spot"]
    day_chg_pct = ((base_snap["spot"] - prev_close) / prev_close) * 100.0

    adj_c = hist["Adj Close"] if "Adj Close" in hist.columns else close
    delta = adj_c.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi_14 = float((100.0 - (100.0 / (1.0 + rs))).fillna(50.0).iloc[-1])

    base_snap["day_chg_pct"] = round(day_chg_pct, 2)
    base_snap["rsi_14"] = round(rsi_14, 1)
    return base_snap


def ensure_dedup_table(db_path: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_dispatch_log (
                trade_date TEXT NOT NULL,
                alert_key TEXT NOT NULL,
                session TEXT NOT NULL,
                dispatched_at TEXT NOT NULL,
                PRIMARY KEY (trade_date, alert_key)
            )
            """
        )


def was_already_alerted_today(db_path: str, alert_key: str) -> bool:
    today_str = datetime.now(ET_TZ).date().isoformat()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM alert_dispatch_log WHERE trade_date = ? AND alert_key = ?",
            (today_str, alert_key),
        ).fetchone()
    return row is not None


def record_alert_dispatched(db_path: str, alert_key: str, session: str) -> None:
    today_str = datetime.now(ET_TZ).date().isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO alert_dispatch_log VALUES (?, ?, ?, ?)",
            (today_str, alert_key, session, datetime.now(ET_TZ).isoformat()),
        )


def pick_live_entry_call(
    ticker: str,
    spot: float,
    div_yield: float,
    fallback_iv: float,
    target_dte: int,
    target_delta: float,
    effective_cost_basis: float = 0.0,
) -> Tuple[Optional[dict], Optional[str]]:
    """
    Selects the live OTM §1092 Covered Call closest to `target_delta` while strictly enforcing:
      1. `strike >= spot * 1.005` (IRS §1092 QCC OTM guard)
      2. `strike >= effective_cost_basis` (Hard Basis Floor)
      3. `delta >= 0.08` and `mid >= $0.25/sh` (No penny calls during deep drawdowns)
    """
    tk = yf.Ticker(ticker)
    expirations = list(tk.options or [])
    today = datetime.now(ET_TZ).date()
    valid_exps = [e for e in expirations if 33 <= (date.fromisoformat(e) - today).days <= 72]
    if not valid_exps:
        return None, "No liquid expiration in 33–72 DTE window."

    best_exp = min(valid_exps, key=lambda e: abs((date.fromisoformat(e) - today).days - target_dte))
    dte = (date.fromisoformat(best_exp) - today).days
    calls = tk.option_chain(best_exp).calls
    if calls.empty:
        return None, f"Empty call chain on `{best_exp}`."

    hard_strike_floor = max(spot * 1.005, effective_cost_basis)
    basis_clamped = effective_cost_basis > (spot * 1.005)

    eligible = calls[calls["strike"] >= hard_strike_floor].copy()
    if eligible.empty:
        return (
            None,
            f"Basis floor `${effective_cost_basis:.2f}` exceeds highest listed strike on `{best_exp}` (Spot `${spot:.2f}`).",
        )

    best_cand: Optional[dict] = None
    best_dist = 999.0
    highest_avail_delta = 0.0
    highest_avail_mid = 0.0

    for _, row in eligible.iterrows():
        k = float(row["strike"])
        iv_k = float(row.get("impliedVolatility", 0.0))
        if iv_k <= 0.05:
            iv_k = max(0.15, fallback_iv * (1.0 - 0.22 * max(0.0, (k - spot) / spot)))

        theo_p, delta_k = bs_call_price_and_delta(spot, k, dte / 365.0, iv_k, div_yield=div_yield)
        b, a, lp = float(row.get("bid", 0.0)), float(row.get("ask", 0.0)), float(row.get("lastPrice", 0.0))
        mid_p = 0.5 * (b + a) if (b > 0 and a > 0) else (lp if lp > 0.05 else theo_p)

        highest_avail_delta = max(highest_avail_delta, delta_k)
        highest_avail_mid = max(highest_avail_mid, mid_p)

        if not (MIN_BASIS_CLAMP_DELTA <= delta_k <= target_delta + 0.03):
            continue
        if mid_p < MIN_STO_CREDIT_PER_SHARE:
            continue

        dist = abs(delta_k - target_delta)
        if dist < best_dist:
            best_dist = dist
            best_cand = {
                "option_type": "CALL",
                "expiration": best_exp,
                "dte": dte,
                "strike": k,
                "delta": round(delta_k, 3),
                "bid": round(b, 2),
                "ask": round(a, 2),
                "sto_limit_mid": round(mid_p, 2),
                "gtc_btc_45pct": round(mid_p * 0.45, 2),
                "basis_floor": round(effective_cost_basis, 2),
                "basis_clamped": basis_clamped,
            }

    if best_cand is None:
        if basis_clamped:
            drawdown_pct = ((spot - effective_cost_basis) / effective_cost_basis) * 100.0
            return (
                None,
                f"UNDERWATER BASIS GUARD: Spot `${spot:.2f}` is `{drawdown_pct:.1f}%` below basis `${effective_cost_basis:.2f}` "
                f"(best strike `>= ${effective_cost_basis:.2f}` only pays `${highest_avail_mid:.2f}/sh` @ `{highest_avail_delta:.2f} Δ` "
                f"< `{MIN_BASIS_CLAMP_DELTA:.2f} Δ` / `${MIN_STO_CREDIT_PER_SHARE:.2f}` min floor) — holding uncapped for recovery.",
            )
        return None, f"No liquid OTM §1092 call matched `{target_delta:.2f} Δ` above `${hard_strike_floor:.2f}`."

    return best_cand, None


def audit_active_positions(
    ledger: CalibrationLedger,
    snapshots: Dict[str, dict],
    rules: Dict[str, TickerRule],
    wheel_flags: Dict[str, bool],
) -> List[dict]:
    cfg = ledger.tax_cfg
    today = datetime.now(ET_TZ).date()

    with sqlite3.connect(ledger.db_path) as conn:
        conn.row_factory = sqlite3.Row
        open_rows = conn.execute("SELECT * FROM positions WHERE status = 'OPEN' ORDER BY ticker ASC, expiration ASC").fetchall()

    actions: List[dict] = []
    for pos in open_rows:
        pos_id = int(pos["id"])
        tkr = str(pos["ticker"])
        if tkr not in snapshots:
            snapshots[tkr] = fetch_intraday_context(tkr)

        opt_type = str(pos["option_type"]) if "option_type" in pos.keys() and pos["option_type"] else "CALL"
        strike = float(pos["strike"])
        exp_str = str(pos["expiration"])
        contracts = int(pos["contracts"])
        entry_cred = float(pos["entry_credit_per_share"])
        basis = float(pos["share_cost_basis"])
        wheel_ok = wheel_flags.get(tkr, False)
        snap = snapshots[tkr]

        if opt_type == "PUT":
            dte = max(0, (date.fromisoformat(exp_str) - today).days)
            put_mark, abs_put_d = bs_put_price_and_abs_delta(
                snap["spot"], strike, max(dte / 365.0, 1 / 365.0), snap["atm_iv_45d"], div_yield=snap["div_yield"]
            )
            profit_pct = ((entry_cred - put_mark) / max(0.01, entry_cred)) * 100.0
            if profit_pct >= 55.0:
                actions.append(
                    {
                        "position_id": pos_id, "ticker": tkr, "option_type": "PUT", "contracts": contracts,
                        "strike": strike, "expiration": exp_str, "dte": dte, "cur_delta": abs_put_d,
                        "mark_price": round(put_mark, 2), "profit_pct": round(profit_pct, 1), "severity": "PROFIT",
                        "reasons": [f"CSP PROFIT HARVEST READY: `{profit_pct:.1f}%` credit captured on `{contracts}x ${strike:g}P`"],
                        "roll_plan": None, "wheel_csp_ticket": None, "dedup_key": f"PUT_{pos_id}_PROFIT",
                    }
                )
            elif dte <= 3 and snap["spot"] <= strike:
                efx_basis = round(strike - entry_cred, 2)
                actions.append(
                    {
                        "position_id": pos_id, "ticker": tkr, "option_type": "PUT", "contracts": contracts,
                        "strike": strike, "expiration": exp_str, "dte": dte, "cur_delta": abs_put_d,
                        "mark_price": round(put_mark, 2), "profit_pct": round(profit_pct, 1), "severity": "WHEEL",
                        "reasons": [f"WHEEL SHARE RE-ACQUISITION READY (`{dte} DTE`): Accept assignment @ `${strike:g}` (Effective basis `${efx_basis:.2f}/sh`)."],
                        "roll_plan": None, "wheel_csp_ticket": None, "dedup_key": f"PUT_{pos_id}_ASSIGN_READY",
                    }
                )
            continue

        opt = MarketAnalytics.evaluate_short_call(tkr, strike, exp_str, snap)
        profit_pct = ((entry_cred - opt["mark_price"]) / max(0.01, entry_cred)) * 100.0
        reasons: List[str] = []
        severity = "NONE"
        needs_roll_solver = False

        if opt["delta"] >= cfg.delta_alert_threshold:
            severity = "WHEEL" if wheel_ok else "URGENT"
            needs_roll_solver = True
            reasons.append(f"CALL THREATENED (`{opt['delta']:.2f} Δ` | Spot `${snap['spot']:.2f}` vs `${strike:g}C`)")
        elif opt["delta"] >= 0.32:
            severity = "WATCH"
            needs_roll_solver = True
            reasons.append(f"EARLY TIER-1 CREDIT ROLL CHECK: Delta `{opt['delta']:.2f} Δ`")

        ex_div = snap["ex_div_date"]
        q_div = snap["quarterly_div"]
        if ex_div and q_div > 0:
            days_to_ex = (ex_div - today).days
            if 0 <= days_to_ex <= cfg.ex_div_days_window and opt["intrinsic"] > 0 and opt["extrinsic"] < cfg.ex_div_extrinsic_mult * q_div:
                severity = "WHEEL" if wheel_ok else "URGENT"
                needs_roll_solver = True
                reasons.append(f"EX-DIV PIN (`{days_to_ex}d` to `{ex_div}`): Extrinsic `${opt['extrinsic']:.2f}` < 1.25x Div `${q_div:.2f}`")

        next_earn = snap["next_earnings"]
        rule = rules.get(tkr)
        if next_earn and rule:
            days_to_earn = (next_earn - today).days
            if 0 <= days_to_earn <= cfg.earnings_days_window and (rule.zero_hold_earnings or profit_pct >= 50.0):
                severity = "URGENT" if not wheel_ok else "WATCH"
                reasons.append(f"EARNINGS IN `{days_to_earn}d` (`{next_earn}`): Close `{contracts}x ${strike:g}C`")

        if profit_pct >= 55.0 and severity == "NONE":
            severity = "PROFIT"
            reasons.append(f"PROFIT HARVEST READY: `{profit_pct:.1f}%` credit captured")

        if not reasons:
            continue

        roll_plan = None
        wheel_csp_ticket = None
        if needs_roll_solver:
            roll_plan = solve_top_roll_for_tranche(
                ticker=tkr, cur_strike=strike, cur_exp=exp_str, contracts=contracts,
                entry_credit_per_sh=entry_cred, cost_basis=basis, high_basis_wheel_ok=wheel_ok,
            )
            best = roll_plan["best_roll"]
            has_free_credit_lift = (
                best is not None
                and best["net_roll_cash_usd"] >= 0.0
                and best["strike_lift"] > 0.0
                and not roll_plan["recommend_tier3_outright_btc"]
            )
            if wheel_ok and not has_free_credit_lift:
                wheel_csp_ticket = solve_wheel_csp_reentry(
                    ticker=tkr, spot=snap["spot"], contracts=contracts, assigned_call_strike=strike,
                    target_put_delta=0.25, target_dte=rule.target_dte if rule else 42,
                    fallback_iv=snap["atm_iv_45d"], div_yield=snap["div_yield"],
                )
                severity = "WHEEL"

        actions.append(
            {
                "position_id": pos_id, "ticker": tkr, "option_type": "CALL", "high_basis_wheel_ok": wheel_ok,
                "contracts": contracts, "strike": strike, "expiration": exp_str, "dte": opt["dte"],
                "cur_delta": opt["delta"], "mark_price": opt["mark_price"], "entry_credit": entry_cred,
                "cost_basis": basis, "profit_pct": round(profit_pct, 1), "severity": severity,
                "reasons": reasons, "roll_plan": roll_plan, "wheel_csp_ticket": wheel_csp_ticket,
                "dedup_key": f"POS_{pos_id}_{severity}",
            }
        )
    return actions


def recommend_idle_tranche_entries(
    ledger: CalibrationLedger,
    snapshots: Dict[str, dict],
    rules: Dict[str, TickerRule],
    wheel_flags: Dict[str, bool],
    tranche_slots_map: Optional[Dict[str, List[int]]] = None,
) -> Tuple[List[dict], List[str]]:
    today = datetime.now(ET_TZ).date()
    entries: List[dict] = []
    stand_downs: List[str] = []
    slots_lookup = tranche_slots_map or load_dynamic_tranche_slots(ledger.db_path)
    cost_bases = resolve_ticker_cost_bases(ledger.db_path)

    with sqlite3.connect(ledger.db_path) as conn:
        conn.row_factory = sqlite3.Row
        open_rows = conn.execute("SELECT * FROM positions WHERE status = 'OPEN'").fetchall()
        last_closed_rows = conn.execute(
            """
            SELECT ticker, y_outcome, exit_reason, closed_date
            FROM brier_ledger
            WHERE id IN (SELECT MAX(id) FROM brier_ledger GROUP BY ticker)
            """
        ).fetchall()

    last_closed_map = {str(r["ticker"]): dict(r) for r in last_closed_rows}

    for tkr, slot_sizes in slots_lookup.items():
        if tkr not in rules or tkr not in snapshots:
            continue
        rule = rules[tkr]
        snap = snapshots[tkr]
        wheel_ok = wheel_flags.get(tkr, False)
        tkr_open = [r for r in open_rows if str(r["ticker"]) == tkr]

        active_contracts = sum(int(r["contracts"]) for r in tkr_open)
        max_contracts = sum(slot_sizes)
        if active_contracts >= max_contracts:
            continue

        next_slot_idx = min(len(tkr_open), len(slot_sizes) - 1)
        contracts_to_sell = min(slot_sizes[next_slot_idx], max_contracts - active_contracts)
        slot_name = SLOT_LABELS.get(next_slot_idx, f"Tranche #{next_slot_idx + 1}")

        open_call_contracts = sum(
            int(r["contracts"]) for r in tkr_open if (r["option_type"] if "option_type" in r.keys() else "CALL") == "CALL"
        )
        uncovered_by_shares = (open_call_contracts + contracts_to_sell) * 100 > rule.shares_owned
        last_info = last_closed_map.get(tkr, {})
        was_just_assigned = str(last_info.get("exit_reason", "")).upper().startswith("LET_ASSIGNED")
        pitch_wheel_put = wheel_ok and (uncovered_by_shares or was_just_assigned)

        min_stagger = 0 if was_just_assigned else (10 if rule.target_dte <= 35 else 14)
        if tkr_open and min_stagger > 0:
            latest_entry_dt = max(date.fromisoformat(str(r["entry_date"])) for r in tkr_open)
            days_since_open = (today - latest_entry_dt).days
            if days_since_open < min_stagger:
                stand_downs.append(f"**{tkr}** ({slot_name}, {contracts_to_sell}c idle): Stagger hold (`{min_stagger - days_since_open}d` left).")
                continue

        next_earn = snap["next_earnings"]
        min_earn_buffer = 12 if rule.zero_hold_earnings else 7
        if next_earn and 0 <= (next_earn - today).days <= min_earn_buffer:
            stand_downs.append(f"**{tkr}** ({slot_name}): Earnings blackout (`{(next_earn - today).days}d` to `{next_earn}`).")
            continue

        if not pitch_wheel_put and bool(last_info.get("y_outcome", 0) == 1) and snap["rsi_14"] >= 65.0:
            stand_downs.append(f"**{tkr}** ({slot_name}): Post-rescue RSI cool-down (`{snap['rsi_14']:.1f}` >= 65).")
            continue

        vrp = snap["vrp_pts"]
        min_vrp = rule.min_vrp_pts
        if vrp < (min_vrp - 2.5):
            stand_downs.append(f"**{tkr}** ({slot_name}): Negative/Compressed VRP (`{vrp:+.1f}p` < `{min_vrp - 2.5:+.1f}p`).")
            continue

        if pitch_wheel_put:
            csp = solve_wheel_csp_reentry(
                ticker=tkr, spot=snap["spot"], contracts=contracts_to_sell, assigned_call_strike=snap["spot"],
                target_put_delta=0.25, target_dte=rule.target_dte, fallback_iv=snap["atm_iv_45d"], div_yield=snap["div_yield"],
            )
            entries.append(
                {
                    "ticker": tkr, "option_type": "PUT", "slot_name": f"{slot_name} — WHEEL 0.25Δ CSP",
                    "contracts": contracts_to_sell, "spot": round(snap["spot"], 2), "day_chg_pct": snap["day_chg_pct"],
                    "rsi_14": snap["rsi_14"], "regime_badge": f"WHEEL PUT RE-ENTRY (VRP {vrp:+.1f}p | $0 Escrow Risk)",
                    "timing_note": "Post-assignment Wheel deployment",
                    "contract": {
                        "expiration": csp["expiration"], "dte": csp["dte"], "strike": csp["strike"],
                        "delta": csp["abs_delta"], "sto_limit_mid": csp["sto_put_mid"],
                        "gtc_btc_45pct": csp["gtc_btc_45pct"], "efx_reentry_basis": csp["efx_reentry_basis"],
                    },
                    "net_credit_usd": csp["net_put_credit_usd"], "escrow_withhold_usd": 0.0,
                    "ann_yield_pct": csp["ann_csp_yield_pct"],
                    "dedup_key": f"ENTRY_PUT_{tkr}_SLOT{next_slot_idx}_{csp['expiration']}_{csp['strike']:g}",
                }
            )
            continue

        if vrp < min_vrp:
            if next_slot_idx >= 1:
                stand_downs.append(f"**{tkr}** ({slot_name}): Thin VRP (`{vrp:+.1f}p` < `{min_vrp:+.1f}p`) — holding {slot_name} dry.")
                continue
            target_delta = round(max(0.08, rule.max_entry_delta - 0.04), 2)
            regime_badge = f"THIN VRP ({vrp:+.1f}p) → Tightened Δ (-0.04)"
        else:
            if next_slot_idx == 2 and (vrp < min_vrp + 1.5 or snap["day_chg_pct"] < 0.75):
                stand_downs.append(f"**{tkr}** ({slot_name}): Waiting for >=+0.75% green rally & Rich VRP.")
                continue
            target_delta = rule.max_entry_delta
            regime_badge = f"{'WHEEL ' if wheel_ok else ''}GREEN VRP ({vrp:+.1f}p >= {min_vrp:+.1f}p)"

        eff_basis = cost_bases.get(tkr, 0.0)
        pick, reject_note = pick_live_entry_call(
            ticker=tkr, spot=snap["spot"], div_yield=snap["div_yield"], fallback_iv=snap["atm_iv_45d"],
            target_dte=rule.target_dte, target_delta=target_delta, effective_cost_basis=eff_basis,
        )
        if not pick:
            stand_downs.append(f"**{tkr}** ({slot_name}, {contracts_to_sell}c idle): {reject_note}")
            continue

        gross_cash = pick["sto_limit_mid"] * 100.0 * contracts_to_sell
        net_cash = gross_cash - ledger.friction.leg_cost(contracts_to_sell)
        capital_at_work = max(snap["spot"], eff_basis) * contracts_to_sell * 100.0
        ann_yield = (net_cash / capital_at_work) * (365.0 / pick["dte"]) * 100.0

        if pick["basis_clamped"] and ann_yield < MIN_ANNUALIZED_CALL_YIELD:
            stand_downs.append(
                f"**{tkr}** ({slot_name}): Basis-clamped `${pick['strike']:g}C` yields only `{ann_yield:.1f}%` (< `{MIN_ANNUALIZED_CALL_YIELD:.1f}%`) — holding uncapped."
            )
            continue

        if pick["basis_clamped"]:
            regime_badge += f" | CLAMPED >= ${eff_basis:.2f} BASIS"

        escrow_cut = 0.0 if wheel_ok else round(net_cash * ledger.tax_cfg.escrow_withhold_pct, 0)
        entries.append(
            {
                "ticker": tkr, "option_type": "CALL", "slot_name": slot_name, "contracts": contracts_to_sell,
                "spot": round(snap["spot"], 2), "day_chg_pct": snap["day_chg_pct"], "rsi_14": snap["rsi_14"],
                "regime_badge": regime_badge, "timing_note": "Intraday window", "contract": pick,
                "net_credit_usd": round(net_cash, 0), "escrow_withhold_usd": escrow_cut, "ann_yield_pct": round(ann_yield, 2),
                "dedup_key": f"ENTRY_CALL_{tkr}_SLOT{next_slot_idx}_{pick['expiration']}_{pick['strike']:g}",
            }
        )
    return entries, stand_downs


def post_discord_intraday_brief(
    webhook_url: Optional[str],
    session_label: str,
    escrow_bal: float,
    active_alerts: List[dict],
    entry_recs: List[dict],
    stand_downs: List[str],
) -> None:
    now_et = datetime.now(ET_TZ)
    now_pt = now_et.astimezone(PT_TZ)
    header = (
        f"📡 **{session_label} Options Desk Check** (`{now_pt.strftime('%I:%M %p PT')} / {now_et.strftime('%I:%M %p ET')}`) — "
        f"Active Alerts: **`{len(active_alerts)}`** | Ready Entries: **`{len(entry_recs)}`** | Core Buyback Escrow: **`${escrow_bal:,.0f}`**"
    )
    print("\n" + header)
    if not webhook_url:
        return
    payload = json.dumps({"content": header}).encode("utf-8")
    req = urllib.request.Request(webhook_url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=12)


def main() -> None:
    parser = argparse.ArgumentParser(description="Twice-Daily Intraday Core + High-Basis Wheel Advisor")
    parser.add_argument("--db", default=os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db"))
    parser.add_argument("--session", choices=["morning", "afternoon", "manual"], default="manual")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--always-notify", action="store_true")
    args = parser.parse_args()

    now_et = datetime.now(ET_TZ)
    valid_session, session_note = is_us_market_session_valid(now_et, force=args.force)
    if not valid_session:
        logger.info("Skipping intraday scan: %s", session_note)
        return

    ensure_portfolio_manager_schema(args.db)
    ensure_dedup_table(args.db)
    ledger = CalibrationLedger(db_path=args.db)
    rules = ledger.get_ticker_rules()
    wheel_flags = load_wheel_flags(args.db)
    slots_map = load_dynamic_tranche_slots(args.db)

    snapshots = {tkr: fetch_intraday_context(tkr) for tkr in slots_map if tkr in rules}
    raw_active = audit_active_positions(ledger, snapshots, rules, wheel_flags)
    raw_entries, stand_downs = recommend_idle_tranche_entries(ledger, snapshots, rules, wheel_flags, slots_map)

    active_to_send = [a for a in raw_active if args.force or a["severity"] in ("URGENT", "WHEEL") or not was_already_alerted_today(args.db, a["dedup_key"])]
    entries_to_send = [e for e in raw_entries if args.force or not was_already_alerted_today(args.db, e["dedup_key"])]

    if not active_to_send and not entries_to_send and not args.always_notify:
        return

    titles = {"morning": "Open + 1h (10:30 AM ET)", "afternoon": "Close - 1h (3:00 PM ET)", "manual": "Manual On-Demand"}
    post_discord_intraday_brief(os.getenv("OPTIONS_WEBHOOK_URL"), titles[args.session], ledger.get_escrow_balance(), active_to_send, entries_to_send, stand_downs)
    for a in active_to_send:
        record_alert_dispatched(args.db, a["dedup_key"], args.session)
    for e in entries_to_send:
        record_alert_dispatched(args.db, e["dedup_key"], args.session)


if __name__ == "__main__":
    main()
