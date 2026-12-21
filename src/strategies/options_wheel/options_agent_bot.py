#!/usr/bin/env python3
"""
options_agent_bot.py

Headless Roll Solver (`solve_top_roll_for_tranche`), Gemini 2.5 Pro Typed Tool Functions,
and Discord 2.x `/options` Slash-Command Bot (`eod-scan`, `roll-eval`, `whatif-roll`, `ask`).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from typing import Dict, List, Optional

from portfolio_regime_monitor import CalibrationLedger, MarketAnalytics
from roll_evaluator_tab import (
    ST_MARGINAL_TAX_RATE,
    WA_STANDARD_DEDUCTION,
    bs_call_price_and_delta,
    ensure_wheel_schema,
    fetch_roll_surface_headless,
    score_roll_candidates,
    solve_wheel_csp_reentry,
)

logger = logging.getLogger("options_agent_bot")


def solve_top_roll_for_tranche(
    ticker: str,
    cur_strike: float,
    cur_exp: str,
    contracts: int,
    entry_credit_per_sh: float,
    cost_basis: float,
    spot_override: Optional[float] = None,
    ytd_ltcg_used: float = WA_STANDARD_DEDUCTION,
    high_basis_wheel_ok: bool = False,
) -> dict:
    """Headless solver returning the #1 IRS § 1092 QCC roll (or Tier-3 BTC / Wheel Assignment verdict)."""
    cur_meta, raw_cand = fetch_roll_surface_headless(ticker=ticker, cur_strike=cur_strike, cur_exp=cur_exp)
    spot = float(spot_override) if spot_override is not None else float(cur_meta["spot"])
    btc_mark = float(cur_meta["btc_mark"])

    work = raw_cand.copy()
    if spot_override is not None and abs(spot - cur_meta["spot"]) > 0.50:
        btc_mark_calc, _ = bs_call_price_and_delta(
            spot, cur_strike, max(cur_meta["cur_dte"] / 365.0, 1.0 / 365.0), cur_meta["cur_iv"], div_yield=cur_meta["div_yield"]
        )
        btc_mark = round(btc_mark_calc, 2)
        r_sto, r_del = [], []
        for _, r in work.iterrows():
            p_n, d_n = bs_call_price_and_delta(
                spot, float(r["new_strike"]), max(int(r["new_dte"]) / 365.0, 1.0 / 365.0), float(r["new_iv"]), div_yield=cur_meta["div_yield"]
            )
            r_sto.append(round(p_n, 2))
            r_del.append(round(d_n, 4))
        work["sto_credit_per_sh"] = r_sto
        work["new_delta"] = r_del

    target_deltas = {"TSLA": 0.12, "MSFT": 0.20, "AMZN": 0.18, "NFLX": 0.16, "ANET": 0.20, "ARM": 0.16}
    summary, scored = score_roll_candidates(
        cand_df=work,
        spot=spot,
        cur_strike=cur_strike,
        entry_credit_per_sh=entry_credit_per_sh,
        btc_debit_per_sh=btc_mark,
        contracts=contracts,
        cost_basis=cost_basis,
        st_tax_rate=ST_MARGINAL_TAX_RATE,
        ytd_ltcg_used=ytd_ltcg_used,
        include_wa_tax=not high_basis_wheel_ok,
        target_max_delta=target_deltas.get(ticker, 0.18),
        high_basis_wheel_ok=high_basis_wheel_ok,
        short_term_shares=high_basis_wheel_ok,
    )

    qcc_rows = scored[scored["qcc_compliant"]]
    best_dict = qcc_rows.iloc[0].to_dict() if not qcc_rows.empty else None
    recommend_tier3 = bool(
        not high_basis_wheel_ok
        and (
            best_dict is None
            or str(best_dict.get("tier_verdict", "")).startswith("EXCEEDS 1.5x CAP")
        )
    )
    csp_ticket = (
        solve_wheel_csp_reentry(ticker, spot, contracts, cur_strike, 0.25, 42, cur_meta["cur_iv"], cur_meta["div_yield"])
        if summary["recommend_wheel_assignment"]
        else None
    )

    return {
        "ticker": ticker,
        "spot": spot,
        "btc_mark": btc_mark,
        "cur_delta": cur_meta["cur_delta"],
        "high_basis_wheel_ok": high_basis_wheel_ok,
        "recommend_wheel_assignment": summary["recommend_wheel_assignment"],
        "recommend_tier3_outright_btc": recommend_tier3,
        "assignment_tax_hit_usd": round(summary["assignment_tax_hit"], 2),
        "outright_btc_net_after_tax_usd": round(summary["outright_btc_net_economic_cost"], 2),
        "best_roll": best_dict,
        "wheel_csp_ticket": csp_ticket,
    }


def scan_all_open_breaches_with_optimal_rolls(db_path: str = "options_brier_ledger.db", force_all: bool = False) -> dict:
    ensure_wheel_schema(db_path)
    ledger = CalibrationLedger(db_path=db_path)
    rules = ledger.get_ticker_rules()
    with ledger._connect() as conn:
        conn.row_factory = sqlite3.Row
        open_rows = conn.execute("SELECT * FROM positions WHERE status = 'OPEN' AND COALESCE(option_type, 'CALL') = 'CALL'").fetchall()

    results: List[dict] = []
    snaps: Dict[str, dict] = {}
    for pos in open_rows:
        tkr = str(pos["ticker"])
        if tkr not in snaps:
            snaps[tkr] = MarketAnalytics.fetch_ticker_snapshot(tkr)
        opt = MarketAnalytics.evaluate_short_call(tkr, float(pos["strike"]), str(pos["expiration"]), snaps[tkr])
        if force_all or opt["delta"] >= ledger.tax_cfg.delta_alert_threshold:
            wheel_ok = rules[tkr].high_basis_wheel_ok if tkr in rules else False
            plan = solve_top_roll_for_tranche(
                ticker=tkr,
                cur_strike=float(pos["strike"]),
                cur_exp=str(pos["expiration"]),
                contracts=int(pos["contracts"]),
                entry_credit_per_sh=float(pos["entry_credit_per_share"]),
                cost_basis=float(pos["share_cost_basis"]),
                high_basis_wheel_ok=wheel_ok,
            )
            plan["position_id"] = int(pos["id"])
            results.append(plan)

    return {"escrow_balance_usd": ledger.get_escrow_balance(), "evaluated_positions": results}


# ============================================================================
# GEMINI 2.5 PRO AUTOMATIC PYTHON TOOL WRAPPERS (`google-genai`)
# ============================================================================

def tool_get_open_positions_and_escrow() -> str:
    """Returns active OPEN option tranches and current Buyback Escrow balance from SQLite."""
    db_path = os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db")
    ledger = CalibrationLedger(db_path=db_path)
    with ledger._connect() as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM positions WHERE status = 'OPEN'").fetchall()]
    return json.dumps({"escrow_balance_usd": ledger.get_escrow_balance(), "open_positions": rows})


def tool_evaluate_optimal_roll_by_position_id(position_id: int, spot_override: Optional[float] = None) -> str:
    """Solves the #1 IRS § 1092 QCC roll or High-Basis Wheel CSP flip for an open SQLite position."""
    db_path = os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db")
    ledger = CalibrationLedger(db_path=db_path)
    rules = ledger.get_ticker_rules()
    with ledger._connect() as conn:
        conn.row_factory = sqlite3.Row
        pos = conn.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()
    if not pos:
        return json.dumps({"error": f"Position #{position_id} not found"})
    tkr = str(pos["ticker"])
    plan = solve_top_roll_for_tranche(
        ticker=tkr,
        cur_strike=float(pos["strike"]),
        cur_exp=str(pos["expiration"]),
        contracts=int(pos["contracts"]),
        entry_credit_per_sh=float(pos["entry_credit_per_share"]),
        cost_basis=float(pos["share_cost_basis"]),
        spot_override=spot_override,
        high_basis_wheel_ok=rules[tkr].high_basis_wheel_ok if tkr in rules else False,
    )
    return json.dumps(plan)


def tool_evaluate_hypothetical_roll(
    ticker: str,
    strike: float,
    expiration: str,
    contracts: int,
    orig_credit: float,
    cost_basis: float,
    spot_override: Optional[float] = None,
    high_basis_wheel_ok: bool = False,
) -> str:
    """Evaluates § 1092 up-and-out rolls or Wheel assignment for any hypothetical option position."""
    plan = solve_top_roll_for_tranche(
        ticker=ticker.upper(),
        cur_strike=strike,
        cur_exp=expiration,
        contracts=contracts,
        entry_credit_per_sh=orig_credit,
        cost_basis=cost_basis,
        spot_override=spot_override,
        high_basis_wheel_ok=high_basis_wheel_ok,
    )
    return json.dumps(plan)


def tool_run_eod_breach_and_roll_scan(force_all: bool = False) -> str:
    """Scans all open tranches in SQLite for Delta >= 0.38 breaches and returns optimal roll plans."""
    db_path = os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db")
    return json.dumps(scan_all_open_breaches_with_optimal_rolls(db_path=db_path, force_all=force_all))


def run_gemini_options_agent_sync(user_prompt: str) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    resp = client.models.generate_content(
        model="gemini-2.5-pro",
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are an institutional Covered Option & High-Basis Wheel Risk Agent. "
                "Always enforce IRS Section 1092 Qualified Covered Call rules (>30 DTE, Strike >= Spot), "
                "30.8% Fed + WA LTCG protection on Low-Basis Core lots, and $0 Buyback Escrow draws on High-Basis Wheel lots."
            ),
            tools=[
                tool_get_open_positions_and_escrow,
                tool_evaluate_optimal_roll_by_position_id,
                tool_evaluate_hypothetical_roll,
                tool_run_eod_breach_and_roll_scan,
            ],
            temperature=0.1,
        ),
    )
    return resp.text or "No response returned."


def run_discord_bot() -> None:
    import discord
    from discord import app_commands

    intents = discord.Intents.default()
    bot = discord.Client(intents=intents)
    tree = app_commands.CommandTree(bot)
    grp = app_commands.Group(name="options", description="6,000-Share Covered Option & Wheel Risk Desk")

    @grp.command(name="eod-scan", description="Scan open SQLite positions and solve #1 §1092 QCC rolls")
    async def eod_scan(interaction: discord.Interaction, force_all: bool = False) -> None:
        await interaction.response.defer()
        res = scan_all_open_breaches_with_optimal_rolls(force_all=force_all)
        await interaction.followup.send(f"```json\n{json.dumps(res, indent=2)[:1850]}\n```")

    @grp.command(name="ask", description="Ask the Gemini 2.5 Pro Options & Tax Agent")
    async def ask_agent(interaction: discord.Interaction, prompt: str) -> None:
        await interaction.response.defer()
        answer = run_gemini_options_agent_sync(prompt)
        await interaction.followup.send(answer[:1950])

    tree.add_command(grp)

    @bot.event
    async def on_ready() -> None:
        await tree.sync()
        logger.info("Discord Options Agent Bot synced and online as %s", bot.user)

    bot.run(os.environ["DISCORD_BOT_TOKEN"])


if __name__ == "__main__":
    run_discord_bot()
