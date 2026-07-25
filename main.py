from tqdm import tqdm
import stock_features as sf

symbols = sf.load_symbols()
symbols = symbols[:150]
periods = [20, 50, 150]
datas = sf.get_stock_data(symbols)
lst = []
for symbol in tqdm(symbols, total=len(symbols)):
    data = datas.get(symbol)
    date = data.index[-1]
    gap = sf.calculate_gap_n_days(data_df=data)
    performance_5 = sf.calculate_performance_last_n_business_days(data_df=data, num_of_days=5)
    performance_25 = sf.calculate_performance_last_n_business_days(data_df=data, num_of_days=25)
    atr = sf.calculate_atr_pct(data)
    smas = {}
    smas_change = {}
    emas = {}
    emas_change = {}
    michos = {}
    for period in periods:
        smas[period] = (sf.calculate_sma(data, period))
        smas_change[period] = (sf.calculate_sma_change(data, period))
        emas[period] = (sf.calculate_ema(data, period))
        emas_change[period] = (sf.calculate_ema_change(data, period))
        michos[period] = sf.micho_method(data, ma_value=period)
    ohlc_pct_changes = sf.get_last_k_days_ohlc_pct(data)
    market_change = sf.load_market_pct_changes(return_all_data=False)
    candle_state = sf.last_candle_state(data)
    fib = sf.fibonacci_state(data)

    rsi = sf.calculate_rsi(data, return_all_data=False)
    cci = sf.calculate_cci(data, return_all_data=False)
    strong_line = sf.strong_line(data)
    crypto_fear_ang_greed = sf.load_crypto_fear_greed(1)
    double_bottom, _, _, _ = sf.double_bottom(data)
    golden_cross = sf.is_golden_cross(data)
    losing_momentum = sf.losing_momentum(data)
    rhns_status, rhns_period = sf.reversal_head_and_shoulders(data)
    week_day = sf.get_week_day_one_hot(data)
    month_day = sf.next_market_day_one_hot(data)
    row = {
        "symbol": symbol,
        "date": date,

        "gap": gap,
        "sma_50_over_sma_150": smas[50] > smas[150],

        "performance_5": performance_5,
        "performance_25": performance_25,

        "atr": atr,

        "rsi": rsi,
        "rsi_over_70": rsi > 70,
        "rsi_under_30": rsi < 30,

        "cci": cci,
        "cci_over_100": cci > 100,
        "cci_under_minus_100": cci < - 100,
        "strong_line_count": strong_line["strong_line_count"],
        "strong_line_closed_above_line": strong_line["strong_line_closed_above_line"],
        "crypto_fear_and_greed": crypto_fear_ang_greed["value"].iloc[0],
        "double_bottom": double_bottom,
        "golden_cross": golden_cross,
        "losing_momentum": losing_momentum,
        "reversal_head_and_shoulders": rhns_status[0],
        "week_day": week_day,
        "month_day": month_day,
    }

    for period in periods:
        row[f"sma_{period}"] = 100 * (data["Close"].iloc[-1] / smas[period] - 1)
        row[f"sma_{period}_change"] = smas_change[period]
        row[f"ema_{period}"] = 100 * (data["Close"].iloc[-1] / emas[period] - 1)
        row[f"ema_{period}_change"] = emas_change[period]
        row[f"micho_{period}"] = michos[period]

    if ohlc_pct_changes is not None:
        for col, days_dict in ohlc_pct_changes.items():
            for days_ago, value in days_dict.items():
                key = f"{col.lower()}_{days_ago}_days_ago_pct"
                row[key] = value

    row = row | market_change | candle_state | fib

    for k, v in row.items():
        if v is None:
            print(f"{k}: {v} (symbol = {symbol} , date = {date})")
