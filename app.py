import streamlit as st
import duckdb
import pandas as pd
import numpy as np
import plotly.express as px
import time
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

# --- Left Panel (Sidebar): Database Tickers ---
with st.sidebar:
    st.header("📊 Database Tickers")
    st.caption("Active stocks stored in `aql.duckdb`")
    
    try:
        # Fetch distinct db_tickers and summary metrics
        ticker_summary_df = con.execute("""
            SELECT 
                p.ticker AS Ticker,
                COALESCE(pf.security_name, p.ticker) AS Name,
                COUNT(p.date) AS Records,
                MAX(p.date) AS Latest,
                ROUND(ARG_MAX(p.close, p.date), 2) AS Close
            FROM daily_prices p
            LEFT JOIN portfolio pf ON p.ticker = pf.ticker
            GROUP BY p.ticker, pf.security_name
            ORDER BY p.ticker ASC
        """).df()
        
        db_tickers = ticker_summary_df["Ticker"].tolist()
        
        # High-level metrics
        col_m1, col_m2 = st.columns(2)
        with col_m1:
            st.metric("Total Stocks", len(db_tickers))
        with col_m2:
            latest_all = ticker_summary_df["Latest"].max()
            st.metric("Latest Date", str(latest_all) if latest_all else "N/A")
            
        st.markdown("### Stock List")
        # Search / filter box
        search_filter = st.text_input("🔍 Filter tickers", placeholder="e.g. NVDA, AAPL")
        if search_filter:
            filtered_df = ticker_summary_df[
                ticker_summary_df["Ticker"].str.contains(search_filter, case=False) |
                ticker_summary_df["Name"].str.contains(search_filter, case=False)
            ]
        else:
            filtered_df = ticker_summary_df
            
        st.dataframe(
            filtered_df[["Ticker", "Name", "Close"]],
            hide_index=True,
            use_container_width=True
        )
        
        # Quick Ticker Inspector
        st.markdown("---")
        st.subheader("⚡ Quick Stock Inspector")
        inspect_ticker = st.selectbox("Select ticker for quick view", db_tickers, key="sidebar_inspect_ticker")
        if inspect_ticker:
            row = ticker_summary_df[ticker_summary_df["Ticker"] == inspect_ticker].iloc[0]
            st.write(f"**{row['Name']}** (`{inspect_ticker}`)")
            st.write(f"• **Latest Close:** ${row['Close']:,.2f}")
            st.write(f"• **Historical Days:** {row['Records']:,}")
            st.write(f"• **Last Updated:** {row['Latest']}")
            
    except Exception as e:
        # Fallback to simple list if summary query fails
        try:
            db_tickers = [r[0] for r in con.execute("SELECT DISTINCT ticker FROM daily_prices ORDER BY ticker").fetchall()]
            st.metric("Total Stocks", len(db_tickers))
            st.write(db_tickers)
        except Exception as inner_e:
            st.error(f"Error loading tickers: {inner_e}")

# Define UI Tabs
tab_db, tab_screener, tab_wfo, tab_results = st.tabs([
    "🗄️ Database Explorer",
    "📊 Fundamental Screener", 
    "⚙️ Strategy Selection & WFO", 
    "📈 Backtest Results"
])

# 0. Database Explorer Tab
with tab_db:
    st.header("🗄️ Database Explorer (`aql.duckdb`)")
    st.caption("Inspect tables, view schemas, preview records, and run custom SQL queries in read-only mode.")
    
    col_left, col_right = st.columns([1, 2])
    
    # Get table list dynamically
    try:
        tables_df = con.execute("SHOW TABLES").df()
        table_names = tables_df['name'].tolist() if 'name' in tables_df.columns else tables_df.iloc[:, 0].tolist()
    except Exception as e:
        table_names = []
        st.error(f"Error reading tables from database: {e}")

    selected_table = None
    with col_left:
        st.subheader("📋 Tables Overview")
        if table_names:
            selected_table = st.selectbox("Select Table to Inspect", table_names)
            
            # Row count & schema
            row_count = con.execute(f"SELECT COUNT(*) FROM {selected_table}").fetchone()[0]
            st.metric("Total Rows", f"{row_count:,}")
            
            schema_df = con.execute(f"DESCRIBE {selected_table}").df()
            st.markdown("**Schema & Types:**")
            st.dataframe(schema_df[['column_name', 'column_type', 'null']], use_container_width=True)
        else:
            st.warning("No tables found in database.")

    with col_right:
        st.subheader("🔍 Table Data Preview")
        if table_names and selected_table:
            preview_order = st.radio("Order preview by", ["Default", "Date (DESC)", "Date (ASC)"], horizontal=True)
            try:
                if preview_order == "Date (DESC)":
                    preview_df = con.execute(f"SELECT * FROM {selected_table} ORDER BY date DESC LIMIT 50").df()
                elif preview_order == "Date (ASC)":
                    preview_df = con.execute(f"SELECT * FROM {selected_table} ORDER BY date ASC LIMIT 50").df()
                else:
                    preview_df = con.execute(f"SELECT * FROM {selected_table} LIMIT 50").df()
                
                st.dataframe(preview_df, use_container_width=True)
            except Exception:
                preview_df = con.execute(f"SELECT * FROM {selected_table} LIMIT 50").df()
                st.dataframe(preview_df, use_container_width=True)

    st.markdown("---")
    st.subheader("⚡ Interactive SQL Console")
    st.markdown("Run custom SQL queries directly against `aql.duckdb`.")
    
    # Preset query buttons
    preset_cols = st.columns(4)
    
    # Session state for query text
    if "sql_query_input" not in st.session_state:
        st.session_state["sql_query_input"] = "SELECT ticker, date, open, high, low, close, volume FROM daily_prices ORDER BY date DESC LIMIT 100;"
        
    with preset_cols[0]:
        if st.button("📊 Price Summary"):
            st.session_state["sql_query_input"] = "SELECT ticker, COUNT(*) as rows, MIN(date) as start_date, MAX(date) as end_date, ROUND(AVG(close), 2) as avg_close FROM daily_prices GROUP BY ticker ORDER BY rows DESC;"
    with preset_cols[1]:
        if st.button("📈 Fundamental Metrics"):
            st.session_state["sql_query_input"] = "SELECT ticker, date, operating_margin, eps_growth_5yr, pe_ratio, p_fcf FROM fundamentals ORDER BY date DESC, ticker ASC LIMIT 50;"
    with preset_cols[2]:
        if st.button("🌐 Macro Indicators"):
            st.session_state["sql_query_input"] = "SELECT date, vix_close, tnx_yield, tips_ief_ratio, xle_close, spy_close FROM macro_regimes ORDER BY date DESC LIMIT 50;"
    with preset_cols[3]:
        if st.button("💼 Portfolio Holdings"):
            st.session_state["sql_query_input"] = "SELECT * FROM portfolio;"

    # SQL input box bound to session_state
    user_query = st.text_area("SQL Query", value=st.session_state["sql_query_input"], height=120, key="sql_textarea")
    
    if st.button("Run Query", type="primary"):
        if user_query.strip():
            with st.spinner("Executing query..."):
                try:
                    start_t = time.time()
                    query_result = con.execute(user_query).df()
                    elapsed = time.time() - start_t
                    st.success(f"Query executed in {elapsed:.3f}s — returned {len(query_result):,} rows")
                    st.dataframe(query_result, use_container_width=True)
                except Exception as query_err:
                    st.error(f"SQL Error: {query_err}")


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
