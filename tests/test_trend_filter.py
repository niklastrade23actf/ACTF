import pandas as pd
import numpy as np
from src.strategy.trend_filter import compute_trend

def _make_trending_df(n=300, direction="up", seed=42):
    np.random.seed(seed)
    dates = pd.date_range("2023-01-01", periods=n, freq="4h", tz="UTC")
    close = np.linspace(100, 200, n) if direction == "up" else np.linspace(200, 100, n)
    close = close + np.random.randn(n) * 0.3
    df = pd.DataFrame({
        "open": close * 0.999, "high": close * 1.005,
        "low": close * 0.995, "close": close,
        "volume": np.random.randint(1000, 5000, n).astype(float),
    }, index=dates)
    return df

def test_trend_returns_series():
    df = _make_trending_df(300, "up")
    result = compute_trend(df)
    assert isinstance(result, pd.Series)
    assert len(result) == len(df)

def test_uptrend_detected():
    df = _make_trending_df(300, "up")
    result = compute_trend(df)
    assert (result.iloc[-50:] == "long").sum() > 30

def test_downtrend_detected():
    df = _make_trending_df(300, "down")
    result = compute_trend(df)
    assert (result.iloc[-50:] == "short").sum() > 30

def test_trend_values_are_valid():
    df = _make_trending_df(300, "up")
    result = compute_trend(df)
    assert set(result.dropna().unique()).issubset({"long", "short", "neutral"})
