"""
Bybit CCXT client for the ACTF trading bot.

Wraps CCXT's Bybit connector with typed methods for balance queries,
order placement, position management, and live OHLCV fetching.
All exceptions are caught and logged; methods return None or empty DataFrame on failure
so callers never need bare try/except.
"""
import ccxt
import logging
import os
import pandas as pd
from typing import Optional, List, Dict

from src.strategy.risk_manager import TradeSetup

logger = logging.getLogger(__name__)


class BybitClient:
    def __init__(
        self,
        api_key: str = None,
        api_secret: str = None,
        testnet: bool = False,
    ) -> None:
        self.exchange = ccxt.bybit({
            "apiKey": api_key or os.getenv("BYBIT_API_KEY", ""),
            "secret": api_secret or os.getenv("BYBIT_API_SECRET", ""),
            "enableRateLimit": True,
            "options": {
                "defaultType": "linear",           # USDT perpetuals
                "adjustForTimeDifference": True,
            },
        })
        # Safety default: testnet ON unless explicitly disabled in .env
        if testnet or os.getenv("BYBIT_TESTNET", "true").lower() == "true":
            self.exchange.set_sandbox_mode(True)
            logger.info("BybitClient: testnet mode active")

    # ── Account ────────────────────────────────────────────────────────

    def get_usdt_balance(self) -> float:
        """Return total USDT balance. Returns 0.0 on error."""
        try:
            balance = self.exchange.fetch_balance()
            return float(balance.get("USDT", {}).get("total", 0.0))
        except Exception as exc:
            logger.error("get_usdt_balance error: %s", exc)
            return 0.0

    # ── Orders ─────────────────────────────────────────────────────────

    def set_leverage(self, symbol: str, leverage: int) -> bool:
        try:
            self.exchange.set_leverage(leverage, symbol)
            return True
        except Exception as exc:
            logger.error("set_leverage %s %dx: %s", symbol, leverage, exc)
            return False

    def open_trade(self, setup: TradeSetup) -> Optional[Dict]:
        """
        Open a new position with market order + stop-loss.
        Returns the order dict on success, None on failure.
        """
        try:
            if not self.set_leverage(setup.symbol, setup.leverage):
                logger.error("open_trade aborted: leverage set failed for %s", setup.symbol)
                return None
            side = "buy" if setup.direction == "long" else "sell"
            qty  = round(setup.position_size_usdt / setup.entry_price, 6)
            order = self.exchange.create_order(
                symbol=setup.symbol,
                type="market",
                side=side,
                amount=qty,
                params={
                    "stopLoss": {"triggerPrice": setup.stop_loss, "type": "market"},
                    # NOTE: Only tp2 is set as exchange takeProfit. TP1 (50% close) is managed
                    # programmatically by the bot loop polling positions against setup.tp1.
                    "takeProfit": {"triggerPrice": setup.tp2, "type": "market"},
                },
            )
            logger.info(
                "Opened %s %s qty=%.6f entry~%.4f SL=%.4f TP2=%.4f lev=%dx",
                setup.direction.upper(), setup.symbol, qty,
                setup.entry_price, setup.stop_loss, setup.tp2, setup.leverage,
            )
            return order
        except Exception as exc:
            logger.error("open_trade %s error: %s", setup.symbol, exc)
            return None

    def close_position(self, symbol: str, direction: str, qty: float) -> Optional[Dict]:
        """Market-close a position (reduce-only). Returns order or None."""
        try:
            side = "sell" if direction == "long" else "buy"
            return self.exchange.create_order(
                symbol=symbol, type="market", side=side,
                amount=round(qty, 6), params={"reduceOnly": True},
            )
        except Exception as exc:
            logger.error("close_position %s error: %s", symbol, exc)
            return None

    def close_half_position(self, symbol: str, direction: str, qty: float) -> Optional[Dict]:
        """Close 50% of a position at TP1."""
        logger.info("close_half_position %s %s qty=%.6f", symbol, direction, qty / 2)
        return self.close_position(symbol, direction, qty / 2)

    # ── Positions ──────────────────────────────────────────────────────

    def get_open_positions(self) -> List[Dict]:
        """Return list of positions with non-zero contract size."""
        try:
            all_pos = self.exchange.fetch_positions()
            return [p for p in all_pos if float(p.get("contracts", 0)) > 0]
        except Exception as exc:
            logger.error("get_open_positions error: %s", exc)
            return []

    # ── Market data ────────────────────────────────────────────────────

    def fetch_ohlcv_live(self, symbol: str, timeframe: str, limit: int = 300) -> pd.DataFrame:
        """
        Fetch recent OHLCV bars from Bybit.
        Returns DataFrame with UTC datetime index and OHLCV columns.
        Returns empty DataFrame on any error.
        """
        try:
            candles = self.exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
            df = pd.DataFrame(
                candles, columns=["timestamp", "open", "high", "low", "close", "volume"]
            )
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
            df.set_index("timestamp", inplace=True)
            return df
        except Exception as exc:
            logger.error("fetch_ohlcv_live %s %s error: %s", symbol, timeframe, exc)
            return pd.DataFrame()

    def _bybit_symbol(self, symbol: str) -> str:
        """Convert CCXT symbol 'BTC/USDT:USDT' -> Bybit native 'BTCUSDT'."""
        return symbol.split("/")[0] + "USDT"

    def fetch_closed_pnl(self, symbol: str, limit: int = 5) -> Optional[Dict]:
        """
        Return the most recent closed-position record for *symbol*.

        Keys in the returned dict:
            exit_price    (float) - average exit fill price
            realized_pnl  (float) - net P&L after fees
            close_reason  (str)  - e.g. "StopLoss", "TakeProfit", "ReduceOnly"

        Returns None if no closed record is found or on any API error.
        """
        try:
            response = self.exchange.private_get_v5_position_closed_pnl({
                "category": "linear",
                "symbol": self._bybit_symbol(symbol),
                "limit": limit,
            })
            rows = response.get("result", {}).get("list", [])
            if not rows:
                return None
            row = rows[0]
            return {
                "exit_price":   float(row.get("avgExitPrice", 0) or 0),
                "realized_pnl": float(row.get("closedPnl",    0) or 0),
                "close_reason": row.get("closeType") or "unknown",
            }
        except Exception as exc:
            logger.warning("fetch_closed_pnl failed for %s: %s", symbol, exc)
            return None

    def modify_stop_loss(self, symbol: str, direction: str, new_sl_price: float) -> bool:
        """
        Amend the stop-loss on an open position (e.g. move to breakeven after TP1).

        Args:
            symbol:       CCXT-format symbol, e.g. "BTC/USDT:USDT"
            direction:    "long" or "short" (unused by Bybit but kept for logging context)
            new_sl_price: New stop-loss price

        Returns True on success, False on any error (error is logged, not raised).
        Note: Bybit one-way position mode requires positionIdx=0.
        """
        try:
            self.exchange.private_post_v5_position_trading_stop({
                "category":    "linear",
                "symbol":      self._bybit_symbol(symbol),
                "stopLoss":    str(new_sl_price),
                "slTriggerBy": "MarkPrice",
                "positionIdx": 0,
            })
            logger.info("SL amended for %s → %.4f", symbol, new_sl_price)
            return True
        except Exception as exc:
            logger.warning("modify_stop_loss failed for %s: %s", symbol, exc)
            return False
