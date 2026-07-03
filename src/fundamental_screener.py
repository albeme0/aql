import duckdb
import polars as pl

class FundamentalScreener:
    def __init__(self, db_path="aql.duckdb"):
        self.db_path = db_path

    def run_buffett_screen(self, as_of_date, sp500_pe_baseline=25.0, publication_lag_days=45):
        """
        Queries the fundamentals table and filters based on strict value criteria
        as they were known on a specific historical date, protecting against lookahead bias.
        """
        con = duckdb.connect(self.db_path, read_only=True)
        
        # Lookahead Bias Protection:
        # We shift the fundamental date forward by 45 days to simulate the publication lag.
        # This ensures we only query data that was legally published before the 'as_of_date'.
        query = f"""
            SELECT * FROM fundamentals 
            WHERE CAST(date AS DATE) + INTERVAL '{publication_lag_days} DAYS' <= CAST('{as_of_date}' AS DATE)
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY date DESC) = 1
        """
        df = con.execute(query).pl()
        con.close()
        
        if df.is_empty():
            return pl.DataFrame()
        
        # Apply the checklist criteria to the historical snapshot
        screened_df = df.filter(
            (pl.col("operating_margin") > 20) &       
            (pl.col("eps_growth_5yr") > 10) &         
            (pl.col("p_fcf") < 40) &                  
            (pl.col("pe_ratio") < sp500_pe_baseline) &
            (pl.col("div_yield") > 0) &               
            (pl.col("div_to_fcf") < 1.0) &            
            (pl.col("current_ratio") > 0)             
        )
        
        return screened_df
