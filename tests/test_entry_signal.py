import pandas as pd
import numpy as np
from src.strategy.entry_signal import compute_entry_signals


def _make_1h_df(n=300, trend="up", seed=42):
    """
    Synthetic 1h OHLCV data.
    trend='up'   → price rises linearly (EMA21 > EMA50 easily satisfied)
    trend='down' → price falls linearly
    trend='flat' → no directional movement (EMAs cross around frequently)
    """
    np.random.seed(seed)
    dates = pd.date_range("2023-01-01", periods=n, freq="1h", tz="UTC")
    if trend == "up":
        close = np.linspace(100, 200, n) + np.random.randn(n) * 0.5
    elif trend == "down":
        close = np.linspace(200, 100, n) + np.random.randn(n) * 0.5
    else:
        close = 150.0 + np.random.randn(n) * 2.0

    close = np.clip(close, 1.0, None)
    vol   = np.random.randint(1000, 3000, n).astype(float)
    # Spike volume on several bars so vol_spike fires at least occasionally
    # Guard against short DataFrames used in edge-case tests
    avg_vol = vol.mean() * 3
    for spike_idx in (n // 3, n // 2, n * 2 // 3):
        if spike_idx < n:
            vol[spike_idx] = avg_vol
    df = pd.DataFrame({
        "open":   close * 0.998,
        "high":   close * 1.005,
        "low":    close * 0.995,
        "close":  close,
        "volume": vol,
    }, index=dates)
    return df


# ── Column-presence / return-shape tests ───────────────────────────────────

def test_returns_dataframe_with_signal_col():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long")
    assert "signal" in result.columns

def test_neutral_trend_gives_no_signals():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "neutral")
    assert result["signal"].isna().all() or all(v is None for v in result["signal"])

def test_signal_values_are_valid():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long")
    assert set(result["signal"].dropna().unique()).issubset({"long", "short"})

def test_no_short_in_long_trend():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long")
    assert "short" not in result["signal"].values

def test_no_long_in_short_trend():
    df = _make_1h_df(300, "down")
    result = compute_entry_signals(df, "short")
    assert "long" not in result["signal"].values


# ── EMA-alignment layer (Layer 5) ──────────────────────────────────────────

def test_ema_alignment_columns_present():
    """New EMA-alignment layer should add ema_long_ok / ema_short_ok columns."""
    df     = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long")
    assert "ema_long_ok"  in result.columns
    assert "ema_short_ok" in result.columns

def test_no_breakout_columns():
    """Old breakout layer (break_up / break_down / resistance / support) must be gone."""
    df     = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long")
    for obsolete_col in ("break_up", "break_down", "resistance", "support"):
        assert obsolete_col not in result.columns, (
            f"Column '{obsolete_col}' should have been removed when the "
            "breakout layer was replaced with EMA alignment"
        )

def test_long_signal_only_when_ema_aligned():
    """A 'long' signal must only fire on bars where ema_long_ok is True."""
    df     = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long")
    long_rows = result[result["signal"] == "long"]
    if not long_rows.empty:
        assert long_rows["ema_long_ok"].all(), (
            "Long signal fired on a bar where EMA21 alignment was not satisfied"
        )

def test_short_signal_only_when_ema_aligned():
    """A 'short' signal must only fire on bars where ema_short_ok is True."""
    df     = _make_1h_df(300, "down")
    result = compute_entry_signals(df, "short")
    short_rows = result[result["signal"] == "short"]
    if not short_rows.empty:
        assert short_rows["ema_short_ok"].all(), (
            "Short signal fired on a bar where EMA21 alignment was not satisfied"
        )

def test_no_signals_on_insufficient_data():
    """With only 30 bars, RSI/MACD/EMAs can't be computed — no signals expected."""
    df     = _make_1h_df(30, "up")
    result = compute_entry_signals(df, "long")
    assert result["signal"].dropna().empty


# ── Custom RSI / MACD-window / vol-multiplier params ────────────────────────

def test_custom_rsi_bounds_accepted():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long", rsi_long_min=55.0, rsi_long_max=75.0)
    assert "signal" in result.columns

def test_custom_vol_multiplier_accepted():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long", vol_multiplier=2.0)
    assert "signal" in result.columns

def test_custom_macd_window_accepted():
    df = _make_1h_df(300, "up")
    result = compute_entry_signals(df, "long", macd_window=1)
    assert "signal" in result.columns
