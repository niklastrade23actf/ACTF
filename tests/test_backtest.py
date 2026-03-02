import pandas as pd
import numpy as np
from src.backtest.engine import run_backtest, BacktestResult

def _make_pair_data(n_1h=5000, seed=42):
    np.random.seed(seed)
    dates_1h = pd.date_range("2020-01-01", periods=n_1h, freq="1h", tz="UTC")
    price = 7000.0
    prices = [price]
    for _ in range(n_1h - 1):
        price = price * (1 + np.random.randn() * 0.005 + 0.00003)
        prices.append(max(price, 100))
    prices = np.array(prices)
    df_1h = pd.DataFrame({
        "open": prices * 0.999, "high": prices * 1.006,
        "low": prices * 0.994, "close": prices,
        "volume": np.random.randint(5000, 20000, n_1h).astype(float),
    }, index=dates_1h)
    df_4h = df_1h.resample("4h").agg({
        "open":"first","high":"max","low":"min","close":"last","volume":"sum"
    }).dropna()
    return df_1h, df_4h

def test_backtest_returns_result():
    df_1h, df_4h = _make_pair_data()
    result = run_backtest({"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h})
    assert isinstance(result, BacktestResult)

def test_backtest_result_has_metrics():
    df_1h, df_4h = _make_pair_data()
    result = run_backtest({"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h})
    assert isinstance(result.sharpe, float)
    assert isinstance(result.max_drawdown, float)
    assert isinstance(result.profit_factor, float)
    assert isinstance(result.win_rate, float)
    assert result.total_trades >= 0

def test_equity_curve_has_values():
    df_1h, df_4h = _make_pair_data()
    result = run_backtest({"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h})
    assert isinstance(result.equity_curve, pd.Series)
    assert len(result.equity_curve) > 0

def test_max_drawdown_is_non_positive():
    df_1h, df_4h = _make_pair_data()
    result = run_backtest({"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h})
    assert result.max_drawdown <= 0.0

def test_win_rate_is_between_0_and_1():
    df_1h, df_4h = _make_pair_data()
    result = run_backtest({"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h})
    if result.total_trades > 0:
        assert 0.0 <= result.win_rate <= 1.0
