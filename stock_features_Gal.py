"""
In this file we write the functions that calculate the values of the
cols of the df.

The structure of the DF we aim to create for now:
    [
  "symbol",
  "date",
  "open",
  "close",
  "high",
  "low",
  "gap_1_day",  //Gal -> Done
  "performance_last_5_business_days",   //Gal -> Done
  "performance_last_25_business_days",   //Gal -> Done
  "atr",   //Noam
  "sma_20",  //Noam -> Done
  "sma_50",  //Noam -> Done
  "sma_150",  //Noam -> Done
  "ema_20",  //Gal -> Done
  "ema_50",  //Gal -> Done
  "ema_150",  //Gal -> Done
  "sma_20_change",  //Gal -> Done
  "sma_50_change",  //Gal -> Done
  "sma_150_change",  //Gal -> Done
  "sma_50_more_than_sma_150",  //Gal -> Done
  "open/close/high/low for last 20 days... (in % relative to last close)",  //Ilay  - result["Open"][8] = % from close of 9 days ago to open of 8 days ago
  "current_RSI",  //Noam
  "current_CCI",  //Noam
//  "big_strong_line",  //Noam
  "bitcoin_price_pct",  //Noam
  "crypto_fear_greed_index",  //Noam
  "double_bottom",  //Noam
  "ethereum_price_pct",  //Noam
  "ftse100_value_pct",  //Noam
  "global_temperature",  //Noam
  "global_wind_speed",  //Noam
  "golden_cross",  //Noam
  "gold_price",  //Noam
  "losing_momentum",  //Noam
  "micho",  //Noam
  "micho_100",  //Noam
  "micho_150",  //Noam
  "micho_20",  //Noam
  "micho_50",  //Noam
  "nasdaq_value_pct",  //Noam
  "nikkei225_value_pct",  //Noam
  "recent_earthquakes_count",  //Noam
  "rhns_outcome",  //Noam
  "rsi_above_x",//Gal -> Done
  "rsi_under_y", // Gal -> Done
  "sp500_value_pct",  //Noam
  "volume_difference_from_avg",  //Gal -> Done
  "lc_red",  //Noam
  "lc_green",  //Noam
  "lc_full",  //Noam
  "lc_bullish",  //Noam
  "lc_inverted_hammer",  //Noam
  "lc_tweezer_bottom",  //Noam
  "lc_three_white_soldiers",  //Noam
  "lc_rising_three",  //Noam
  "week_day__friday", //one hot encoding  //Ilay
  "week_day__monday",//one hot encoding   //Ilay
  "week_day__thursday",//one hot encoding   //Ilay
  "week_day__tuesday",//one hot encoding   //Ilay
  "week_day__wednesday",//one hot encoding   //Ilay
  "fibonacci",  //Noam
]

The df is built such the row_i, row_j are i-j business days apart
"""

# todo: add Testing in a different py file
# todo: maybe create a function to do the error handling -> reddened
# todo: normalized the fields carefully so there won't be any data leaking
# todo: we need to add more fields like short %, P/E ratio

from typing import List

import numpy as np
import pandas as pd

def check_general_errors(data_df: pd.DataFrame, num_of_days: int = 1, must_fields: List[str] = ["open", "close"])-> None:
    """
    Validates standard structure and constraints for financial technical analysis functions.
    Raises TypeError or ValueError if validation fails.
    :param data_df: The data frame we work on.
    :param num_of_days: The number of days that we need for the calculation.
    :param must_fields: The fields we must have to calculate the values that function is suppose to.
    :return: Nothing
    """
    if(data_df is None):
        raise TypeError("df can't be None!")

    if not isinstance(data_df, pd.DataFrame):
        raise TypeError(f"Expected a pandas.DataFrame, but got {type(data_df).__name__}!")

    if data_df.empty:
        raise ValueError("DataFrame cannot be empty!")

    if(num_of_days <= 0):
        raise ValueError("num_of_days must be greater than 0!")

    if(len(data_df) <= num_of_days):
        raise ValueError("can't calculate n_days_return when there are less then n+1 rows!")

    fields_of_df = data_df.columns.tolist()

    for field in must_fields:
        if( field not in fields_of_df ):
            raise ValueError(f"{field} must be in the DF!")


def calculate_gap_n_days(data_df: pd.DataFrame, num_of_days: int) -> List[float]:
    """
    Calculates the gap of a stock for the given amount of days,
    ad returns the df with the gap_x_days col filed.
    gap_n_days -> open(day_(i_n)) - close(day_i)
    For days that do not have num_of_days records before them,
    the value of the col will be Nan.
    :param data_df: The df we work on.
    :param num_of_days: The number of days we want to calculate the gap for.
    :return: A list with of the gap_n_days
    """
    check_general_errors(data_df, num_of_days)
    # work
    close_n_days_ago = data_df['close'].shift(num_of_days)

    # Calculate the gap vectorially
    gap_series = close_n_days_ago - data_df['close']


    return gap_series.tolist()


def calculate_performance_last_n_business_days(data_df: pd.DataFrame, num_of_days: int) -> List[float]:
    """
    n_days_return = ((close_today - close_n_days_ago) / close_n_days_ago)*100
    :param data_df: The df we work on.
    :param num_of_days: The number of days we want to calculate the performance on.
    :return: A list with of the performance last n days.
    """
    check_general_errors(data_df, num_of_days)

    closed_n_days_ago = data_df["close"].shift(num_of_days)

    return_n_days_ago = ( (data_df["close"]-closed_n_days_ago)/closed_n_days_ago ) * 100

    return return_n_days_ago.tolist()


# def calculate_sma_n_days(data_df: pd.DataFrame, num_of_days: int) -> List[float]:
#     """
#     The sma_n_days is: (close_t + close(t-1) + ... + close(t-n+1))/n_days s.t t is the current date
#     :param data_df: The df we work on.
#     :param num_of_days: The number of day for the sma calculation.
#     :return: A list of the smas. fill the places we don't have enough info with Nan
#     """
#     check_general_errors(data_df=data_df, num_of_days=num_of_days, must_fields=["close"])
#
#     # Calculate the rolling average (including current day)
#     rolling_avg = data_df["close"].rolling(window=num_of_days).mean()
#
#     # Convert back to a list to match your type hint
#     return rolling_avg.tolist()


def calculate_sma_n_days_change(data_df: pd.DataFrame, num_of_days: int) -> List[float]:
    """
    This calculates the sma n days change: ((sma_n_days_today - sma_n_days_yesterday)/ sma_n_days_yesterday) * 100
    :param data_df: The df we work on.
    :param num_of_days: The number of days for the sma.
    :return: A list of the sma changes in %.
    """
    sma_col_name = "sma_" + str(num_of_days)

    check_general_errors(data_df=data_df, num_of_days=num_of_days, must_fields=[sma_col_name])

    # use the shift 1 for the calculation
    pre_sma_n_days = data_df[sma_col_name].shift(1)

    sma_change = ( (data_df[sma_col_name] - pre_sma_n_days)/pre_sma_n_days )*100

    return sma_change.tolist()




def calculate_ema_n_days(data_df: pd.DataFrame, num_of_days: int) -> List[float]:
    """
    Calculates the ema for n day.
    ema = (close_t * alpha) + (EMA_(t-1) * (1-alpha))
    :param data_df: The df we work on.
    :param num_of_days: The number of days we want to calculate the ema on.
    :return: a list of the ema values.
    """
    check_general_errors(data_df = data_df,num_of_days = num_of_days, must_fields = ["close"])

    # Calculate a num_of_days-day EMA
    ema_values = data_df['close'].ewm(span=num_of_days, adjust=False).mean()

    return ema_values.tolist()


def calculate_volume_difference_from_avg(data_df: pd.DataFrame, num_of_days: int) -> List[float]:
    """
    Calculates the volume difference between today and the AVG of the last n days.
    volume_difference_i = (volume_day_i - (volume_n_days_i+...+volume_n_days_(i-n+1) )/n ) * 100
    :param data_df: The df we work on.
    :param num_of_days: The number of days we want to calculate the AVG volume for.
    :return: A list with the volume difference from the AVG volume of the last n days in %.
    If there weren't enough days before, we put Nan
    """
    check_general_errors(data_df=data_df, num_of_days=num_of_days, must_fields=["volume"])

    # Calculate the rolling average (including current day)
    rolling_avg = data_df["volume"].rolling(window=num_of_days).mean()

    # Subtract the rolling average from the current day's volume
    diff_series = ( (data_df["volume"] - rolling_avg)/ rolling_avg)*100

    # Convert back to a list to match your type hint
    return diff_series.tolist()



def rsi_above_or_under_threshold(data_df: pd.DataFrame, rsi_threshold: float, above_flag: bool = True) -> List[int]:
    """
    Check for each day if it is above rsi_threshold
    :param data_df: The df we work on.
    :param rsi_threshold: The 0 <= rsi <= 100, if the rsi is above this, we return 1 in the field, else 0.
    :param above_flag: A flag that says if we want check if the rsi is above or under the threshold.
    :return: A bin list (values 0 or 1) of each day is the stock was above the rsi_threshold
    """
    # the error here are different, so I'll just define them here.
    if (data_df is None):
        raise TypeError("df can't be None!")

    if not isinstance(data_df, pd.DataFrame):
        raise TypeError(f"Expected a pandas.DataFrame, but got {type(data_df).__name__}!")

    if data_df.empty:
        raise ValueError("DataFrame cannot be empty!")

    if (rsi_threshold < 0 or rsi_threshold > 100):
        raise ValueError("the RSI threshold must be between 0 and 100")

    fields_of_df = data_df.columns.tolist()

    if("current_RSI" not in fields_of_df):
        raise ValueError(" 'current_RSI' must be a field in the df.")

    # Vectorized way: true evaluations become 1, false become 0
    if(above_flag):
        rsi_check_list = (data_df["current_RSI"] > rsi_threshold).astype(int)
    else:
        rsi_check_list = (data_df["current_RSI"] < rsi_threshold).astype(int)

    return rsi_check_list.tolist()


def calculate_sma_50_more_than_sma_150(data_df: pd.DataFrame) -> List[int]:
    """
    In all rows with Nan values in the sma_50, sma_150 cols, will return 0.
    :param data_df: The df we work on
    :return: A bin list: 1 if sma_50 > sma_150 else 0
    """
    check_general_errors(data_df = data_df,must_fields=["sma_50","sma_150"])

    sma_50_more_than_sma_150_values = (data_df["sma_50"] > data_df["sma_150"]).astype(int)

    return sma_50_more_than_sma_150_values.tolist()



if __name__ == "__main__":
    main()