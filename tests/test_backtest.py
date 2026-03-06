import pandas as pd
import numpy as np
from src.backtest.engine import run_backtest, BacktestResult, _calc_pnl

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


# ── Basic smoke tests ────────────────────────────────────────────────────────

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


# ── Margin-return regression (critical accounting fix) ──────────────────────

def test_equity_starts_at_initial_capital():
    """No open trades at bar 0 → equity_curve[0] should equal initial_capital."""
    df_1h, df_4h = _make_pair_data()
    initial = 1000.0
    result = run_backtest(
        {"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h},
        initial_capital=initial,
    )
    assert abs(result.equity_curve.iloc[0] - initial) < 1.0  # within $1

def test_equity_does_not_blow_up_within_first_100_bars():
    """
    Regression: before the margin fix, each trade's margin was permanently
    consumed (never returned at close), driving balance → 0 over hundreds of
    trades.  With the fix, equity must remain well above zero.
    """
    df_1h, df_4h = _make_pair_data(n_1h=5000)
    result = run_backtest(
        {"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h},
        initial_capital=1000.0,
    )
    # Equity at every bar must be > 5% of initial_capital (not blown to zero)
    assert result.equity_curve.min() > 50.0, (
        f"Equity dropped to {result.equity_curve.min():.2f} — "
        "margin is probably not being returned on close"
    )

def test_final_equity_is_sensible():
    """
    After the margin fix, a strategy losing 50% is plausible; losing 100%
    indicates margin accounting bug.  MaxDD >= -95% is our sanity gate.
    """
    df_1h, df_4h = _make_pair_data(n_1h=5000)
    result = run_backtest(
        {"BTC/USDT:USDT": df_4h}, {"BTC/USDT:USDT": df_1h},
        initial_capital=1000.0,
    )
    assert result.max_drawdown >= -0.95, (
        f"MaxDD={result.max_drawdown:.1%} — suspicious near-100% loss"
    )


# ── _calc_pnl unit tests ─────────────────────────────────────────────────────

def test_calc_pnl_long_win():
    pnl = _calc_pnl("long", 100.0, 103.0, 1000.0)
    assert abs(pnl - 30.0) < 1e-9

def test_calc_pnl_long_loss():
    pnl = _calc_pnl("long", 100.0, 98.5, 1000.0)
    assert abs(pnl - (-15.0)) < 1e-9

def test_calc_pnl_short_win():
    pnl = _calc_pnl("short", 100.0, 97.0, 1000.0)
    assert abs(pnl - 30.0) < 1e-9

def test_calc_pnl_short_loss():
    pnl = _calc_pnl("short", 100.0, 101.5, 1000.0)
    assert abs(pnl - (-15.0)) < 1e-9
