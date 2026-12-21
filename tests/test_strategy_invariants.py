#!/usr/bin/env python3
"""
test_strategy_invariants.py

Deterministic, offline pytest suite verifying:
  1. IRS § 1092 Qualified Covered Call (QCC) >30 DTE & >= Spot straddle guards
  2. 2026 Federal (23.8%) + WA State (7.0% above $290,000 standard deduction) LTCG math
  3. High-Basis Wheel (`ANET`, `ARM`) $0-Escrow fork vs. Low-Basis Core (`TSLA`, `MSFT`) Tier-2/3 defense
  4. 3-Zone Underwater Cost-Basis Floor Guard + Form 8949 (`put_strike - put_credit`) persistence
  5. Rolling 20-tranche Brier Score auto-tightening (`y_bar > 1.5 * p_bar` -> -0.02 Δ, +1.5 VRP)
  6. Dynamic Portfolio Manager weighted-average basis CRUD, Naked Call Safety Guard, and Tier Sizing
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from typing import List

import pandas as pd
import pytest

# Ensure package directory is importable whether invoked from repo root or strategies dir
PKG_PATH = Path(__file__).resolve().parents[1] / "src" / "strategies" / "options_wheel"
if str(PKG_PATH) not in sys.path:
    sys.path.insert(0, str(PKG_PATH))

from portfolio_regime_monitor import CalibrationLedger
from portfolio_manager import allocate_contracts_to_tiers, manage_portfolio_holding
from roll_evaluator_tab import (
    FED_LTCG_NIIT_RATE,
    LEG_FRICTION_PER_CONTRACT,
    ST_MARGINAL_TAX_RATE,
    WA_EXCISE_RATE,
    WA_STANDARD_DEDUCTION,
    compute_assignment_tax,
    ensure_wheel_schema,
    is_qualified_covered_call,
    score_roll_candidates,
)
import daily_intraday_advisor as advisor


@pytest.fixture
def isolated_ledger(tmp_path, monkeypatch) -> CalibrationLedger:
    db_file = str(tmp_path / "test_options_brier.db")
    ledger = CalibrationLedger(db_path=db_file)
    ensure_wheel_schema(db_file)

    def _fake_snapshot(ticker: str) -> dict:
        return {
            "ticker": ticker,
            "spot": 350.0,
            "dma_50": 335.0,
            "rv_30d": 0.42,
            "atm_iv_45d": 0.48,
            "vrp_pts": 6.0,
            "div_yield": 0.0,
            "quarterly_div": 0.0,
            "ex_div_date": None,
            "next_earnings": None,
        }

    def _fake_eval_call(ticker: str, strike: float, expiration: str, snapshot: dict) -> dict:
        return {
            "dte": 49,
            "mark_price": 5.50,
            "iv": 0.48,
            "delta": 0.12,
            "intrinsic": 0.0,
            "extrinsic": 5.50,
        }

    monkeypatch.setattr("portfolio_regime_monitor.MarketAnalytics.fetch_ticker_snapshot", _fake_snapshot)
    monkeypatch.setattr("portfolio_regime_monitor.MarketAnalytics.evaluate_short_call", _fake_eval_call)
    return ledger


class FakeYFinanceTicker:
    def __init__(self, exp_str: str, calls_df: pd.DataFrame):
        self._exp_str = exp_str
        self._calls_df = calls_df

    @property
    def options(self) -> List[str]:
        return [self._exp_str]

    def option_chain(self, expiration: str) -> SimpleNamespace:
        assert expiration == self._exp_str
        return SimpleNamespace(calls=self._calls_df.copy(), puts=pd.DataFrame())


class TestSection1092QCCGuard:
    @pytest.mark.parametrize(
        "spot,new_strike,new_dte,expected",
        [
            (350.00, 355.00, 31, True),
            (350.00, 350.00, 35, True),
            (350.00, 360.00, 30, False),
            (350.00, 360.00, 21, False),
            (350.00, 349.99, 45, False),
        ],
    )
    def test_qcc_boundary_conditions(self, spot: float, new_strike: float, new_dte: int, expected: bool):
        assert is_qualified_covered_call(spot=spot, new_strike=new_strike, new_dte=new_dte) is expected

    def test_disqualified_rolls_are_ranked_last_and_flagged(self):
        cand_df = pd.DataFrame(
            [
                {"new_exp": "2027-01-10", "new_dte": 28, "days_added": 14, "new_strike": 405.0, "sto_credit_per_sh": 14.0, "new_iv": 0.45, "new_delta": 0.18},
                {"new_exp": "2027-02-19", "new_dte": 49, "days_added": 35, "new_strike": 395.0, "sto_credit_per_sh": 18.0, "new_iv": 0.45, "new_delta": 0.28},
                {"new_exp": "2027-02-19", "new_dte": 49, "days_added": 35, "new_strike": 425.0, "sto_credit_per_sh": 11.2, "new_iv": 0.45, "new_delta": 0.15},
            ]
        )
        _, scored = score_roll_candidates(
            cand_df=cand_df, spot=400.0, cur_strike=385.0, entry_credit_per_sh=5.40,
            btc_debit_per_sh=10.50, contracts=5, cost_basis=40.0, st_tax_rate=ST_MARGINAL_TAX_RATE,
            ytd_ltcg_used=WA_STANDARD_DEDUCTION, include_wa_tax=True, target_max_delta=0.14, high_basis_wheel_ok=False,
        )
        assert scored.iloc[0]["new_strike"] == 425.0
        assert bool(scored.iloc[0]["qcc_compliant"]) is True
        disq = scored[~scored["qcc_compliant"]]
        assert len(disq) == 2
        assert all(disq["tier_verdict"] == "DISQUALIFIED (§1092 Straddle Risk)")


class TestProgressiveFedAndWATaxMath:
    def test_full_30_8_pct_marginal_rate_when_wa_deduction_exhausted(self):
        gain = 500 * (390.0 - 40.0)
        tax, eff_rate = compute_assignment_tax(gain, ytd_ltcg_used=290_000.0, include_wa_tax=True, short_term_holding=False)
        assert eff_rate == pytest.approx(0.308, rel=1e-6)
        assert tax == pytest.approx(175_000.0 * 0.308, abs=0.01)

    def test_untouched_290k_wa_deduction_pays_23_8_pct_federal_only(self):
        tax, eff_rate = compute_assignment_tax(200_000.0, ytd_ltcg_used=0.0, include_wa_tax=True, short_term_holding=False)
        assert eff_rate == pytest.approx(FED_LTCG_NIIT_RATE, rel=1e-6)
        assert tax == pytest.approx(200_000.0 * 0.238, abs=0.01)

    def test_progressive_straddle_across_290k_wa_threshold(self):
        tax, eff_rate = compute_assignment_tax(150_000.0, ytd_ltcg_used=200_000.0, include_wa_tax=True, short_term_holding=False)
        expected_tax = (150_000.0 * 0.238) + (60_000.0 * WA_EXCISE_RATE)
        assert tax == pytest.approx(expected_tax, abs=0.01)
        assert eff_rate == pytest.approx(expected_tax / 150_000.0, rel=1e-6)

    def test_short_term_high_basis_wheel_holding_uses_37pct_st_rate_without_wa_excise(self):
        tax, eff_rate = compute_assignment_tax(8_000.0, ytd_ltcg_used=500_000.0, include_wa_tax=True, short_term_holding=True)
        assert eff_rate == pytest.approx(ST_MARGINAL_TAX_RATE, rel=1e-6)
        assert tax == pytest.approx(8_000.0 * 0.37, abs=0.01)


class TestHighBasisWheelZeroEscrowFork:
    def _debit_only_candidates(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {"new_exp": "2027-02-19", "new_dte": 42, "days_added": 28, "new_strike": 210.0, "sto_credit_per_sh": 9.50, "new_iv": 0.42, "new_delta": 0.19},
                {"new_exp": "2027-03-05", "new_dte": 56, "days_added": 42, "new_strike": 215.0, "sto_credit_per_sh": 8.90, "new_iv": 0.42, "new_delta": 0.17},
            ]
        )

    def test_high_basis_wheel_blocks_debit_rolls_and_triggers_assignment_flip(self):
        summary, scored = score_roll_candidates(
            cand_df=self._debit_only_candidates(), spot=205.0, cur_strike=195.0, entry_credit_per_sh=4.20,
            btc_debit_per_sh=12.00, contracts=4, cost_basis=186.0, st_tax_rate=0.37, ytd_ltcg_used=290_000.0,
            include_wa_tax=False, target_max_delta=0.20, high_basis_wheel_ok=True, short_term_shares=True,
        )
        assert summary["tier2_max_debit_cap"] == 0.0
        assert summary["recommend_wheel_assignment"] is True
        assert all(scored["tier_verdict"].str.startswith("SKIP DEBIT ROLL"))

    def test_high_basis_wheel_still_accepts_free_tier1_net_credit_lift(self):
        credit_cand = pd.DataFrame(
            [{"new_exp": "2027-02-26", "new_dte": 49, "days_added": 35, "new_strike": 210.0, "sto_credit_per_sh": 12.40, "new_iv": 0.44, "new_delta": 0.20}]
        )
        summary, scored = score_roll_candidates(
            cand_df=credit_cand, spot=205.0, cur_strike=195.0, entry_credit_per_sh=4.20,
            btc_debit_per_sh=12.00, contracts=4, cost_basis=186.0, st_tax_rate=0.37, ytd_ltcg_used=290_000.0,
            include_wa_tax=False, target_max_delta=0.20, high_basis_wheel_ok=True, short_term_shares=True,
        )
        assert summary["recommend_wheel_assignment"] is False
        assert scored.iloc[0]["net_roll_cash_usd"] == pytest.approx(160.0 - (8 * LEG_FRICTION_PER_CONTRACT), abs=0.01)
        assert scored.iloc[0]["tier_verdict"].startswith("TIER 1: Free Net-Credit Roll")

    def test_low_basis_core_allows_tier2_escrow_debit_rescue_within_1_5x_cap(self):
        summary, scored = score_roll_candidates(
            cand_df=self._debit_only_candidates(), spot=205.0, cur_strike=195.0, entry_credit_per_sh=6.00,
            btc_debit_per_sh=12.00, contracts=4, cost_basis=40.0, st_tax_rate=0.37, ytd_ltcg_used=290_000.0,
            include_wa_tax=True, target_max_delta=0.18, high_basis_wheel_ok=False,
        )
        assert summary["tier2_max_debit_cap"] == pytest.approx(3_600.0)
        assert scored.iloc[0]["tier_verdict"].startswith("TIER 2: Escrow Debit Rescue")

    def test_escrow_25pct_withholding_stops_at_50k_watermark(self, isolated_ledger: CalibrationLedger):
        with sqlite3.connect(isolated_ledger.db_path) as conn:
            conn.execute(
                "INSERT INTO escrow_ledger (ts, position_id, delta_cash, note) VALUES (?, NULL, 49500.0, 'Seed')",
                (datetime.utcnow().isoformat(),),
            )
        isolated_ledger.open_tranche("TSLA", 410.0, (date.today() + timedelta(days=49)).isoformat(), 5, 20.20, 40.0)
        assert isolated_ledger.get_escrow_balance() == pytest.approx(50_000.0, abs=0.01)


class TestUnderwaterCostBasisFloorGuard:
    def _mock_chain(self, monkeypatch, dte_days: int, rows: List[dict]) -> str:
        exp_str = (datetime.now(advisor.ET_TZ).date() + timedelta(days=dte_days)).isoformat()
        monkeypatch.setattr(advisor.yf, "Ticker", lambda _tkr: FakeYFinanceTicker(exp_str, pd.DataFrame(rows)))
        return exp_str

    def test_zone2_mild_drawdown_skips_below_basis_strikes_and_clamps_to_basis(self, monkeypatch):
        self._mock_chain(
            monkeypatch,
            dte_days=49,
            rows=[
                {"strike": 138.0, "impliedVolatility": 0.22, "bid": 2.10, "ask": 2.30, "lastPrice": 2.20},
                {"strike": 140.0, "impliedVolatility": 0.21, "bid": 1.60, "ask": 1.80, "lastPrice": 1.70},
                {"strike": 145.0, "impliedVolatility": 0.20, "bid": 0.85, "ask": 0.95, "lastPrice": 0.90},
            ],
        )
        pick, reject = advisor.pick_live_entry_call("ARM", 134.0, 0.0, 0.20, 49, 0.16, effective_cost_basis=140.50)
        assert reject is None
        assert pick is not None and pick["strike"] == 145.0 and pick["basis_clamped"] is True

    def test_zone3_deep_drawdown_blocks_penny_calls_and_triggers_stand_down(self, monkeypatch):
        self._mock_chain(
            monkeypatch,
            dte_days=49,
            rows=[
                {"strike": 120.0, "impliedVolatility": 0.45, "bid": 2.40, "ask": 2.60, "lastPrice": 2.50},
                {"strike": 141.0, "impliedVolatility": 0.35, "bid": 0.10, "ask": 0.16, "lastPrice": 0.13},
            ],
        )
        pick, reject = advisor.pick_live_entry_call("ARM", 105.0, 0.0, 0.35, 49, 0.16, effective_cost_basis=140.50)
        assert pick is None and reject is not None and "UNDERWATER BASIS GUARD" in reject

    def test_assigned_wheel_put_automatically_updates_form8949_effective_basis(self, isolated_ledger: CalibrationLedger):
        with sqlite3.connect(isolated_ledger.db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO positions (
                    ticker, strike, expiration, contracts, entry_date, entry_spot,
                    entry_credit_per_share, entry_delta, entry_iv, entry_rv,
                    entry_vrp_pts, dist_50dma_pct, share_cost_basis, status, option_type
                ) VALUES ('ANET', 175.0, '2027-02-19', 4, '2027-01-08', 186.0, 4.10, 0.25, 0.42, 0.38, 4.0, 1.5, 0.0, 'CLOSED', 'PUT')
                """
            )
            pos_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO brier_ledger (
                    position_id, ticker, closed_date, p_forecast, y_outcome,
                    brier_component, net_pnl_after_friction, exit_reason, entry_vrp_pts, dist_50dma_pct
                ) VALUES (?, 'ANET', '2027-02-19', 0.25, 0, 0.0625, 1617.20, 'PUT_ASSIGNED_WHEEL', 4.0, 1.5)
                """,
                (pos_id,),
            )
        bases = advisor.resolve_ticker_cost_bases(isolated_ledger.db_path)
        assert bases["ANET"] == pytest.approx(170.90, abs=0.01)


class TestBrierAutoCalibrationTrigger:
    def test_20_trade_breach_excess_tightens_delta_by_0_02_and_raises_vrp_by_1_5(self, isolated_ledger: CalibrationLedger):
        exp_str = (date.today() + timedelta(days=49)).isoformat()
        pos_ids = [isolated_ledger.open_tranche("TSLA", 420.0, exp_str, 5, 5.50, 40.0) for _ in range(20)]
        for idx, pid in enumerate(pos_ids):
            breached = 1 if idx in (3, 7, 11, 15, 19) else 0
            res = isolated_ledger.close_tranche(pid, 12.0 if breached else 2.20, breached, "TIER2_ROLL_DEBIT" if breached else "GTC_55PCT_PROFIT")
            if idx < 19:
                assert "Collecting sample" in res["calibration_action"]
            else:
                assert "AUTO-TIGHTENED TSLA" in res["calibration_action"]

        after_rule = isolated_ledger.get_ticker_rules()["TSLA"]
        assert after_rule.max_entry_delta == pytest.approx(0.10)
        assert after_rule.min_vrp_pts == pytest.approx(4.5)


class TestDynamicPortfolioManagerInvariants:
    def test_tier_allocation_templates(self):
        assert allocate_contracts_to_tiers(15, 9.2, 0.14, False)[0] == [5, 5, 2]   # MSFT/AMZN Low-Jump Grinder
        assert allocate_contracts_to_tiers(15, 21.0, 0.22, False)[0] == [5, 5]     # TSLA Fat-Tail Core
        assert allocate_contracts_to_tiers(10, 14.5, 0.19, True)[0] == [4, 4]      # ANET High-Basis Wheel
        assert allocate_contracts_to_tiers(10, 27.5, 0.25, True)[0] == [3, 3]      # ARM Extreme Squeeze

    def test_weighted_average_basis_and_naked_call_safety_guard(self, isolated_ledger: CalibrationLedger, monkeypatch):
        monkeypatch.setattr("portfolio_manager.yf.Ticker", lambda _t: SimpleNamespace(fast_info={"lastPrice": 185.0}))
        manage_portfolio_holding("ANET", "set", shares=1000, cost_basis=190.00, high_basis_wheel_ok=True, db_path=isolated_ledger.db_path)
        res = manage_portfolio_holding("ANET", "add", shares=500, cost_basis=175.00, db_path=isolated_ledger.db_path)
        assert res["shares_owned"] == 1500
        assert res["effective_cost_basis"] == pytest.approx((1000 * 190.0 + 500 * 175.0) / 1500.0, abs=0.01)

        # Open 8 short CALL contracts (requires 800 shares) -> trying to remove 800 shares (leaving 700) MUST raise RuntimeError!
        isolated_ledger.open_tranche("ANET", 205.0, (date.today() + timedelta(days=42)).isoformat(), 8, 4.10, 185.0)
        with pytest.raises(RuntimeError, match="NAKED CALL GUARD BLOCKED"):
            manage_portfolio_holding("ANET", "remove", shares=800, db_path=isolated_ledger.db_path)
