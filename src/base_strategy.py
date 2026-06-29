from abc import ABC, abstractmethod
import polars as pl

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
