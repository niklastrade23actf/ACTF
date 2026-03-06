import logging
import numpy as np
import pandas as pd
import pandas_ta as ta
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class TradeSetup:
    """All parameters needed to execute and track a single trade."""
    symbol: str
    direction: str              # 'long' or 'short'
    entry_price: float
    stop_loss: float
    tp1: float                  # 2R target — close 50% of position here
    tp2: float                  # 5R target — close remaining 50%
    position_size_usdt: float   # total notional value of the position
    leverage: int               # dynamic leverage (1–10x)
    margin_required: float      # USDT margin to lock up = position_size / leverage
    risk_amount: float          # USDT at risk = account * 1%


def compute_dynamic_leverage(current_atr_pct: float, baseline_atr_pct: float) -> int:
    """
    Calculate leverage inversely proportional to current volatility.

    Formula: leverage = 10 / (current_atr_pct / baseline_atr_pct)

    Intuition:
      - When volatility is at baseline (ratio = 1.0): leverage = 10
      - When volatility is 2x baseline (ratio = 2.0): leverage = 5
      - When volatility is 5x baseline (ratio = 5.0): leverage = 2
      - Always clamped to [1, 10].

    Degenerate inputs (zero ATR) return a conservative fallback of 3.

    Args:
        current_atr_pct:  ATR of the current bar expressed as a fraction of entry price.
        baseline_atr_pct: Median ATR over a lookback window, same units.

    Returns:
        Integer leverage in [1, 10].
    """
    if baseline_atr_pct == 0 or current_atr_pct == 0:
        return 3
    raw = 10.0 / (current_atr_pct / baseline_atr_pct)
    return int(np.clip(raw, 1, 10))


def build_trade_setup(
    symbol: str,
    direction: str,
    entry_price: float,
    df_1h: pd.DataFrame,
    account_balance: float,
    open_trades_count: int,
    atr_multiplier: float = 1.5,
    risk_pct: float = 0.01,
    max_open_trades: int = 3,
    max_margin_pct: float = 0.20,
) -> Optional[TradeSetup]:
    """
    Build a complete trade setup from entry price and current market data.

    Returns None if any guard condition blocks the trade:
      - Too many open trades already (open_trades_count >= max_open_trades).
      - ATR cannot be computed (insufficient data).
      - Stop distance is zero (degenerate price action).

    Position sizing formula:
        risk_amount        = account_balance * risk_pct
        stop_distance      = ATR(14) * atr_multiplier
        stop_distance_pct  = stop_distance / entry_price
        position_size_usdt = risk_amount / stop_distance_pct

    Stop and take-profit levels:
        Long:  stop_loss = entry - stop_distance
               tp1       = entry + stop_distance * 2  (2R)
               tp2       = entry + stop_distance * 5  (5R)
        Short: inverted symmetrically.

    Leverage is determined dynamically by compute_dynamic_leverage.
    Margin is then capped at max_margin_pct of account balance.

    Args:
        symbol:             Trading pair identifier (e.g. 'BTC/USDT:USDT').
        direction:          'long' or 'short'.
        entry_price:        Planned entry price in USDT.
        df_1h:              1h OHLCV DataFrame used to compute ATR.
        account_balance:    Current account equity in USDT.
        open_trades_count:  Number of currently open positions.
        atr_multiplier:     Multiplier on ATR(14) for stop placement (default 1.5).
        risk_pct:           Fraction of account to risk per trade (default 0.01 = 1%).
        max_open_trades:    Maximum concurrent positions allowed (default 3).
        max_margin_pct:     Maximum margin as fraction of account (default 0.20 = 20%).

    Returns:
        TradeSetup dataclass, or None if the trade is blocked.
    """
    if direction not in ("long", "short"):
        logger.warning("Invalid direction '%s' for %s — skipping", direction, symbol)
        return None

    if open_trades_count >= max_open_trades:
        return None

    atr_series = ta.atr(df_1h["high"], df_1h["low"], df_1h["close"], length=14)
    if atr_series is None or atr_series.dropna().empty:
        logger.warning("Cannot compute ATR for %s — insufficient data", symbol)
        return None

    atr = float(atr_series.dropna().iloc[-1])
    stop_distance = atr * atr_multiplier

    if direction == "long":
        stop_loss = entry_price - stop_distance
        tp1       = entry_price + stop_distance * 2
        tp2       = entry_price + stop_distance * 5   # 5R: maximise runner profit
    else:
        stop_loss = entry_price + stop_distance
        tp1       = entry_price - stop_distance * 2
        tp2       = entry_price - stop_distance * 5   # 5R: maximise runner profit

    stop_pct = abs(entry_price - stop_loss) / entry_price
    if stop_pct == 0:
        logger.warning("Zero stop distance for %s — skipping", symbol)
        return None

    risk_amount        = account_balance * risk_pct
    position_size_usdt = risk_amount / stop_pct

    # Dynamic leverage: compare current ATR% to median ATR% over recent history
    atr_pct       = atr / entry_price
    lookback_bars = min(len(df_1h), 30 * 24)           # up to 30 days of 1h bars
    baseline_atr  = float(atr_series.dropna().iloc[-lookback_bars:].median())
    baseline_pct  = baseline_atr / entry_price
    leverage      = compute_dynamic_leverage(atr_pct, baseline_pct)

    margin_required = position_size_usdt / leverage

    # Cap margin at max_margin_pct of account balance
    if margin_required > account_balance * max_margin_pct:
        scale              = (account_balance * max_margin_pct) / margin_required
        position_size_usdt *= scale
        margin_required    = account_balance * max_margin_pct
        risk_amount        = round(position_size_usdt * stop_pct, 4)  # actual risk after scaling

    return TradeSetup(
        symbol=symbol,
        direction=direction,
        entry_price=entry_price,
        stop_loss=round(stop_loss, 8),
        tp1=round(tp1, 8),
        tp2=round(tp2, 8),
        position_size_usdt=round(position_size_usdt, 4),
        leverage=leverage,
        margin_required=round(margin_required, 4),
        risk_amount=round(risk_amount, 4),
    )
