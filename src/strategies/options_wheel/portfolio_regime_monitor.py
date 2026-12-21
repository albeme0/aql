#!/usr/bin/env python3
"""
portfolio_regime_monitor.py

Core SQLite WAL ledger (`options_brier_ledger.db`), dividend-adjusted Black-Scholes
analytics, 30-day Yang-Zhang realized volatility estimator, Buyback Escrow watermark
accounting, rolling 20-trade Brier Score auto-calibration, EOD exception scanner,
and Saturday `weekend-report`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Tuple
import urllib.request
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.stats import norm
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("portfolio_regime_monitor")


@dataclass(frozen=True)
class FrictionConfig:
    commission_per_contract: float = 0.65
    exchange_fee_per_contract: float = 0.05
    slippage_per_contract: float = 5.00  # $0.05/share * 100

    def leg_cost(self, contracts: int) -> float:
        per_c = self.commission_per_contract + self.exchange_fee_per_contract + self.slippage_per_contract
        return round(float(contracts) * per_c, 2)


@dataclass(frozen=True)
class TaxAndEscrowConfig:
    fed_ltcg_niit_rate: float = 0.238
    wa_excise_rate: float = 0.070
    wa_standard_deduction: float = 290_000.0
    st_marginal_rate: float = 0.370
    escrow_withhold_pct: float = 0.25
    escrow_target_cap: float = 50_000.0
    delta_alert_threshold: float = 0.38
    ex_div_days_window: int = 6
    ex_div_extrinsic_mult: float = 1.25
    earnings_days_window: int = 8


@dataclass
class TickerRule:
    ticker: str
    shares_owned: int
    max_active_contracts: int
    target_dte: int
    max_entry_delta: float
    min_vrp_pts: float
    zero_hold_earnings: bool
    high_basis_wheel_ok: bool = False
    effective_cost_basis: float = 0.0


DEFAULT_TICKER_RULES: Dict[str, TickerRule] = {
    "MSFT": TickerRule("MSFT", 1500, 12, 35, 0.20, 1.5, False, False, 55.00),
    "TSLA": TickerRule("TSLA", 1500, 10, 49, 0.12, 3.0, True,  False, 40.00),
    "AMZN": TickerRule("AMZN", 1500, 12, 35, 0.18, 2.0, False, False, 48.00),
    "NFLX": TickerRule("NFLX", 1500, 10, 42, 0.16, 2.5, True,  False, 18.00),
    "ANET": TickerRule("ANET", 1000,  8, 42, 0.20, 2.5, True,  True, 189.56),
    "ARM":  TickerRule("ARM",  1000,  6, 49, 0.16, 3.5, True,  True, 156.95),
}


class MarketAnalytics:
    RISK_FREE_RATE: float = 0.042
    ET_TZ = ZoneInfo("America/New_York")
    NYSE_HOLIDAYS = {
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    }

    @classmethod
    def resolve_aql_duckdb_path(cls) -> Optional[str]:
        """Resolves read-only `aql.duckdb` path (or returns None in standalone mode)."""
        env_path = os.getenv("AQL_DUCKDB_PATH")
        if env_path:
            p = Path(env_path)
            return str(p) if p.exists() else None
        cwd_candidate = Path("aql.duckdb")
        if cwd_candidate.exists():
            return str(cwd_candidate)
        repo_candidate = Path(__file__).resolve().parents[3] / "aql.duckdb"
        if repo_candidate.exists():
            return str(repo_candidate)
        return None

    @classmethod
    def latest_nyse_session_date(cls, now_et: Optional[datetime] = None) -> date:
        """Returns the current (or most recent completed) NYSE trading session date."""
        cur_et = now_et or datetime.now(cls.ET_TZ)
        d = cur_et.date()
        if cur_et.weekday() < 5 and cur_et.time() < time(9, 30):
            d -= timedelta(days=1)
        while d.weekday() >= 5 or d.isoformat() in cls.NYSE_HOLIDAYS:
            d -= timedelta(days=1)
        return d

    @staticmethod
    def _wilder_rsi_last(close_series: pd.Series, period: int = 14) -> float:
        if len(close_series) < period + 1:
            return 50.0
        delta = close_series.diff()
        gain = delta.clip(lower=0.0).ewm(alpha=1.0 / period, adjust=False).mean()
        loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / period, adjust=False).mean()
        rs = gain / loss.replace(0.0, np.nan)
        return float((100.0 - (100.0 / (1.0 + rs))).fillna(50.0).iloc[-1])

    @staticmethod
    def _build_adjusted_ohlc_from_raw(hist: pd.DataFrame) -> pd.DataFrame:
        """
        Enforces AQL's Dual-Price Vector Rule: scales OHLC by `Adj Close / Close`
        so split/dividend discontinuities never create phantom volatility or RSI spikes.
        """
        if "Adj Close" not in hist.columns:
            return hist[["Open", "High", "Low", "Close"]].copy()
        raw_c = hist["Close"].astype(float)
        adj_c = hist["Adj Close"].astype(float)
        ratio = np.where(raw_c > 0.0, adj_c / raw_c, 1.0)
        return pd.DataFrame(
            {
                "Open": hist["Open"].astype(float) * ratio,
                "High": hist["High"].astype(float) * ratio,
                "Low": hist["Low"].astype(float) * ratio,
                "Close": adj_c,
            },
            index=hist.index,
        )

    @classmethod
    def query_duckdb_daily_prices_polars(
        cls,
        ticker: str,
        start_date: date,
        require_current_session: bool = True,
    ) -> Optional[Tuple["pl.DataFrame", float, Optional[date]]]:
        """
        Zero-copy DuckDB (`read_only=True`) -> Polars query on `daily_prices`.
        Returns `(pl_df, latest_quarterly_div, cached_next_earnings)` when `MAX(date)`
        matches the current NYSE session, or `None` to trigger seamless `yfinance` fallback.
        """
        if duckdb is None or pl is None:
            return None
        db_path = cls.resolve_aql_duckdb_path()
        if not db_path:
            return None
        try:
            with duckdb.connect(db_path, read_only=True) as con:
                pl_df = con.execute(
                    """
                    SELECT date, open, high, low, close, adj_close, volume
                    FROM daily_prices
                    WHERE ticker = ? AND date >= ?
                    ORDER BY date ASC
                    """,
                    [ticker, start_date.isoformat()],
                ).pl()
                if pl_df.is_empty():
                    return None
                max_dt_val = pl_df["date"].max()
                max_bar_date = max_dt_val.date() if isinstance(max_dt_val, datetime) else max_dt_val
                if require_current_session and max_bar_date < cls.latest_nyse_session_date():
                    return None

                quarterly_div = 0.0
                try:
                    div_cutoff = (date.today() - timedelta(days=200)).isoformat()
                    div_row = con.execute(
                        """
                        SELECT value FROM corporate_actions
                        WHERE ticker = ? AND type = 'dividend' AND value > 0 AND date >= ?
                        ORDER BY date DESC LIMIT 1
                        """,
                        [ticker, div_cutoff],
                    ).fetchone()
                    if div_row and div_row[0] is not None:
                        quarterly_div = float(div_row[0])
                except Exception:
                    pass

                cached_earnings: Optional[date] = None
                try:
                    e_row = con.execute(
                        "SELECT next_earnings_date FROM portfolio WHERE ticker = ?",
                        [ticker],
                    ).fetchone()
                    if e_row and e_row[0] is not None:
                        ev = e_row[0]
                        cached_earnings = ev.date() if isinstance(ev, datetime) else ev
                except Exception:
                    pass

                return pl_df, quarterly_div, cached_earnings
        except Exception:
            return None

    @staticmethod
    def yang_zhang_rv(hist: pd.DataFrame, window: int = 30) -> float:
        """Returns annualized Yang-Zhang realized volatility as a decimal (e.g., 0.32)."""
        if len(hist) < window + 2:
            cc = np.log(hist["Close"] / hist["Close"].shift(1)).dropna()
            return float(cc.std() * np.sqrt(252)) if len(cc) > 2 else 0.30

        sub = hist.tail(window + 1).copy()
        log_ho = np.log(sub["High"] / sub["Open"])
        log_lo = np.log(sub["Low"] / sub["Open"])
        log_co = np.log(sub["Close"] / sub["Open"])
        log_oc = np.log(sub["Open"] / sub["Close"].shift(1)).dropna()
        log_cc = np.log(sub["Close"] / sub["Close"].shift(1)).dropna()

        rs = (log_ho * (log_ho - log_co) + log_lo * (log_lo - log_co)).iloc[1:]
        k = 0.34 / (1.34 + (window + 1) / max(1, window - 1))
        yz_var = float(log_oc.var(ddof=1)) + k * float(log_cc.var(ddof=1)) + (1.0 - k) * float(rs.mean())
        return float(math.sqrt(max(1e-8, yz_var) * 252.0))

    @staticmethod
    def bs_call_delta_and_price(
        spot: float,
        strike: float,
        t_years: float,
        iv: float,
        r: float = 0.042,
        div_yield: float = 0.0,
    ) -> Tuple[float, float]:
        """Returns (call_delta, theoretical_call_price)."""
        if t_years <= 0.0 or iv <= 0.0:
            intrinsic = max(0.0, spot - strike)
            return (1.0 if spot > strike else 0.0), intrinsic

        sqrt_t = math.sqrt(t_years)
        d1 = (math.log(spot / strike) + (r - div_yield + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
        d2 = d1 - iv * sqrt_t
        disc_q = math.exp(-div_yield * t_years)
        disc_r = math.exp(-r * t_years)

        delta = disc_q * float(norm.cdf(d1))
        price = spot * disc_q * float(norm.cdf(d1)) - strike * disc_r * float(norm.cdf(d2))
        return delta, max(0.0, price)

    @classmethod
    def _fetch_atm_iv(cls, tk: yf.Ticker, spot: float, target_dte: int = 45, fallback_rv: float = 0.32) -> float:
        today = date.today()
        exps = list(tk.options or [])
        if not exps:
            return round(fallback_rv * 1.08, 4)
        best_exp = min(exps, key=lambda e: abs((date.fromisoformat(e) - today).days - target_dte))
        calls = tk.option_chain(best_exp).calls
        if calls.empty:
            return round(fallback_rv * 1.08, 4)
        calls = calls.copy()
        calls["dist"] = (calls["strike"] - spot).abs()
        near = calls.nsmallest(3, "dist")
        valid = [float(v) for v in near.get("impliedVolatility", []) if pd.notna(v) and 0.05 < float(v) < 2.50]
        return round(float(np.median(valid)), 4) if valid else round(fallback_rv * 1.08, 4)

    @classmethod
    def fetch_ticker_snapshot(cls, ticker: str) -> dict:
        tk = yf.Ticker(ticker)
        start_cutoff = date.today() - timedelta(days=210)
        duck_res = cls.query_duckdb_daily_prices_polars(
            ticker=ticker,
            start_date=start_cutoff,
            require_current_session=True,
        )

        cached_earnings: Optional[date] = None
        if duck_res is not None and len(duck_res[0]) >= 35:
            pl_df, quarterly_div, cached_earnings = duck_res
            # Dual-Price Vector Rule:
            #   - Raw unadjusted `close` for option strike matching & IRS § 1092 (`Strike >= Spot`)
            #   - `adj_close` & adjusted OHLC ratios for Yang-Zhang RV, 50-DMA, and 14d Wilder RSI
            spot = float(pl_df["close"][-1])
            prev_close = float(pl_df["close"][-2]) if len(pl_df) >= 2 else spot
            day_chg_pct = round(((spot - prev_close) / max(1e-6, prev_close)) * 100.0, 2)

            adj_pl = pl_df.with_columns(
                pl.when(pl.col("close") > 0.0)
                .then(pl.col("adj_close") / pl.col("close"))
                .otherwise(1.0)
                .alias("_adj_ratio")
            ).select(
                (pl.col("open") * pl.col("_adj_ratio")).alias("Open"),
                (pl.col("high") * pl.col("_adj_ratio")).alias("High"),
                (pl.col("low") * pl.col("_adj_ratio")).alias("Low"),
                pl.col("adj_close").alias("Close"),
            )
            adj_hist = adj_pl.to_pandas()
            dma_50 = float(adj_hist["Close"].tail(50).mean())
            rv_30d = cls.yang_zhang_rv(adj_hist, window=30)
            rv_10d = cls.yang_zhang_rv(adj_hist, window=10)
            rsi_14 = round(cls._wilder_rsi_last(adj_hist["Close"], period=14), 1)
            div_yield = round((quarterly_div * 4.0) / spot, 4) if spot > 0 else 0.0
        else:
            hist = tk.history(period="6mo", interval="1d", auto_adjust=False, actions=True)
            if hist.empty:
                raise RuntimeError(f"Unable to fetch market OHLC for {ticker}")

            spot = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else spot
            day_chg_pct = round(((spot - prev_close) / max(1e-6, prev_close)) * 100.0, 2)

            adj_hist = cls._build_adjusted_ohlc_from_raw(hist)
            dma_50 = float(adj_hist["Close"].tail(50).mean())
            rv_30d = cls.yang_zhang_rv(adj_hist, window=30)
            rv_10d = cls.yang_zhang_rv(adj_hist, window=10)
            rsi_14 = round(cls._wilder_rsi_last(adj_hist["Close"], period=14), 1)

            divs = hist["Dividends"] if "Dividends" in hist.columns else pd.Series(dtype=float)
            nonzero_divs = divs[divs > 0]
            quarterly_div = float(nonzero_divs.iloc[-1]) if not nonzero_divs.empty else 0.0
            div_yield = round((quarterly_div * 4.0) / spot, 4) if spot > 0 else 0.0

        atm_iv = cls._fetch_atm_iv(tk, spot, target_dte=45, fallback_rv=rv_30d)
        vrp_pts = round((atm_iv - rv_30d) * 100.0, 2)

        ex_div_date: Optional[date] = None
        next_earnings: Optional[date] = cached_earnings
        try:
            cal = tk.calendar
            if isinstance(cal, dict):
                ed = cal.get("Ex-Dividend Date")
                if isinstance(ed, date):
                    ex_div_date = ed
                earn_list = cal.get("Earnings Date")
                if isinstance(earn_list, list) and earn_list and isinstance(earn_list[0], date):
                    next_earnings = earn_list[0]
        except Exception:
            pass

        return {
            "ticker": ticker,
            "spot": round(spot, 2),
            "dma_50": round(dma_50, 2),
            "rv_10d": round(rv_10d, 4),
            "rv_30d": round(rv_30d, 4),
            "atm_iv_45d": round(atm_iv, 4),
            "vrp_pts": vrp_pts,
            "day_chg_pct": day_chg_pct,
            "rsi_14": rsi_14,
            "div_yield": div_yield,
            "quarterly_div": round(quarterly_div, 4),
            "ex_div_date": ex_div_date,
            "next_earnings": next_earnings,
        }

    @classmethod
    def evaluate_short_call(cls, ticker: str, strike: float, expiration: str, snapshot: dict) -> dict:
        today = date.today()
        dte = max(0, (date.fromisoformat(expiration) - today).days)
        spot = float(snapshot["spot"])
        iv = float(snapshot["atm_iv_45d"])
        mark: Optional[float] = None

        try:
            tk = yf.Ticker(ticker)
            if expiration in (tk.options or []):
                calls = tk.option_chain(expiration).calls
                m = calls[np.isclose(calls["strike"], strike, atol=0.05)]
                if not m.empty:
                    r0 = m.iloc[0]
                    if float(r0.get("impliedVolatility", 0.0)) > 0.05:
                        iv = float(r0["impliedVolatility"])
                    b, a, lp = float(r0.get("bid", 0.0)), float(r0.get("ask", 0.0)), float(r0.get("lastPrice", 0.0))
                    mark = 0.5 * (b + a) if (b > 0 and a > 0) else (lp if lp > 0 else None)
        except Exception:
            pass

        delta, theo_px = cls.bs_call_delta_and_price(
            spot=spot,
            strike=strike,
            t_years=max(dte / 365.0, 1.0 / 365.0),
            iv=iv,
            div_yield=float(snapshot.get("div_yield", 0.0)),
        )
        final_px = round(mark if mark is not None else theo_px, 2)
        intrinsic = round(max(0.0, spot - strike), 2)
        extrinsic = round(max(0.0, final_px - intrinsic), 2)
        return {
            "dte": dte,
            "mark_price": final_px,
            "iv": round(iv, 4),
            "delta": round(delta, 4),
            "intrinsic": intrinsic,
            "extrinsic": extrinsic,
        }


class CalibrationLedger:
    def __init__(
        self,
        db_path: str = "options_brier_ledger.db",
        friction: Optional[FrictionConfig] = None,
        tax_cfg: Optional[TaxAndEscrowConfig] = None,
    ) -> None:
        self.db_path = db_path
        self.friction = friction or FrictionConfig()
        self.tax_cfg = tax_cfg or TaxAndEscrowConfig()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ticker_rules (
                    ticker TEXT PRIMARY KEY,
                    shares_owned INTEGER NOT NULL,
                    max_active_contracts INTEGER NOT NULL,
                    target_dte INTEGER NOT NULL,
                    max_entry_delta REAL NOT NULL,
                    min_vrp_pts REAL NOT NULL,
                    zero_hold_earnings INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    high_basis_wheel_ok INTEGER NOT NULL DEFAULT 0,
                    effective_cost_basis REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    strike REAL NOT NULL,
                    expiration TEXT NOT NULL,
                    contracts INTEGER NOT NULL,
                    entry_date TEXT NOT NULL,
                    entry_spot REAL NOT NULL,
                    entry_credit_per_share REAL NOT NULL,
                    entry_delta REAL NOT NULL,
                    entry_iv REAL NOT NULL,
                    entry_rv REAL NOT NULL,
                    entry_vrp_pts REAL NOT NULL,
                    dist_50dma_pct REAL NOT NULL,
                    share_cost_basis REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    option_type TEXT NOT NULL DEFAULT 'CALL'
                );
                CREATE TABLE IF NOT EXISTS brier_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    position_id INTEGER NOT NULL,
                    ticker TEXT NOT NULL,
                    closed_date TEXT NOT NULL,
                    p_forecast REAL NOT NULL,
                    y_outcome INTEGER NOT NULL,
                    brier_component REAL NOT NULL,
                    net_pnl_after_friction REAL NOT NULL,
                    exit_reason TEXT NOT NULL,
                    entry_vrp_pts REAL NOT NULL,
                    dist_50dma_pct REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS escrow_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    position_id INTEGER,
                    delta_cash REAL NOT NULL,
                    note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_meta (
                    key TEXT PRIMARY KEY,
                    value_num REAL,
                    value_text TEXT,
                    updated_at TEXT NOT NULL
                );
                """
            )
            now_iso = datetime.utcnow().isoformat()
            for r in DEFAULT_TICKER_RULES.values():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ticker_rules (
                        ticker, shares_owned, max_active_contracts, target_dte,
                        max_entry_delta, min_vrp_pts, zero_hold_earnings, updated_at,
                        high_basis_wheel_ok, effective_cost_basis
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r.ticker, r.shares_owned, r.max_active_contracts, r.target_dte,
                        r.max_entry_delta, r.min_vrp_pts, int(r.zero_hold_earnings),
                        now_iso, int(r.high_basis_wheel_ok), r.effective_cost_basis,
                    ),
                )

    def get_ticker_rules(self) -> Dict[str, TickerRule]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM ticker_rules").fetchall()
        out: Dict[str, TickerRule] = {}
        for row in rows:
            keys = row.keys()
            if "is_active" in keys and int(row["is_active"]) == 0:
                continue
            out[str(row["ticker"])] = TickerRule(
                ticker=str(row["ticker"]),
                shares_owned=int(row["shares_owned"]),
                max_active_contracts=int(row["max_active_contracts"]),
                target_dte=int(row["target_dte"]),
                max_entry_delta=float(row["max_entry_delta"]),
                min_vrp_pts=float(row["min_vrp_pts"]),
                zero_hold_earnings=bool(row["zero_hold_earnings"]),
                high_basis_wheel_ok=bool(row["high_basis_wheel_ok"]) if "high_basis_wheel_ok" in keys else False,
                effective_cost_basis=float(row["effective_cost_basis"]) if "effective_cost_basis" in keys else 0.0,
            )
        return out

    def get_escrow_balance(self) -> float:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(SUM(delta_cash), 0.0) FROM escrow_ledger").fetchone()
        return round(float(row[0]) if row else 0.0, 2)

    def get_escrow_target_cap(self) -> float:
        with self._connect() as conn:
            row = conn.execute("SELECT value_num FROM portfolio_meta WHERE key = 'escrow_target_cap'").fetchone()
        if row and row[0] is not None and float(row[0]) > 0:
            return float(row[0])
        return self.tax_cfg.escrow_target_cap

    def open_tranche(
        self,
        ticker: str,
        strike: float,
        expiration: str,
        contracts: int,
        credit_per_share: float,
        share_cost_basis: float,
        option_type: str = "CALL",
    ) -> int:
        tkr = ticker.upper().strip()
        opt_type = option_type.upper().strip()
        snap = MarketAnalytics.fetch_ticker_snapshot(tkr)
        opt = MarketAnalytics.evaluate_short_call(tkr, strike, expiration, snap)
        dist_50dma = ((snap["spot"] - snap["dma_50"]) / max(1e-6, snap["dma_50"])) * 100.0

        rules = self.get_ticker_rules()
        wheel_ok = rules[tkr].high_basis_wheel_ok if tkr in rules else False

        gross_credit = credit_per_share * 100.0 * contracts
        entry_friction = self.friction.leg_cost(contracts)
        net_entry_cash = max(0.0, gross_credit - entry_friction)

        cur_escrow = self.get_escrow_balance()
        cap = self.get_escrow_target_cap()
        escrow_add = 0.0 if wheel_ok else round(min(max(0.0, cap - cur_escrow), net_entry_cash * self.tax_cfg.escrow_withhold_pct), 2)

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO positions (
                    ticker, strike, expiration, contracts, entry_date, entry_spot,
                    entry_credit_per_share, entry_delta, entry_iv, entry_rv,
                    entry_vrp_pts, dist_50dma_pct, share_cost_basis, status, option_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    tkr, strike, expiration, contracts, date.today().isoformat(),
                    snap["spot"], credit_per_share, opt["delta"], opt["iv"], snap["rv_30d"],
                    snap["vrp_pts"], round(dist_50dma, 2), share_cost_basis, opt_type,
                ),
            )
            pos_id = int(cur.lastrowid)
            if escrow_add > 0.0:
                conn.execute(
                    "INSERT INTO escrow_ledger (ts, position_id, delta_cash, note) VALUES (?, ?, ?, ?)",
                    (datetime.utcnow().isoformat(), pos_id, escrow_add, f"25% withhold {tkr} #{pos_id}"),
                )

        gtc_45 = round(credit_per_share * 0.45, 2)
        logger.info(
            "OPENED #%d: %s %dx %s $%g%s @ $%.2f (Entry Δ %.2f | Escrow +$%.2f | Resting 55%% GTC BTC @ $%.2f)",
            pos_id, tkr, contracts, expiration, strike, opt_type[0], credit_per_share, opt["delta"], escrow_add, gtc_45,
        )
        return pos_id

    def close_tranche(
        self,
        position_id: int,
        debit_per_share: float,
        breached: int,
        exit_reason: str,
    ) -> dict:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            pos = conn.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()
            if not pos:
                raise ValueError(f"Position #{position_id} not found.")
            if str(pos["status"]) == "CLOSED":
                raise ValueError(f"Position #{position_id} is already CLOSED.")

            tkr = str(pos["ticker"])
            contracts = int(pos["contracts"])
            entry_cred = float(pos["entry_credit_per_share"])
            p_forecast = float(pos["entry_delta"])
            entry_vrp = float(pos["entry_vrp_pts"])
            dist_50 = float(pos["dist_50dma_pct"])

            entry_fric = self.friction.leg_cost(contracts)
            exit_fric = 0.0 if debit_per_share <= 0.0 else self.friction.leg_cost(contracts)
            net_pnl = round(((entry_cred - debit_per_share) * 100.0 * contracts) - entry_fric - exit_fric, 2)
            y_val = 1 if int(breached) else 0
            brier_comp = round((p_forecast - y_val) ** 2, 6)

            rule_row = conn.execute("SELECT COALESCE(high_basis_wheel_ok, 0) FROM ticker_rules WHERE ticker = ?", (tkr,)).fetchone()
            wheel_ok = bool(rule_row[0]) if rule_row else False

            conn.execute("UPDATE positions SET status = 'CLOSED' WHERE id = ?", (position_id,))
            conn.execute(
                """
                INSERT INTO brier_ledger (
                    position_id, ticker, closed_date, p_forecast, y_outcome,
                    brier_component, net_pnl_after_friction, exit_reason,
                    entry_vrp_pts, dist_50dma_pct
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    position_id, tkr, date.today().isoformat(), p_forecast, y_val,
                    brier_comp, net_pnl, exit_reason, entry_vrp, dist_50,
                ),
            )

            if net_pnl < 0.0 and not wheel_ok:
                conn.execute(
                    "INSERT INTO escrow_ledger (ts, position_id, delta_cash, note) VALUES (?, ?, ?, ?)",
                    (datetime.utcnow().isoformat(), position_id, net_pnl, f"{exit_reason} {tkr} #{position_id}"),
                )

            cal_msg = self._run_auto_calibration(conn, tkr)

        return {
            "position_id": position_id,
            "ticker": tkr,
            "net_pnl_after_friction": net_pnl,
            "brier_component": brier_comp,
            "escrow_balance": self.get_escrow_balance(),
            "calibration_action": cal_msg,
        }

    def _run_auto_calibration(self, conn: sqlite3.Connection, ticker: str) -> str:
        rows = conn.execute(
            "SELECT p_forecast, y_outcome FROM brier_ledger WHERE ticker = ? ORDER BY id DESC LIMIT 20",
            (ticker,),
        ).fetchall()
        if len(rows) < 20:
            return f"Collecting sample ({len(rows)}/20 closed tranches on {ticker})"

        p_bar = float(np.mean([r[0] for r in rows]))
        y_bar = float(np.mean([r[1] for r in rows]))
        if y_bar > 1.5 * p_bar:
            cur = conn.execute(
                "SELECT max_entry_delta, min_vrp_pts FROM ticker_rules WHERE ticker = ?",
                (ticker,),
            ).fetchone()
            if cur:
                new_delta = round(max(0.08, float(cur[0]) - 0.02), 2)
                new_vrp = round(min(8.0, float(cur[1]) + 1.5), 2)
                conn.execute(
                    "UPDATE ticker_rules SET max_entry_delta = ?, min_vrp_pts = ?, updated_at = ? WHERE ticker = ?",
                    (new_delta, new_vrp, datetime.utcnow().isoformat(), ticker),
                )
                return (
                    f"AUTO-TIGHTENED {ticker}: 20-trade breach {y_bar:.1%} > 1.5x implied {p_bar:.1%} -> "
                    f"max_entry_delta={new_delta:.2f}, min_vrp_pts={new_vrp:+.1f}"
                )
        return f"CALIBRATED {ticker}: 20-trade breach {y_bar:.1%} vs implied {p_bar:.1%}"


class EODAlertEngine:
    def __init__(self, ledger: CalibrationLedger, webhook_url: Optional[str] = None) -> None:
        self.ledger = ledger
        self.webhook_url = webhook_url or os.getenv("OPTIONS_WEBHOOK_URL")

    def run_eod_scan(self) -> List[dict]:
        cfg = self.ledger.tax_cfg
        rules = self.ledger.get_ticker_rules()
        today = date.today()
        with self.ledger._connect() as conn:
            conn.row_factory = sqlite3.Row
            open_rows = conn.execute("SELECT * FROM positions WHERE status = 'OPEN'").fetchall()

        alerts: List[dict] = []
        snaps: Dict[str, dict] = {}
        for pos in open_rows:
            tkr = str(pos["ticker"])
            if tkr not in snaps:
                snaps[tkr] = MarketAnalytics.fetch_ticker_snapshot(tkr)
            snap = snaps[tkr]
            opt = MarketAnalytics.evaluate_short_call(tkr, float(pos["strike"]), str(pos["expiration"]), snap)
            reasons: List[str] = []
            if opt["delta"] >= cfg.delta_alert_threshold:
                reasons.append(f"DELTA BREACH ({opt['delta']:.2f} >= {cfg.delta_alert_threshold:.2f})")
            if snap["ex_div_date"] and snap["quarterly_div"] > 0:
                d_ex = (snap["ex_div_date"] - today).days
                if 0 <= d_ex <= cfg.ex_div_days_window and opt["intrinsic"] > 0 and opt["extrinsic"] < cfg.ex_div_extrinsic_mult * snap["quarterly_div"]:
                    reasons.append(f"EX-DIV PIN ({d_ex}d to {snap['ex_div_date']})")
            rule = rules.get(tkr)
            if snap["next_earnings"] and rule:
                d_earn = (snap["next_earnings"] - today).days
                profit_pct = ((float(pos["entry_credit_per_share"]) - opt["mark_price"]) / max(0.01, float(pos["entry_credit_per_share"]))) * 100.0
                if 0 <= d_earn <= cfg.earnings_days_window and (rule.zero_hold_earnings or profit_pct >= 50.0):
                    reasons.append(f"EARNINGS GATE ({d_earn}d to {snap['next_earnings']})")
            if reasons:
                alerts.append({"position_id": int(pos["id"]), "ticker": tkr, "reasons": reasons, "delta": opt["delta"]})

        if alerts and self.webhook_url:
            self._dispatch_webhook(alerts)
        return alerts

    def _dispatch_webhook(self, alerts: List[dict]) -> None:
        lines = [f"• **#{a['position_id']} {a['ticker']}** (`{a['delta']:.2f} Δ`): {', '.join(a['reasons'])}" for a in alerts]
        payload = json.dumps({"content": "🚨 **EOD Options Exception Alert**\n" + "\n".join(lines)}).encode("utf-8")
        req = urllib.request.Request(self.webhook_url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=10)


def generate_weekend_report(ledger: CalibrationLedger) -> None:
    rules = ledger.get_ticker_rules()
    escrow = ledger.get_escrow_balance()
    cap = ledger.get_escrow_target_cap()
    print("\n" + "=" * 104)
    print(f"SATURDAY VRP REGIME & BRIER CALIBRATION AUDIT | Buyback Escrow: ${escrow:,.2f} / ${cap:,.0f}")
    print("=" * 104)
    print(f"{'TICKER':<8} {'SPOT':>9} {'45d IV':>8} {'30d RV':>8} {'VRP':>8} {'MIN GATE':>9} {'REGIME VERDICT':<24} {'BRIER':>8} {'NET PNL':>11}")
    print("-" * 104)
    with ledger._connect() as conn:
        for tkr, rule in rules.items():
            snap = MarketAnalytics.fetch_ticker_snapshot(tkr)
            b_row = conn.execute(
                "SELECT AVG(brier_component), COALESCE(SUM(net_pnl_after_friction), 0.0) FROM brier_ledger WHERE ticker = ?",
                (tkr,),
            ).fetchone()
            bs = f"{float(b_row[0]):.4f}" if (b_row and b_row[0] is not None) else "—"
            pnl = float(b_row[1]) if b_row else 0.0
            verdict = "GREEN VRP" if snap["vrp_pts"] >= rule.min_vrp_pts else ("THIN VRP (Slot A)" if snap["vrp_pts"] >= rule.min_vrp_pts - 2.5 else "HARD STAND-DOWN")
            print(
                f"{tkr:<8} ${snap['spot']:>8.2f} {snap['atm_iv_45d']*100:>7.1f}% {snap['rv_30d']*100:>7.1f}% "
                f"{snap['vrp_pts']:>+7.1f}p {rule.min_vrp_pts:>+8.1f}p {verdict:<24} {bs:>8} ${pnl:>10,.0f}"
            )
    print("=" * 104 + "\n")


def build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Options Regime Monitor, Escrow & Brier Calibration Ledger")
    p.add_argument("--db", default=os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")

    sp_open = sub.add_parser("open")
    sp_open.add_argument("--ticker", required=True)
    sp_open.add_argument("--strike", required=True, type=float)
    sp_open.add_argument("--exp", required=True)
    sp_open.add_argument("--contracts", required=True, type=int)
    sp_open.add_argument("--credit", required=True, type=float)
    sp_open.add_argument("--basis", required=True, type=float)
    sp_open.add_argument("--type", default="CALL", choices=["CALL", "PUT"])

    sp_close = sub.add_parser("close")
    sp_close.add_argument("--id", required=True, type=int)
    sp_close.add_argument("--debit", required=True, type=float)
    sp_close.add_argument("--breached", required=True, type=int, choices=[0, 1])
    sp_close.add_argument("--reason", required=True)

    sub.add_parser("eod-check")
    sub.add_parser("weekend-report")
    return p


if __name__ == "__main__":
    args = build_cli().parse_args()
    ledger = CalibrationLedger(db_path=args.db)
    if args.cmd == "init":
        logger.info("Initialized SQLite WAL schema at %s", args.db)
    elif args.cmd == "open":
        ledger.open_tranche(args.ticker, args.strike, args.exp, args.contracts, args.credit, args.basis, args.type)
    elif args.cmd == "close":
        res = ledger.close_tranche(args.id, args.debit, args.breached, args.reason)
        logger.info("CLOSED: %s", json.dumps(res))
    elif args.cmd == "eod-check":
        EODAlertEngine(ledger).run_eod_scan()
    elif args.cmd == "weekend-report":
        generate_weekend_report(ledger)
