#!/usr/bin/env python3
"""
portfolio_manager.py

Dynamic Portfolio Holdings Manager & Backtest-Driven Initial Tier Allocator
for `options_brier_ledger.db`.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
import logging
import math
import os
import sqlite3
from typing import Dict, List, Literal, Optional, Tuple

import numpy as np
import pandas as pd
try:
    import duckdb
    import polars as pl
except ImportError:
    duckdb = None
    pl = None
try:
    import yfinance as yf
except ImportError:
    from types import SimpleNamespace as _SNS
    yf = _SNS(Ticker=None)

from portfolio_regime_monitor import CalibrationLedger, MarketAnalytics
from roll_evaluator_tab import ensure_wheel_schema

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("portfolio_manager")

PortfolioAction = Literal["set", "add", "remove", "delete"]


def ensure_portfolio_manager_schema(db_path: str) -> None:
    CalibrationLedger(db_path=db_path)
    ensure_wheel_schema(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")

        cols = {r[1] for r in conn.execute("PRAGMA table_info(ticker_rules)").fetchall()}
        if "tranche_slots_json" not in cols:
            conn.execute("ALTER TABLE ticker_rules ADD COLUMN tranche_slots_json TEXT NOT NULL DEFAULT '[]'")
        if "is_active" not in cols:
            conn.execute("ALTER TABLE ticker_rules ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
        if "jump_99_5d_pct" not in cols:
            conn.execute("ALTER TABLE ticker_rules ADD COLUMN jump_99_5d_pct REAL NOT NULL DEFAULT 0.0")
        if "rescue_drag_ratio" not in cols:
            conn.execute("ALTER TABLE ticker_rules ADD COLUMN rescue_drag_ratio REAL NOT NULL DEFAULT 0.0")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_meta (
                key TEXT PRIMARY KEY,
                value_num REAL,
                value_text TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )

        rows = conn.execute(
            "SELECT ticker, shares_owned, max_active_contracts, tranche_slots_json, COALESCE(high_basis_wheel_ok, 0) FROM ticker_rules"
        ).fetchall()
        for tkr, sh, max_c, slots_str, wheel_ok in rows:
            if not slots_str or slots_str == "[]":
                total_c = int(sh) // 100
                low_jump = tkr in ("MSFT", "AMZN", "LLY", "GS", "XOM", "AAPL")
                extreme_jump = tkr in ("ARM",)
                j99 = 9.0 if low_jump else (26.0 if extreme_jump else (20.0 if tkr == "TSLA" else 14.0))
                slots, _, _ = allocate_contracts_to_tiers(
                    total_contracts=total_c,
                    jump_99_5d_pct=j99,
                    rescue_drag_ratio=0.14 if low_jump else 0.22,
                    high_basis_wheel_ok=bool(wheel_ok),
                )
                conn.execute(
                    "UPDATE ticker_rules SET tranche_slots_json = ?, max_active_contracts = ? WHERE ticker = ?",
                    (json.dumps(slots), sum(slots), tkr),
                )


def allocate_contracts_to_tiers(
    total_contracts: int,
    jump_99_5d_pct: float,
    rescue_drag_ratio: float,
    high_basis_wheel_ok: bool,
) -> Tuple[List[int], int, str]:
    if total_contracts <= 0:
        return [], 35, "ODD_LOT_UNCOVERABLE (<100 sh)"

    if jump_99_5d_pct < 11.0 and rescue_drag_ratio < 0.18:
        profile = "LOW_JUMP_GRINDER"
        rec_dte = 35
        coverage_cap = 0.80
        allow_tier_c = True
    elif jump_99_5d_pct < 18.0 and rescue_drag_ratio < 0.28:
        profile = "MOD_GAP_WHEEL" if high_basis_wheel_ok else "MOD_GAP_CORE"
        rec_dte = 42
        coverage_cap = 0.80 if high_basis_wheel_ok else (2.0 / 3.0)
        allow_tier_c = False
    else:
        profile = "EXTREME_SQUEEZE" if jump_99_5d_pct >= 25.0 else "FAT_TAIL_JUMP"
        rec_dte = 49
        coverage_cap = 0.60 if jump_99_5d_pct >= 25.0 else (2.0 / 3.0)
        allow_tier_c = False

    if total_contracts == 1:
        return [1], rec_dte, profile
    if total_contracts == 2:
        if profile in ("EXTREME_SQUEEZE", "FAT_TAIL_JUMP") and not high_basis_wheel_ok:
            return [1], rec_dte, profile
        return [1, 1], rec_dte, profile
    if total_contracts == 3:
        return ([2, 1] if high_basis_wheel_ok else [1, 1]), rec_dte, profile

    max_active = max(1, int(math.floor(total_contracts * coverage_cap + 1e-6)))

    if allow_tier_c and max_active >= 6:
        tier_a = int(round(max_active * 0.42))
        tier_b = int(round(max_active * 0.42))
        tier_c = max(0, max_active - tier_a - tier_b)
        slots = [s for s in (tier_a, tier_b, tier_c) if s > 0]
    else:
        tier_a = int(math.ceil(max_active / 2.0))
        tier_b = max(0, max_active - tier_a)
        slots = [s for s in (tier_a, tier_b) if s > 0]

    return slots, rec_dte, profile


def _recompute_escrow_watermark(conn: sqlite3.Connection) -> float:
    rows = conn.execute(
        "SELECT ticker, shares_owned, effective_cost_basis FROM ticker_rules WHERE is_active = 1 AND COALESCE(high_basis_wheel_ok, 0) = 0"
    ).fetchall()
    core_notional = 0.0
    for tkr, sh, basis in rows:
        px = 0.0
        try:
            px = float(yf.Ticker(tkr).fast_info.get("lastPrice") or 0.0)
        except Exception:
            px = 0.0
        if px <= 0:
            px = max(float(basis) * 3.0, 150.0)
        core_notional += int(sh) * px

    target = round((core_notional * 0.03) / 1000.0) * 1000.0 if core_notional > 0 else 0.0
    if core_notional > 0:
        target = max(10_000.0, target)

    conn.execute(
        "INSERT OR REPLACE INTO portfolio_meta VALUES ('escrow_target_cap', ?, NULL, ?)",
        (target, datetime.utcnow().isoformat()),
    )
    return float(target)


def manage_portfolio_holding(
    ticker: str,
    action: PortfolioAction,
    shares: int = 0,
    cost_basis: Optional[float] = None,
    high_basis_wheel_ok: Optional[bool] = None,
    zero_hold_earnings: Optional[bool] = None,
    db_path: str = "options_brier_ledger.db",
) -> dict:
    ensure_portfolio_manager_schema(db_path)
    tkr = ticker.upper().strip()
    now_iso = datetime.utcnow().isoformat()

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        existing = conn.execute("SELECT * FROM ticker_rules WHERE ticker = ?", (tkr,)).fetchone()
        open_calls_row = conn.execute(
            "SELECT COALESCE(SUM(contracts), 0) AS c FROM positions WHERE ticker = ? AND status = 'OPEN' AND COALESCE(option_type, 'CALL') = 'CALL'",
            (tkr,),
        ).fetchone()
        open_puts_row = conn.execute(
            "SELECT COALESCE(SUM(contracts), 0) AS p FROM positions WHERE ticker = ? AND status = 'OPEN' AND COALESCE(option_type, 'CALL') = 'PUT'",
            (tkr,),
        ).fetchone()

        open_call_contracts = int(open_calls_row["c"])
        open_put_contracts = int(open_puts_row["p"])

        old_shares = int(existing["shares_owned"]) if (existing and int(existing["is_active"]) == 1) else 0
        old_basis = float(existing["effective_cost_basis"]) if existing else 0.0

        if action == "set":
            if shares < 0:
                raise ValueError("Share quantity for 'set' must be >= 0.")
            new_shares = shares
            new_basis = float(cost_basis) if cost_basis is not None else old_basis
        elif action == "add":
            if shares <= 0:
                raise ValueError("Share quantity for 'add' must be > 0.")
            new_shares = old_shares + shares
            if cost_basis is not None and old_shares > 0 and old_basis > 0:
                new_basis = ((old_shares * old_basis) + (shares * float(cost_basis))) / new_shares
            elif cost_basis is not None:
                new_basis = float(cost_basis)
            else:
                new_basis = old_basis
        elif action == "remove":
            if shares <= 0:
                raise ValueError("Share quantity for 'remove' must be > 0.")
            if old_shares == 0:
                raise ValueError(f"Ticker {tkr} has 0 active shares to remove.")
            if shares > old_shares:
                raise ValueError(f"Cannot remove {shares} shares of {tkr}; only {old_shares} owned.")
            new_shares = old_shares - shares
            new_basis = float(cost_basis) if cost_basis is not None else old_basis
        elif action == "delete":
            new_shares = 0
            new_basis = old_basis
        else:
            raise ValueError(f"Unsupported portfolio action: {action}")

        required_shares_for_open_calls = open_call_contracts * 100
        if new_shares < required_shares_for_open_calls:
            deficit_contracts = math.ceil((required_shares_for_open_calls - new_shares) / 100.0)
            raise RuntimeError(
                f"NAKED CALL GUARD BLOCKED: {tkr} currently has {open_call_contracts} OPEN short CALL contract(s) "
                f"requiring {required_shares_for_open_calls} shares, so shares cannot drop to {new_shares}. "
                f"Buy-to-Close at least {deficit_contracts} contract(s) first."
            )

        if action == "delete" and (open_call_contracts + open_put_contracts) > 0:
            raise RuntimeError(
                f"Cannot delete {tkr} while {open_call_contracts} CALL and {open_put_contracts} PUT contracts remain OPEN."
            )

        if action == "delete" or (new_shares == 0 and open_put_contracts == 0 and action == "remove"):
            if existing:
                conn.execute(
                    "UPDATE ticker_rules SET shares_owned = 0, max_active_contracts = 0, tranche_slots_json = '[]', is_active = 0, updated_at = ? WHERE ticker = ?",
                    (now_iso, tkr),
                )
            escrow_target = _recompute_escrow_watermark(conn)
            return {"ticker": tkr, "action": action, "status": "DEACTIVATED", "shares_owned": 0, "escrow_target_usd": escrow_target}

        try:
            snap = MarketAnalytics.fetch_ticker_snapshot(tkr)
            spot = float(snap["spot"])
            rv_pct = float(snap["rv_30d"]) * 100.0
        except Exception:
            spot = new_basis if new_basis > 0 else 150.0
            rv_pct = 32.0

        if new_basis <= 0.0:
            new_basis = round(spot, 2)

        if high_basis_wheel_ok is not None:
            wheel_flag = bool(high_basis_wheel_ok)
        elif existing is not None:
            wheel_flag = bool(existing["high_basis_wheel_ok"])
        else:
            embedded_gain_pct = ((spot - new_basis) / max(1.0, spot)) * 100.0
            wheel_flag = embedded_gain_pct < 25.0

        j99_est = float(existing["jump_99_5d_pct"]) if (existing and float(existing["jump_99_5d_pct"]) > 0) else round(rv_pct * 0.42, 2)
        drag_est = float(existing["rescue_drag_ratio"]) if (existing and float(existing["rescue_drag_ratio"]) > 0) else 0.16

        total_contracts = new_shares // 100
        slots, rec_dte, profile = allocate_contracts_to_tiers(
            total_contracts=total_contracts,
            jump_99_5d_pct=j99_est,
            rescue_drag_ratio=drag_est,
            high_basis_wheel_ok=wheel_flag,
        )

        if existing is not None and int(existing["is_active"]) == 1:
            dte_val = int(existing["target_dte"])
            max_delta = float(existing["max_entry_delta"])
            min_vrp = float(existing["min_vrp_pts"])
            z_earn = bool(zero_hold_earnings) if zero_hold_earnings is not None else bool(existing["zero_hold_earnings"])
        else:
            dte_val = rec_dte
            if rec_dte == 35:
                max_delta, min_vrp, default_z = (0.20 if wheel_flag else 0.19), 1.5, False
            elif rec_dte == 42:
                max_delta, min_vrp, default_z = (0.20 if wheel_flag else 0.16), 2.5, True
            else:
                max_delta, min_vrp, default_z = (0.16 if wheel_flag else 0.12), 3.0, True
            z_earn = bool(zero_hold_earnings) if zero_hold_earnings is not None else default_z

        conn.execute(
            """
            INSERT INTO ticker_rules (
                ticker, shares_owned, max_active_contracts, target_dte,
                max_entry_delta, min_vrp_pts, zero_hold_earnings, updated_at,
                high_basis_wheel_ok, effective_cost_basis, tranche_slots_json,
                is_active, jump_99_5d_pct, rescue_drag_ratio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                shares_owned = excluded.shares_owned,
                max_active_contracts = excluded.max_active_contracts,
                target_dte = excluded.target_dte,
                max_entry_delta = excluded.max_entry_delta,
                min_vrp_pts = excluded.min_vrp_pts,
                zero_hold_earnings = excluded.zero_hold_earnings,
                updated_at = excluded.updated_at,
                high_basis_wheel_ok = excluded.high_basis_wheel_ok,
                effective_cost_basis = excluded.effective_cost_basis,
                tranche_slots_json = excluded.tranche_slots_json,
                is_active = 1,
                jump_99_5d_pct = excluded.jump_99_5d_pct,
                rescue_drag_ratio = excluded.rescue_drag_ratio
            """,
            (
                tkr, new_shares, sum(slots), dte_val, round(max_delta, 2), round(min_vrp, 2),
                int(z_earn), now_iso, int(wheel_flag), round(new_basis, 2),
                json.dumps(slots), j99_est, drag_est,
            ),
        )
        escrow_target = _recompute_escrow_watermark(conn)

    return {
        "ticker": tkr,
        "action": action,
        "old_shares": old_shares,
        "shares_owned": new_shares,
        "odd_lot_uncoverable_shares": new_shares % 100,
        "effective_cost_basis": round(new_basis, 2),
        "high_basis_wheel_ok": wheel_flag,
        "tranche_slots": slots,
        "max_active_contracts": sum(slots),
        "uncapped_shares": new_shares - (sum(slots) * 100),
        "target_dte": dte_val,
        "profile_est": profile,
        "portfolio_escrow_target_usd": escrow_target,
    }


def initialize_portfolio(
    holdings: List[dict],
    replace_existing: bool = False,
    db_path: str = "options_brier_ledger.db",
) -> List[dict]:
    ensure_portfolio_manager_schema(db_path)
    if replace_existing:
        keep_set = {h["ticker"].upper() for h in holdings}
        with sqlite3.connect(db_path) as conn:
            existing_tkrs = [r[0] for r in conn.execute("SELECT ticker FROM ticker_rules WHERE is_active = 1").fetchall()]
        for old_t in existing_tkrs:
            if old_t not in keep_set:
                manage_portfolio_holding(old_t, action="delete", db_path=db_path)

    return [
        manage_portfolio_holding(
            ticker=item["ticker"],
            action="set",
            shares=int(item["shares"]),
            cost_basis=float(item["cost_basis"]) if "cost_basis" in item else None,
            high_basis_wheel_ok=item.get("wheel"),
            zero_hold_earnings=item.get("zero_hold_earnings"),
            db_path=db_path,
        )
        for item in holdings
    ]


def _fetch_vix_5yr_series(start_dt: date, end_dt: date) -> pd.Series:
    """Attempts read-only DuckDB/Polars fast-path for `^VIX`, falling back seamlessly to `yfinance`."""
    duck_vix = MarketAnalytics.query_duckdb_daily_prices_polars(
        ticker="^VIX",
        start_date=start_dt,
        require_current_session=True,
    )
    if duck_vix is not None and len(duck_vix[0]) >= 80:
        v_pdf = duck_vix[0].select(["date", "adj_close"]).to_pandas()
        idx = pd.to_datetime(v_pdf["date"]).dt.normalize()
        ser = pd.Series(v_pdf["adj_close"].to_numpy(dtype=float) / 100.0, index=idx)
        return ser[~ser.index.duplicated(keep="last")]

    vix_hist = yf.Ticker("^VIX").history(start=start_dt.isoformat(), end=end_dt.isoformat(), auto_adjust=False)
    vix_close = (vix_hist["Close"] / 100.0).tz_localize(None)
    vix_close.index = vix_close.index.normalize()
    return vix_close


def _fetch_single_ticker_5yr_panel(ticker: str, vix_close: pd.Series, years: int = 5) -> pd.DataFrame:
    from backtest_vbt_covered_calls import compute_rsi_series, compute_yang_zhang_rv_series

    end_dt = date.today()
    start_dt = end_dt - timedelta(days=int(years * 365.25) + 95)
    bt_start_ts = pd.Timestamp(end_dt - timedelta(days=int(years * 365.25)))

    adj_hist: Optional[pd.DataFrame] = None
    raw_close_ser: Optional[pd.Series] = None
    div_ser: Optional[pd.Series] = None

    # Optional DuckDB (`read_only=True`) Polars fast-path when latest bar matches current NYSE session
    if duckdb is not None and pl is not None:
        aql_db_path = MarketAnalytics.resolve_aql_duckdb_path()
        if aql_db_path:
            try:
                with duckdb.connect(aql_db_path, read_only=True) as con:
                    pl_df = con.execute(
                        """
                        SELECT date, open, high, low, close, adj_close, volume
                        FROM daily_prices
                        WHERE ticker = ? AND date >= ?
                        ORDER BY date ASC
                        """,
                        [ticker, start_dt.isoformat()],
                    ).pl()
                    if not pl_df.is_empty() and len(pl_df) >= 80:
                        max_dt_val = pl_df["date"].max()
                        max_bar_date = max_dt_val.date() if isinstance(max_dt_val, datetime) else max_dt_val
                        if max_bar_date >= MarketAnalytics.latest_nyse_session_date():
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
                            pdf = adj_pl.to_pandas()
                            idx = pd.to_datetime(pdf["date"]).dt.normalize()
                            pdf.index = idx
                            pdf = pdf[~pdf.index.duplicated(keep="last")]
                            adj_hist = pdf[["Open", "High", "Low", "Close"]]
                            raw_close_ser = pdf["Raw_Close"]

                            div_pl = con.execute(
                                """
                                SELECT date, value
                                FROM corporate_actions
                                WHERE ticker = ? AND type = 'dividend' AND date >= ?
                                ORDER BY date ASC
                                """,
                                [ticker, start_dt.isoformat()],
                            ).pl()
                            div_ser = pd.Series(0.0, index=adj_hist.index)
                            if not div_pl.is_empty():
                                d_pdf = div_pl.to_pandas()
                                d_idx = pd.to_datetime(d_pdf["date"]).dt.normalize()
                                d_map = pd.Series(d_pdf["value"].to_numpy(dtype=float), index=d_idx).groupby(level=0).sum()
                                div_ser = div_ser.add(d_map.reindex(adj_hist.index, fill_value=0.0), fill_value=0.0)
            except Exception:
                adj_hist = None

    if adj_hist is None:
        tk = yf.Ticker(ticker)
        hist = tk.history(start=start_dt.isoformat(), end=end_dt.isoformat(), auto_adjust=False, actions=True)
        if hist.empty or len(hist) < 80:
            raise RuntimeError(f"Insufficient historical data for {ticker} ({len(hist)} bars).")

        hist = hist.copy()
        hist.index = hist.index.tz_localize(None).normalize()
        hist = hist[~hist.index.duplicated(keep="last")]
        adj_hist = MarketAnalytics._build_adjusted_ohlc_from_raw(hist)
        raw_close_ser = hist["Close"].astype(float)
        div_ser = hist["Dividends"].fillna(0.0) if "Dividends" in hist.columns else pd.Series(0.0, index=hist.index)

    assert raw_close_ser is not None and div_ser is not None
    rv_30 = compute_yang_zhang_rv_series(adj_hist, window=30)
    rv_10 = compute_yang_zhang_rv_series(adj_hist, window=10)
    rsi_14 = compute_rsi_series(adj_hist["Close"], period=14)
    aligned_vix = vix_close.reindex(adj_hist.index).ffill().bfill().fillna(0.18)

    iv_floor = float(np.clip(rv_30.median() * 0.72, 0.16, 0.45))
    blended = 0.70 * rv_30 + 0.30 * np.maximum(aligned_vix * 1.15, iv_floor)
    atm_iv = (blended.shift(2).bfill() * 1.085).clip(lower=iv_floor, upper=1.40)
    active_rv = 0.65 * rv_30 + 0.35 * rv_10
    vrp_pts = (atm_iv - active_rv) * 100.0
    div_yield = (div_ser.rolling(252, min_periods=1).sum() / raw_close_ser.clip(lower=1e-6)).clip(0.0, 0.06)

    ret_5d_pct = ((adj_hist["Close"] / adj_hist["Close"].shift(5)) - 1.0).dropna() * 100.0
    jump_99_5d = float(np.percentile(ret_5d_pct, 99)) if len(ret_5d_pct) > 20 else 14.0

    panel = pd.DataFrame(
        {
            "Close": adj_hist["Close"],
            "Raw_Close": raw_close_ser,
            "RSI_14": rsi_14,
            "RV_30": active_rv,
            "ATM_IV": atm_iv,
            "VRP_PTS": vrp_pts,
            "DIV_YIELD": div_yield,
        },
        index=adj_hist.index,
    )
    panel = panel[panel.index >= bt_start_ts]
    panel.attrs["jump_99_5d_pct"] = round(jump_99_5d, 2)
    return panel


def calibrate_initial_portfolio_tiers(db_path: str = "options_brier_ledger.db", years: int = 5) -> dict:
    from backtest_vbt_covered_calls import LEG_FRICTION_PER_CONTRACT, solve_otm_strike_for_delta
    from scipy.ndimage import uniform_filter

    ensure_portfolio_manager_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        holdings = conn.execute("SELECT * FROM ticker_rules WHERE is_active = 1 AND shares_owned > 0 ORDER BY shares_owned DESC").fetchall()

    if not holdings:
        raise RuntimeError("No active holdings found in SQLite.")

    end_dt = date.today()
    start_dt = end_dt - timedelta(days=int(years * 365.25) + 95)
    vix_close = _fetch_vix_5yr_series(start_dt, end_dt)

    delta_candidates = np.array([0.10, 0.12, 0.14, 0.16, 0.18, 0.20, 0.22])
    vrp_candidates = np.array([0.5, 1.5, 2.0, 2.5, 3.0, 3.5, 4.5])

    calibrated_rows, wave1_today, wave2_staggered, wave3_tactical = [], [], [], []
    now_iso = datetime.utcnow().isoformat()

    for h in holdings:
        tkr = str(h["ticker"])
        shares = int(h["shares_owned"])
        total_contracts = shares // 100
        wheel_ok = bool(h["high_basis_wheel_ok"])
        basis = float(h["effective_cost_basis"])

        panel = _fetch_single_ticker_5yr_panel(tkr, vix_close=vix_close, years=years)
        j99_5d = float(panel.attrs["jump_99_5d_pct"])
        prov_slots, rec_dte, _ = allocate_contracts_to_tiers(total_contracts, j99_5d, 0.15 if j99_5d < 11.0 else 0.22, wheel_ok)
        if total_contracts == 0:
            continue

        closes = panel["Close"].to_numpy(dtype=float)
        atm_ivs = panel["ATM_IV"].to_numpy(dtype=float)
        vrps = panel["VRP_PTS"].to_numpy(dtype=float)
        div_ys = panel["DIV_YIELD"].to_numpy(dtype=float)
        fridays_idx = np.where(panel.index.weekday == 4)[0]

        strike_cache: Dict[Tuple[int, float], Tuple[float, float]] = {}
        for f_i in fridays_idx:
            for dv in delta_candidates:
                k, p, _ = solve_otm_strike_for_delta(closes[f_i], float(dv), rec_dte, atm_ivs[f_i], div_ys[f_i])
                strike_cache[(int(f_i), float(dv))] = (k, p)

        util_mat = np.zeros((len(vrp_candidates), len(delta_candidates)), dtype=float)
        drag_mat = np.zeros_like(util_mat)
        yield_mat = np.zeros_like(util_mat)
        n_years = max(1.0, (panel.index[-1] - panel.index[0]).days / 365.25)
        avg_notional = float(np.mean(closes) * shares)
        sim_contracts = max(1, sum(prov_slots))

        for r_i, v_gate in enumerate(vrp_candidates):
            for c_i, d_val in enumerate(delta_candidates):
                gross_c, rescue_d, fric_c, next_free_idx = 0.0, 0.0, 0.0, 0
                for f_i in fridays_idx:
                    if f_i < next_free_idx or vrps[f_i] < v_gate:
                        continue
                    strike, sto_p = strike_cache[(int(f_i), float(d_val))]
                    exp_idx = min(len(closes) - 1, f_i + int(rec_dte * 5 / 7))
                    gross_c += sto_p * sim_contracts * 100.0
                    fric_c += sim_contracts * LEG_FRICTION_PER_CONTRACT
                    max_spot = float(np.max(closes[f_i : exp_idx + 1]))
                    if max_spot >= strike * 1.015:
                        if not wheel_ok:
                            overshoot = max(0.0, closes[exp_idx] - strike) + 0.35 * max(0.0, max_spot - strike)
                            rescue_d += overshoot * sim_contracts * 100.0
                            fric_c += sim_contracts * LEG_FRICTION_PER_CONTRACT
                        next_free_idx = exp_idx + 5
                    else:
                        fric_c += sim_contracts * LEG_FRICTION_PER_CONTRACT
                        next_free_idx = f_i + max(10, int(rec_dte * 0.38))

                net_pnl = gross_c - rescue_d - fric_c
                escrow_pen = (rescue_d * 0.55) if not wheel_ok else (d_val * 8_000.0 if d_val > 0.20 else 0.0)
                util_mat[r_i, c_i] = net_pnl - escrow_pen
                drag_mat[r_i, c_i] = rescue_d / max(1.0, gross_c)
                yield_mat[r_i, c_i] = ((net_pnl / n_years) / max(1.0, avg_notional)) * 100.0

        smoothed = uniform_filter(util_mat, size=3, mode="nearest")
        best_r, best_c = divmod(int(np.argmax(smoothed)), smoothed.shape[1])
        opt_vrp = float(vrp_candidates[best_r])
        opt_delta = float(delta_candidates[best_c])
        emp_drag = round(float(drag_mat[best_r, best_c]), 3)
        est_ann_yield = round(float(yield_mat[best_r, best_c]), 2)

        final_slots, final_dte, profile = allocate_contracts_to_tiers(total_contracts, j99_5d, emp_drag, wheel_ok)
        zero_hold_earn = bool(j99_5d >= 12.5 or wheel_ok)

        with sqlite3.connect(db_path) as conn:
            conn.execute(
                """
                UPDATE ticker_rules
                SET max_active_contracts = ?, target_dte = ?, max_entry_delta = ?,
                    min_vrp_pts = ?, zero_hold_earnings = ?, tranche_slots_json = ?,
                    jump_99_5d_pct = ?, rescue_drag_ratio = ?, updated_at = ?
                WHERE ticker = ?
                """,
                (sum(final_slots), final_dte, opt_delta, opt_vrp, int(zero_hold_earn), json.dumps(final_slots), j99_5d, emp_drag, now_iso, tkr),
            )

        live_vrp = float(vrps[-1])
        stagger_days = 10 if final_dte <= 35 else 14
        tier_a = final_slots[0] if len(final_slots) >= 1 else 0
        tier_b = final_slots[1] if len(final_slots) >= 2 else 0
        tier_c = final_slots[2] if len(final_slots) >= 3 else 0

        calibrated_rows.append(
            {
                "ticker": tkr, "policy": "WHEEL" if wheel_ok else "CORE_LOW_BASIS", "shares": shares,
                "basis": round(basis, 2), "jump_99_5d_pct": j99_5d, "rescue_drag": emp_drag, "profile": profile,
                "tier_a_c": tier_a, "tier_b_c": tier_b, "tier_c_c": tier_c, "slots": final_slots,
                "uncapped_shares": shares - sum(final_slots) * 100, "target_dte": final_dte,
                "opt_delta": opt_delta, "opt_min_vrp": opt_vrp, "est_ann_net_yield_pct": est_ann_yield,
            }
        )
        if tier_a > 0:
            wave1_today.append({"ticker": tkr, "contracts": tier_a, "instruction": f"Tier A ({final_dte} DTE @ <= {opt_delta:.2f} Δ if VRP >= {opt_vrp - 2.5:+.1f}p)"})
        if tier_b > 0:
            wave2_staggered.append({"ticker": tkr, "contracts": tier_b, "instruction": f"+{stagger_days}d stagger if VRP >= {opt_vrp:+.1f}p"})
        if tier_c > 0:
            wave3_tactical.append({"ticker": tkr, "contracts": tier_c, "instruction": f"+{stagger_days*2}d tactical on >=+0.75% green day & VRP >= {opt_vrp + 1.5:+.1f}p"})

    with sqlite3.connect(db_path) as conn:
        escrow_watermark = _recompute_escrow_watermark(conn)

    return {
        "calibrated_at": now_iso,
        "lookback_years": years,
        "escrow_target_watermark_usd": escrow_watermark,
        "tickers": calibrated_rows,
        "day1_rollout_waves": {
            "wave_1_immediate_tier_a": wave1_today,
            "wave_2_staggered_tier_b": wave2_staggered,
            "wave_3_tactical_tier_c": wave3_tactical,
        },
    }


def list_portfolio_holdings(db_path: str = "options_brier_ledger.db", verbose: bool = True) -> pd.DataFrame:
    ensure_portfolio_manager_schema(db_path)
    with sqlite3.connect(db_path) as conn:
        df = pd.read_sql_query(
            """
            SELECT ticker,
                   CASE WHEN COALESCE(high_basis_wheel_ok, 0) = 1 THEN 'WHEEL' ELSE 'CORE' END AS policy,
                   shares_owned, effective_cost_basis AS basis, tranche_slots_json AS tier_slots,
                   max_active_contracts AS max_c, (shares_owned - max_active_contracts * 100) AS uncapped_sh,
                   target_dte AS dte, max_entry_delta AS max_delta, min_vrp_pts AS min_vrp
            FROM ticker_rules WHERE is_active = 1 ORDER BY shares_owned DESC
            """,
            conn,
        )
    if verbose:
        print("\n" + df.to_string(index=False) + "\n")
    return df


def build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Portfolio Holdings CRUD & Backtest-Driven Tier Allocator")
    p.add_argument("--db", default=os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-book")
    sub.add_parser("list")
    for act in ("set", "add", "remove"):
        sp = sub.add_parser(act)
        sp.add_argument("--ticker", required=True)
        sp.add_argument("--shares", required=True, type=int)
        sp.add_argument("--basis", type=float, default=None)
        sp.add_argument("--wheel", type=int, choices=[0, 1], default=None)
    sp_del = sub.add_parser("delete")
    sp_del.add_argument("--ticker", required=True)
    sp_cal = sub.add_parser("calibrate-tiers")
    sp_cal.add_argument("--years", type=int, default=5)
    return p


if __name__ == "__main__":
    args = build_cli().parse_args()
    if args.cmd == "init-book":
        initialize_portfolio(
            holdings=[
                {"ticker": "MSFT", "shares": 1500, "cost_basis": 55.00, "wheel": False},
                {"ticker": "TSLA", "shares": 1500, "cost_basis": 40.00, "wheel": False},
                {"ticker": "AMZN", "shares": 1500, "cost_basis": 48.00, "wheel": False},
                {"ticker": "NFLX", "shares": 1500, "cost_basis": 18.00, "wheel": False},
                {"ticker": "ANET", "shares": 1000, "cost_basis": 189.56, "wheel": True},
                {"ticker": "ARM",  "shares": 1000, "cost_basis": 156.95, "wheel": True},
            ],
            db_path=args.db,
        )
        list_portfolio_holdings(args.db)
    elif args.cmd in ("set", "add", "remove"):
        manage_portfolio_holding(args.ticker, args.cmd, args.shares, args.basis, bool(args.wheel) if args.wheel is not None else None, db_path=args.db)
        list_portfolio_holdings(args.db)
    elif args.cmd == "delete":
        manage_portfolio_holding(args.ticker, "delete", db_path=args.db)
        list_portfolio_holdings(args.db)
    elif args.cmd == "list":
        list_portfolio_holdings(args.db)
    elif args.cmd == "calibrate-tiers":
        res = calibrate_initial_portfolio_tiers(db_path=args.db, years=args.years)
        list_portfolio_holdings(args.db)
        print(f"Dynamic 3.0% Low-Basis Core Escrow Watermark: ${res['escrow_target_watermark_usd']:,.0f}")
        for wave_key, items in res["day1_rollout_waves"].items():
            print(f"  [{wave_key}]")
            for it in items:
                print(f"    - {it['ticker']} ({it['contracts']}c): {it['instruction']}")
