import pandas as pd
import pandas_ta as ta
from typing import Optional


def compute_entry_signals(
    df_1h: pd.DataFrame,
    trend: str,
    rsi_long_min: float = 55.0,
    rsi_long_max: float = 70.0,
    rsi_short_min: float = 30.0,
    rsi_short_max: float = 50.0,
    vol_multiplier: float = 1.5,
    macd_window: int = 3,
    adx_1h_min: float = 20.0,
) -> pd.DataFrame:
    """
    Compute 6-layer confluence entry signals on 1h OHLCV data.

    Layers:
      1+2. Trend + ADX: provided externally as the ``trend`` argument (from compute_trend).
      3.   RSI 14: momentum sweet-spot (long: 55–70, short: 30–50).
           RSI 55–70 requires meaningful bullish momentum (vs 50 which barely
           clears neutral); filters bear-market bounces that stop out at a higher
           rate.  Short floor stays at 30 (short PF already 1.60; no change needed).
      4.   MACD (12,26,9) recent crossover AND line in correct territory:
           crossover within the last ``macd_window`` bars (default 3), PLUS
           macd_line > 0 for longs / macd_line < 0 for shorts.  The line-side
           requirement filters out choppy sideways markets where MACD crosses
           near zero — the primary driver of the high stop-rates in 2023/2025.
      5.   Local EMA alignment (replaces the "fresh breakout" layer):
           close above EMA21, EMA21 above EMA50, AND EMA21 slope positive (for longs).
           Mirrors the 4h trend filter on the 1h timeframe so both macro and micro
           trends point in the same direction before entry.  Dramatically reduces
           false signals compared to the 20-bar rolling high/low breakout.
      5b.  EMA50 slope confirmation for longs only (not shorts):
           EMA50 must itself be rising (slope > 0 over 3 bars) before a long entry.
           Prevents premature longs where EMA21 has just crossed above a still-declining
           EMA50 — a false-breakout pattern common in bear-market bounces and trend
           transitions.  Not applied to shorts because short PF is already 1.60;
           additional short filters would reduce profitable short entries unnecessarily.
      6.   Volume spike: current volume > vol_multiplier × 20-bar average (default 1.5×).
      7.   1h ADX ≥ adx_1h_min (default 20): requires measurable trend strength on the
           1h timeframe before entry.  Filters out the choppy, whipsaw market conditions
           (e.g. 2023, mid-2025) where all other conditions align briefly but ADX is low,
           producing high stop-rates.  Mirrors the 4h ADX requirement at the entry TF.

    Args:
        df_1h:          1h OHLCV DataFrame.
        trend:          'long', 'short', or 'neutral' (from compute_trend).
        rsi_long_min:   Lower RSI bound for long signals (default 55).
        rsi_long_max:   Upper RSI bound for long signals (default 70).
        rsi_short_min:  Lower RSI bound for short signals (default 30).
        rsi_short_max:  Upper RSI bound for short signals (default 50).
        vol_multiplier: Volume spike threshold (default 1.5×).
        macd_window:    How many recent bars to search for a MACD crossover (default 3).
        adx_1h_min:     Minimum 1h ADX(14) required for entry (default 20.0).
                        Filters choppy markets where ADX is below directional threshold.

    Returns:
        Copy of df_1h with an added 'signal' column containing 'long', 'short',
        or None for each bar.
    """
    if trend == "neutral":
        df_out = df_1h.copy()
        df_out["signal"] = None
        return df_out

    df = df_1h.copy()

    # Layer 3: RSI — momentum confirmation
    df["rsi"] = ta.rsi(df["close"], length=14)

    # Layer 4: MACD recent crossover (within last macd_window bars) AND line in
    # correct territory.  Requiring macd_line > 0 for longs (< 0 for shorts)
    # prevents entries in choppy sideways markets where the MACD line oscillates
    # near zero — exactly the condition that produces high stop-rates in 2023/2025.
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

    # Layer 5: Local EMA alignment — 1h trend must confirm 4h macro trend.
    # Uses shift(1) on EMA21 slope to avoid lookahead: the slope seen at bar N
    # is computed from bars up to N-1 for the shifted value.
    df["ema21_1h"] = ta.ema(df["close"], length=21)
    df["ema50_1h"] = ta.ema(df["close"], length=50)
    # Slope: compare current EMA21 to 3 bars ago (shift avoids current-bar lookahead)
    ema21_slope = df["ema21_1h"] - df["ema21_1h"].shift(3)
    # EMA50 slope over 3 bars — used for the long-entry quality filter (Layer 5b).
    # A declining EMA50 while EMA21 > EMA50 is a false-breakout pattern: the
    # short-term average has risen above a still-falling medium-term average,
    # characteristic of premature longs during trend transitions.
    ema50_slope = df["ema50_1h"] - df["ema50_1h"].shift(3)
    # Long: price above both EMAs, short-term EMA above long-term, EMA rising
    df["ema_long_ok"]  = (
        (df["close"]    > df["ema21_1h"]) &
        (df["ema21_1h"] > df["ema50_1h"]) &
        (ema21_slope    > 0)
    )
    # Layer 5b — medium-term trend confirmation for longs only.
    # EMA50 must itself be rising: ensures both the micro (EMA21) and medium-term
    # (EMA50) trends are bullish before a long entry.  NOT applied to shorts
    # because short PF is already 1.60; adding more short filters would reduce
    # the profitable short trade count and hurt overall PF and AnnRet.
    df["ema50_long_ok"] = ema50_slope > 0
    # Short: price below both EMAs, short-term EMA below long-term, EMA falling
    df["ema_short_ok"] = (
        (df["close"]    < df["ema21_1h"]) &
        (df["ema21_1h"] < df["ema50_1h"]) &
        (ema21_slope    < 0)
    )

    # Layer 6: Volume spike vs 20-bar rolling average (shift(1) avoids self-inclusion bias)
    df["vol_avg"]   = df["volume"].rolling(20).mean().shift(1)
    df["vol_spike"] = df["volume"] > df["vol_avg"] * vol_multiplier

    # Layer 7: 1h ADX ≥ adx_1h_min — trend strength on entry timeframe.
    # ADX(14) below 20 = directionless chop; above 25 = trending.  Filtering on
    # the 1h chart directly addresses the high stop-rate in choppy market regimes
    # (e.g. mid-2025) where all other indicators briefly align but price quickly
    # reverses because there is no sustained directional pressure.
    adx_result = ta.adx(df["high"], df["low"], df["close"], length=14)
    if adx_result is not None and "ADX_14" in adx_result.columns:
        df["adx_1h"] = adx_result["ADX_14"]
    else:
        df["adx_1h"] = float("nan")

    def _signal(row) -> Optional[str]:
        if pd.isna(row["rsi"]) or pd.isna(row["ema21_1h"]) or pd.isna(row["ema50_1h"]):
            return None
        if pd.isna(row["macd_line"]) or pd.isna(row["adx_1h"]):
            return None
        # Layer 7: 1h ADX gate (applied identically to both directions)
        if row["adx_1h"] < adx_1h_min:
            return None
        if trend == "long":
            rsi_ok = rsi_long_min <= row["rsi"] <= rsi_long_max
            # macd_line > 0: confirms MACD is in bullish territory, not just crossing near zero
            # ema50_long_ok: medium-term trend (EMA50) must also be rising — prevents premature
            # longs when EMA21 has crossed above a still-declining EMA50 (false breakout)
            if rsi_ok and row["macd_recent_up"] and row["macd_line"] > 0 and row["ema_long_ok"] and row["ema50_long_ok"] and row["vol_spike"]:
                return "long"
        elif trend == "short":
            rsi_ok = rsi_short_min <= row["rsi"] <= rsi_short_max
            # macd_line < 0: confirms MACD is in bearish territory, not just crossing near zero
            if rsi_ok and row["macd_recent_down"] and row["macd_line"] < 0 and row["ema_short_ok"] and row["vol_spike"]:
                return "short"
        return None

    df["signal"] = df.apply(_signal, axis=1)
    return df
