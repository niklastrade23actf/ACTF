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
    vol_multiplier: float = 1.3,
    macd_window: int = 5,
) -> pd.DataFrame:
    """
    Compute 6-layer confluence entry signals on 1h OHLCV data.

    Layers:
      1+2. Trend + ADX: provided externally as the ``trend`` argument (from compute_trend).
      3.   RSI 14: momentum sweet-spot (long: 45–65, short: 35–55 — avoids extremes).
      4.   MACD (12,26,9) recent crossover: crossover occurred within the last ``macd_window``
           bars.  More selective than pure momentum (fires every bar) but less fragile than
           exact single-bar crossover (fires on exactly one bar).
      5.   Fresh structure breakout: close just pushed beyond the prior 20-bar
           resistance/support (breakout within the last 2 bars).
           Uses shift(1) inside _compute_key_levels — no lookahead bias.
      6.   Volume spike: current volume > vol_multiplier × 20-bar average (default 1.3×).

    Args:
        df_1h:          1h OHLCV DataFrame.
        trend:          'long', 'short', or 'neutral' (from compute_trend).
        rsi_long_min:   Lower RSI bound for long signals (default 45).
        rsi_long_max:   Upper RSI bound for long signals (default 65).
        rsi_short_min:  Lower RSI bound for short signals (default 35).
        rsi_short_max:  Upper RSI bound for short signals (default 55).
        vol_multiplier: Volume spike threshold (default 1.3×).
        macd_window:    How many recent bars to search for a MACD crossover (default 5).

    Returns:
        Copy of df_1h with an added 'signal' column containing 'long', 'short',
        or None for each bar.
    """
    if trend == "neutral":
        df_out = df_1h.copy()
        df_out["signal"] = None
        return df_out

    df = df_1h.copy()

    # Layer 3: RSI — momentum sweet-spot filter
    df["rsi"] = ta.rsi(df["close"], length=14)

    # Layer 4: MACD recent crossover (within last macd_window bars)
    macd = ta.macd(df["close"], fast=12, slow=26, signal=9)
    if macd is None:
        df["signal"] = None
        return df
    df["macd_line"]   = macd["MACD_12_26_9"]
    df["macd_signal"] = macd["MACDs_12_26_9"]
    # Exact crossover columns (fire once per event)
    macd_x_up   = (df["macd_line"] > df["macd_signal"]) & \
                  (df["macd_line"].shift(1) <= df["macd_signal"].shift(1))
    macd_x_down = (df["macd_line"] < df["macd_signal"]) & \
                  (df["macd_line"].shift(1) >= df["macd_signal"].shift(1))
    # Rolling window: was there a crossover in the last N bars?
    df["macd_recent_up"]   = macd_x_up.rolling(macd_window).max().fillna(0).astype(bool)
    df["macd_recent_down"] = macd_x_down.rolling(macd_window).max().fillna(0).astype(bool)

    # Layer 5: Fresh breakout — price just crossed the resistance/support level
    # (within the last 2 bars, to catch the momentum bar and the confirmation bar)
    df = _compute_key_levels(df)
    fresh_break_up   = (df["close"] > df["resistance"]) & \
                       (~(df["close"].shift(1) > df["resistance"].shift(1)))
    fresh_break_down = (df["close"] < df["support"]) & \
                       (~(df["close"].shift(1) < df["support"].shift(1)))
    df["break_up"]   = fresh_break_up.rolling(2).max().fillna(0).astype(bool)
    df["break_down"] = fresh_break_down.rolling(2).max().fillna(0).astype(bool)

    # Layer 6: Volume spike vs 20-bar rolling average (shift(1) avoids self-inclusion bias)
    df["vol_avg"]   = df["volume"].rolling(20).mean().shift(1)
    df["vol_spike"] = df["volume"] > df["vol_avg"] * vol_multiplier

    def _signal(row) -> Optional[str]:
        if pd.isna(row["rsi"]) or pd.isna(row["resistance"]):
            return None
        if trend == "long":
            rsi_ok = rsi_long_min <= row["rsi"] <= rsi_long_max
            if rsi_ok and row["macd_recent_up"] and row["break_up"] and row["vol_spike"]:
                return "long"
        elif trend == "short":
            rsi_ok = rsi_short_min <= row["rsi"] <= rsi_short_max
            if rsi_ok and row["macd_recent_down"] and row["break_down"] and row["vol_spike"]:
                return "short"
        return None

    df["signal"] = df.apply(_signal, axis=1)
    return df
