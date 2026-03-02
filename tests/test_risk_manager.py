import pandas as pd
import numpy as np
import pytest
from src.strategy.risk_manager import build_trade_setup, compute_dynamic_leverage

def _make_df(n=100):
    dates = pd.date_range("2023-01-01", periods=n, freq="1h", tz="UTC")
    close = np.linspace(100, 110, n) + np.random.randn(n) * 0.5
    df = pd.DataFrame({
        "open": close * 0.999, "high": close * 1.005,
        "low": close * 0.995, "close": close,
        "volume": np.random.randint(1000, 5000, n).astype(float),
    }, index=dates)
    return df

def test_setup_returns_valid_trade():
    df = _make_df(100)
    setup = build_trade_setup("BTC/USDT:USDT", "long", 100.0, df, 1000.0, 0)
    assert setup is not None
    assert setup.stop_loss < setup.entry_price
    assert setup.tp1 > setup.entry_price
    assert setup.tp2 > setup.tp1
    assert 1 <= setup.leverage <= 10
    assert setup.risk_amount == pytest.approx(10.0, rel=0.01)

def test_setup_short_direction():
    df = _make_df(100)
    setup = build_trade_setup("BTC/USDT:USDT", "short", 100.0, df, 1000.0, 0)
    assert setup.stop_loss > setup.entry_price
    assert setup.tp1 < setup.entry_price

def test_blocks_when_max_trades_reached():
    df = _make_df(100)
    setup = build_trade_setup("BTC/USDT:USDT", "long", 100.0, df, 1000.0, open_trades_count=3)
    assert setup is None

def test_margin_never_exceeds_20pct():
    df = _make_df(100)
    setup = build_trade_setup("BTC/USDT:USDT", "long", 100.0, df, 1000.0, 0)
    assert setup.margin_required <= 1000.0 * 0.20 + 0.01

def test_leverage_range():
    assert compute_dynamic_leverage(0.01, 0.01) == 10
    assert compute_dynamic_leverage(0.05, 0.01) == 2
    assert compute_dynamic_leverage(0.001, 0.01) == 10
