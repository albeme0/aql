# Complete Streamlit App with Dynamic Portfolio Management, Earnings Calendar, & Technical Indicators
import sys
import os
from datetime import datetime, timedelta, date

# Ensure root directory, src, and options_wheel strategy package are in path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.append(SRC_DIR)
OPTIONS_WHEEL_DIR = os.path.join(SRC_DIR, "strategies", "options_wheel")
if OPTIONS_WHEEL_DIR not in sys.path:
    sys.path.append(OPTIONS_WHEEL_DIR)

import streamlit as st
import duckdb
import pandas as pd
import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from ingest import sync_single_ticker
from downloader import validate_ticker
from brier_dashboard_tab import render_brier_calibration_tab
from roll_evaluator_tab import render_tax_roll_evaluator_tab
from optimize_vrp_delta_surface import render_parameter_surface_tab
from portfolio_manager import ensure_portfolio_manager_schema, list_portfolio_holdings

DB_PATH = os.path.join(BASE_DIR, "aql.duckdb")
OPTIONS_DB_PATH = os.getenv("OPTIONS_DB_PATH", os.path.join(BASE_DIR, "data", "options_brier_ledger.db"))
if os.path.dirname(OPTIONS_DB_PATH):
    os.makedirs(os.path.dirname(OPTIONS_DB_PATH), exist_ok=True)
ensure_portfolio_manager_schema(OPTIONS_DB_PATH)

st.set_page_config(page_title="AQL — Quant Lab & Covered Option Wheel Desk", layout="wide")

# ----------------- Database Query Helpers (Ephemeral Connections) -----------------
PERIOD_OPTIONS = ["max", "10y", "5y", "2y", "1y", "6mo", "3mo"]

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
    elif timeframe == "10y":
        return (now - timedelta(days=3652)).strftime("%Y-%m-%d")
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

def calculate_support_resistance(df: pd.DataFrame, is_adj: bool = True, method: str = "Swing High/Low Pivots") -> dict:
    """Calculate key Support & Resistance levels using either dynamic swing extrema or classic floor pivot points."""
    if df.empty or len(df) < 5:
        return {"levels": [], "nearest_r": None, "nearest_s": None, "current_price": 0.0}

    high_col = "adj_high" if is_adj and "adj_high" in df.columns else "high"
    low_col = "adj_low" if is_adj and "adj_low" in df.columns else "low"
    close_col = "adj_close" if is_adj and "adj_close" in df.columns else "close"

    current_price = float(df[close_col].iloc[-1])
    levels = []

    if method == "Classic Floor Pivots":
        H = float(df[high_col].max())
        L = float(df[low_col].min())
        C = current_price
        P = (H + L + C) / 3.0
        R1 = 2 * P - L
        S1 = 2 * P - H
        R2 = P + (H - L)
        S2 = P - (H - L)
        R3 = H + 2 * (P - L)
        S3 = L - 2 * (H - P)

        raw_levels = [
            ("R3", "resistance", R3),
            ("R2", "resistance", R2),
            ("R1", "resistance", R1),
            ("Pivot", "pivot", P),
            ("S1", "support", S1),
            ("S2", "support", S2),
            ("S3", "support", S3),
        ]
        for name, ltype, p in raw_levels:
            if p <= 0:
                continue
            dist = ((p - current_price) / current_price) * 100
            levels.append({"name": name, "type": ltype, "price": round(p, 2), "dist_pct": round(dist, 2)})

        res_candidates = [lvl for lvl in levels if lvl["type"] == "resistance" and lvl["price"] > current_price]
        sup_candidates = [lvl for lvl in levels if lvl["type"] == "support" and lvl["price"] < current_price]
        nearest_r = min(res_candidates, key=lambda x: x["price"] - current_price) if res_candidates else None
        nearest_s = max(sup_candidates, key=lambda x: x["price"]) if sup_candidates else None

    else:
        # Swing High/Low Pivots with adaptive rolling window & clustering
        n = len(df)
        w = min(10, max(2, n // 10))

        peaks = df[high_col][df[high_col] == df[high_col].rolling(2 * w + 1, center=True).max()].dropna().tolist()
        troughs = df[low_col][df[low_col] == df[low_col].rolling(2 * w + 1, center=True).min()].dropna().tolist()

        peaks.append(float(df[high_col].max()))
        troughs.append(float(df[low_col].min()))

        all_candidates = sorted(peaks + troughs)
        clusters = []
        for p in all_candidates:
            if not clusters:
                clusters.append([p])
            else:
                if (p - np.mean(clusters[-1])) / np.mean(clusters[-1]) <= 0.015:
                    clusters[-1].append(p)
                else:
                    clusters.append([p])

        clustered_prices = [float(np.mean(c)) for c in clusters]

        res_prices = sorted([p for p in clustered_prices if p > current_price * 1.002])
        sup_prices = sorted([p for p in clustered_prices if p < current_price * 0.998], reverse=True)

        for i, p in enumerate(res_prices[:3], 1):
            dist = ((p - current_price) / current_price) * 100
            levels.append({"name": f"R{i}", "type": "resistance", "price": round(p, 2), "dist_pct": round(dist, 2)})

        for i, p in enumerate(sup_prices[:3], 1):
            dist = ((p - current_price) / current_price) * 100
            levels.append({"name": f"S{i}", "type": "support", "price": round(p, 2), "dist_pct": round(dist, 2)})

        nearest_r = levels[0] if levels and levels[0]["type"] == "resistance" else None
        sup_list = [lvl for lvl in levels if lvl["type"] == "support"]
        nearest_s = sup_list[0] if sup_list else None

    return {"levels": levels, "nearest_r": nearest_r, "nearest_s": nearest_s, "current_price": current_price}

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
            with st.spinner(f"Validating '{new_ticker_input}' with Yahoo Finance..."):
                is_valid, validation_msg = validate_ticker(new_ticker_input)
            
            if not is_valid:
                st.error(f"❌ Cannot add '{new_ticker_input}': {validation_msg}")
            else:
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
                            st.error(f"Could not ingest market data for symbol '{new_ticker_input}'.")
                    except Exception as e:
                        st.error(f"Failed to add ticker: {e}")
        else:
            st.warning("Please enter a valid ticker symbol.")

    st.markdown("---")
    # 4. Chart Basis
    st.subheader("Chart Basis")
    chart_basis = st.radio("Price Basis", ["Split & Dividend Adjusted", "Raw Unadjusted"], index=0)

    st.markdown("---")
    st.subheader("Moving Averages & Bands")
    
    st.markdown("<div style='font-size: 13px; font-weight: 600; color: #a0aec0; margin-bottom: 2px;'>Simple Moving Averages (SMA)</div>", unsafe_allow_html=True)
    selected_smas = st.segmented_control(
        "SMA Period Selector",
        options=["7", "20", "50", "100", "200"],
        default=["20"],
        selection_mode="multi",
        key="sma_segmented_btn",
        label_visibility="collapsed",
        help="Select Simple Moving Averages to display on chart"
    ) or []

    st.markdown("<div style='font-size: 13px; font-weight: 600; color: #a0aec0; margin-top: 10px; margin-bottom: 2px;'>Bollinger Bands (BB)</div>", unsafe_allow_html=True)
    selected_bbs = st.segmented_control(
        "BB Period Selector",
        options=["20", "20-3s", "50", "100", "200"],
        default=["20"],
        selection_mode="multi",
        key="bb_segmented_btn",
        label_visibility="collapsed",
        help="Select Bollinger Bands to display: 20 (2σ), 20-3s (3σ), 50 (2σ), 100 (2σ), 200 (2σ)"
    ) or []

    # Map selections to boolean flags
    show_sma7 = "7" in selected_smas
    show_sma20 = "20" in selected_smas
    show_sma50 = "50" in selected_smas
    show_sma100 = "100" in selected_smas
    show_sma200 = "200" in selected_smas

    show_bb20 = "20" in selected_bbs
    show_bb20_3s = "20-3s" in selected_bbs
    show_bb50 = "50" in selected_bbs
    show_bb100 = "100" in selected_bbs
    show_bb200 = "200" in selected_bbs

    # Aliases for compatibility
    show_bb_20_2sigma = show_bb20
    show_bb_20_3sigma = show_bb20_3s
    show_bb_50_2sigma = show_bb50
    show_bb_100_2sigma = show_bb100
    show_bb_200_2sigma = show_bb200
    
    st.markdown("---")  
    st.subheader("Support & Resistance")
    sr_choice = st.segmented_control(
        "S/R Method Selector",
        options=["Off", "Swing Pivots", "Classic Floor"],
        default="Swing Pivots",
        key="sr_segmented_btn",
        label_visibility="collapsed",
        help="Detect dynamic Swing High/Low levels or calculate Classic Floor Pivots"
    ) or "Off"
    show_sr = (sr_choice != "Off")
    sr_method = "Classic Floor Pivots" if sr_choice == "Classic Floor" else "Swing High/Low Pivots"

    st.markdown("---")
    st.subheader("Volume & Momentum")
    
    st.markdown("<div style='font-size: 13px; font-weight: 600; color: #a0aec0; margin-bottom: 2px;'>Trading Volume</div>", unsafe_allow_html=True)
    vol_choice = st.segmented_control(
        "Volume Placement Selector",
        options=["Off", "Overlay", "Subplot"],
        default="Overlay",
        key="vol_segmented_btn",
        label_visibility="collapsed",
        help="Trading Volume placement: Overlay on price chart or in a separate subplot"
    ) or "Off"
    show_volume = (vol_choice != "Off")
    vol_mode = "Separate Subplot" if vol_choice == "Subplot" else ("Overlay on Price Chart" if show_volume else None)

    st.markdown("<div style='font-size: 13px; font-weight: 600; color: #a0aec0; margin-top: 10px; margin-bottom: 2px;'>RSI (14) Oscillator</div>", unsafe_allow_html=True)
    rsi_choice = st.segmented_control(
        "RSI Selector",
        options=["Off", "On"],
        default="On",
        key="rsi_segmented_btn",
        label_visibility="collapsed",
        help="Display RSI (14) momentum oscillator in a subplot below the price chart"
    ) or "Off"
    show_rsi = (rsi_choice == "On")

    st.markdown("---")
    st.subheader("Cursor & Crosshair")
    cursor_mode = st.segmented_control(
        "Cursor Mode Selector",
        options=["Standard", "Crosshair Timeline"],
        default="Standard",
        key="cursor_mode_btn",
        label_visibility="collapsed",
        help="Standard: Lightweight native hover. Crosshair Timeline: Vertical line down to timeline with date pop-up badge."
    ) or "Standard"

    st.markdown("---")
    with st.expander("⚙️ 6,000-Share Core + Wheel Book", expanded=False):
        st.caption(f"SQLite WAL Ledger: `{os.path.relpath(OPTIONS_DB_PATH, BASE_DIR)}`")
        _wheel_holdings_df = list_portfolio_holdings(OPTIONS_DB_PATH, verbose=False)
        if not _wheel_holdings_df.empty:
            st.dataframe(
                _wheel_holdings_df[["ticker", "policy", "shares_owned", "tier_slots", "dte"]],
                hide_index=True,
                width="stretch",
            )

# ----------------- Top-Level AQL Workspace & Options Wheel Tabs -----------------
tab_chart, tab_vrp, tab_roll, tab_surf = st.tabs(
    [
        "📈 Stock & Indicator Chart",
        "📡 Live VRP, Brier & Escrow",
        "🔄 Tax-Equivalence Roll & Wheel",
        "🏔️ 2D Delta × VRP Surface",
    ]
)

with tab_chart:
    # ----------------- Timeframe State & Main Dashboard -----------------
    if "timeframe" not in st.session_state or st.session_state["timeframe"] not in PERIOD_OPTIONS:
        st.session_state["timeframe"] = "6mo"

    timeframe = st.session_state["timeframe"]
    meta = get_ticker_meta(selected_ticker)
    df = fetch_stock_data_from_db(selected_ticker, timeframe)

    if df.empty:
        st.warning(f"No price data available in database for **{selected_ticker}**. Attempting automatic sync...")
        try:
            with st.spinner(f"Syncing data for {selected_ticker}..."):
                with duckdb.connect(DB_PATH, config={'access_mode': 'READ_WRITE'}) as con:
                    res = sync_single_ticker(con, selected_ticker)
            st.cache_data.clear()
            if res.get("rows_added", 0) > 0:
                st.rerun()
            else:
                st.error(f"Could not retrieve price data for '{selected_ticker}'.")
        except Exception as e:
            st.error(f"Automatic sync failed: {e}")
    else:
        # ----------------- Price Column Selection (Adjusted vs Raw) -----------------
        is_adj = (chart_basis == "Split & Dividend Adjusted")
        c_open = df["adj_open"] if is_adj and "adj_open" in df.columns else df["open"]
        c_high = df["adj_high"] if is_adj and "adj_high" in df.columns else df["high"]
        c_low = df["adj_low"] if is_adj and "adj_low" in df.columns else df["low"]
        c_close = df["adj_close"] if is_adj and "adj_close" in df.columns else df["close"]

        # Latest Price & Daily Change calculation
        latest_close = c_close.iloc[-1]
        prev_close = c_close.iloc[-2] if len(df) > 1 else latest_close
        chg_dollar = latest_close - prev_close
        chg_pct = (chg_dollar / prev_close) * 100 if prev_close else 0.0

        # Support & Resistance Calculation
        sr_data = calculate_support_resistance(df, is_adj=is_adj, method=sr_method) if show_sr else None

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
        if show_sr and sr_data and (sr_data.get("nearest_r") or sr_data.get("nearest_s")):
            h_col1, h_col2, h_col3, h_col4 = st.columns([2, 1.1, 1.3, 1.6])
        else:
            h_col1, h_col2, h_col4 = st.columns([2, 1.2, 1.8])
            h_col3 = None

        with h_col1:
            st.title(f"📊 {meta.get('security_name', selected_ticker)} ({selected_ticker})")
            st.caption(f"Sector: **{meta.get('sector', 'Unknown')}** | Market Cap: **${meta.get('market_cap', 0):,.0f}** | Div Yield: **{meta.get('dividend_yield', 0):.2f}%**")

        with h_col2:
            st.metric(
                label="Latest Close",
                value=f"${latest_close:,.2f}",
                delta=f"{chg_dollar:+,.2f} ({chg_pct:+.2f}%)"
            )

        if h_col3:
            with h_col3:
                nr = sr_data.get("nearest_r")
                ns = sr_data.get("nearest_s")
                r_html = f"<div style='color: #ef5350; font-weight: 600; font-size: 13px;'>🔴 {nr['name']}: ${nr['price']:,.2f} <small style='color: #ff8a80;'>({nr['dist_pct']:+.1f}%)</small></div>" if nr else "<div style='color: #888; font-size: 13px;'>R: None</div>"
                s_html = f"<div style='color: #26a69a; font-weight: 600; font-size: 13px;'>🟢 {ns['name']}: ${ns['price']:,.2f} <small style='color: #80cbc4;'>({ns['dist_pct']:+.1f}%)</small></div>" if ns else "<div style='color: #888; font-size: 13px;'>S: None</div>"
                st.markdown(
                    f"""
                    <div style="background-color: #1e222d; border: 1px solid #363c4e; border-radius: 8px; padding: 10px 14px; margin-top: 10px;">
                        <div style="font-size: 11px; text-transform: uppercase; color: #90a4ae; font-weight: 600; margin-bottom: 2px;">Nearest Key S / R</div>
                        {r_html}
                        {s_html}
                    </div>
                    """,
                    unsafe_allow_html=True
                )

        with h_col4:
            st.markdown(
                f"""
                <div style="background-color: {badge_color}; color: white; padding: 12px 16px; border-radius: 8px; margin-top: 15px; font-size: 15px; text-align: center;">
                    {earnings_badge}
                </div>
                """,
                unsafe_allow_html=True
            )

        # ----------------- Top Right Period Selector Buttons (Above Figure & Below Legenda) -----------------
        st.markdown(
            """
            <style>
            /* Top chart period selector: right aligned */
            [data-testid="stMain"] div[data-testid="stSegmentedControl"] {
                display: flex;
                justify-content: flex-end;
                width: 100%;
            }
            /* Sidebar indicator button bars: compact full width */
            [data-testid="stSidebar"] div[data-testid="stSegmentedControl"] {
                display: flex;
                justify-content: flex-start;
                width: 100%;
            }
            [data-testid="stSidebar"] div[data-testid="stSegmentedControl"] > div {
                display: flex;
                width: 100%;
            }
            [data-testid="stSidebar"] div[data-testid="stSegmentedControl"] button {
                flex: 1 1 0;
                min-width: 0;
                padding: 2px 4px;
                font-size: 12px;
                text-align: center;
            }
            </style>
            """,
            unsafe_allow_html=True
        )
        col_active_info, col_period_buttons = st.columns([1.2, 1.8])
        with col_active_info:
            st.markdown(
                f"<div style='font-size: 14px; color: #888888; padding-top: 8px;'>"
                f"Active Period: <b style='color: #4fc3f7;'>{timeframe.upper()}</b> &bull; "
                f"Basis: <b style='color: #ffffff;'>{'Adjusted' if chart_basis == 'Split & Dividend Adjusted' else 'Raw'}</b>"
                f"</div>",
                unsafe_allow_html=True
            )
        with col_period_buttons:
            top_period = st.segmented_control(
                "Chart Period Selector",
                options=PERIOD_OPTIONS,
                default=timeframe,
                key="top_period_btn",
                label_visibility="collapsed"
            )
            if top_period and top_period != st.session_state["timeframe"]:
                st.session_state["timeframe"] = top_period
                st.rerun()

        # Price columns (c_open, c_high, c_low, c_close, is_adj) were resolved above for header metrics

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
        if show_bb20 and "bb_upper_20_2" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_upper_20_2"],
                    mode="lines", name="Upper BB (20, 2σ)",
                    line=dict(color="rgba(33, 150, 243, 0.6)", width=1),
                    hovertemplate="Upper BB (20, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_lower_20_2"],
                    mode="lines", name="Lower BB (20, 2σ)",
                    line=dict(color="rgba(33, 150, 243, 0.6)", width=1),
                    fill="tonexty", fillcolor="rgba(33, 150, 243, 0.08)",
                    hoveron="points",
                    hovertemplate="Lower BB (20, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_mid_20"],
                    mode="lines", name="BB Mid (20)",
                    line=dict(color="rgba(33, 150, 243, 0.9)", width=1, dash="dot"),
                    hovertemplate="BB Mid (20): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        # Bollinger Bands (20, 3σ) - Blue Dash
        if show_bb20_3s and "bb_upper_20_3" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_upper_20_3"],
                    mode="lines", name="Upper BB (20, 3σ)",
                    line=dict(color="rgba(33, 150, 243, 0.5)", width=1, dash="dash"),
                    hovertemplate="Upper BB (20, 3σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_lower_20_3"],
                    mode="lines", name="Lower BB (20, 3σ)",
                    line=dict(color="rgba(33, 150, 243, 0.5)", width=1, dash="dash"),
                    fill="tonexty", fillcolor="rgba(33, 150, 243, 0.04)",
                    hoveron="points",
                    hovertemplate="Lower BB (20, 3σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        # Bollinger Bands (50, 2σ) - Green
        if show_bb50 and "bb_upper_50_2" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_upper_50_2"],
                    mode="lines", name="Upper BB (50, 2σ)",
                    line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                    hovertemplate="Upper BB (50, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_lower_50_2"],
                    mode="lines", name="Lower BB (50, 2σ)",
                    line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                    fill="tonexty", fillcolor="rgba(76, 175, 80, 0.06)",
                    hoveron="points",
                    hovertemplate="Lower BB (50, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_mid_50"],
                    mode="lines", name="BB Mid (50)",
                    line=dict(color="rgba(76, 175, 80, 0.9)", width=1, dash="dot"),
                    hovertemplate="BB Mid (50): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        # Bollinger Bands (100, 2σ) - Yellow #ffd600
        if show_bb100 and "bb_upper_100_2" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_upper_100_2"],
                    mode="lines", name="Upper BB (100, 2σ)",
                    line=dict(color="rgba(255, 214, 0, 0.65)", width=1),
                    hovertemplate="Upper BB (100, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_lower_100_2"],
                    mode="lines", name="Lower BB (100, 2σ)",
                    line=dict(color="rgba(255, 214, 0, 0.65)", width=1),
                    fill="tonexty", fillcolor="rgba(255, 214, 0, 0.07)",
                    hoveron="points",
                    hovertemplate="Lower BB (100, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_mid_100"],
                    mode="lines", name="BB Mid (100)",
                    line=dict(color="rgba(255, 214, 0, 0.95)", width=1, dash="dot"),
                    hovertemplate="BB Mid (100): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        # Bollinger Bands (200, 2σ) - Red #f44336
        if show_bb200 and "bb_upper_200_2" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_upper_200_2"],
                    mode="lines", name="Upper BB (200, 2σ)",
                    line=dict(color="rgba(244, 67, 54, 0.6)", width=1),
                    hovertemplate="Upper BB (200, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_lower_200_2"],
                    mode="lines", name="Lower BB (200, 2σ)",
                    line=dict(color="rgba(244, 67, 54, 0.6)", width=1),
                    fill="tonexty", fillcolor="rgba(244, 67, 54, 0.06)",
                    hoveron="points",
                    hovertemplate="Lower BB (200, 2σ): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["bb_mid_200"],
                    mode="lines", name="BB Mid (200)",
                    line=dict(color="rgba(244, 67, 54, 0.9)", width=1, dash="dot"),
                    hovertemplate="BB Mid (200): $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        # Moving Averages
        if show_sma7 and "sma_7" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["sma_7"],
                    mode="lines", name="7 SMA",
                    line=dict(color="#9c27b0", width=1.5),
                    hovertemplate="7 SMA: $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        if show_sma20 and "sma_20" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["sma_20"],
                    mode="lines", name="20 SMA",
                    line=dict(color="#2196f3", width=1.5),
                    hovertemplate="20 SMA: $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        if show_sma50 and "sma_50" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["sma_50"],
                    mode="lines", name="50 SMA",
                    line=dict(color="#4caf50", width=1.5),
                    hovertemplate="50 SMA: $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        if show_sma100 and "sma_100" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["sma_100"],
                    mode="lines", name="100 SMA",
                    line=dict(color="#ffd600", width=1.5),
                    hovertemplate="100 SMA: $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )

        if show_sma200 and "sma_200" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index, y=df["sma_200"],
                    mode="lines", name="200 SMA",
                    line=dict(color="#f44336", width=1.5),
                    hovertemplate="200 SMA: $%{y:,.2f}<extra></extra>"
                ),
                row=1, col=1
            )


        # Candlestick Trace
        fig.add_trace(
            go.Candlestick(
                x=df.index,
                open=c_open, high=c_high, low=c_low, close=c_close,
                name="Candlesticks",
                increasing_line_color="#26a69a", decreasing_line_color="#ef5350",
                hovertemplate=(
                    "Open: $%{open:,.2f}<br>"
                    "High: $%{high:,.2f}<br>"
                    "Low: $%{low:,.2f}<br>"
                    "Close: $%{close:,.2f}<br>"
                    "Date: %{x|%b %d, %Y}"
                    "<extra></extra>"
                )
            ),
            row=1, col=1
        )

        # ----------------- Support & Resistance Levels (Row 1) -----------------
        if show_sr and sr_data and sr_data.get("levels"):
            for lvl in sr_data["levels"]:
                ltype = lvl["type"]
                lname = lvl["name"]
                lprice = lvl["price"]
                ldist = lvl["dist_pct"]

                if ltype == "resistance":
                    line_color = "rgba(239, 83, 80, 0.85)"
                    dash_style = "dash"
                    label_prefix = "Resistance"
                elif ltype == "support":
                    line_color = "rgba(38, 166, 154, 0.85)"
                    dash_style = "dash"
                    label_prefix = "Support"
                else:  # pivot
                    line_color = "rgba(255, 193, 7, 0.85)"
                    dash_style = "dot"
                    label_prefix = "Pivot"

                fig.add_trace(
                    go.Scatter(
                        x=df.index,
                        y=[lprice] * len(df),
                        mode="lines",
                        name=f"{lname} {label_prefix} (${lprice:,.2f})",
                        line=dict(color=line_color, width=1.5, dash=dash_style),
                        hoverinfo="skip"
                    ),
                    row=1, col=1
                )

                fig.add_annotation(
                    x=df.index[-1],
                    y=lprice,
                    text=f"<b>{lname}</b> ${lprice:,.2f}",
                    showarrow=False,
                    xanchor="right",
                    yanchor="middle",
                    xshift=-6,
                    font=dict(size=10, color=line_color),
                    bgcolor="rgba(24, 28, 38, 0.85)",
                    bordercolor=line_color,
                    borderwidth=1,
                    borderpad=3,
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
                    hovertemplate="Volume: %{y:,.0f}<br>Date: %{x|%b %d, %Y}<extra></extra>"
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
                    line=dict(color="#ab47bc", width=1.5),
                    hovertemplate="RSI: %{y:.2f}<br>Date: %{x|%b %d, %Y}<extra></extra>"
                ),
                row=rsi_row, col=1
            )
            fig.add_hline(y=70, line_dash="dot", line_color="rgba(239, 83, 80, 0.6)", row=rsi_row, col=1)
            fig.add_hline(y=30, line_dash="dot", line_color="rgba(38, 166, 154, 0.6)", row=rsi_row, col=1)
            fig.add_hrect(y0=30, y1=70, fillcolor="gray", opacity=0.08, line_width=0, row=rsi_row, col=1)
            fig.update_yaxes(title_text="RSI", range=[0, 100], row=rsi_row, col=1)

        is_crosshair = (cursor_mode == "Crosshair Timeline")

        # ----------------- Formatting -----------------
        fig.update_layout(
            template="plotly_dark",
            height=chart_height,
            margin=dict(l=30, r=30, t=50, b=65),
            xaxis_rangeslider_visible=False,
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
            bargap=0.1,
            hovermode="x" if is_crosshair else "closest",
            spikedistance=-1 if is_crosshair else 0,
            hoverdistance=100 if is_crosshair else 25
        )

        if is_crosshair:
            # Crosshair vertical spikeline: draw line down from cross across all subplots to the timeline
            fig.update_xaxes(
                showspikes=True,
                spikemode="across+toaxis",
                spikesnap="cursor",
                spikethickness=1,
                spikedash="solid",
                spikecolor="rgba(144, 202, 249, 0.7)",
                hoverformat="%b %d, %Y",
                showgrid=True,
                gridcolor="rgba(255, 255, 255, 0.08)",
                showline=True,
                linecolor="#374151"
            )
        else:
            # Standard mode: clean grid, no vertical crosshair line across chart
            fig.update_xaxes(
                showspikes=False,
                showgrid=True,
                gridcolor="rgba(255, 255, 255, 0.08)",
                showline=True,
                linecolor="#374151"
            )

        # Style the bottom-most subplot to clearly display Date ticks and Title
        fig.update_xaxes(
            showticklabels=True,
            type="date",
            tickformat="%b %d, %Y",
            tickfont=dict(color="#b0bec5", size=11),
            title_text="Date",
            title_font=dict(color="#90caf9", size=13),
            row=rows_total, col=1
        )

        fig.update_yaxes(title_text="Price (USD)", row=1, col=1)

        st.plotly_chart(fig, width="stretch")

with tab_vrp:
    render_brier_calibration_tab(OPTIONS_DB_PATH)

with tab_roll:
    render_tax_roll_evaluator_tab(OPTIONS_DB_PATH)

with tab_surf:
    render_parameter_surface_tab(OPTIONS_DB_PATH)
