import pandas as pd
import pandas_ta as ta
from typing import Optional


def _compute_key_levels(df: pd.DataFrame, lookback: int = 20) -> pd.DataFrame:
    """
    Compute rolling support and resistance levels.

    Uses shift(1) to avoid lookahead bias: the resistance/support for bar N
    is computed from bars 0..N-1 only.

    Args:
        df:       OHLCV DataFrame.
        lookback: Number of bars for the rolling window (default 20).

    Returns:
        Copy of df with added 'resistance' and 'support' columns.
    """
    df = df.copy()
    df["resistance"] = df["high"].rolling(lookback).max().shift(1)
    df["support"]    = df["low"].rolling(lookback).min().shift(1)
    return df


def compute_entry_signals(
    df_1h: pd.DataFrame,
    trend: str,
    rsi_long_min: float = 45.0,
    rsi_long_max: float = 65.0,
    rsi_short_min: float = 35.0,
    rsi_short_max: float = 55.0,
    vol_multiplier: float = 1.5,
) -> pd.DataFrame:
    """
    Compute 6-layer confluence entry signals on 1h OHLCV data.

    Layers:
      1+2. Trend + ADX: provided externally as the ``trend`` argument (from compute_trend).
      3.   RSI 14: momentum not exhausted (long: 45–65, short: 35–55).
      4.   MACD (12,26,9) crossover: confirms momentum direction.
      5.   Key level structure breakout: close beyond prior 20-bar support/resistance.
           Uses shift(1) inside _compute_key_levels — no lookahead bias.
      6.   Volume spike: current volume > vol_multiplier x 20-bar average.

    Args:
        df_1h:          1h OHLCV DataFrame.
        trend:          'long', 'short', or 'neutral' (from compute_trend).
        rsi_long_min:   Lower RSI bound for long signals (default 45).
        rsi_long_max:   Upper RSI bound for long signals (default 65).
        rsi_short_min:  Lower RSI bound for short signals (default 35).
        rsi_short_max:  Upper RSI bound for short signals (default 55).
        vol_multiplier: Volume spike threshold — current volume must exceed
                        this multiple of the 20-bar average (default 1.5).

    Returns:
        Copy of df_1h with an added 'signal' column containing 'long', 'short',
        or None for each bar.
    """
    if trend == "neutral":
        df_out = df_1h.copy()
        df_out["signal"] = None
        return df_out

    df = df_1h.copy()

    # Layer 3: RSI — momentum filter
    df["rsi"] = ta.rsi(df["close"], length=14)

    # Layer 4: MACD crossover — directional momentum confirmation
    macd = ta.macd(df["close"], fast=12, slow=26, signal=9)
    if macd is None:
        df["signal"] = None
        return df
    df["macd_line"]   = macd["MACD_12_26_9"]
    df["macd_signal"] = macd["MACDs_12_26_9"]
    df["macd_x_up"]   = (
        (df["macd_line"] > df["macd_signal"]) &
        (df["macd_line"].shift(1) <= df["macd_signal"].shift(1))
    )
    df["macd_x_down"] = (
        (df["macd_line"] < df["macd_signal"]) &
        (df["macd_line"].shift(1) >= df["macd_signal"].shift(1))
    )

    # Layer 5: Key level breakout (shift(1) inside — no lookahead)
    df = _compute_key_levels(df)
    df["break_up"]   = df["close"] > df["resistance"]
    df["break_down"] = df["close"] < df["support"]

    # Layer 6: Volume spike vs 20-bar rolling average (shift(1) avoids self-inclusion bias)
    df["vol_avg"]   = df["volume"].rolling(20).mean().shift(1)
    df["vol_spike"] = df["volume"] > df["vol_avg"] * vol_multiplier

    def _signal(row) -> Optional[str]:
        if pd.isna(row["rsi"]) or pd.isna(row["resistance"]):
            return None
        if trend == "long":
            rsi_ok = rsi_long_min <= row["rsi"] <= rsi_long_max
            if rsi_ok and row["macd_x_up"] and row["break_up"] and row["vol_spike"]:
                return "long"
        elif trend == "short":
            rsi_ok = rsi_short_min <= row["rsi"] <= rsi_short_max
            if rsi_ok and row["macd_x_down"] and row["break_down"] and row["vol_spike"]:
                return "short"
        return None

    df["signal"] = df.apply(_signal, axis=1)
    return df
