import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polars as pl
import numpy as np
import logging
from base_strategy import BaseStrategy

class AssetValueEquilibratingBacktest(BaseStrategy):
    def generate_signals(self):
        """Signals are dynamically generated on-path inside the run_backtest loop."""
        pass

    def run_backtest(self) -> dict:
        cash = float(self.config["backtest"]["initial_capital"])
        base_ratio = self.config["backtest"]["target_equity_ratio"]
        current_target_ratio = base_ratio
        tolerance = self.config["backtest"]["rebalance_tolerance"]
        yield_rate = self.config["backtest"]["cash_yield"] / 365.25
        friction = self.config["backtest"]["friction_fee"]
        
        # Load liquidity parameter from configuration to avoid hardcoded variables (Constraint 0)
        max_volume_participation = float(self.config["backtest"]["max_volume_participation"])
        
        shares = 0.0
        grid_initialized = False
        pending_action, pending_shares = None, 0.0

        # Retrieve vectors for simulation (Constraint 2)
        timestamps = self.data["date"].to_list()
        open_prices = self.data["open"].to_numpy().astype(float)
        close_prices = self.data["adj_close"].to_numpy().astype(float)
        market_volumes = self.data["volume"].to_numpy().astype(float)
        
        start_anchor_price = float(close_prices[0])
        ticker = self.data["ticker"][0]

        for i in range(len(timestamps)):
            date = timestamps[i]
            current_open = float(open_prices[i])
            current_close = float(close_prices[i])
            daily_market_volume = float(market_volumes[i])
            
            # Phase 1: Execute Pending orders at morning Open (Constraint 4)
            if pending_action is not None:
                # Limit order execution based on liquidity constraint (Constraint 3)
                max_allowed_shares = daily_market_volume * max_volume_participation
                executed_shares = min(pending_shares, max_allowed_shares)
                
                if pending_action == 'BUY' and cash > 0:
                    cost = executed_shares * current_open * (1 + friction)
                    if cash < cost:
                        executed_shares = float(int(round(cash / (current_open * (1 + friction)))))
                        cost = executed_shares * current_open * (1 + friction)
                    if executed_shares > 0:
                        cash -= cost
                        shares += executed_shares
                elif pending_action == 'SELL' and shares > 0:
                    executed_shares = min(executed_shares, shares)
                    if executed_shares > 0:
                        cash += (executed_shares * current_open * (1 - friction))
                        shares -= executed_shares
                pending_action, pending_shares = None, 0.0

            if cash > 0 and grid_initialized:
                cash += (cash * yield_rate)

            current_nav = cash + (shares * current_close)
            current_ratio = (shares * current_close) / current_nav if current_nav > 0 else 0

            # Grid initialization
            if not grid_initialized:
                target_val = current_nav * current_target_ratio
                initial_shares = float(int(round(target_val / current_open)))
                max_init = daily_market_volume * max_volume_participation
                shares = min(initial_shares, float(int(max_init)))
                cash -= (shares * current_open * (1 + friction))
                grid_initialized = True
                start_anchor_price = current_close
                continue

            # Volatility Accelerant Logic
            if current_close >= start_anchor_price * 1.15:
                start_anchor_price = current_close
                if current_target_ratio < 0.85:
                    current_target_ratio += 0.05
            elif current_close <= start_anchor_price * 0.85:
                start_anchor_price = current_close
                current_target_ratio = base_ratio

            # Signal Generation for Tomorrow morning (Constraint 4: Calculated at Day T Close)
            deviation = current_ratio - current_target_ratio
            if deviation <= -tolerance:
                deficit = (current_nav * current_target_ratio) - (shares * current_close)
                pending_shares = float(int(round(deficit / current_close)))
                if pending_shares > 0:
                    pending_action = 'BUY'
            elif deviation >= tolerance:
                surplus = (shares * current_close) - (current_nav * current_target_ratio)
                pending_shares = float(int(round(surplus / current_close)))
                if pending_shares > 0:
                    pending_action = 'SELL'

            self.daily_metrics.append({'date': date, 'nav': cash + (shares * current_close)})

        final_nav = cash + (shares * close_prices[-1])
        strat_return = ((final_nav - self.config["backtest"]["initial_capital"]) / self.config["backtest"]["initial_capital"]) * 100
        return {"ticker": ticker, "final_nav": final_nav, "strategy_return_pct": strat_return}
