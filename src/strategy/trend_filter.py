import pandas as pd
import pandas_ta as ta


def compute_trend(df_4h: pd.DataFrame, adx_threshold: float = 25.0) -> pd.Series:
    """
    Compute trend direction from 4h OHLCV data.

    Returns a Series with values: 'long', 'short', or 'neutral'.
      Long:    EMA21 > EMA50 > EMA200 AND ADX > threshold
      Short:   EMA21 < EMA50 < EMA200 AND ADX > threshold
      Neutral: Everything else (weak trend or mixed EMAs)

    No lookahead bias: all indicators are computed using only past bars.
    The EMA and ADX implementations in pandas_ta are causal (no future data used).

    Args:
        df_4h:         OHLCV DataFrame with 4h bars.
        adx_threshold: Minimum ADX to consider a trend valid (default 25).

    Returns:
        pd.Series of str with same index as df_4h.
    """
    df = df_4h.copy()
    df["ema21"]  = ta.ema(df["close"], length=21)
    df["ema50"]  = ta.ema(df["close"], length=50)
    df["ema200"] = ta.ema(df["close"], length=200)

    adx_df = ta.adx(df["high"], df["low"], df["close"], length=14)
    if adx_df is None:
        return pd.Series("neutral", index=df_4h.index, name="trend")
    df["adx"] = adx_df["ADX_14"]

    valid  = df["ema200"].notna() & df["adx"].notna()
    strong = valid & (df["adx"] > adx_threshold)
    bull   = (df["ema21"] > df["ema50"]) & (df["ema50"] > df["ema200"])
    bear   = (df["ema21"] < df["ema50"]) & (df["ema50"] < df["ema200"])
    result = pd.Series("neutral", index=df_4h.index, name="trend")
    result[strong & bull] = "long"
    result[strong & bear] = "short"
    return result
