import duckdb
import pandas as pd

class DuckDBVectorBTAdapter:
    def __init__(self, db_path="aql.duckdb"):
        self.db_path = db_path

    def get_prices(self, tickers, start_date, end_date, price_col="adj_close"):
        """
        Pulls time-series data from DuckDB and pivots it for vectorbt compatibility.
        Returns a Pandas DataFrame with dates as index and tickers as columns.
        """
        con = duckdb.connect(self.db_path, read_only=True)
        
        tickers_str = ", ".join([f"'{t}'" for t in tickers])
        query = f"""
            SELECT date, ticker, {price_col} as price
            FROM daily_prices
            WHERE ticker IN ({tickers_str})
              AND date >= '{start_date}'
              AND date <= '{end_date}'
            ORDER BY date
        """
        df = con.execute(query).df()
        con.close()
        
        if df.empty:
            return pd.DataFrame()
            
        # Pivot the DataFrame for vectorbt multidimensional arrays
        vbt_df = df.pivot(index='date', columns='ticker', values='price')
        vbt_df.index = pd.to_datetime(vbt_df.index)
        return vbt_df
