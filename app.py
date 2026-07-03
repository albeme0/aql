import streamlit as st
import duckdb
import pandas as pd
import numpy as np
import plotly.express as px
from datetime import date
import sys
import os

# Ensure src/ is in the python path
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

# Import AQL modules
from fundamental_screener import FundamentalScreener
from wfo_adapter import DuckDBVectorBTAdapter
from wfo_engine import WalkForwardOptimizer

st.set_page_config(page_title="AQL Dashboard", layout="wide")
st.title("🧪 Alb Quant Lab (AQL)")

# Establish cached read-only database connection to prevent locking during ingestion
@st.cache_resource
def get_db_connection():
    return duckdb.connect("aql.duckdb", read_only=True)

con = get_db_connection()

# Define UI Tabs
tab_screener, tab_wfo, tab_results = st.tabs([
    "📊 Fundamental Screener", 
    "⚙️ Strategy Selection & WFO", 
    "📈 Backtest Results"
])

# 1. Fundamental Screener Tab
with tab_screener:
    st.header("Warren Buffett Value Screener")
    
    col1, col2 = st.columns(2)
    with col1:
        target_date = st.date_input("As of Date (Lookahead Protection)", value=date.today())
    with col2:
        sp500_pe = st.number_input("S&P 500 Baseline P/E", value=25.0)
        
    if st.button("Run Fundamental Screen"):
        with st.spinner("Querying fundamentals..."):
            screener = FundamentalScreener(db_path="aql.duckdb")
            # Convert Polars DF to Pandas for Streamlit rendering
            results_df = screener.run_buffett_screen(
                as_of_date=target_date.strftime("%Y-%m-%d"), 
                sp500_pe_baseline=sp500_pe
            ).to_pandas()
            
            if not results_df.empty:
                st.success(f"Found {len(results_df)} stocks meeting the criteria.")
                st.dataframe(results_df, use_container_width=True)
            else:
                st.warning("No stocks met the strict fundamental criteria for this date.")

# 2. WFO tab
with tab_wfo:
    st.header("Walk-Forward Optimization (WFO) Setup")
    
    # Fetch available tickers for the dropdown
    tickers = []
    try:
        tickers = con.execute("SELECT DISTINCT ticker FROM daily_prices ORDER BY ticker").df()['ticker'].tolist()
    except Exception:
        pass
        
    selected_ticker = st.selectbox("Select Asset", tickers if tickers else ["AMD", "META", "AAPL"])
    start_date = st.date_input("Start Date", value=pd.to_datetime("2015-01-01"))
    end_date = st.date_input("End Date", value=date.today())
    
    st.markdown("### Moving Average Grid Search Parameters")
    fast_ma_range = st.slider("Fast MA Range", 5, 50, (10, 30))
    slow_ma_range = st.slider("Slow MA Range", 50, 200, (50, 100))
    
    run_wfo = st.button("Execute Vectorized WFO")

# 3. Backtest Results tab
with tab_results:
    if run_wfo:
        with st.spinner(f"Running high-speed optimization for {selected_ticker}..."):
            # 1. Pull Data
            adapter = DuckDBVectorBTAdapter(db_path="aql.duckdb")
            prices = adapter.get_prices([selected_ticker], start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d"))
            
            if prices.empty:
                st.error("No price data found. Please run the ingestion pipeline.")
            else:
                # 2. Run Optimization Engine
                engine = WalkForwardOptimizer(prices)
                
                # Create the parameter arrays based on UI sliders
                fast_windows = np.arange(fast_ma_range[0], fast_ma_range[1] + 1, 5)
                slow_windows = np.arange(slow_ma_range[0], slow_ma_range[1] + 1, 10)
                
                # Get the multidimensional results and the portfolio object
                sortino_matrix, pf = engine.optimize_ma_crossover(fast_windows, slow_windows)
                
                # 3. Visualize Heatmap
                st.subheader("Sortino Ratio Surface (Parameter Heatmap)")
                try:
                    # Select the ticker level from the MultiIndex
                    clean_matrix = sortino_matrix.xs(selected_ticker, level=2)
                    # Unstack the fast window (level 0) for the heatmap
                    heatmap_data = clean_matrix.unstack(level=0)
                    
                    fig_heat = px.imshow(
                        heatmap_data, 
                        labels=dict(x="Fast MA", y="Slow MA", color="Sortino Ratio"),
                        color_continuous_scale="Viridis"
                    )
                    st.plotly_chart(fig_heat, use_container_width=True)
                except Exception as e:
                    st.error(f"Error generating heatmap: {e}")
                
                # 4. Visualize Best Equity Curve
                st.subheader("Optimal Equity Curve")
                best_params = sortino_matrix.idxmax()
                st.write(f"**Best Parameters Found:** Fast MA: {best_params[0]}, Slow MA: {best_params[1]}")
                
                try:
                    # Extract the equity curve for the best parameter combination
                    best_equity = pf.value()[best_params]
                    best_equity_df = best_equity.to_frame(name="Portfolio Value")
                    fig_equity = px.line(best_equity_df, y="Portfolio Value", title="Portfolio Value Over Time")
                    st.plotly_chart(fig_equity, use_container_width=True)
                except Exception as e:
                    st.error(f"Error plotting equity curve: {e}")
    else:
        st.info("Configure your strategy parameters in the 'Strategy Selection & WFO' tab and click 'Execute Vectorized WFO' to run the backtest.")
