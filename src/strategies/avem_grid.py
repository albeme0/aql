import sys
import os
# Add parent directory (src) to path for importing base_strategy
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polars as pl
import numpy as np
from base_strategy import BaseStrategy

class AssetValueEquilibratingBacktest(BaseStrategy):
    def generate_signals(self):
        """Calculates entry/exit boundaries. 
        
        Note: For the Asset-Value Equilibrating Model, signals are calculated 
        dynamically on path iterations in the run_backtest loop rather than 
        pre-computed.
        """
        pass # Grid models calculate signals on path iterations dynamically

    def run_backtest(self) -> dict:
        """Executes the grid backtesting simulation loop.

        Simulates portfolio rebalancing dynamically to match the target equity ratio,
        applying volatility-based target ratio modifications, transaction friction,
        and cash interest yield.

        Returns:
            A dictionary containing:
            - ticker: The stock ticker symbol.
            - final_nav: The ending Net Asset Value of the portfolio.
            - strategy_return_pct: The strategy percentage return.
        """
        cash = float(self.config["backtest"]["initial_capital"])
        base_ratio = self.config["backtest"]["target_equity_ratio"]
        current_target_ratio = base_ratio
        tolerance = self.config["backtest"]["rebalance_tolerance"]
        yield_rate = self.config["backtest"]["cash_yield"] / 365.25
        friction = self.config["backtest"]["friction_fee"]
        
        shares = 0.0
        grid_initialized = False
        
        # High-speed extraction via native Polars series arrays
        timestamps = self.data["date"].to_list()
        prices = self.data["close"].to_numpy().astype(float)
        start_anchor_price = float(prices[0])
        ticker = self.data["ticker"][0]

        for date, current_price in zip(timestamps, prices):
            current_price = float(current_price)
            if cash > 0 and grid_initialized:
                cash += (cash * yield_rate)

            current_nav = cash + (shares * current_price)
            current_ratio = (shares * current_price) / current_nav if current_nav > 0 else 0

            if not grid_initialized:
                target_val = current_nav * current_target_ratio
                shares = float(int(round(target_val / current_price)))
                cash -= (shares * current_price * (1 + friction))
                grid_initialized = True
                continue

            # Volatility Accelerant Logic
            if current_price >= start_anchor_price * 1.15:
                start_anchor_price = current_price
                if current_target_ratio < 0.85:
                    current_target_ratio += 0.05
            elif current_price <= start_anchor_price * 0.85:
                start_anchor_price = current_price
                current_target_ratio = base_ratio

            # Rebalancing Evaluation
            deviation = current_ratio - current_target_ratio
            if deviation <= -tolerance and cash > 0:
                deficit = (current_nav * current_target_ratio) - (shares * current_price)
                to_buy = float(int(round(deficit / current_price)))
                cost = to_buy * current_price * (1 + friction)
                if cash >= cost and to_buy > 0:
                    cash -= cost
                    shares += to_buy
            elif deviation >= tolerance and shares > 0:
                surplus = (shares * current_price) - (current_nav * current_target_ratio)
                to_sell = float(int(round(surplus / current_price)))
                if shares >= to_sell and to_sell > 0:
                    cash += (to_sell * current_price * (1 - friction))
                    shares -= to_sell

            self.daily_metrics.append({'date': date, 'nav': cash + (shares * current_price)})

        final_nav = cash + (shares * prices[-1])
        strat_return = ((final_nav - self.config["backtest"]["initial_capital"]) / self.config["backtest"]["initial_capital"]) * 100
        return {"ticker": ticker, "final_nav": final_nav, "strategy_return_pct": strat_return}
