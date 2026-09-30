from strategies.covcall_d15_dte45 import run_covered_call_screener
import sys
import os
# Ensure the root directory and src directory are in the Python search path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

import yaml
import duckdb
import polars as pl
from ingest import run_upsert_pipeline
from strategies.avem_grid import AssetValueEquilibratingBacktest
from strategies.pairs_arb import run_pairs_screener
from strategies.options_vol import run_options_vol_screener
from fundamental_screener import FundamentalScreener

def main(config_path="config.yaml"):
    print("==================================================")
    print("        ALB QUANT LAB (AQL) WORKFLOW RUNNER       ")
    print("==================================================")
    
    # 1. Run Data Ingestion Sync
    print("\n[STEP 1] Running Database Ingestion Pipeline...")
    run_upsert_pipeline(config_path)
    
    # Load configuration
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        
    db_path = config["database"]["path"]
    
    # 1.5 Run Fundamental Screening
    print("\n[STEP 1.5] Running Fundamental Screener...")
    try:
        import datetime
        today_str = datetime.date.today().strftime("%Y-%m-%d")
        screener = FundamentalScreener(db_path)
        sp500_pe = float(config.get("fundamental_screening", {}).get("sp500_pe_baseline", 25.0))
        passed_stocks = screener.run_buffett_screen(as_of_date=today_str, sp500_pe_baseline=sp500_pe)
        print("\nFUNDAMENTAL SCREENING RESULTS (Buffett Screen):")
        if not passed_stocks.is_empty():
            print(passed_stocks)
        else:
            print("  ❌ No tickers passed the Warren Buffett fundamental checklist.")
    except Exception as e:
        print(f"  ❌ Error running fundamental screener: {e}")
        
    # 2. Run AVEM Grid Backtest
    print("\n[STEP 2] Running Asset-Value Equilibrating Grid Backtests...")
    # Open DB connection in read_only mode (Constraint 1)
    con = duckdb.connect(db_path, read_only=True)
    
    # Get all tickers that have prices ingested
    available_tickers = con.execute("SELECT DISTINCT ticker FROM daily_prices").df()['ticker'].tolist()
    
    if available_tickers:
        # We run the backtest for the first ticker in the database
        ticker_to_test = available_tickers[0]
        print(f"Loading daily price data for backtest: {ticker_to_test}...")
        
        # Load historical price series (Constraint 2: load open, close, adj_close, volume)
        data = con.execute("""
            SELECT ticker, date, open, high, low, close, adj_close, volume 
            FROM daily_prices 
            WHERE ticker = ? 
            ORDER BY date
        """, (ticker_to_test,)).pl()
        
        con.close()
        
        if not data.is_empty():
            print(f"Data successfully loaded ({len(data)} records). Initializing AVEM Grid strategy...")
            strategy = AssetValueEquilibratingBacktest(data, config)
            backtest_results = strategy.run_backtest()
            print("\nAVEM BACKTEST RESULTS:")
            print(f"  Asset Ticker:           {backtest_results['ticker']}")
            print(f"  Ending Portfolio NAV:   ${backtest_results['final_nav']:.2f}")
            print(f"  Strategy Return:        {backtest_results['strategy_return_pct']:.2f}%")
        else:
            print(f"No price records found for {ticker_to_test}.")
    else:
        con.close()
        print("No ingested price data found. Please check database sync.")
        
    # 3. Run Pairs Cointegration Screener
    print("\n[STEP 3] Running Cointegration Pairs Screener...")
    run_pairs_screener(config_path)
    
    # 4. Run Options Volatility Put Screener
    print("\n[STEP 4] Running Options Volatility Put Screener...")
    run_options_vol_screener(config_path)
    
    # 5. Run run_covered_call_screener(target_ticker=ticker_arg)
    print("\n[STEP 5] Running Covered Call Screener...")
    run_covered_call_screener(config_path)
    
    print("\n==================================================")
    print("        AQL WORKFLOW RUNNER COMPLETED             ")
    print("==================================================")

if __name__ == "__main__":
    main()
