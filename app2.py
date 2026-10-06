# Complete Streamlit App with Dynamic Portfolio Management, Earnings Calendar, & Technical Indicators
import sys
import os
from datetime import datetime, timedelta, date

# Ensure root directory and src are in path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.append(SRC_DIR)

import streamlit as st
import duckdb
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from ingest import sync_single_ticker

DB_PATH = os.path.join(BASE_DIR, "aql.duckdb")

st.set_page_config(page_title="AQL Stock & Indicator Chart", layout="wide")

# ----------------- Database Query Helpers (Ephemeral Connections) -----------------
def get_start_date_for_timeframe(timeframe: str) -> str:
    now = datetime.now()
    if timeframe == "3mo":
        return (now - timedelta(days=92)).strftime("%Y-%m-%d")
    elif timeframe == "6mo":
        return (now - timedelta(days=183)).strftime("%Y-%m-%d")
    elif timeframe == "1y":
        return (now - timedelta(days=365)).strftime("%Y-%m-%d")
    elif timeframe == "2y":
        return (now - timedelta(days=730)).strftime("%Y-%m-%d")
    elif timeframe == "5y":
        return (now - timedelta(days=1825)).strftime("%Y-%m-%d")
    else:  # "max"
        return "1900-01-01"

def get_active_portfolio_tickers():
    """Fetch active tickers from DuckDB using an ephemeral read-only connection."""
    try:
        with duckdb.connect(DB_PATH, read_only=True) as con:
            rows = con.execute("""
                SELECT ticker, COALESCE(security_name, ticker) AS name
                FROM portfolio
                WHERE active = TRUE
                ORDER BY ticker ASC
            """).fetchall()
            return rows if rows else [("AAPL", "Apple Inc.")]
    except Exception as e:
        st.sidebar.error(f"Error querying portfolio: {e}")
        return [("AAPL", "Apple Inc.")]

def get_ticker_meta(ticker: str):
    """Retrieve metadata (name, sector, market cap, dividend yield, next earnings date) from DB."""
    try:
        with duckdb.connect(DB_PATH, read_only=True) as con:
            row = con.execute("""
                SELECT ticker, security_name, sector, market_cap, dividend_yield, next_earnings_date
                FROM portfolio
                WHERE ticker = ?
            """, [ticker]).fetchone()
            if row:
                return {
                    "ticker": row[0],
                    "security_name": row[1] or row[0],
                    "sector": row[2] or "Unknown",
                    "market_cap": row[3] or 0.0,
                    "dividend_yield": row[4] or 0.0,
                    "next_earnings_date": row[5]
                }
    except Exception:
        pass
    return {
        "ticker": ticker,
        "security_name": ticker,
        "sector": "Unknown",
        "market_cap": 0.0,
        "dividend_yield": 0.0,
        "next_earnings_date": None
    }

@st.cache_data(ttl=60)
def fetch_stock_data_from_db(ticker: str, timeframe: str):
    """
    Fetch pre-calculated indicators from DuckDB view `v_indicators`.
    Because window functions are computed over the full history before date filtering,
    SMA200 and BB200 have zero leading NaNs even for 3mo/6mo views!
    """
    start_date = get_start_date_for_timeframe(timeframe)
    try:
        with duckdb.connect(DB_PATH, read_only=True) as con:
            cnt = con.execute("SELECT COUNT(*) FROM prices_raw WHERE ticker = ?", [ticker]).fetchone()[0]
            if cnt == 0:
                return pd.DataFrame()
            df = con.execute("""
                SELECT * FROM v_indicators
                WHERE ticker = ? AND date >= ?
                ORDER BY date ASC
            """, [ticker, start_date]).df()
            if not df.empty:
                df['date'] = pd.to_datetime(df['date'])
                df.set_index('date', inplace=True)
            return df
    except Exception as e:
        st.error(f"Error loading indicators from database for {ticker}: {e}")
        return pd.DataFrame()

def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

# ----------------- Sidebar Controls -----------------
with st.sidebar:
    st.header("Portfolio & Asset Selection")
    
    # 1. Active Portfolio Picker
    active_items = get_active_portfolio_tickers()
    ticker_list = [item[0] for item in active_items]
    ticker_label_map = {item[0]: f"{item[0]} - {item[1]}" for item in active_items}
    
    if "selected_ticker" not in st.session_state or st.session_state["selected_ticker"] not in ticker_list:
        st.session_state["selected_ticker"] = ticker_list[0] if ticker_list else "AAPL"
        
    current_idx = ticker_list.index(st.session_state["selected_ticker"]) if st.session_state["selected_ticker"] in ticker_list else 0
    selected_ticker = st.selectbox(
        "Select Portfolio Ticker",
        options=ticker_list,
        index=current_idx,
        format_func=lambda sym: ticker_label_map.get(sym, sym)
    )
    st.session_state["selected_ticker"] = selected_ticker
    
    # 2. Trash / Remove button for currently selected ticker
    col_rm, col_sync = st.columns([1, 1])
    with col_rm:
        if st.button("🗑️ Remove", help="Remove selected ticker from active portfolio"):
            try:
                with duckdb.connect(DB_PATH, config={'access_mode': 'READ_WRITE'}) as con:
                    con.execute("UPDATE portfolio SET active = FALSE WHERE ticker = ?", [selected_ticker])
                st.cache_data.clear()
                st.success(f"Removed {selected_ticker} from active portfolio.")
                # Switch selection to remaining
                remaining = [t for t in ticker_list if t != selected_ticker]
                st.session_state["selected_ticker"] = remaining[0] if remaining else "AAPL"
                st.rerun()
            except Exception as e:
                st.error(f"Error removing ticker: {e}")
                
    with col_sync:
        if st.button("🔄 Sync Live", help="Sync latest price bar & earnings date"):
            try:
                with st.spinner(f"Syncing {selected_ticker}..."):
                    with duckdb.connect(DB_PATH, config={'access_mode': 'READ_WRITE'}) as con:
                        sync_single_ticker(con, selected_ticker)
                st.cache_data.clear()
                st.success(f"Updated {selected_ticker}!")
                st.rerun()
            except Exception as e:
                st.error(f"Error syncing {selected_ticker}: {e}")

    st.markdown("---")
    # 3. Free Text Box to Add New Ticker on the Fly
    st.subheader("➕ Add New Ticker")
    new_ticker_input = st.text_input("Ticker Symbol", placeholder="e.g. PLTR, COIN, SPY").upper().strip()
    if st.button("Add to Portfolio", type="primary"):
        if new_ticker_input:
            with st.spinner(f"Ingesting raw prices, corporate actions & metadata for {new_ticker_input}..."):
                try:
                    with duckdb.connect(DB_PATH, config={'access_mode': 'READ_WRITE'}) as con:
                        res = sync_single_ticker(con, new_ticker_input)
                    if res.get("rows_added", 0) > 0 or res.get("meta", {}).get("security_name"):
                        st.cache_data.clear()
                        st.session_state["selected_ticker"] = new_ticker_input
                        st.success(f"Added {new_ticker_input} ({res.get('rows_added', 0)} rows synced)!")
                        st.rerun()
                    else:
                        st.error(f"Could not find market data for symbol '{new_ticker_input}'.")
                except Exception as e:
                    st.error(f"Failed to add ticker: {e}")
        else:
            st.warning("Please enter a valid ticker symbol.")

    st.markdown("---")
    # 4. Period & Chart Basis
    st.subheader("Chart Period & Basis")
    timeframe = st.selectbox("Period", ["3mo", "6mo", "1y", "2y", "5y", "max"], index=1)
    chart_basis = st.radio("Price Basis", ["Split & Dividend Adjusted", "Raw Unadjusted"], index=0)

    st.markdown("---")
    st.subheader("Moving Averages & Bands")
    show_sma7 = st.toggle("7-Day SMA", value=False)
    show_sma20 = st.toggle("20-Day SMA", value=True)
    show_bb_20_2sigma = st.toggle("Bollinger Bands (20, 2σ)", value=True)
    show_bb_20_3sigma = st.toggle("Bollinger Bands (20, 3σ)", value=False)
    show_sma50 = st.toggle("50-Day SMA", value=False)
    show_bb_50_2sigma = st.toggle("Bollinger Bands (50, 2σ)", value=False)
    show_sma100 = st.toggle("100-Day SMA", value=False)
    show_bb_100_2sigma = st.toggle("Bollinger Bands (100, 2σ)", value=False)
    show_sma200 = st.toggle("200-Day SMA", value=False)
    show_bb_200_2sigma = st.toggle("Bollinger Bands (200, 2σ)", value=False)
    
    st.markdown("---")
    st.subheader("Volume & Momentum")
    show_volume = st.toggle("Show Trading Volume", value=True)
    if show_volume:
        vol_mode = st.radio(
            "Volume Placement",
            ["Overlay on Price Chart", "Separate Subplot"],
            index=0
        )
    else:
        vol_mode = None
    show_rsi = st.toggle("RSI (14) Panel", value=True)

# ----------------- Main Dashboard Header & Metrics -----------------
meta = get_ticker_meta(selected_ticker)
df = fetch_stock_data_from_db(selected_ticker, timeframe)

if df.empty:
    st.warning(f"No price data available in database for **{selected_ticker}**. Attempting automatic sync...")
    try:
        with st.spinner(f"Syncing data for {selected_ticker}..."):
            with duckdb.connect(DB_PATH, config={'access_mode': 'READ_WRITE'}) as con:
                sync_single_ticker(con, selected_ticker)
        st.cache_data.clear()
        st.rerun()
    except Exception as e:
        st.error(f"Automatic sync failed: {e}")
else:
    # Latest Price & Daily Change calculation
    latest_close = df["close"].iloc[-1]
    prev_close = df["close"].iloc[-2] if len(df) > 1 else latest_close
    chg_dollar = latest_close - prev_close
    chg_pct = (chg_dollar / prev_close) * 100 if prev_close else 0.0

    # Earnings Date Badge & Countdown
    next_earnings = meta.get("next_earnings_date")
    if next_earnings:
        if isinstance(next_earnings, str):
            next_earnings = datetime.strptime(next_earnings, "%Y-%m-%d").date()
        today = datetime.now().date()
        days_to_earnings = (next_earnings - today).days
        
        if days_to_earnings >= 0:
            if days_to_earnings <= 14:
                earnings_badge = f"⚠️ **Next Earnings:** {next_earnings.strftime('%b %d, %Y')} (**{days_to_earnings} days** - *Imminent IV Expansion*)"
                badge_color = "#ff9800"
            else:
                earnings_badge = f"📅 **Next Earnings:** {next_earnings.strftime('%b %d, %Y')} (in {days_to_earnings} days)"
                badge_color = "#2e7d32"
        else:
            earnings_badge = f"📅 **Last Earnings:** {next_earnings.strftime('%b %d, %Y')}"
            badge_color = "#616161"
    else:
        earnings_badge = "📅 **Next Earnings:** Date TBD"
        badge_color = "#424242"

    # Header Layout
    h_col1, h_col2, h_col3 = st.columns([2, 1.2, 1.8])
    with h_col1:
        st.title(f"📊 {meta.get('security_name', selected_ticker)} ({selected_ticker})")
        st.caption(f"Sector: **{meta.get('sector', 'Unknown')}** | Market Cap: **${meta.get('market_cap', 0):,.0f}** | Div Yield: **{meta.get('dividend_yield', 0):.2f}%**")
    
    with h_col2:
        st.metric(
            label="Latest Close",
            value=f"${latest_close:,.2f}",
            delta=f"{chg_dollar:+,.2f} ({chg_pct:+.2f}%)"
        )
        
    with h_col3:
        st.markdown(
            f"""
            <div style="background-color: {badge_color}; color: white; padding: 12px 16px; border-radius: 8px; margin-top: 15px; font-size: 15px; text-align: center;">
                {earnings_badge}
            </div>
            """,
            unsafe_allow_html=True
        )

    # ----------------- Price Column Selection (Adjusted vs Raw) -----------------
    is_adj = (chart_basis == "Split & Dividend Adjusted")
    c_open = df["adj_open"] if is_adj and "adj_open" in df.columns else df["open"]
    c_high = df["adj_high"] if is_adj and "adj_high" in df.columns else df["high"]
    c_low = df["adj_low"] if is_adj and "adj_low" in df.columns else df["low"]
    c_close = df["adj_close"] if is_adj and "adj_close" in df.columns else df["close"]

    # Calculate RSI
    if show_rsi:
        df["RSI"] = calculate_rsi(c_close, period=14)

    # Dynamic Volume colors
    vol_colors = [
        "rgba(38, 166, 154, 0.45)" if c >= o else "rgba(239, 83, 80, 0.45)"
        for c, o in zip(c_close, c_open)
    ]

    # ----------------- Dynamic Subplot Architecture -----------------
    row_titles = [f"{selected_ticker} Price Action ({'Adjusted' if is_adj else 'Raw'})"]
    specs = [[{"secondary_y": (show_volume and vol_mode == "Overlay on Price Chart")}]]
    row_heights = [0.7]

    has_vol_subplot = show_volume and (vol_mode == "Separate Subplot")

    if has_vol_subplot and show_rsi:
        rows_total = 3
        vol_row = 2
        rsi_row = 3
        row_heights = [0.60, 0.20, 0.20]
        row_titles.extend(["Volume", "RSI (14)"])
        specs.extend([[{}], [{}]])
        chart_height = 800
    elif has_vol_subplot and not show_rsi:
        rows_total = 2
        vol_row = 2
        rsi_row = None
        row_heights = [0.75, 0.25]
        row_titles.append("Volume")
        specs.append([{}])
        chart_height = 650
    elif not has_vol_subplot and show_rsi:
        rows_total = 2
        vol_row = 1
        rsi_row = 2
        row_heights = [0.75, 0.25]
        row_titles.append("RSI (14)")
        specs.append([{}])
        chart_height = 650
    else:
        rows_total = 1
        vol_row = 1
        rsi_row = None
        row_heights = [1.0]
        chart_height = 550

    fig = make_subplots(
        rows=rows_total,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=row_heights,
        subplot_titles=row_titles,
        specs=specs
    )

    # ----------------- 1. Price Traces (Row 1) -----------------
    # Bollinger Bands (20, 2σ) - Blue
    if show_bb_20_2sigma and "bb_upper_20_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_upper_20_2"],
                mode="lines", name="Upper BB (20, 2σ)",
                line=dict(color="rgba(33, 150, 243, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_lower_20_2"],
                mode="lines", name="Lower BB (20, 2σ)",
                line=dict(color="rgba(33, 150, 243, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(33, 150, 243, 0.08)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_mid_20"],
                mode="lines", name="BB Mid (20)",
                line=dict(color="rgba(33, 150, 243, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Bollinger Bands (20, 3σ) - Blue Dash
    if show_bb_20_3sigma and "bb_upper_20_3" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_upper_20_3"],
                mode="lines", name="Upper BB (20, 3σ)",
                line=dict(color="rgba(33, 150, 243, 0.5)", width=1, dash="dash"),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_lower_20_3"],
                mode="lines", name="Lower BB (20, 3σ)",
                line=dict(color="rgba(33, 150, 243, 0.5)", width=1, dash="dash"),
                fill="tonexty", fillcolor="rgba(33, 150, 243, 0.04)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )

    # Bollinger Bands (50, 2σ) - Green
    if show_bb_50_2sigma and "bb_upper_50_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_upper_50_2"],
                mode="lines", name="Upper BB (50, 2σ)",
                line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_lower_50_2"],
                mode="lines", name="Lower BB (50, 2σ)",
                line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(76, 175, 80, 0.06)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_mid_50"],
                mode="lines", name="BB Mid (50)",
                line=dict(color="rgba(76, 175, 80, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Bollinger Bands (100, 2σ) - Yellow #ffd600
    if show_bb_100_2sigma and "bb_upper_100_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_upper_100_2"],
                mode="lines", name="Upper BB (100, 2σ)",
                line=dict(color="rgba(255, 214, 0, 0.65)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_lower_100_2"],
                mode="lines", name="Lower BB (100, 2σ)",
                line=dict(color="rgba(255, 214, 0, 0.65)", width=1),
                fill="tonexty", fillcolor="rgba(255, 214, 0, 0.07)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_mid_100"],
                mode="lines", name="BB Mid (100)",
                line=dict(color="rgba(255, 214, 0, 0.95)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Bollinger Bands (200, 2σ) - Red #f44336
    if show_bb_200_2sigma and "bb_upper_200_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_upper_200_2"],
                mode="lines", name="Upper BB (200, 2σ)",
                line=dict(color="rgba(244, 67, 54, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_lower_200_2"],
                mode="lines", name="Lower BB (200, 2σ)",
                line=dict(color="rgba(244, 67, 54, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(244, 67, 54, 0.06)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["bb_mid_200"],
                mode="lines", name="BB Mid (200)",
                line=dict(color="rgba(244, 67, 54, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Moving Averages
    if show_sma7 and "sma_7" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["sma_7"],
                mode="lines", name="7 SMA",
                line=dict(color="#9c27b0", width=1.5)
            ),
            row=1, col=1
        )
    
    if show_sma20 and "sma_20" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["sma_20"],
                mode="lines", name="20 SMA",
                line=dict(color="#2196f3", width=1.5)
            ),
            row=1, col=1
        )

    if show_sma50 and "sma_50" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["sma_50"],
                mode="lines", name="50 SMA",
                line=dict(color="#4caf50", width=1.5)
            ),
            row=1, col=1
        )

    if show_sma100 and "sma_100" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["sma_100"],
                mode="lines", name="100 SMA",
                line=dict(color="#ffd600", width=1.5)
            ),
            row=1, col=1
        )

    if show_sma200 and "sma_200" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["sma_200"],
                mode="lines", name="200 SMA",
                line=dict(color="#f44336", width=1.5)
            ),
            row=1, col=1
        )

    # Candlestick Trace
    fig.add_trace(
        go.Candlestick(
            x=df.index,
            open=c_open, high=c_high, low=c_low, close=c_close,
            name="Candlesticks",
            increasing_line_color="#26a69a", decreasing_line_color="#ef5350"
        ),
        row=1, col=1
    )

    # ----------------- 2. Trading Volume Traces -----------------
    if show_volume and "volume" in df.columns:
        is_overlay = (vol_mode == "Overlay on Price Chart")
        v_target_row = 1 if is_overlay else vol_row
        v_secondary_y = is_overlay

        # Volume Bars
        fig.add_trace(
            go.Bar(
                x=df.index,
                y=df["volume"],
                name="Volume",
                marker_color=vol_colors,
                marker_line_width=0,
                hovertemplate="Volume: %{y:,.0f}<extra></extra>"
            ),
            row=v_target_row, col=1, secondary_y=v_secondary_y
        )

        # 20-Day Volume SMA line
        if "vol_sma_20" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index,
                    y=df["vol_sma_20"],
                    mode="lines",
                    name="Vol SMA (20)",
                    line=dict(color="#bdbdbd", width=1, dash="dash"),
                    hovertemplate="Avg Vol: %{y:,.0f}<extra></extra>"
                ),
                row=v_target_row, col=1, secondary_y=v_secondary_y
            )

        if is_overlay:
            max_vol = df["volume"].max()
            if pd.notna(max_vol) and max_vol > 0:
                fig.update_yaxes(
                    range=[0, max_vol * 4.5],
                    showgrid=False,
                    showticklabels=False,
                    secondary_y=True,
                    row=1, col=1
                )
        else:
            fig.update_yaxes(title_text="Volume", row=vol_row, col=1)

    # ----------------- 3. RSI Subplot -----------------
    if show_rsi and rsi_row is not None and "RSI" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["RSI"],
                mode="lines", name="RSI (14)",
                line=dict(color="#ab47bc", width=1.5)
            ),
            row=rsi_row, col=1
        )
        fig.add_hline(y=70, line_dash="dot", line_color="rgba(239, 83, 80, 0.6)", row=rsi_row, col=1)
        fig.add_hline(y=30, line_dash="dot", line_color="rgba(38, 166, 154, 0.6)", row=rsi_row, col=1)
        fig.add_hrect(y0=30, y1=70, fillcolor="gray", opacity=0.08, line_width=0, row=rsi_row, col=1)
        fig.update_yaxes(title_text="RSI", range=[0, 100], row=rsi_row, col=1)

    # ----------------- Formatting -----------------
    fig.update_layout(
        template="plotly_dark",
        height=chart_height,
        margin=dict(l=30, r=30, t=50, b=30),
        xaxis_rangeslider_visible=False,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        bargap=0.1
    )
    fig.update_yaxes(title_text="Price (USD)", row=1, col=1)

    st.plotly_chart(fig, use_container_width=True)
