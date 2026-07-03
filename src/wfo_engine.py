import vectorbt as vbt
import numpy as np

class WalkForwardOptimizer:
    def __init__(self, price_data):
        self.price_data = price_data

    def create_splits(self, total_window_len=500, oos_len=100):
        """
        Splits data into rolling In-Sample (IS) and Out-of-Sample (OOS) windows.
        Example: 500-day window total, reserving the last 100 days for OOS testing.
        """
        splitter = vbt.RollingSplitter()
        split_indices = list(splitter.split(
            self.price_data.index,
            window_len=total_window_len,
            set_lens=(oos_len,),
            left_to_right=False
        ))
        return splitter, split_indices

    def optimize_ma_crossover(self, fast_windows, slow_windows, metric='sortino_ratio'):
        """
        Vectorized grid search for technical strategies.
        Evaluates all parameter combinations concurrently.
        """
        # Generate cartesian product combinations
        fast_comb, slow_comb = np.meshgrid(fast_windows, slow_windows)
        fast_windows_flat = fast_comb.flatten()
        slow_windows_flat = slow_comb.flatten()

        # Run combinations
        fast_ma = vbt.MA.run(self.price_data, window=fast_windows_flat, per_column=False)
        slow_ma = vbt.MA.run(self.price_data, window=slow_windows_flat, per_column=False)
        
        # Generate Signals
        entries = fast_ma.ma_crossed_above(slow_ma)
        exits = fast_ma.ma_crossed_below(slow_ma)
        
        # Build multi-dimensional portfolio
        pf = vbt.Portfolio.from_signals(
            self.price_data, 
            entries, 
            exits, 
            freq='1D',
            direction='both' # long and short
        )
        
        # Extract target metric for the optimization surface
        if metric == 'sortino_ratio':
            results = pf.sortino_ratio()
        elif metric == 'total_return':
            results = pf.total_return()
        else:
            results = pf.sharpe_ratio()
            
        return results, pf
