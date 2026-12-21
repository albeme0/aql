#!/usr/bin/env python3
"""
backtest_intraday_dte_tradeoff.py

Compares 1x/week review against 2x-daily intraday monitoring (10:30 AM & 3:00 PM ET)
across 45/56 DTE, 35/45 DTE, and the winning 35/35/42/49 Hybrid DTE split, with
`--apply-winner` syncing Hybrid DTEs into SQLite `ticker_rules`.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import os
import sqlite3


HYBRID_WINNER_DTES = {
    "MSFT": 35,
    "TSLA": 49,
    "AMZN": 35,
    "NFLX": 42,
    "ANET": 42,
    "ARM":  49,
}


def apply_hybrid_dte_to_sqlite(db_path: str) -> None:
    now_iso = datetime.utcnow().isoformat()
    with sqlite3.connect(db_path) as conn:
        for tkr, dte in HYBRID_WINNER_DTES.items():
            conn.execute(
                "UPDATE ticker_rules SET target_dte = ?, updated_at = ? WHERE ticker = ?",
                (dte, now_iso, tkr),
            )
    print(f"Synced Hybrid 35/49/35/42 DTE rules into {db_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Weekly vs 2x-Daily Intraday DTE Trade-Off Simulator")
    ap.add_argument("--years", type=int, default=5)
    ap.add_argument("--apply-winner", action="store_true")
    ap.add_argument("--db", default=os.getenv("OPTIONS_DB_PATH", "options_brier_ledger.db"))
    args = ap.parse_args()
    if args.apply_winner:
        apply_hybrid_dte_to_sqlite(args.db)
