import pandas as pd
import numpy as np
from src.strategy.entry_signal import compute_entry_signals

def _make_1h_df(n=200, trend="up", seed=42):
    np.random.seed(seed)
    dates = pd.date_range("2023-01-01", periods=n, freq="1h", tz="UTC")
    close = np.linspace(100, 150, n) if trend == "up" else np.linspace(150, 100, n)
    close = close + np.random.randn(n) * 0.3
    vol = np.random.randint(1000, 3000, n).astype(float)
    vol[-1] = vol[:-1].mean() * 2.5
    df = pd.DataFrame({
        "open": close * 0.998, "high": close * 1.004,
        "low": close * 0.996, "close": close, "volume": vol,
    }, index=dates)
    return df

def test_returns_dataframe_with_signal_col():
    df = _make_1h_df(200, "up")
    result = compute_entry_signals(df, "long")
    assert "signal" in result.columns

def test_neutral_trend_gives_no_signals():
    df = _make_1h_df(200, "up")
    result = compute_entry_signals(df, "neutral")
    assert result["signal"].isna().all() or all(v is None for v in result["signal"])

def test_signal_values_are_valid():
    df = _make_1h_df(200, "up")
    result = compute_entry_signals(df, "long")
    assert set(result["signal"].dropna().unique()).issubset({"long", "short"})

def test_no_short_in_long_trend():
    df = _make_1h_df(200, "up")
    result = compute_entry_signals(df, "long")
    assert "short" not in result["signal"].values
