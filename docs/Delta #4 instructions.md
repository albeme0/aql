Delta #4 instructions 

Here is the complete content for your delta#4.md file. You can save this directly to your repository root and point Antigravity (agy) to it to build out the Streamlit user interface.

Markdown
# Implementation Guide: Delta 4 - Interactive Visualization (UI)

## Objective
Implement Delta 4 for the Alb Quant Lab (aql) architecture. [cite_start]The goal is to build a Python-native frontend using Streamlit to tie the laboratory together[cite: 12, 36]. [cite_start]This dashboard must connect directly to the local `aql.duckdb` database in read-only mode to prevent thread locking, and use Plotly Express to render interactive equity curves and drawdowns[cite: 23, 39].

Please execute the following tasks to build the core `app.py` dashboard.

---

### Task 1: The Core Dashboard Architecture (`app.py`)
Create the main Streamlit application file at the root of the repository.

**Instructions:**
Create `app.py`. [cite_start]Set up the page configuration, establish a cached, read-only DuckDB connection [cite: 23][cite_start], and create the main interactive tabs: one for the Fundamental Screener, one for Strategy Selection, and one for Backtest Results[cite: 39].

```python
import streamlit as st
import duckdb
import pandas as pd
import plotly.express as px
from datetime import date

# Import AQL modules
from src.fundamental_screener import FundamentalScreener
from src.wfo_adapter import DuckDBVectorBTAdapter
from src.wfo_engine import WalkForwardOptimizer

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
Task 2: Implementing the Fundamental Screener Tab
Build the interface to interact with the screening logic created in Delta 1.

Instructions:
Inside the tab_screener context block, add UI inputs for the baseline S&P 500 P/E and the "as of date" to protect against lookahead bias. Then, execute the screen and display the resulting Polars dataframe.

Python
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
                as_of_date=target_date, 
                sp500_pe_baseline=sp500_pe
            ).to_pandas()
            
            if not results_df.empty:
                st.success(f"Found {len(results_df)} stocks meeting the criteria.")
                st.dataframe(results_df, use_container_width=True)
            else:
                st.warning("No stocks met the strict fundamental criteria for this date.")
Task 3: Implementing the WFO and Results Tabs
Connect the UI to the vectorbt engine created in Delta 3 to visualize the multi-dimensional grid search.

Instructions:
Inside the tab_wfo and tab_results context blocks, allow the user to select tickers and define parameter ranges. Use Plotly Express to visualize the vectorbt output.

Python
with tab_wfo:
    st.header("Walk-Forward Optimization (WFO) Setup")
    
    # Fetch available tickers for the dropdown
    tickers = con.execute("SELECT DISTINCT ticker FROM daily_prices ORDER BY ticker").df()['ticker'].tolist()
    
    selected_ticker = st.selectbox("Select Asset", tickers if tickers else ["META", "AAPL"])
    start_date = st.date_input("Start Date", value=pd.to_datetime("2015-01-01"))
    end_date = st.date_input("End Date", value=date.today())
    
    st.markdown("### Moving Average Grid Search Parameters")
    fast_ma_range = st.slider("Fast MA Range", 5, 50, (10, 30))
    slow_ma_range = st.slider("Slow MA Range", 50, 200, (50, 100))
    
    run_wfo = st.button("Execute Vectorized WFO")

with tab_results:
    if run_wfo:
        with st.spinner(f"Running high-speed optimization for {selected_ticker}..."):
            # 1. Pull Data
            adapter = DuckDBVectorBTAdapter(db_path="aql.duckdb")
            prices = adapter.get_prices([selected_ticker], start_date, end_date)
            
            if prices.empty:
                st.error("No price data found. Please run the ingestion pipeline.")
            else:
                # 2. Run Optimization Engine
                engine = WalkForwardOptimizer(prices)
                import numpy as np
                
                # Create the parameter arrays based on UI sliders
                fast_windows = np.arange(fast_ma_range[0], fast_ma_range[1] + 1, 5)
                slow_windows = np.arange(slow_ma_range[0], slow_ma_range[1] + 1, 10)
                
                # Get the multidimensional results and the portfolio object
                sortino_matrix, pf = engine.optimize_ma_crossover(fast_windows, slow_windows)
                
                # 3. Visualize Heatmap
                st.subheader("Sortino Ratio Surface (Parameter Heatmap)")
                # Unstack the vectorbt series for a Plotly heatmap
                heatmap_data = sortino_matrix.unstack(level=0) 
                fig_heat = px.imshow(
                    heatmap_data, 
                    labels=dict(x="Fast MA", y="Slow MA", color="Sortino Ratio"),
                    color_continuous_scale="Viridis"
                )
                st.plotly_chart(fig_heat, use_container_width=True)
                
                # 4. Visualize Best Equity Curve
                st.subheader("Optimal Equity Curve")
                best_params = sortino_matrix.idxmax()
                st.write(f"**Best Parameters Found:** Fast MA: {best_params[0]}, Slow MA: {best_params[1]}")
                
                # Extract the equity curve for the best parameter combination
                best_equity = pf.loc[:, best_params[0], best_params[1]].value()
                fig_equity = px.line(best_equity, title="Portfolio Value Over Time")
                st.plotly_chart(fig_equity, use_container_width=True)