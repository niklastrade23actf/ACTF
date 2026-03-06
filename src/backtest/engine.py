"""
Event-driven backtest engine for the ACTF multi-confluence strategy.

Simulates the live bot's decision loop bar by bar:
  - Check exits for open trades (stop, TP1, TP2, breakeven)
  - Record equity AFTER exits (prevents artificial MaxDD from close prices
    temporarily below stop levels on gap bars — positions stop at the stop
    price, not at the worse close)
  - Check daily loss circuit breaker
  - Scan all symbols for new entry signals
  - Apply position sizing and leverage

Trade management:
  - TP1 (2R): close 50% of position, move stop to breakeven
  - TP2 (5R): close remaining 50%
  - Trend exit: if 4h trend no longer agrees with position direction, close at market
              (applies to ALL open trades — pre- and post-TP1)
"""
import logging
import pandas as pd
from dataclasses import dataclass
from typing import List, Optional

from src.strategy.trend_filter import compute_trend
from src.strategy.entry_signal import compute_entry_signals
from src.strategy.risk_manager import build_trade_setup

logger = logging.getLogger(__name__)


@dataclass
class BacktestTrade:
    symbol: str
    direction: str
    entry_time: pd.Timestamp
    entry_price: float
    stop_loss: float
    tp1: float
    tp2: float
    position_size_usdt: float
    leverage: int
    risk_amount: float
    exit_time: Optional[pd.Timestamp] = None
    exit_price: Optional[float] = None
    pnl: float = 0.0
    status: str = "open"   # open | stop | tp2 | tp1_then_stop | trend_exit | forced_close
    tp1_hit: bool = False
    be_active: bool = False  # breakeven stop engaged after TP1


@dataclass
class BacktestResult:
    trades: List[BacktestTrade]
    equity_curve: pd.Series
    sharpe: float
    max_drawdown: float
    profit_factor: float
    win_rate: float
    annual_return: float
    total_trades: int

    def passes_gates(self) -> bool:
        """All gates must pass before going live."""
        return (
            self.sharpe         >= 1.0
            and self.max_drawdown  >= -0.20
            and self.profit_factor >= 1.5
            and self.win_rate      >= 0.38
            and self.annual_return >= 0.30
            and self.total_trades  >= 200
        )

    def summary(self) -> str:
        gate = "PASSES" if self.passes_gates() else "FAILS"
        return (
            f"[{gate}] Sharpe:{self.sharpe:.2f} MaxDD:{self.max_drawdown:.1%} "
            f"PF:{self.profit_factor:.2f} WR:{self.win_rate:.1%} "
            f"AnnRet:{self.annual_return:.1%} Trades:{self.total_trades}"
        )


def _calc_pnl(direction: str, entry: float, exit_price: float, size_usdt: float) -> float:
    """Calculate P&L for a position. Positive = profit."""
    pct = (exit_price - entry) / entry if direction == "long" else (entry - exit_price) / entry
    return size_usdt * pct


def _process_exits(
    trade: BacktestTrade,
    bar: pd.Series,
    fee_rate: float,
    tp1_close_fraction: float = 0.5,
) -> bool:
    """
    Process exits for a single trade against one bar.
    Mutates `trade` in place. Returns True if trade is now closed.

    Exit priority: stop loss checked first (prevents holding through stop to TP).

    Args:
        tp1_close_fraction: Fraction of position closed at TP1 (default 0.5 = 50%).
                            The runner fraction is (1 - tp1_close_fraction).
                            Reducing this (e.g. 0.25) leaves more capital on the
                            runner, improving avg_win on TP2 trades at the cost of
                            a smaller partial capture on tp1_then_stop outcomes.
    """
    high, low, ts = bar["high"], bar["low"], bar.name
    stop = trade.entry_price if trade.be_active else trade.stop_loss
    runner_fraction = 1.0 - tp1_close_fraction

    hit_stop = (
        (trade.direction == "long"  and low  <= stop) or
        (trade.direction == "short" and high >= stop)
    )
    hit_tp1 = (not trade.tp1_hit) and (
        (trade.direction == "long"  and high >= trade.tp1) or
        (trade.direction == "short" and low  <= trade.tp1)
    )
    # hit_tp2 is evaluated AFTER the TP1 block so that same-bar TP1+TP2 is caught

    fee = trade.position_size_usdt * fee_rate

    if hit_stop:
        trade.exit_price = stop
        trade.exit_time  = ts
        if not trade.tp1_hit:
            # Full position stops out
            trade.pnl += _calc_pnl(trade.direction, trade.entry_price, stop, trade.position_size_usdt)
            trade.pnl -= fee
            trade.status = "stop"
        else:
            # tp1_close_fraction already closed at TP1 — runner_fraction stops at breakeven
            trade.pnl += _calc_pnl(trade.direction, trade.entry_price, stop, trade.position_size_usdt * runner_fraction)
            trade.pnl -= fee * runner_fraction
            trade.status = "tp1_then_stop"
        return True

    if hit_tp1:
        trade.tp1_hit   = True
        trade.be_active = True
        trade.pnl      += _calc_pnl(trade.direction, trade.entry_price, trade.tp1, trade.position_size_usdt * tp1_close_fraction)
        trade.pnl      -= fee * tp1_close_fraction

    # Evaluate TP2 AFTER potentially setting tp1_hit above so same-bar TP1+TP2 is not missed
    hit_tp2 = trade.tp1_hit and (
        (trade.direction == "long"  and high >= trade.tp2) or
        (trade.direction == "short" and low  <= trade.tp2)
    )

    if hit_tp2:
        trade.exit_price = trade.tp2
        trade.exit_time  = ts
        trade.pnl       += _calc_pnl(trade.direction, trade.entry_price, trade.tp2, trade.position_size_usdt * runner_fraction)
        trade.pnl       -= fee * runner_fraction
        trade.status     = "tp2"
        return True

    return False


def run_backtest(
    data_4h: dict,
    data_1h: dict,
    initial_capital: float = 1000.0,
    fee_rate: float = 0.00055,
    atr_multiplier: float = 1.5,
    adx_threshold: float = 25.0,
    adx_1h_min: float = 20.0,
    adx_1h_long_min: Optional[float] = None,
    tp1_close_fraction: float = 0.5,
) -> BacktestResult:
    """
    Run a multi-symbol backtest against historical OHLCV data.

    Args:
        data_4h: {symbol: DataFrame} — 4h bars for trend detection
        data_1h: {symbol: DataFrame} — 1h bars for signal and exit management
        initial_capital: Starting account balance in USDT
        fee_rate: Exchange fee per trade (default: Bybit taker 0.055%)
        atr_multiplier: Stop distance = ATR * multiplier
        adx_threshold: Minimum ADX to consider trend valid (4h timeframe)
        adx_1h_min: Minimum ADX(14) on 1h timeframe required for short entry (default 20.0).
                    Filters entries during choppy market regimes where the 1h trend
                    lacks directional strength even while the 4h macro trend is valid.
        adx_1h_long_min: Minimum ADX(14) on 1h timeframe required for LONG entries
                    (default: same as adx_1h_min).  Long trades benefit from a stricter
                    ADX gate because ADX 20–24 longs occur disproportionately during
                    bear-market bounces (weak bullish pressure that soon reverses).
                    Setting this higher than adx_1h_min filters those weak-trend longs
                    without touching the high-quality short entries (PF=1.64).
        tp1_close_fraction: Fraction of position closed at TP1 (default 0.5 = 50%).

    Returns:
        BacktestResult with equity curve, trade list, and performance metrics
    """
    balance = initial_capital
    open_trades: List[BacktestTrade] = []
    all_trades:  List[BacktestTrade] = []
    equity_points: List[dict] = []

    # ── Stop-loss cooldown: avoid re-entering within 12 h after a stop ──
    # Prevents churning in choppy/reversing markets that repeatedly trigger
    # stop losses on the same symbol before the trend reasserts itself.
    COOLDOWN_HOURS = 12
    avoid_until: dict = {}  # symbol → pd.Timestamp (avoid entries before this)

    # ── Pre-compute 4h trend series (once per symbol) ─────────────────
    logger.info("Pre-computing trend series for %d symbols...", len(data_4h))
    trend_cache = {
        sym: compute_trend(df, adx_threshold)
        for sym, df in data_4h.items()
    }

    # ── Pre-compute entry signals (once per symbol, not per bar) ──────
    # This converts the O(n²) "growing-slice" approach to O(n).
    # Pre-computing on the full dataset is correct: all indicators (RSI,
    # MACD, key levels, volume) only look backward — shift(1) guards are
    # already in place.  We store separate Series for "long" and "short"
    # mode and look up the signal for the current bar inside the loop.
    # Resolve the per-direction ADX floor.  Long entries require at least
    # adx_1h_long_min (default = adx_1h_min) to filter weak-trend bear-bounce
    # entries; short entries use the base adx_1h_min gate unchanged.
    _adx_long = adx_1h_long_min if adx_1h_long_min is not None else adx_1h_min

    logger.info("Pre-computing entry signals for %d symbols...", len(data_1h))
    signal_long:  dict = {}
    signal_short: dict = {}
    for sym, df in data_1h.items():
        signal_long[sym]  = compute_entry_signals(df, "long",  adx_1h_min=_adx_long)["signal"]
        signal_short[sym] = compute_entry_signals(df, "short", adx_1h_min=adx_1h_min)["signal"]

    # Unified timeline: all 1h timestamps across all symbols, sorted
    all_ts = sorted(set().union(*[set(df.index) for df in data_1h.values()]))
    daily_pnl: dict = {}  # date -> cumulative realized PnL

    for ts in all_ts:
        ts_date = ts.date()

        # ── Process exits ──────────────────────────────────────────────
        for trade in open_trades[:]:
            if trade.symbol not in data_1h or ts not in data_1h[trade.symbol].index:
                continue
            bar = data_1h[trade.symbol].loc[ts]
            if _process_exits(trade, bar, fee_rate, tp1_close_fraction):
                # Return collateral (margin) that was locked at entry, then add P&L.
                # Without this, every close permanently destroys margin from the balance.
                margin_back = trade.position_size_usdt / trade.leverage
                balance += margin_back + trade.pnl
                daily_pnl[ts_date] = daily_pnl.get(ts_date, 0.0) + trade.pnl
                # After a stop loss, place a 12-hour cooldown on re-entry for
                # this symbol to avoid immediately re-entering a choppy market.
                if trade.status in ("stop", "tp1_then_stop"):
                    avoid_until[trade.symbol] = ts + pd.Timedelta(hours=COOLDOWN_HOURS)
                all_trades.append(trade)
                open_trades.remove(trade)

        # ── Trend exit: close positions when 4h trend no longer agrees ─
        # Primary MaxDD protection: as soon as the 4h trend stops supporting
        # the position (flips neutral or opposite), close at market.
        # Applies to ALL open positions (pre- and post-TP1):
        #   - Pre-TP1: exit reduces full-stop losses to smaller trend-exit losses
        #   - Post-TP1: exit locks in a portion of the runner's gain rather than
        #     letting price retrace all the way to breakeven (the BE stop level)
        # This improves both PF (lower avg_loss) and Sharpe (smoother equity).
        for trade in open_trades[:]:
            if trade.symbol not in trend_cache:
                continue
            if ts not in data_1h[trade.symbol].index:
                continue
            ts_4h_idx = trend_cache[trade.symbol].index[trend_cache[trade.symbol].index <= ts]
            if len(ts_4h_idx) == 0:
                continue
            cur_trend = trend_cache[trade.symbol].loc[ts_4h_idx[-1]]
            if not isinstance(cur_trend, str):
                continue
            # Close the moment the 4h trend is no longer aligned with the position
            if cur_trend == trade.direction:
                continue
            # Trend has shifted (neutral or reversed): close at current bar close
            close_price  = float(data_1h[trade.symbol].at[ts, "close"])
            remaining    = trade.position_size_usdt * (1.0 - tp1_close_fraction) if trade.tp1_hit else trade.position_size_usdt
            trade.pnl   += _calc_pnl(trade.direction, trade.entry_price, close_price, remaining)
            trade.pnl   -= remaining * fee_rate
            trade.exit_price = close_price
            trade.exit_time  = ts
            trade.status     = "trend_exit"
            margin_back  = trade.position_size_usdt / trade.leverage
            balance     += margin_back + trade.pnl
            daily_pnl[ts_date] = daily_pnl.get(ts_date, 0.0) + trade.pnl
            all_trades.append(trade)
            open_trades.remove(trade)

        # ── Record equity (post-exit, mark-to-market) ──────────────────
        # Equity is recorded AFTER stops and trend-exits are processed.
        # This prevents artificial MaxDD spikes from bars where the close
        # price is temporarily below a stop level (gap bars, sudden crashes):
        # in those cases the position is stopped at the stop price (not the
        # worse close), so equity should reflect the post-stop balance plus
        # remaining unrealised P&L — not the close-price overshoot.
        unrealized   = 0.0
        margin_locked = 0.0
        for t in open_trades:
            if t.symbol in data_1h and ts in data_1h[t.symbol].index:
                current_price = float(data_1h[t.symbol].at[ts, "close"])
                remaining = t.position_size_usdt * (1.0 - tp1_close_fraction) if t.tp1_hit else t.position_size_usdt
                unrealized   += _calc_pnl(t.direction, t.entry_price, current_price, remaining)
                margin_locked += t.position_size_usdt / t.leverage
        # balance = free cash (margins from closed trades already returned above).
        # Equity = free cash + locked margin (remaining open) + unrealised P&L.
        equity_now = balance + margin_locked + unrealized
        equity_points.append({"ts": ts, "equity": equity_now})

        # ── Daily circuit breaker (3% daily loss limit) ────────────────
        if daily_pnl.get(ts_date, 0.0) <= -(initial_capital * 0.03):
            continue

        # ── Max concurrent trades guard (cap at 3) ─────────────────────
        if len(open_trades) >= 3:
            continue

        # ── Scan for new entry signals ─────────────────────────────────
        for symbol in data_1h:
            if len(open_trades) >= 3:
                break
            # One trade per symbol at a time
            if any(t.symbol == symbol for t in open_trades):
                continue
            if ts not in data_1h[symbol].index:
                continue
            # Respect stop-loss cooldown: don't re-enter within COOLDOWN_HOURS of a stop
            if ts < avoid_until.get(symbol, pd.Timestamp.min.tz_localize("UTC")):
                continue

            # Get current 4h trend (most recent 4h bar at or before this 1h bar)
            if symbol not in trend_cache:
                continue
            ts_4h_idx = trend_cache[symbol].index[trend_cache[symbol].index <= ts]
            if len(ts_4h_idx) == 0:
                continue
            trend_val = trend_cache[symbol].loc[ts_4h_idx[-1]]
            if not isinstance(trend_val, str) or trend_val == "neutral":
                continue
            trend = trend_val


            # Look up pre-computed signal for this bar (O(1) vs O(n) slice recompute)
            sig_series = signal_long[symbol] if trend == "long" else signal_short[symbol]
            sig = sig_series.get(ts)          # None if ts not in index
            if not isinstance(sig, str):
                continue

            # Also need enough historical bars for ATR-based position sizing
            df_1h_slice = data_1h[symbol].loc[:ts]
            if len(df_1h_slice) < 60:
                continue

            entry_price = float(data_1h[symbol].at[ts, "close"])
            setup = build_trade_setup(
                symbol, sig, entry_price, df_1h_slice,
                balance, len(open_trades), atr_multiplier,
            )
            if setup is None:
                continue

            # Deduct margin + entry fee from balance (guard against insufficient funds)
            entry_fee = setup.position_size_usdt * fee_rate
            if balance < setup.margin_required + entry_fee:
                continue
            balance -= setup.margin_required + entry_fee

            open_trades.append(BacktestTrade(
                symbol=symbol,
                direction=sig,
                entry_time=ts,
                entry_price=entry_price,
                stop_loss=setup.stop_loss,
                tp1=setup.tp1,
                tp2=setup.tp2,
                position_size_usdt=setup.position_size_usdt,
                leverage=setup.leverage,
                risk_amount=setup.risk_amount,
            ))
            logger.debug("[%s] Opened %s %s @ %.4f lev=%dx", ts, sig, symbol, entry_price, setup.leverage)

    # ── Force-close all remaining open trades at last bar's close ─────
    for trade in open_trades:
        df = data_1h.get(trade.symbol)
        if df is not None and not df.empty:
            last_price = float(df["close"].iloc[-1])
            # Only runner_fraction remains open if TP1 was already hit
            remaining_size = trade.position_size_usdt * (1.0 - tp1_close_fraction) if trade.tp1_hit else trade.position_size_usdt
            close_pnl = _calc_pnl(trade.direction, trade.entry_price, last_price, remaining_size)
            trade.pnl       += close_pnl - remaining_size * fee_rate  # += preserves TP1 partial profit
            trade.exit_price = last_price
            trade.exit_time  = df.index[-1]
            trade.status     = "forced_close"
            # Return full margin (regardless of TP1 status) — TP1 partial close did not
            # return any margin in this simplified model, so return it all at final close.
            margin_back = trade.position_size_usdt / trade.leverage
            balance    += margin_back + trade.pnl
            all_trades.append(trade)

    equity_curve = pd.Series(
        [p["equity"] for p in equity_points],
        index=[p["ts"] for p in equity_points],
        name="equity",
    )

    return _compute_metrics(all_trades, equity_curve, initial_capital)


def _compute_metrics(
    trades: List[BacktestTrade],
    equity_curve: pd.Series,
    initial_capital: float,
) -> BacktestResult:
    """Compute all performance metrics from a completed trade list and equity curve."""
    if not trades:
        return BacktestResult(
            trades=[], equity_curve=equity_curve,
            sharpe=0.0, max_drawdown=0.0, profit_factor=0.0,
            win_rate=0.0, annual_return=0.0, total_trades=0,
        )

    done    = [t for t in trades if t.status != "open"]
    wins    = [t for t in done if t.pnl > 0]
    losses  = [t for t in done if t.pnl <= 0]

    win_rate = len(wins) / len(done) if done else 0.0
    gp       = sum(t.pnl for t in wins)
    gl       = abs(sum(t.pnl for t in losses))
    pf       = gp / gl if gl > 0 else 99.0  # infinite if no losing trades

    # Sharpe ratio (annualised from daily returns)
    daily_ret = equity_curve.resample("1D").last().ffill().pct_change().dropna()
    if len(daily_ret) > 1 and daily_ret.std() > 0:
        sharpe = float((daily_ret.mean() * 252) / (daily_ret.std() * (252 ** 0.5)))
    else:
        sharpe = 0.0

    # Maximum drawdown
    roll_max = equity_curve.cummax()
    drawdown = (equity_curve - roll_max) / roll_max
    max_dd   = float(drawdown.min()) if not drawdown.empty else 0.0

    # Annualised return (CAGR)
    if len(equity_curve) > 1:
        total_ret = equity_curve.iloc[-1] / initial_capital - 1
        years     = (equity_curve.index[-1] - equity_curve.index[0]).days / 365.25
        ann_ret   = float((1 + total_ret) ** (1 / years) - 1) if years > 0 else 0.0
    else:
        ann_ret = 0.0

    return BacktestResult(
        trades=done,
        equity_curve=equity_curve,
        sharpe=round(sharpe, 3),
        max_drawdown=round(max_dd, 4),
        profit_factor=round(pf, 3),
        win_rate=round(win_rate, 4),
        annual_return=round(ann_ret, 4),
        total_trades=len(done),
    )
