from __future__ import annotations

import json
import math
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import joblib
import numpy as np
import pandas as pd
import torch
import yfinance as yf
from tqdm import tqdm

import train_linear_meta_intraday as meta_training
import train_mlp_large_intraday as model_common
from build_hourly_data import add_time_features, build_feature_row
from build_massive_intraday_data import calculate_volume_features
from enrich_sector_features import normalize_sector, sanitize_column_name


MODEL_FEATURE_COUNT = 169
MODEL_PERIODS = (20, 50, 150)
RSI_PERIOD = 14
CCI_PERIOD = 20
ATR_PERIOD = 14
ATR_HISTORY_BARS = 750
TEMPORAL_BARS = 20
REQUIRED_HISTORY_BARS = ATR_HISTORY_BARS

PROVIDER_ALIASES = {
    "BK": "BNY",
    "BRK.B": "BRK-B",
}

SHARED_TICKERS = {
    "market_spy_pct_change": "SPY",
    "market_qqq_pct_change": "QQQ",
    "sector_etf_xlb_pct_change": "XLB",
    "sector_etf_xlc_pct_change": "XLC",
    "sector_etf_xle_pct_change": "XLE",
    "sector_etf_xlf_pct_change": "XLF",
    "sector_etf_xli_pct_change": "XLI",
    "sector_etf_xlk_pct_change": "XLK",
    "sector_etf_xlp_pct_change": "XLP",
    "sector_etf_xlre_pct_change": "XLRE",
    "sector_etf_xlu_pct_change": "XLU",
    "sector_etf_xlv_pct_change": "XLV",
    "sector_etf_xly_pct_change": "XLY",
    "market_bitcoin_pct_change": "BTC-USD",
    "market_ethereum_pct_change": "ETH-USD",
}

CRYPTO_TICKERS = {"BTC-USD", "ETH-USD"}


@dataclass(frozen=True)
class PairDefinition:
    name: str
    dataset: str
    cutoff: float


PAIR_DEFINITIONS = (
    PairDefinition(
        name="tp_0p75_sl_0p35",
        dataset="intraday_data_tp_0p75_sl_0p35",
        cutoff=0.8919040043152322,
    ),
    PairDefinition(
        name="tp_1_sl_0p5",
        dataset="intraday_data_tp_1_sl_0p5",
        cutoff=0.9291926274656919,
    ),
)


@dataclass
class DownloadBatch:
    frames: dict[str, pd.DataFrame]
    missing: list[str]
    errors: dict[str, str]


@dataclass
class FeatureParity:
    symbol: str
    max_absolute_difference: float
    differing_columns: list[str]
    reference_nonfinite_fills: int
    incremental_nonfinite_fills: int


@dataclass
class PairInferenceResult:
    definition: PairDefinition
    frame: pd.DataFrame
    base_seconds: float
    meta_seconds: float


def read_symbol_files(paths: Iterable[str | Path]) -> list[str]:
    symbols: set[str] = set()
    for value in paths:
        path = Path(value)
        if not path.exists():
            raise FileNotFoundError(f"symbol file does not exist: {path}")
        for line in path.read_text(encoding="utf-8").splitlines():
            symbol = line.strip().upper()
            if symbol and not symbol.startswith("#"):
                symbols.add(symbol)
    return sorted(symbols)


def load_sector_map(path: str | Path) -> dict[str, str]:
    sector_path = Path(path)
    if not sector_path.exists():
        raise FileNotFoundError(f"sector cache does not exist: {sector_path}")
    frame = pd.read_csv(sector_path)
    if not {"symbol", "sector"}.issubset(frame.columns):
        raise ValueError("sector cache must contain symbol and sector columns")
    return {
        str(row.symbol).strip().upper(): normalize_sector(row.sector)
        for row in frame[["symbol", "sector"]].itertuples(index=False)
    }


def prepare_ohlcv(frame: pd.DataFrame | None, regular_hours_only: bool) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

    columns = {str(column).strip().lower(): column for column in frame.columns}
    required = ("open", "high", "low", "close")
    if any(name not in columns for name in required):
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

    prepared = pd.DataFrame(index=frame.index)
    for name in required:
        prepared[name.title()] = pd.to_numeric(frame[columns[name]], errors="coerce")
    if "volume" in columns:
        prepared["Volume"] = pd.to_numeric(frame[columns["volume"]], errors="coerce")
    else:
        prepared["Volume"] = 0.0

    parsed_index = pd.to_datetime(prepared.index, utc=True, errors="coerce")
    prepared = prepared.loc[~parsed_index.isna()].copy()
    parsed_index = parsed_index[~parsed_index.isna()]

    if regular_hours_only:
        ny_index = parsed_index.tz_convert("America/New_York")
        market_open = pd.Timestamp("09:30").time()
        market_close = pd.Timestamp("16:00").time()
        mask = (
            (ny_index.weekday < 5)
            & (ny_index.time >= market_open)
            & (ny_index.time < market_close)
        )
        prepared = prepared.loc[mask].copy()
        parsed_index = parsed_index[mask]

    prepared.index = pd.DatetimeIndex(parsed_index).tz_convert(None)
    prepared = prepared.dropna(subset=["Open", "High", "Low", "Close"])
    prepared["Volume"] = prepared["Volume"].fillna(0.0)
    prepared = prepared.groupby(level=0).last().sort_index()
    return prepared


class YahooFiveMinuteProvider:
    def __init__(
        self,
        interval: str = "5m",
        chunk_size: int = 50,
        threads: int = 8,
        show_progress: bool = True,
    ) -> None:
        if chunk_size <= 0:
            raise ValueError("chunk_size must be greater than zero")
        if threads <= 0:
            raise ValueError("threads must be greater than zero")
        self.interval = interval
        self.chunk_size = chunk_size
        self.threads = threads
        self.show_progress = show_progress

    @staticmethod
    def provider_symbol(symbol: str) -> str:
        return PROVIDER_ALIASES.get(symbol, symbol)

    @staticmethod
    def _extract_symbol_frame(downloaded: pd.DataFrame, provider_symbol: str) -> pd.DataFrame:
        if downloaded is None or downloaded.empty:
            return pd.DataFrame()

        if not isinstance(downloaded.columns, pd.MultiIndex):
            return downloaded.copy()

        for level in range(downloaded.columns.nlevels):
            values = {str(value).upper() for value in downloaded.columns.get_level_values(level)}
            if provider_symbol.upper() in values:
                try:
                    return downloaded.xs(provider_symbol, axis=1, level=level).copy()
                except KeyError:
                    matching = next(
                        (
                            value
                            for value in downloaded.columns.get_level_values(level).unique()
                            if str(value).upper() == provider_symbol.upper()
                        ),
                        None,
                    )
                    if matching is not None:
                        return downloaded.xs(matching, axis=1, level=level).copy()
        return pd.DataFrame()

    def _download_chunk(
        self,
        canonical_symbols: list[str],
        period: str,
    ) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
        provider_symbols = [self.provider_symbol(symbol) for symbol in canonical_symbols]
        errors: dict[str, str] = {}
        try:
            downloaded = yf.download(
                tickers=provider_symbols,
                period=period,
                interval=self.interval,
                group_by="ticker",
                auto_adjust=True,
                actions=False,
                prepost=False,
                repair=False,
                progress=False,
                threads=self.threads,
                ignore_tz=False,
                multi_level_index=True,
                timeout=20,
            )
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            return {}, {symbol: message for symbol in canonical_symbols}

        frames: dict[str, pd.DataFrame] = {}
        for canonical, provider in zip(canonical_symbols, provider_symbols):
            extracted = self._extract_symbol_frame(downloaded, provider)
            prepared = prepare_ohlcv(
                extracted,
                regular_hours_only=provider not in CRYPTO_TICKERS,
            )
            if prepared.empty:
                errors[canonical] = "Yahoo returned no usable OHLCV rows"
            else:
                frames[canonical] = prepared
        return frames, errors

    def download(self, symbols: Iterable[str], period: str, desc: str) -> DownloadBatch:
        canonical_symbols = sorted(set(str(symbol).strip().upper() for symbol in symbols))
        frames: dict[str, pd.DataFrame] = {}
        errors: dict[str, str] = {}

        chunks = [
            canonical_symbols[start : start + self.chunk_size]
            for start in range(0, len(canonical_symbols), self.chunk_size)
        ]
        for chunk in tqdm(
            chunks,
            desc=desc,
            unit="chunk",
            smoothing=0,
            disable=not self.show_progress,
        ):
            chunk_frames, chunk_errors = self._download_chunk(chunk, period)
            frames.update(chunk_frames)
            errors.update(chunk_errors)

        missing = [symbol for symbol in canonical_symbols if symbol not in frames]
        if missing:
            retry_frames, retry_errors = self._download_chunk(missing, period)
            frames.update(retry_frames)
            for symbol in missing:
                if symbol in retry_frames:
                    errors.pop(symbol, None)
                else:
                    errors[symbol] = retry_errors.get(symbol, errors.get(symbol, "unknown error"))

        missing = [symbol for symbol in canonical_symbols if symbol not in frames]
        return DownloadBatch(frames=frames, missing=missing, errors=errors)

    @staticmethod
    def split_newest(
        frames: dict[str, pd.DataFrame],
    ) -> tuple[dict[str, pd.DataFrame], dict[str, pd.Series]]:
        history: dict[str, pd.DataFrame] = {}
        newest: dict[str, pd.Series] = {}
        for symbol, frame in frames.items():
            if frame.empty:
                continue
            newest[symbol] = frame.iloc[-1].copy()
            newest[symbol].name = frame.index[-1]
            history[symbol] = frame.iloc[:-1].copy()
        return history, newest


def _pct_distance(current: float, reference: float) -> float:
    if not math.isfinite(reference) or reference == 0:
        return math.nan
    return 100.0 * (current / reference - 1.0)


def _volume_pct_distance(current: float, reference: float) -> float:
    # Zero-volume bars have no meaningful percentage denominator. Historical
    # training rows used zero for this case, so encode that rule directly.
    if reference == 0:
        return 0.0
    return _pct_distance(current, reference)


def _atr_pct_from_ohlc(values: np.ndarray, period: int = ATR_PERIOD) -> float:
    high = values[:, 0]
    low = values[:, 1]
    close = values[:, 2]
    previous_close = np.empty_like(close)
    previous_close[0] = np.nan
    previous_close[1:] = close[:-1]

    true_range = np.fmax(
        high - low,
        np.fmax(
            np.abs(high - previous_close),
            np.abs(low - previous_close),
        ),
    )
    atr = float(np.mean(true_range[:period]))
    alpha = 1.0 / period
    for value in true_range[period:]:
        atr = alpha * float(value) + (1.0 - alpha) * atr

    latest_close = float(close[-1])
    if not math.isfinite(atr) or not math.isfinite(latest_close) or latest_close == 0:
        return math.nan
    return atr / latest_close * 100.0


def _cci_from_typical_prices(typical_prices: np.ndarray) -> float:
    mean = float(np.mean(typical_prices))
    mean_deviation = float(np.mean(np.abs(typical_prices - mean)))
    if mean_deviation == 0 or not math.isfinite(mean_deviation):
        return math.nan
    return float((typical_prices[-1] - mean) / (0.015 * mean_deviation))


def _clean_row_detailed(
    row: dict[str, object],
    feature_columns: list[str],
) -> tuple[dict[str, float], list[str]]:
    missing = [column for column in feature_columns if column not in row]
    if missing:
        raise ValueError(f"feature row is missing columns: {missing[:10]}")

    cleaned: dict[str, float] = {}
    replacement_columns: list[str] = []
    for column in feature_columns:
        try:
            value = float(row[column])
        except (TypeError, ValueError):
            value = math.nan
        if not math.isfinite(value):
            value = 0.0
            replacement_columns.append(column)
        cleaned[column] = value
    return cleaned, replacement_columns


def _clean_row(
    row: dict[str, object],
    feature_columns: list[str],
) -> tuple[dict[str, float], int]:
    cleaned, replacement_columns = _clean_row_detailed(row, feature_columns)
    return cleaned, len(replacement_columns)


class SharedMarketState:
    def __init__(
        self,
        history: dict[str, pd.DataFrame],
        shared_tickers: dict[str, str] | None = None,
    ) -> None:
        self.shared_tickers = dict(shared_tickers or SHARED_TICKERS)
        missing = [
            ticker
            for ticker in self.shared_tickers.values()
            if ticker not in history or history[ticker].empty
        ]
        if missing:
            raise ValueError(f"shared history is missing tickers: {missing}")
        self.history = {
            ticker: history[ticker].copy()
            for ticker in self.shared_tickers.values()
        }
        self.changes_frame = self._build_changes_frame(self.history)

    def _build_changes_frame(
        self,
        frames: dict[str, pd.DataFrame],
    ) -> pd.DataFrame:
        series_by_column: dict[str, pd.Series] = {}
        all_index: pd.DatetimeIndex | None = None
        for column, ticker in self.shared_tickers.items():
            close = frames[ticker]["Close"].sort_index()
            series_by_column[column] = close.pct_change(fill_method=None) * 100.0
            all_index = close.index if all_index is None else all_index.union(close.index)
        if all_index is None:
            return pd.DataFrame(columns=list(self.shared_tickers))
        return (
            pd.DataFrame(series_by_column)
            .reindex(all_index)
            .sort_index()
            .ffill()
            .fillna(0.0)
        )

    def add_latest(self, latest_frames: dict[str, pd.DataFrame]) -> None:
        combined: dict[str, pd.DataFrame] = {}
        for ticker, history in self.history.items():
            latest = latest_frames.get(ticker)
            if latest is None or latest.empty:
                combined[ticker] = history
                continue
            combined[ticker] = (
                pd.concat([history, latest])
                .groupby(level=0)
                .last()
                .sort_index()
            )
        self.history = combined
        self.changes_frame = self._build_changes_frame(combined)

    def snapshot(self, timestamp: pd.Timestamp) -> dict[str, float]:
        if self.changes_frame.empty:
            raise ValueError("shared market changes are empty")
        target = pd.Timestamp(timestamp)
        position = self.changes_frame.index.searchsorted(target, side="right") - 1
        if position < 0:
            raise ValueError(f"no shared market changes at or before {target}")
        row = self.changes_frame.iloc[position]
        return {column: float(row[column]) for column in self.shared_tickers}


class SymbolFeatureState:
    def __init__(
        self,
        symbol: str,
        sector: str,
        history: pd.DataFrame,
        feature_columns: list[str],
    ) -> None:
        self.symbol = symbol.strip().upper()
        self.sector = normalize_sector(sector)
        self.feature_columns = list(feature_columns)
        self.last_nonfinite_columns: list[str] = []
        self.sector_columns = [
            column
            for column in self.feature_columns
            if column.startswith("sector_") and not column.startswith("sector_etf_")
        ]
        self.history = prepare_ohlcv(history, regular_hours_only=False)
        if len(self.history) < REQUIRED_HISTORY_BARS:
            raise ValueError(
                f"{self.symbol} needs at least {REQUIRED_HISTORY_BARS} history bars, "
                f"got {len(self.history)}"
            )
        self._prepare()

    def _prepare(self) -> None:
        close = self.history["Close"].astype(float)
        volume = self.history["Volume"].astype(float)

        self.previous_close = float(close.iloc[-1])
        self.previous_volume = float(volume.iloc[-1])
        self.sma_previous: dict[int, float] = {}
        self.sma_past: dict[int, float] = {}
        self.ema_previous: dict[int, float] = {}
        self.ema_past: dict[int, float] = {}

        for period in MODEL_PERIODS:
            sma = close.rolling(window=period).mean()
            ema = close.ewm(
                span=period,
                adjust=False,
                min_periods=period,
            ).mean()
            self.sma_previous[period] = float(sma.iloc[-1])
            self.sma_past[period] = float(sma.iloc[-period])
            self.ema_previous[period] = float(ema.iloc[-1])
            self.ema_past[period] = float(ema.iloc[-period])

        delta = close.diff()
        gain = delta.clip(lower=0)
        loss = -delta.clip(upper=0)
        self.rsi_average_gain = float(
            gain.ewm(
                alpha=1 / RSI_PERIOD,
                adjust=False,
                min_periods=RSI_PERIOD,
            ).mean().iloc[-1]
        )
        self.rsi_average_loss = float(
            loss.ewm(
                alpha=1 / RSI_PERIOD,
                adjust=False,
                min_periods=RSI_PERIOD,
            ).mean().iloc[-1]
        )

        self.prior_ohlc_bars: dict[str, float] = {}
        for bar in range(TEMPORAL_BARS - 1):
            current_index = len(self.history) - 1 - bar
            previous_index = current_index - 1
            reference = float(close.iloc[previous_index])
            for column in ("Open", "Close", "High", "Low"):
                self.prior_ohlc_bars[f"{column.lower()}_{bar}_bars_ago_pct"] = (
                    _pct_distance(float(self.history[column].iloc[current_index]), reference)
                )

        self.prior_volume_bars: dict[str, float] = {}
        for bar in range(TEMPORAL_BARS - 1):
            current_index = len(volume) - 1 - bar
            previous_index = current_index - 1
            self.prior_volume_bars[f"volume_{bar}_bars_ago_pct"] = (
                _volume_pct_distance(
                    float(volume.iloc[current_index]),
                    float(volume.iloc[previous_index]),
                )
            )

        self.previous_volume_sma = {
            period: float(volume.rolling(period).mean().iloc[-1])
            for period in MODEL_PERIODS
        }
        self.atr_history = self.history[
            ["High", "Low", "Close"]
        ].tail(ATR_HISTORY_BARS - 1).to_numpy(dtype=np.float64, copy=True)
        historical_typical_price = (
            self.history["High"].astype(float)
            + self.history["Low"].astype(float)
            + self.history["Close"].astype(float)
        ) / 3.0
        self.cci_typical_prices = historical_typical_price.tail(
            CCI_PERIOD - 1
        ).to_numpy(dtype=np.float64, copy=True)
        self.sector_template = {column: 0 for column in self.sector_columns}
        active_sector = f"sector_{sanitize_column_name(self.sector)}"
        if active_sector not in self.sector_template:
            active_sector = "sector_unknown"
        if active_sector not in self.sector_template:
            raise ValueError(f"feature contract has no sector column for {self.sector}")
        self.sector_template[active_sector] = 1

    def catch_up(self, completed_rows: pd.DataFrame) -> None:
        if completed_rows is None or completed_rows.empty:
            return
        self.history = (
            pd.concat([self.history, completed_rows])
            .groupby(level=0)
            .last()
            .sort_index()
        )
        self._prepare()

    def _latest_sma(self, period: int, close: float) -> float:
        prior_values = self.history["Close"].iloc[-(period - 1) :].astype(float)
        return float((prior_values.sum() + close) / period)

    def _latest_ema(self, period: int, close: float) -> float:
        alpha = 2.0 / (period + 1.0)
        return float(alpha * close + (1.0 - alpha) * self.ema_previous[period])

    def _latest_rsi(self, close: float) -> float:
        delta = close - self.previous_close
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        alpha = 1.0 / RSI_PERIOD
        average_gain = alpha * gain + (1.0 - alpha) * self.rsi_average_gain
        average_loss = alpha * loss + (1.0 - alpha) * self.rsi_average_loss
        if average_loss == 0:
            return 100.0 if average_gain > 0 else math.nan
        relative_strength = average_gain / average_loss
        return float(100.0 - 100.0 / (1.0 + relative_strength))

    def finalize(
        self,
        candle: pd.Series,
        shared_changes: dict[str, float],
    ) -> tuple[dict[str, float], int]:
        timestamp = pd.Timestamp(candle.name)
        values = {
            column: float(candle[column])
            for column in ("Open", "High", "Low", "Close", "Volume")
        }
        close = values["Close"]
        high = values["High"]
        low = values["Low"]
        volume = values["Volume"]

        atr_values = np.vstack(
            [
                self.atr_history,
                np.asarray([[high, low, close]], dtype=np.float64),
            ]
        )
        current_typical_price = (high + low + close) / 3.0
        cci_values = np.append(
            self.cci_typical_prices,
            current_typical_price,
        )

        latest_sma = {
            period: self._latest_sma(period, close)
            for period in MODEL_PERIODS
        }
        latest_ema = {
            period: self._latest_ema(period, close)
            for period in MODEL_PERIODS
        }
        rsi = self._latest_rsi(close)
        cci = _cci_from_typical_prices(cci_values)

        gap = 0.0
        if high < self.previous_close:
            gap = _pct_distance(high, self.previous_close)
        elif low > self.previous_close:
            gap = _pct_distance(low, self.previous_close)

        row: dict[str, object] = {
            "gap": gap,
            "sma_50_over_sma_150": int(latest_sma[50] > latest_sma[150]),
            "performance_5": _pct_distance(
                close,
                float(self.history["Close"].iloc[-5]),
            ),
            "performance_25": _pct_distance(
                close,
                float(self.history["Close"].iloc[-25]),
            ),
            "atr": _atr_pct_from_ohlc(atr_values, period=ATR_PERIOD),
            "rsi": rsi,
            "rsi_over_70": int(rsi > 70),
            "rsi_under_30": int(rsi < 30),
            "cci": cci,
            "cci_over_100": int(cci > 100),
            "cci_under_minus_100": int(cci < -100),
        }

        for period in MODEL_PERIODS:
            row[f"sma_{period}"] = _pct_distance(close, latest_sma[period])
            row[f"sma_{period}_change"] = _pct_distance(
                latest_sma[period],
                self.sma_past[period],
            )
            row[f"ema_{period}"] = _pct_distance(close, latest_ema[period])
            row[f"ema_{period}_change"] = _pct_distance(
                latest_ema[period],
                self.ema_past[period],
            )

        for column in ("Open", "Close", "High", "Low"):
            row[f"{column.lower()}_0_bars_ago_pct"] = _pct_distance(
                values[column],
                self.previous_close,
            )
        for bar in range(1, TEMPORAL_BARS):
            for column in ("open", "close", "high", "low"):
                row[f"{column}_{bar}_bars_ago_pct"] = self.prior_ohlc_bars[
                    f"{column}_{bar - 1}_bars_ago_pct"
                ]

        row.update(shared_changes)
        row.update(self.sector_template)
        add_time_features(row, timestamp)

        history_volume = self.history["Volume"].astype(float)
        for period in MODEL_PERIODS:
            current_sma = float(
                (history_volume.iloc[-(period - 1) :].sum() + volume) / period
            )
            row[f"volume_vs_sma_{period}_pct"] = _volume_pct_distance(
                volume,
                current_sma,
            )
            row[f"volume_sma_{period}_change"] = _volume_pct_distance(
                current_sma,
                self.previous_volume_sma[period],
            )

        row["volume_0_bars_ago_pct"] = _volume_pct_distance(
            volume,
            self.previous_volume,
        )
        for bar in range(1, TEMPORAL_BARS):
            row[f"volume_{bar}_bars_ago_pct"] = self.prior_volume_bars[
                f"volume_{bar - 1}_bars_ago_pct"
            ]

        cleaned, replacement_columns = _clean_row_detailed(
            row,
            self.feature_columns,
        )
        self.last_nonfinite_columns = replacement_columns
        return cleaned, len(replacement_columns)

    def reference_row(
        self,
        candle: pd.Series,
        shared_changes_frame: pd.DataFrame,
    ) -> tuple[dict[str, float], int]:
        timestamp = pd.Timestamp(candle.name)
        candle_frame = pd.DataFrame(
            [
                {
                    column: float(candle[column])
                    for column in ("Open", "High", "Low", "Close", "Volume")
                }
            ],
            index=[timestamp],
        )
        combined = pd.concat([self.history, candle_frame]).sort_index()
        row = build_feature_row(
            symbol=self.symbol,
            historical_data=combined,
            source_position=len(combined) - 1,
            sector_columns=self.sector_columns,
            sector=self.sector,
            hourly_changes=shared_changes_frame,
        )
        row.update(calculate_volume_features(combined))
        return _clean_row(row, self.feature_columns)

    def compare_reference(
        self,
        candle: pd.Series,
        shared_state: SharedMarketState,
        tolerance: float = 1e-5,
    ) -> FeatureParity:
        shared = shared_state.snapshot(pd.Timestamp(candle.name))
        incremental, incremental_fills = self.finalize(candle, shared)
        reference, reference_fills = self.reference_row(
            candle,
            shared_state.changes_frame,
        )
        differences = {
            column: abs(incremental[column] - reference[column])
            for column in self.feature_columns
        }
        differing = [
            column
            for column, difference in differences.items()
            if difference > tolerance
        ]
        return FeatureParity(
            symbol=self.symbol,
            max_absolute_difference=max(differences.values(), default=0.0),
            differing_columns=differing,
            reference_nonfinite_fills=reference_fills,
            incremental_nonfinite_fills=incremental_fills,
        )


class _PairModelBundle:
    def __init__(
        self,
        definition: PairDefinition,
        artifacts_root: Path,
        device: torch.device,
    ) -> None:
        self.definition = definition
        self.device = device
        roots = meta_training.model_roots(artifacts_root)
        (
            self.torch_models,
            self.booster,
            self.torch_preprocessing,
            self.xgboost_preprocessing,
            _,
        ) = meta_training.load_models(
            definition.dataset,
            roots,
            device,
        )
        meta_path = (
            artifacts_root
            / "intraday_220stocks_linear_meta"
            / definition.dataset
            / "meta_model.joblib"
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.meta_model = joblib.load(meta_path)

    @property
    def feature_columns(self) -> list[str]:
        return self.xgboost_preprocessing.feature_columns

    def predict(
        self,
        raw_values: np.ndarray,
        batch_size: int,
    ) -> tuple[np.ndarray, np.ndarray, float, float]:
        import time

        standardized = np.asarray(raw_values, dtype=np.float32).copy()
        standardized = model_common.standardize_features(
            standardized,
            self.xgboost_preprocessing,
        )

        base_started = time.perf_counter()
        base_scores = meta_training.predict_batch(
            values=standardized,
            feature_columns=self.feature_columns,
            torch_models=self.torch_models,
            booster=self.booster,
            device=self.device,
            batch_size=batch_size,
            torch_clip_z=self.torch_preprocessing.clip_z,
        )
        base_seconds = time.perf_counter() - base_started

        meta_started = time.perf_counter()
        meta_scores = self.meta_model.predict_proba(
            base_scores.astype(np.float64, copy=False)
        )[:, 1].astype(np.float32)
        meta_seconds = time.perf_counter() - meta_started
        return base_scores, meta_scores, base_seconds, meta_seconds


class ModelBundle:
    def __init__(
        self,
        artifacts_root: str | Path = "model_artifacts",
        torch_threads: int = 6,
    ) -> None:
        if torch_threads <= 0:
            raise ValueError("torch_threads must be greater than zero")
        torch.set_num_threads(torch_threads)
        self.artifacts_root = Path(artifacts_root)
        self.device = torch.device("cpu")
        self.pairs = {
            definition.name: _PairModelBundle(
                definition=definition,
                artifacts_root=self.artifacts_root,
                device=self.device,
            )
            for definition in PAIR_DEFINITIONS
        }
        feature_orders = {
            tuple(bundle.feature_columns)
            for bundle in self.pairs.values()
        }
        if len(feature_orders) != 1:
            raise ValueError("pair model artifacts use different feature orders")
        self.feature_columns = list(next(iter(feature_orders)))
        if len(self.feature_columns) != MODEL_FEATURE_COUNT:
            raise ValueError(
                f"expected {MODEL_FEATURE_COUNT} model features, "
                f"found {len(self.feature_columns)}"
            )

    def predict(
        self,
        symbols: list[str],
        feature_frame: pd.DataFrame,
        batch_size: int = 4096,
    ) -> list[PairInferenceResult]:
        ordered = feature_frame.reindex(columns=self.feature_columns)
        raw_values = ordered.to_numpy(dtype=np.float32, copy=True)
        if not np.isfinite(raw_values).all():
            raise ValueError("live feature matrix contains non-finite values")
        if len(raw_values) != len(symbols):
            raise ValueError("symbol count does not match feature row count")

        results: list[PairInferenceResult] = []
        for definition in PAIR_DEFINITIONS:
            bundle = self.pairs[definition.name]
            base, meta_scores, base_seconds, meta_seconds = bundle.predict(
                raw_values,
                batch_size=batch_size,
            )
            frame = pd.DataFrame({"symbol": symbols})
            for index, model_name in enumerate(meta_training.BASE_MODELS):
                frame[f"{model_name}_score"] = base[:, index]
            frame["meta_score"] = meta_scores
            frame["cutoff"] = definition.cutoff
            frame["buy"] = meta_scores >= definition.cutoff
            frame.insert(1, "pair", definition.name)
            results.append(
                PairInferenceResult(
                    definition=definition,
                    frame=frame,
                    base_seconds=base_seconds,
                    meta_seconds=meta_seconds,
                )
            )
        return results

    def verify_saved_predictions(
        self,
        intraday_root: str | Path = "intraday_data_200stocks_5m_h3",
        symbol: str = "AAPL",
        tolerance: float = 1e-4,
    ) -> dict[str, float]:
        intraday_root = Path(intraday_root)
        verification: dict[str, float] = {}
        for definition in PAIR_DEFINITIONS:
            saved_path = (
                self.artifacts_root
                / "intraday_220stocks_linear_meta"
                / definition.dataset
                / "test_predictions.parquet"
            )
            saved = pd.read_parquet(
                saved_path,
                filters=[("symbol", "==", symbol)],
            )
            if saved.empty:
                raise ValueError(f"saved test predictions contain no rows for {symbol}")
            expected = saved.iloc[0]

            label_path = (
                intraday_root
                / "labeled"
                / definition.name
                / f"{symbol}.csv"
            )
            available_columns = set(pd.read_csv(label_path, nrows=0).columns)
            missing_features = [
                column
                for column in self.feature_columns
                if column not in available_columns
            ]
            invalid_missing = [
                column
                for column in missing_features
                if not (
                    column.startswith("sector_")
                    and not column.startswith("sector_etf_")
                )
            ]
            if invalid_missing:
                raise ValueError(
                    f"{label_path} is missing non-sector features: {invalid_missing}"
                )
            source = pd.read_csv(
                label_path,
                usecols=[
                    "date",
                    *[
                        column
                        for column in self.feature_columns
                        if column in available_columns
                    ],
                ],
            )
            for column in missing_features:
                source[column] = 0.0
            matched = source[source["date"].astype(str) == str(expected["date"])]
            if matched.empty:
                raise ValueError(
                    f"could not find saved test row {symbol} {expected['date']}"
                )
            values = matched.iloc[[0]][self.feature_columns].to_numpy(
                dtype=np.float32,
                copy=True,
            )
            pair_bundle = self.pairs[definition.name]
            base, meta_scores, _, _ = pair_bundle.predict(values, batch_size=1)

            differences = [
                abs(float(base[0, index]) - float(expected[f"{name}_score"]))
                for index, name in enumerate(meta_training.BASE_MODELS)
            ]
            differences.append(
                abs(float(meta_scores[0]) - float(expected["meta_score"]))
            )
            maximum = max(differences)
            if maximum > tolerance:
                raise ValueError(
                    f"{definition.name} saved prediction mismatch: "
                    f"max difference={maximum:.8g}"
                )
            verification[definition.name] = maximum
        return verification


def pair_definitions_json() -> list[dict[str, object]]:
    return [
        {
            "name": definition.name,
            "dataset": definition.dataset,
            "cutoff": definition.cutoff,
        }
        for definition in PAIR_DEFINITIONS
    ]


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, default=str), encoding="utf-8")
