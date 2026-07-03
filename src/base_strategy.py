from abc import ABC, abstractmethod
import polars as pl
import duckdb

class BaseStrategy(ABC):
    """Abstract Base Class template enforcing architectural standard across all user models."""
    def __init__(self, data: pl.DataFrame, config: dict):
        """Initializes the base strategy class.

        Args:
            data: Polars DataFrame containing historical asset price data.
            config: A dictionary containing backtest configuration settings.
        """
        self.data = data
        self.config = config
        self.trades = []
        self.daily_metrics = []
        self.db_path = config.get("database", {}).get("path", "aql.duckdb") if config else "aql.duckdb"

    @abstractmethod
    def run_backtest(self) -> dict:
        """Runs the backtest simulation loop.

        Returns:
            A dictionary containing key performance metrics of the backtest execution.
        """
        pass

    @abstractmethod
    def generate_signals(self):
        """Calculates entry and exit signals or boundaries dynamically over the time series."""
        pass

    def check_macro_regime(self, trade_date, max_vix=30.0, require_spy_uptrend=False):
        """
        Master Filter: Checks if the macro environment permits trading on a given date.
        Returns True if safe to trade, False if circuit breakers are triggered.
        """
        con = duckdb.connect(self.db_path, read_only=True)
        
        # Pull the macro data for the requested date (or the most recent prior trading day)
        query = f"""
            SELECT vix_close, spy_close, tips_ief_ratio 
            FROM macro_regimes 
            WHERE date <= '{trade_date}' 
            ORDER BY date DESC 
            LIMIT 200
        """
        df = con.execute(query).df()
        con.close()
        
        if df.empty:
            return True # Default to allow if no macro data exists
            
        current_vix = df['vix_close'].iloc[0]
        
        # 1. Volatility Circuit Breaker
        if current_vix > max_vix:
            return False
            
        # 2. Trend Circuit Breaker (Optional: Price > 200 SMA)
        if require_spy_uptrend and len(df) == 200:
            current_spy = df['spy_close'].iloc[0]
            spy_sma_200 = df['spy_close'].mean()
            if current_spy < spy_sma_200:
                return False
                
        # Future expansion: Add logic for rapid spikes in TNX or TIPS/IEF ratio
        
        return True

    def get_optimization_grid(self):
        """
        Defines the parameter search space for Walk-Forward Optimization.
        Must be overridden by child strategy classes.
        Example return for a child class: 
        {'fast_window': np.arange(10, 50, 5), 'slow_window': np.arange(50, 200, 10)}
        """
        raise NotImplementedError("Strategy must define its parameter grid for WFO.")
