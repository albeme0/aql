import duckdb
import polars as pl

class FundamentalScreener:
    def __init__(self, db_path="aql.duckdb"):
        self.db_path = db_path

    def run_buffett_screen(self, sp500_pe_baseline=25.0):
        con = duckdb.connect(self.db_path, read_only=True)
        
        query = """
            SELECT * FROM fundamentals 
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY date DESC) = 1
        """
        df = con.execute(query).pl()
        
        screened_df = df.filter(
            (pl.col("operating_margin") > 20) &       
            (pl.col("eps_growth_5yr") > 10) &         
            (pl.col("p_fcf") < 40) &                  
            (pl.col("pe_ratio") < sp500_pe_baseline) &
            (pl.col("div_yield") > 0) &               
            (pl.col("div_to_fcf") < 1.0) &            
            (pl.col("current_ratio") > 0)             
        )
        
        con.close()
        return screened_df
