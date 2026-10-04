# Complete Streamlit App with Dynamic Volume & Technical Indicators
import streamlit as st
import yfinance as yf
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

st.set_page_config(page_title="Stock Chart with Volume", layout="wide")
st.title("📊 Stock Chart with Configurable Volume & Indicators")

# ----------------- Helper Functions -----------------
def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

@st.cache_data(ttl=3600)
def fetch_stock_data(ticker: str, period: str):
    try:
        data = yf.download(ticker, period=period, interval="1d", auto_adjust=False, progress=False)
        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)
        return data
    except Exception as e:
        st.error(f"Error downloading data for {ticker}: {e}")
        return pd.DataFrame()

def calculate_bollinger_bands(series: pd.Series, window: int = 20, num_std: float = 2):
    middle = series.rolling(window=window).mean()
    std = series.rolling(window=window).std()
    upper = middle + (num_std * std)
    lower = middle - (num_std * std)
    return upper, middle, lower

# ----------------- Sidebar Controls -----------------
with st.sidebar:
    st.header("Asset Selection")
    ticker = st.text_input("Ticker Symbol", value="AAPL").upper().strip()
    timeframe = st.selectbox("Period", ["3mo", "6mo", "1y", "2y", "5y", "max"], index=1)

    st.markdown("---")
    st.header("Moving Averages")
    show_sma7 = st.toggle("7-Day SMA", value=False)
    show_sma20 = st.toggle("20-Day SMA", value=True)
    show_sma50 = st.toggle("50-Day SMA", value=False)
    show_sma100 = st.toggle("100-Day SMA", value=False)
    show_sma200 = st.toggle("200-Day SMA", value=False)
    st.markdown("---")
    st.header("Bollinger Bands")
    show_bb_20_2sigma = st.toggle("Bollinger Bands (20, 2σ)", value=True)
    show_bb_20_3sigma = st.toggle("Bollinger Bands (20, 3σ)", value=False)
    show_bb_50_2sigma = st.toggle("Bollinger Bands (50, 2σ)", value=False)
    show_bb_100_2sigma = st.toggle("Bollinger Bands (100, 2σ)", value=False)
    show_bb_200_2sigma = st.toggle("Bollinger Bands (200, 2σ)", value=False)
    st.markdown("---")
    st.header("Volume Settings")
    show_volume = st.toggle("Show Trading Volume", value=True)
    if show_volume:
        vol_mode = st.radio(
            "Volume Placement",
            ["Overlay on Price Chart", "Separate Subplot"],
            index=0
        )
    else:
        vol_mode = None
    st.markdown("---")
    st.header("Momentum")
    show_rsi = st.toggle("RSI (14) Panel", value=True)

df = fetch_stock_data(ticker, timeframe)

if df.empty or "Close" not in df.columns or len(df) == 0:
    st.error(f"No price data available for '{ticker}'. Please verify the ticker symbol.")
else:
    # ----------------- Pre-calculate Indicators -----------------
    # Bollinger Bands
    if show_bb_20_2sigma:
        df["BB_Upper_20_2"], df["BB_Mid_20"], df["BB_Lower_20_2"] = calculate_bollinger_bands(df["Close"], 20, 2)

    if show_bb_20_3sigma:
        df["BB_Upper_20_3"], df["BB_Mid_20"], df["BB_Lower_20_3"] = calculate_bollinger_bands(df["Close"], 20, 3)

    if show_bb_50_2sigma:
        df["BB_Upper_50_2"], df["BB_Mid_50"], df["BB_Lower_50_2"] = calculate_bollinger_bands(df["Close"], 50, 2)

    if show_bb_100_2sigma:
        df["BB_Upper_100_2"], df["BB_Mid_100"], df["BB_Lower_100_2"] = calculate_bollinger_bands(df["Close"], 100, 2)

    if show_bb_200_2sigma:
        df["BB_Upper_200_2"], df["BB_Mid_200"], df["BB_Lower_200_2"] = calculate_bollinger_bands(df["Close"], 200, 2)

    # Moving Averages
    if show_sma7:
        df["SMA_7"] = df["Close"].rolling(window=7).mean()

    if show_sma20:
        df["SMA_20"] = df["Close"].rolling(window=20).mean()

    if show_sma50:
        df["SMA_50"] = df["Close"].rolling(window=50).mean()

    if show_sma100:
        df["SMA_100"] = df["Close"].rolling(window=100).mean()

    if show_sma200:
        df["SMA_200"] = df["Close"].rolling(window=200).mean()

    # RSI
    if show_rsi:
        df["RSI"] = calculate_rsi(df["Close"], period=14)

    # Calculate 20-day Volume Moving Average
    if "Volume" in df.columns:
        df["Vol_SMA"] = df["Volume"].rolling(window=20).mean()

        # Dynamic color mapping: green if Close >= Open, red if Close < Open
        vol_colors = [
            "rgba(38, 166, 154, 0.45)" if c >= o else "rgba(239, 83, 80, 0.45)"
            for c, o in zip(df["Close"], df["Open"])
        ]
    else:
        vol_colors = []

    # ----------------- Dynamic Subplot Architecture -----------------
    row_titles = [f"{ticker} Price Action"]
    specs = [[{"secondary_y": (show_volume and vol_mode == "Overlay on Price Chart")}]]
    row_heights = [0.7]

    has_vol_subplot = show_volume and (vol_mode == "Separate Subplot")

    if has_vol_subplot and show_rsi:
        # 3 Rows: Price (60%), Volume (20%), RSI (20%)
        rows_total = 3
        vol_row = 2
        rsi_row = 3
        row_heights = [0.60, 0.20, 0.20]
        row_titles.extend(["Volume", "RSI (14)"])
        specs.extend([[{}], [{}]])
        chart_height = 800
    elif has_vol_subplot and not show_rsi:
        # 2 Rows: Price (75%), Volume (25%)
        rows_total = 2
        vol_row = 2
        rsi_row = None
        row_heights = [0.75, 0.25]
        row_titles.append("Volume")
        specs.append([{}])
        chart_height = 650
    elif not has_vol_subplot and show_rsi:
        # 2 Rows: Price (75%), RSI (25%)
        rows_total = 2
        vol_row = 1  # overlaid if active
        rsi_row = 2
        row_heights = [0.75, 0.25]
        row_titles.append("RSI (14)")
        specs.append([{}])
        chart_height = 650
    else:
        # 1 Row: Price Only (with or without volume overlay)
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
    # Bollinger Bands (20, 2σ)
    if show_bb_20_2sigma and "BB_Upper_20_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Upper_20_2"],
                mode="lines", name="Upper BB (20, 2σ)",
                line=dict(color="rgba(33, 150, 243, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Lower_20_2"],
                mode="lines", name="Lower BB (20, 2σ)",
                line=dict(color="rgba(33, 150, 243, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(33, 150, 243, 0.08)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Mid_20"],
                mode="lines", name="BB Mid (20)",
                line=dict(color="rgba(33, 150, 243, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Bollinger Bands (20, 3σ) - Blue family (matching 20 SMA)
    if show_bb_20_3sigma and "BB_Upper_20_3" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Upper_20_3"],
                mode="lines", name="Upper BB (20, 3σ)",
                line=dict(color="rgba(33, 150, 243, 0.5)", width=1, dash="dash"),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Lower_20_3"],
                mode="lines", name="Lower BB (20, 3σ)",
                line=dict(color="rgba(33, 150, 243, 0.5)", width=1, dash="dash"),
                fill="tonexty", fillcolor="rgba(33, 150, 243, 0.04)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )

    # Bollinger Bands (50, 2σ) - Green family (matching 50 SMA)
    if show_bb_50_2sigma and "BB_Upper_50_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Upper_50_2"],
                mode="lines", name="Upper BB (50, 2σ)",
                line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Lower_50_2"],
                mode="lines", name="Lower BB (50, 2σ)",
                line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(76, 175, 80, 0.06)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Mid_50"],
                mode="lines", name="BB Mid (50)",
                line=dict(color="rgba(76, 175, 80, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Bollinger Bands (100, 2σ) - Purple family (matching 100 SMA)
    if show_bb_100_2sigma and "BB_Upper_100_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Upper_100_2"],
                mode="lines", name="Upper BB (100, 2σ)",
                line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Lower_100_2"],
                mode="lines", name="Lower BB (100, 2σ)",
                line=dict(color="rgba(76, 175, 80, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(76, 175, 80, 0.06)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Mid_100"],
                mode="lines", name="BB Mid (100)",
                line=dict(color="rgba(76, 175, 80, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # Bollinger Bands (200, 2σ) - Red family (matching 200 SMA)
    if show_bb_200_2sigma and "BB_Upper_200_2" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Upper_200_2"],
                mode="lines", name="Upper BB (200, 2σ)",
                line=dict(color="rgba(244, 67, 54, 0.6)", width=1),
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Lower_200_2"],
                mode="lines", name="Lower BB (200, 2σ)",
                line=dict(color="rgba(244, 67, 54, 0.6)", width=1),
                fill="tonexty", fillcolor="rgba(244, 67, 54, 0.06)",
                hoverinfo="skip"
            ),
            row=1, col=1
        )
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["BB_Mid_200"],
                mode="lines", name="BB Mid (200)",
                line=dict(color="rgba(244, 67, 54, 0.9)", width=1, dash="dot")
            ),
            row=1, col=1
        )

    # 7 SMA
    if show_sma7 and "SMA_7" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["SMA_7"],
                mode="lines", name="7 SMA",
                line=dict(color="#9c27b0", width=1.5)
            ),
            row=1, col=1
        )
    
    # 20 SMA
    if show_sma20 and "SMA_20" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["SMA_20"],
                mode="lines", name="20 SMA",
                line=dict(color="#2196f3", width=1.5)
            ),
            row=1, col=1
        )

    # 50 SMA
    if show_sma50 and "SMA_50" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["SMA_50"],
                mode="lines", name="50 SMA",
                line=dict(color="#4caf50", width=1.5)
            ),
            row=1, col=1
        )

    # 100 SMA
    if show_sma100 and "SMA_100" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["SMA_100"],
                mode="lines", name="100 SMA",
                line=dict(color="#ffeb3b", width=1.5)
            ),
            row=1, col=1
        )

    # 200 SMA
    if show_sma200 and "SMA_200" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=df.index, y=df["SMA_200"],
                mode="lines", name="200 SMA",
                line=dict(color="#f44336", width=1.5)
            ),
            row=1, col=1
        )

    # Candlesticks
    fig.add_trace(
        go.Candlestick(
            x=df.index,
            open=df["Open"], high=df["High"], low=df["Low"], close=df["Close"],
            name="Candlesticks",
            increasing_line_color="#26a69a", decreasing_line_color="#ef5350"
        ),
        row=1, col=1
    )

    # ----------------- 2. Trading Volume Traces -----------------
    if show_volume and "Volume" in df.columns:
        is_overlay = (vol_mode == "Overlay on Price Chart")
        v_target_row = 1 if is_overlay else vol_row
        v_secondary_y = is_overlay

        # Volume Bars
        fig.add_trace(
            go.Bar(
                x=df.index,
                y=df["Volume"],
                name="Volume",
                marker_color=vol_colors,
                marker_line_width=0,
                hovertemplate="Volume: %{y:,.0f}<extra></extra>"
            ),
            row=v_target_row, col=1, secondary_y=v_secondary_y
        )

        # 20-Day Volume SMA line
        if "Vol_SMA" in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=df.index,
                    y=df["Vol_SMA"],
                    mode="lines",
                    name="Vol SMA (20)",
                    line=dict(color="#bdbdbd", width=1, dash="dash"),
                    hovertemplate="Avg Vol: %{y:,.0f}<extra></extra>"
                ),
                row=v_target_row, col=1, secondary_y=v_secondary_y
            )

        if is_overlay:
            # Anchor volume to bottom 20% by scaling secondary axis range to 4x-5x max volume
            max_vol = df["Volume"].max()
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
