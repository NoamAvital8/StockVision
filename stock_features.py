from datetime import timedelta
import os
import yfinance as yf
import pandas as pd
import numpy as np
import requests
import pandas_market_calendars as mcal

CONFIRMED = [1, 0, 0]
ALMOST = [0, 1, 0]
NO_PATTERN = [0, 0, 1]

FIB_STATES = [
    "In Golden Zone",
    "Golden Zone Breakout",
    "Golden Breakout Zone",
    "Soft Zone",
    "Soft Zone Breakout",
    "Soft Breakout Zone",
]


def get_stock_data(tickers):
    try:
        data = yf.download(
            tickers,
            period="max",
            auto_adjust=True,
            interval="1d",
            actions=True,
            progress=True,
            multi_level_index=False,
            group_by="ticker",
            threads=True,
        )
        if data.index.tz is None:
            data.index = data.index.tz_localize("UTC")
        return data
    except:
        return None


def calculate_atr_pct(data: pd.DataFrame, period: int = 14) -> float:
    """
    Calculate latest ATR percentage using RMA/Wilder smoothing.

    Returns:
        ATR% = ATR / Close * 100
    """

    if len(data) < period:
        return np.nan

    high = data["High"]
    low = data["Low"]
    close = data["Close"]

    prev_close = close.shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    true_range = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = true_range.copy()
    atr.iloc[:period - 1] = np.nan
    atr.iloc[period - 1] = true_range.iloc[:period].mean()

    alpha = 1 / period

    for i in range(period, len(true_range)):
        atr.iloc[i] = alpha * true_range.iloc[i] + (1 - alpha) * atr.iloc[i - 1]

    latest_atr = atr.iloc[-1]
    latest_close = close.iloc[-1]

    if pd.isna(latest_atr) or pd.isna(latest_close) or latest_close == 0:
        return np.nan

    return float(latest_atr / latest_close * 100)


def calculate_sma(data, x, return_all_data=False):
    """
    Calculates the x-day moving average of Close prices.

    Args:
        data: Stock data with a 'Close' column.
        x: Window size, e.g. 20 for MA20.
        return_all_data: If True returns all MA values, else only the latest one.
    """
    ma = data['Close'].rolling(window=x).mean()
    if not return_all_data:
        ma = ma.iloc[-1]
    return ma


def calculate_rsi(data: pd.DataFrame, window: int = 14, return_all_data: bool = True):
    """
    Calculates RSI using Close prices.

    Args:
        data: Stock data with a 'Close' column.
        window: RSI period, usually 14.
        return_all_data: If True returns RSI for all dates, else only latest RSI.
    """
    if "Close" not in data:
        return None

    close = data["Close"]

    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    # Wilder/RMA smoothing
    avg_gain = gain.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()

    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))

    if not return_all_data:
        return rsi.iloc[-1]

    return rsi


import numpy as np
import pandas as pd


def calculate_cci(data: pd.DataFrame, window: int = 20, return_all_data: bool = True):
    """
    Calculates CCI using High, Low, Close.

    Args:
        data: Stock data with 'High', 'Low', 'Close' columns.
        window: CCI period, usually 20.
        return_all_data: If True returns CCI for all dates, else only latest CCI.
    """
    required_cols = {"High", "Low", "Close"}
    if not required_cols.issubset(data.columns):
        return None

    high = data["High"]
    low = data["Low"]
    close = data["Close"]

    typical_price = (high + low + close) / 3

    tp_sma = typical_price.rolling(window=window, min_periods=window).mean()

    mean_deviation = typical_price.rolling(
        window=window,
        min_periods=window
    ).apply(
        lambda x: np.mean(np.abs(x - x.mean())),
        raw=True
    )

    cci = (typical_price - tp_sma) / (0.015 * mean_deviation)
    cci = cci.replace([np.inf, -np.inf], np.nan)

    cci.name = f"cci_{window}"

    if not return_all_data:
        return cci.iloc[-1]

    return cci


def load_crypto_fear_greed(limit: int = 0) -> pd.DataFrame:
    """
    limit=1 -> latest value
    limit=0 -> all available history
    """
    url = "https://api.alternative.me/fng/"
    params = {
        "limit": limit,
        "format": "json",
    }

    res = requests.get(url, params=params, timeout=10)
    res.raise_for_status()

    json_data = res.json()["data"]
    df = pd.DataFrame(json_data)

    df["value"] = df["value"].astype(float)
    df["timestamp"] = pd.to_datetime(df["timestamp"].astype(int), unit="s", utc=True)

    return df


def load_market_pct_changes(
        period: str = "max",
        interval: str = "1d",
        return_all_data: bool = True,
) -> pd.DataFrame | dict | None:
    """
    Downloads market/index data and calculates daily pct changes.

    Args:
        period: yfinance period, e.g. "1y", "5y", "max".
        interval: yfinance interval, usually "1d".
        return_all_data: If True returns full pct-change DataFrame,
                         else returns only latest values as dict.
    """
    MARKET_TICKERS = {
        "bitcoin": "BTC-USD",
        "ethereum": "ETH-USD",
        "ftse100": "^FTSE",
        "nasdaq": "^IXIC",
        "nikkei225": "^N225",
        "sp500": "^GSPC",
        "gold": "GC=F",
        "wti_oil": "CL=F",
        "brent_oil": "BZ=F",
    }
    try:
        data = yf.download(
            list(MARKET_TICKERS.values()),
            period=period,
            interval=interval,
            auto_adjust=True,
            progress=False,
            group_by="column",
            threads=True,
        )

        close = data["Close"]

        # Rename columns from ticker symbols to readable names
        reverse_names = {v: k for k, v in MARKET_TICKERS.items()}
        close = close.rename(columns=reverse_names)

        pct_changes = close.pct_change() * 100

        if pct_changes.index.tz is None:
            pct_changes.index = pct_changes.index.tz_localize("UTC")

        # Rename columns clearly
        pct_changes = pct_changes.add_suffix("_pct_change")

        if not return_all_data:
            return pct_changes.iloc[-1].to_dict()

        return pct_changes

    except Exception as e:
        print(f"Error loading market pct changes: {e}")
        return None


def micho_method(data, ma_value, ma_series=None, atr=None) -> bool:
    if ma_series is None:
        data = data.iloc[-(ma_value + 10):]
        ma_series = calculate_sma(data, ma_value, return_all_data=True)
    last_close = data['Close'].iloc[-1]
    last_ma = ma_series.iloc[-1]
    before_last_ma = ma_series.iloc[-2]
    if before_last_ma > last_ma or last_close < last_ma:
        return False

    dist = 100 * (last_close - last_ma) / last_ma
    if atr is None:
        atr = calculate_atr_pct(data)
    print(f"atr = {atr} , ma = {ma_value} , dist = {dist} , last_close = {last_close} , last_ma = {last_ma}")
    return dist <= atr


def is_last_candle_green(data):
    """
    returns True if last candle closed above its opening, otherwise False
    """
    if len(data) > 2 and 'Close' in data.columns and 'Open' in data.columns:
        yesterday = data.iloc[-1]
        last_close = yesterday['Close']
        last_open = yesterday['Open']
        return last_close > last_open
    return False


def get_williams_fractals(data, start_date=None, period=2, bullish=True, bearish=True):
    if start_date is not None:
        data = data.loc[data.index >= start_date - timedelta(days=period)]

    fractals = []

    for i in range(period, len(data) - period):
        if bullish:
            is_bullish = all(
                data['Low'].iloc[i] < data['Low'].iloc[i - j] and data['Low'].iloc[i] < data['Low'].iloc[i + j] for j in
                range(1, period + 1))
            if is_bullish:
                fractals.append([data.index[i], 'Bullish'])
        if bearish:
            is_bearish = all(
                data['High'].iloc[i] > data['High'].iloc[i - j] and data['High'].iloc[i] > data['High'].iloc[i + j] for
                j in
                range(1, period + 1))
            if is_bearish:
                fractals.append([data.index[i], 'Bearish'])
    return fractals


def double_bottom_with_fractals(data, period=10, atr_pct=None):
    """
    Detects a double-bottom pattern using bullish Williams fractals.

    Returns:
        (1, 0, 0), date1, date2, neckline  -> confirmed breakout
        (0, 1, 0), date1, date2, neckline  -> almost breakout
        (0, 0, 1), None, None, None        -> no pattern
    """
    if atr_pct is None:
        atr_pct = calculate_atr_pct(data)
    data = data[-300:]
    closes = data["Close"]
    opens = data["Open"]
    atr_value = closes.iloc[-1] * (atr_pct / 100)
    if not is_last_candle_green(data):
        return NO_PATTERN, None, None, None
    fractals = get_williams_fractals(data, period=period, bearish=False)
    indices = [x for x in range(len(fractals))]
    for i in range(len(fractals)):
        date_i = fractals[i][0]
        low_i = data.loc[data.index == date_i, 'Low'].values[0]
        for j in range(i + 1, len(fractals)):
            date_j = fractals[j][0]
            low_j = data.loc[data.index == date_j, 'Low'].values[0]
            if low_i - atr_value > low_j:
                indices.remove(i)
                break
    potential_db_fractals = [fractals[i] for i in indices]
    if len(potential_db_fractals) < len(fractals):
        pass

    for i in range(len(potential_db_fractals)):
        for j in range(i + 1, len(potential_db_fractals)):
            date_i = potential_db_fractals[i][0]
            date_j = potential_db_fractals[j][0]
            low_i = data.loc[data.index == date_i, 'Low'].values[0]
            low_j = data.loc[data.index == date_j, 'Low'].values[0]
            if abs(low_i - low_j) > atr_value:
                continue
            highs_between_fractals = data.loc[(date_j >= data.index) & (data.index >= date_i), 'High']
            neckline = max(highs_between_fractals)

            if neckline - max(low_i, low_j) < 2 * atr_value:
                continue

            if not neckline > opens.iloc[-1]:
                continue

            closes_after_second_bottom = data.loc[data.index > date_j, 'Close']

            previous_closes = closes_after_second_bottom.iloc[:-1]

            if not previous_closes.empty and previous_closes.max() > neckline:
                continue

            if closes.iloc[-1] > neckline:
                return CONFIRMED, date_i, date_j, neckline

            if closes.iloc[-1] + atr_value > neckline:
                return ALMOST, date_i, date_j, neckline

    return NO_PATTERN, None, None, None


def is_golden_cross(data, short_window=50, long_window=200, days=7) -> bool:
    """
    Checks if short MA crossed above long MA in the last `days` candles
    and is still above it now.
    """

    if "Close" not in data or len(data) < long_window + 1:
        return False

    short_ma = calculate_sma(data, short_window, return_all_data=True)
    long_ma = calculate_sma(data, long_window, return_all_data=True)

    # Make sure short MA is currently still above long MA
    if short_ma.iloc[-1] <= long_ma.iloc[-1]:
        return False

    recent_short = short_ma.tail(days + 1)
    recent_long = long_ma.tail(days + 1)

    for i in range(1, len(recent_short)):
        today_short = recent_short.iloc[-i]
        today_long = recent_long.iloc[-i]

        yesterday_short = recent_short.iloc[-i - 1]
        yesterday_long = recent_long.iloc[-i - 1]

        if today_short > today_long and yesterday_short <= yesterday_long:
            return True

    return False


def losing_momentum(data, period=5):
    """
    Checks if recent bullish fractal lows show weakening bearish momentum.

    Returns:
        0  -> no signal
        >0 -> number of previous lower-low fractals before momentum lost
    """

    fractals = get_williams_fractals(data, period=period, bearish=False)

    if len(fractals) < 2:
        return False

    def fractal_body_low(date):
        candle_open = data.loc[date, "Open"]
        candle_close = data.loc[date, "Close"]
        return min(candle_open, candle_close)

    last_date = fractals[-1][0]
    prev_date = fractals[-2][0]

    last_body_low = fractal_body_low(last_date)
    prev_body_low = fractal_body_low(prev_date)

    # If latest fractal is still lower, bearish momentum did not weaken
    if last_body_low < prev_body_low:
        return False

    counter = 0
    current_body_low = prev_body_low

    # Go backward and count previous fractals that were higher,
    # meaning forward in time they formed lower lows
    for i in range(len(fractals) - 3, -1, -1):
        date = fractals[i][0]
        body_low = fractal_body_low(date)

        if body_low > current_body_low:
            counter += 1
            current_body_low = body_low
        else:
            break

    return counter


def load_symbols():
    """Load stock symbols from stocks.txt (one symbol per line)."""
    if not os.path.exists("stocks.txt"):
        open("stocks.txt", "w", encoding="utf-8").close()
        return []

    with open("stocks.txt", "r", encoding="utf-8") as f:
        symbols = [
            line.strip().upper()
            for line in f
            if line.strip()
        ]

    return symbols


def check_breakout(close, neckline, atr_range):
    """
    Checks if price confirmed or almost confirmed a neckline breakout.
    """
    if close > neckline:
        return CONFIRMED

    if close > neckline - atr_range:
        return ALMOST

    return NO_PATTERN


def get_value(data, date, col):
    """
    Gets one value from data by date and column.
    """
    return data.loc[date, col]


def reversal_head_and_shoulders(data, atr_percentage=None):
    """
    Detects reversal head and shoulders using bullish Williams fractals.

    Args:
        data: Stock data from yfinance.
        atr_percentage: atr of the stock, will be used as max allowed percent difference between
                        the left shoulder and right shoulder lows.
                        Example: 3 means shoulders can differ by up to 3%.

    Returns:
        status, period

        status:
            "confirmed" -> close broke above neckline
            "almost"    -> last close is close to neckline
            "none"      -> no pattern
    """

    if data is None or data.empty:
        print(1)
        return NO_PATTERN, None

    data = data.tail(300)

    if not is_last_candle_green(data):
        print(2)
        return NO_PATTERN, None

    if atr_percentage is None:
        atr_percentage = calculate_atr_pct(data)
    atr_range = data["Close"].iloc[-1] * (atr_percentage / 100)

    for period in range(30, 10, -5):
        fractals = get_williams_fractals(data.copy(), period=period, bearish=False)

        status = reversal_head_and_shoulders_3_fractals(data=data, fractals=fractals, atr_percentage=atr_percentage,
                                                        atr_range=atr_range)

        if status != NO_PATTERN:
            return status, period

        status = reversal_head_and_shoulders_2_fractals(data=data, fractals=fractals, atr_range=atr_range)

        if status != NO_PATTERN:
            return status, period
    print(3)
    return NO_PATTERN, None


def reversal_head_and_shoulders_3_fractals(data, fractals, atr_percentage, atr_range):
    """
    Checks full reversal head and shoulders pattern from last 3 bullish fractals:
    left shoulder, head, right shoulder.
    """

    if len(fractals) < 3:
        return NO_PATTERN

    fractals = fractals[-3:]

    ls_date = fractals[0][0]
    h_date = fractals[1][0]
    rs_date = fractals[2][0]

    ls = get_value(data, ls_date, "Low")
    h = get_value(data, h_date, "Low")
    rs = get_value(data, rs_date, "Low")

    # Head must be meaningfully lower than both shoulders
    if min(ls, rs) - atr_range < h:
        return NO_PATTERN

    # Shoulders should be close in price
    shoulder_diff_pct = abs(100 * (ls - rs) / min(ls, rs))
    if shoulder_diff_pct > atr_percentage:
        return NO_PATTERN

    # Right shoulder should not be broken after it forms
    lows_after_rs = data.loc[data.index >= rs_date, "Low"]
    if lows_after_rs.min() < rs:
        return NO_PATTERN

    ls_to_h_highs = data.loc[
        (data.index >= ls_date) & (data.index <= h_date),
        "High"
    ]

    h_to_rs_highs = data.loc[
        (data.index >= h_date) & (data.index <= rs_date),
        "High"
    ]

    neckline = ls_to_h_highs.max()
    second_neckline_high = h_to_rs_highs.max()

    # Neckline highs should be close
    if abs(second_neckline_high - neckline) > atr_range:
        return NO_PATTERN

    closes_after_head = data.loc[data.index >= h_date, "Close"]
    previous_closes = closes_after_head.iloc[:-1]

    # Avoid old breakouts before today's candle
    if not previous_closes.empty and previous_closes.max() > neckline + atr_range:
        return NO_PATTERN

    latest_close = data["Close"].iloc[-1]

    return check_breakout(latest_close, neckline, atr_range)


def reversal_head_and_shoulders_2_fractals(data, fractals, atr_range):
    """
    Checks partial reversal head and shoulders using last 2 bullish fractals.
    It treats them as left shoulder and head, then tries to infer right shoulder.
    """

    if len(fractals) < 2:
        return NO_PATTERN

    fractals = fractals[-2:]

    ls_date = fractals[0][0]
    h_date = fractals[1][0]

    ls = get_value(data, ls_date, "Low")
    h = get_value(data, h_date, "Low")

    # Head must be lower than left shoulder
    if ls - h < atr_range:
        return NO_PATTERN

    ls_to_h_highs = data.loc[
        (data.index >= ls_date) & (data.index <= h_date),
        "High"
    ]

    neckline = ls_to_h_highs.max()

    closes_after_head = data.loc[data.index >= h_date, "Close"]
    previous_closes = closes_after_head.iloc[:-1]

    # Avoid old breakout
    if not previous_closes.empty and previous_closes.max() > neckline:
        return NO_PATTERN

    # Price must be near neckline now
    latest_close = closes_after_head.iloc[-1]
    if latest_close + atr_range < neckline:
        return NO_PATTERN

    neckline_date = None

    for date, close in closes_after_head.items():
        if abs(close - neckline) < atr_range:
            neckline_date = date

    if neckline_date is None:
        return NO_PATTERN

    lows_after_neckline_touch = data.loc[data.index >= neckline_date, "Low"]

    rs = lows_after_neckline_touch.min()

    # Inferred right shoulder should be close to left shoulder and above head
    if abs(rs - ls) > atr_range:
        return NO_PATTERN

    if rs - h < atr_range:
        return NO_PATTERN

    return check_breakout(latest_close, neckline, atr_range)


def is_engulfing_candle(data) -> int:
    """
    Detects bullish engulfing on the last candle.

    Returns:
        2 -> "Strong Bullish Engulfing" : last candle engulfs previous body and closes above previous high
        1 -> "Bullish Engulfing": last candle engulfs previous body
        0 -> no bullish engulfing
    """

    if data is None or len(data) < 2:
        return 0

    last = data.iloc[-1]
    prev = data.iloc[-2]

    last_open = last["Open"]
    last_close = last["Close"]

    prev_open = prev["Open"]
    prev_close = prev["Close"]
    prev_high = prev["High"]

    # Previous candle should be red, last candle should be green
    if prev_close >= prev_open or last_close <= last_open:
        return 0

    # Last candle body should engulf previous candle body
    if last_open <= prev_close and last_close >= prev_open:
        if last_close > prev_high:
            return 2
        return 1
    return 0


def is_last_candle_full(data):
    """
    Checks if the last candle is a near-perfect bullish full candle:
    open is effectively low and close is effectively high.
    """

    if data is None or data.empty:
        return False

    last = data.iloc[-1]

    return (
            np.isclose(last["Open"], last["Low"]) and
            np.isclose(last["Close"], last["High"])
    )


# def is_down_trend(data):
#     fractals = get_williams_fractals(data, period=2, bearish=False)
#     if len(fractals) >= 2:
#         last_fractal_date = fractals[-1][0]
#         before_last_fractal_date = fractals[-2][0]
#         last_fractal_close = get_value(data, last_fractal_date, "Close")
#         before_last_fractal_close = get_value(data, before_last_fractal_date, "Close")
#         last_fractal_low = get_value(data, last_fractal_date, "Low")
#         before_last_fractal_low = get_value(data, before_last_fractal_date, "Low")
#         if last_fractal_low > before_last_fractal_low and last_fractal_close > before_last_fractal_close:
#             return False
#     return True

def is_down_trend(data, short_window=20, lookback=5) -> bool:
    """
    Checks if the stock is in a short-term downtrend.

    Downtrend means:
    1. Latest close is below the moving average.
    2. The moving average is lower now than it was `lookback` candles ago.
    """

    if data is None or len(data) < short_window + lookback:
        return False

    close = data["Close"]
    ma = calculate_sma(data, short_window, return_all_data=True)

    latest_close = close.iloc[-1]
    latest_ma = ma.iloc[-1]
    past_ma = ma.iloc[-1 - lookback]

    return latest_close < latest_ma < past_ma


def is_up_trend(data, short_window=20, lookback=5) -> bool:
    """
    Checks if the stock is in a short-term uptrend.

    Downtrend means:
    1. Latest close is above the moving average.
    2. The moving average is higher now than it was `lookback` candles ago.
    """
    if data is None or len(data) < short_window + lookback:
        return False

    close = data["Close"]
    ma = close.rolling(window=short_window).mean()

    latest_close = close.iloc[-1]
    latest_ma = ma.iloc[-1]
    past_ma = ma.iloc[-1 - lookback]

    recent_return = (close.iloc[-1] - close.iloc[-1 - lookback]) / close.iloc[-1 - lookback]

    return (
            latest_close > latest_ma > past_ma and
            recent_return > 0
    )


def is_inverted_hammer(data, lookback=3) -> bool:
    """
    Detects inverted hammer on the last candle on downtrend.
    https://www.tradingview.com/support/solutions/43000583780-inverted-hammer-bullish/

    Returns:
        1 -> inverted hammer after downtrend
        0 -> no inverted hammer
    """

    if data is None or len(data) < 20:
        return False

    data = data.tail(200)
    close = data["Close"]
    lows = data["Low"]
    latest_low = lows.iloc[-1]

    for i in range(2, 2 + lookback):
        if close.iloc[-i] < latest_low:
            return False

    # Pattern should appear after a downtrend, not including the last candle
    if not is_down_trend(data.iloc[:-1]):
        return False

    last = data.iloc[-1]

    open_price = last["Open"]
    latest_high = last["High"]
    latest_close = last["Close"]

    candle_range = latest_high - latest_low
    body = abs(latest_close - open_price)

    if candle_range <= 0:
        return False

    body_high = max(open_price, latest_close)
    body_low = min(open_price, latest_close)

    upper_wick = latest_high - body_high
    lower_wick = body_low - latest_low

    # Small body
    if body > 0.35 * candle_range:
        return False

    # Long upper wick
    if upper_wick < 2 * body:
        return False

    # Small lower wick
    if lower_wick > 0.25 * candle_range:
        return False

    return True


def tweezer_bottom(data, buffer=0.003, min_profit_pct=0.5) -> bool:
    """
    Detects a bullish tweezer bottom pattern.
    https://www.tradingview.com/support/solutions/43000592709-tweezer-bottom-bullish/

    Args:
        data: Stock OHLC data.
        buffer: Max allowed difference between the two lows.
                Example: 0.005 means lows can differ by up to 0.5%.
        min_profit_pct: Minimum percent gain of the last candle.

    Returns:
        1 -> tweezer bottom detected
        0 -> no pattern
    """

    if data is None or len(data) < 20:
        return False

    prev = data.iloc[-2]
    last = data.iloc[-1]

    prev_open = prev["Open"]
    prev_close = prev["Close"]
    prev_low = prev["Low"]

    last_open = last["Open"]
    last_close = last["Close"]
    last_low = last["Low"]

    # Pattern should appear after a downtrend, before the two pattern candles
    if not is_down_trend(data.iloc[:-2]):
        return False

    # Previous candle should be red
    if prev_close >= prev_open:
        return False

    # Last candle should be green
    if last_close <= last_open:
        return False

    # Last candle should be meaningfully green
    if last_open == 0:
        return False

    last_profit_pct = 100 * (last_close - last_open) / last_open

    if last_profit_pct < min_profit_pct:
        return False

    # Lows should be almost equal
    lower_bound = prev_low * (1 - buffer)
    upper_bound = prev_low * (1 + buffer)

    if lower_bound <= last_low <= upper_bound:
        return True

    return False


def three_white_soldiers(data, max_upper_wick_pct=0.5) -> bool:
    """
    Detects Three White Soldiers pattern.
    https://www.tradingview.com/support/solutions/43000583793-three-white-soldiers-bullish/

    Returns:
        1 -> pattern detected
        0 -> no pattern
    """

    if data is None or len(data) < 23:
        return False

    # Pattern should appear after a downtrend, before the 3 candles
    if not is_down_trend(data.iloc[:-3]):
        return False

    candles = data.tail(3)

    for i in range(3):
        candle = candles.iloc[i]

        open_price = candle["Open"]
        close = candle["Close"]
        high = candle["High"]

        # Each candle must be green
        if close <= open_price:
            return False

        # Each candle should close near its high
        upper_wick_pct = 100 * (high - close) / close
        if upper_wick_pct > max_upper_wick_pct:
            return False

        # From second candle onward
        if i > 0:
            prev = candles.iloc[i - 1]
            prev_open = prev["Open"]
            prev_close = prev["Close"]

            # Close should be higher than previous close
            if close <= prev_close:
                return False

            # Open should be inside previous candle body
            if not (prev_open <= open_price <= prev_close):
                return False

    return True


def rising_three_methods(data) -> int:
    """
    Detects Rising Three Methods candlestick pattern.
    https://www.tradingview.com/support/solutions/43000592711-rising-three-methods-bullish/

    Returns:
        1 -> pattern detected
        0 -> no pattern
    """

    if data is None or len(data) < 25:
        return 0

    # Continuation pattern: should appear during an uptrend
    if not is_up_trend(data.iloc[:-5]):
        return 0

    candles = data.tail(5)

    first = candles.iloc[0]
    middle = candles.iloc[1:4]
    last = candles.iloc[4]

    first_open = first["Open"]
    first_close = first["Close"]
    first_high = first["High"]
    first_low = first["Low"]
    first_range = first_high - first_low
    first_body = first_close - first_open

    # First candle should be long green
    if first_range <= 0 or first_close <= first_open:
        return 0

    if first_body < 0.5 * first_range:
        return 0

    # Middle candles should be short red candles inside first candle range
    for _, candle in middle.iterrows():
        candle_open = candle["Open"]
        candle_close = candle["Close"]
        candle_high = candle["High"]
        candle_low = candle["Low"]
        candle_range = candle_high - candle_low
        candle_body = abs(candle_close - candle_open)

        # Should be red
        if candle_close >= candle_open:
            return 0

        # Body/range should stay inside first candle range
        if candle_high > first_high or candle_low < first_low:
            return 0

        # Should be short compared to first candle
        if candle_body > 0.5 * first_body:
            return 0

    last_open = last["Open"]
    last_close = last["Close"]
    last_high = last["High"]
    last_low = last["Low"]
    last_range = last_high - last_low
    last_body = last_close - last_open

    # Last candle should be long green and close above first close
    if last_range <= 0 or last_close <= last_open:
        return 0

    if last_body < 0.5 * last_range:
        return 0

    if last_close <= first_close:
        return 0

    return 1


def last_candle_state(data):
    """
    Returns bullish last-candle / recent-candle pattern states.
    Values are booleans and can later be converted to 0/1 for the ML dataframe.
    """

    if data is None or data.empty:
        return {
            "green": False,
            "inverted_hammer": False,
            "full": False,
            "tweezer_bottom": False,
            "three_white_soldiers": False,
            "rising_three": False,
        }

    return {
        "green": is_last_candle_green(data),
        "inverted_hammer": is_inverted_hammer(data),
        "full": is_last_candle_full(data),
        "tweezer_bottom": tweezer_bottom(data),
        "three_white_soldiers": three_white_soldiers(data),
        "rising_three": rising_three_methods(data),
        "engulfing_candle": is_engulfing_candle(data),
    }


def calculate_bullish_fibonacci_levels(low_price, high_price):
    """
    Calculates bullish Fibonacci retracement levels from swing low to swing high.
    """

    diff = high_price - low_price

    if diff <= 0:
        return None

    return {
        "38.2%": high_price - 0.382 * diff,
        "50%": high_price - 0.5 * diff,
        "61.8%": high_price - 0.618 * diff,
        "100%": low_price,
    }


def calculate_bullish_fibonacci_levels(low_price, high_price):
    """
    Calculates bullish Fibonacci retracement levels from swing low to swing high.
    """

    diff = high_price - low_price

    if diff <= 0:
        return None

    return {
        "38.2%": high_price - 0.382 * diff,
        "50%": high_price - 0.5 * diff,
        "61.8%": high_price - 0.618 * diff,
        "100%": low_price,
    }


def fibonacci_state(data, atr_percentage=None):
    """
    Detects bullish Fibonacci retracement states.

    Returns:
        dict where each key is a Fibonacci state and value is 1/0.
    """

    fib_state = {state: 0 for state in FIB_STATES}

    if data is None or len(data) < 50:
        return fib_state

    data = data.tail(250)

    if atr_percentage is None:
        atr_percentage = calculate_atr_pct(data)
    atr_range = data["Close"].iloc[-1] * (atr_percentage / 100)

    last_close = data["Close"].iloc[-1]
    last_low = data["Low"].iloc[-1]
    prev_low = data["Low"].iloc[-2]

    fractals = get_williams_fractals(data, period=10, bearish=False)

    for fractal in fractals:
        fractal_date = fractal[0]

        data_after_fractal = data.loc[data.index >= fractal_date]

        if len(data_after_fractal) < 3:
            continue

        swing_low = data_after_fractal["Low"].iloc[0]
        data_after_fractal = data_after_fractal.iloc[1:]

        if data_after_fractal.empty:
            continue

        # Fractal low should not be broken later
        if data_after_fractal["Low"].min() < swing_low:
            continue

        highest_date = data_after_fractal["High"].idxmax()
        swing_high = data_after_fractal.loc[highest_date, "High"]

        fib_levels = calculate_bullish_fibonacci_levels(
            low_price=swing_low,
            high_price=swing_high
        )

        if fib_levels is None:
            continue

        data_after_high = data.loc[data.index > highest_date]

        if data_after_high.empty:
            continue

        min_close_after_high = data_after_high["Close"].min()
        min_low_after_high = data_after_high["Low"].min()

        # If price closed below 61.8%, setup is invalid
        if min_close_after_high < fib_levels["61.8%"]:
            continue

        lowest_date_after_high = data_after_high["Low"].idxmin()
        data_after_lowest = data.loc[data.index >= lowest_date_after_high]
        max_close_after_lowest = data_after_lowest["Close"].max()

        if fib_levels["61.8%"] < last_close < fib_levels["50%"]:
            fib_state["In Golden Zone"] = 1
            continue

        if fib_levels["50%"] < last_close < fib_levels["38.2%"]:
            if min(prev_low, last_low) < fib_levels["50%"]:
                fib_state["Golden Zone Breakout"] = 1
                continue

            if (
                    min_low_after_high < fib_levels["50%"]
                    and max_close_after_lowest < fib_levels["38.2%"]
            ):
                fib_state["Golden Breakout Zone"] = 1
                continue

            fib_state["Soft Zone"] = 1
            continue

        if last_close > fib_levels["38.2%"]:
            if min(prev_low, last_low) < fib_levels["38.2%"]:
                fib_state["Soft Zone Breakout"] = 1
                continue

            if (
                    min_low_after_high < fib_levels["38.2%"]
                    and max_close_after_lowest < fib_levels["38.2%"] + atr_range
            ):
                fib_state["Soft Breakout Zone"] = 1
                continue

    return fib_state


def next_market_day_one_hot(data, market="NYSE") -> list[int]:
    """
    Finds the next open market day after the last date in data.

    Returns:
        one hot encoded list of length 31.
        Index 0 represents day 1, index 30 represents day 31.
    """

    if data is None or data.empty:
        return [0] * 31

    last_date = pd.Timestamp(data.index[-1]).date()

    calendar = mcal.get_calendar(market)

    start_date = last_date + pd.Timedelta(days=1)
    end_date = last_date + pd.Timedelta(days=14)

    schedule = calendar.schedule(
        start_date=start_date,
        end_date=end_date
    )

    if schedule.empty:
        return [0] * 31

    next_date = schedule.index[0]
    day = next_date.day

    one_hot = [0] * 31
    one_hot[day - 1] = 1

    return one_hot


def strong_line(data, buffer=0.05, fixed_buffer=True, fractal_period=20):
    """
    Finds a strong price zone near the middle of the last green candle,
    based on how many Williams fractals are inside that zone.

    Returns:
        {
            "strong_line_count": number of fractals inside the zone,
            "strong_line_closed_above_line": % last close is above upper line,
            "strong_line_pct": % distance between upper and lower line
        }
    """

    result = {
        "strong_line_count": 0,
        "strong_line_closed_above_line": 0,
        "strong_line_pct": 0,
    }

    if data is None or len(data) < fractal_period * 2 + 1:
        return result

    data = data.tail(500)

    if not is_last_candle_green(data):
        return result

    fractals = get_williams_fractals(data, period=fractal_period)

    last_open = data["Open"].iloc[-1]
    last_close = data["Close"].iloc[-1]

    if last_open == 0:
        return result

    if not fixed_buffer:
        candle_body_pct = (last_close - last_open) / last_open
        buffer = min(3 * candle_body_pct, 0.05)  # max 5%

    upper_line = (last_open + last_close) / 2
    lower_line = upper_line * (1 - buffer)

    prices_in_zone = []

    for date, fractal_type in fractals:
        if fractal_type == "Bearish":
            fractal_price = data.loc[date, "High"]
        else:
            fractal_price = data.loc[date, "Low"]

        if lower_line <= fractal_price <= upper_line:
            prices_in_zone.append(fractal_price)

    if not prices_in_zone:
        return result

    lower_line = min(prices_in_zone)
    count = len(prices_in_zone)

    strong_line_closed_above_line = max(
        0,
        100 * (last_close - upper_line) / upper_line
    )

    strong_line_pct = 100 * (upper_line - lower_line) / upper_line

    return {
        "strong_line_count": count,
        "strong_line_closed_above_line": strong_line_closed_above_line,
        "strong_line_pct": strong_line_pct,
    }