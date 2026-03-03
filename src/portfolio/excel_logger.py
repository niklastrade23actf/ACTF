"""
Excel portfolio logger for the ACTF trading bot.

Writes every trade and daily snapshot to ~/Desktop/My Portfolio_BUILT.xlsx,
keeping all existing formula-driven sheets (Dashboard, Equity_Curve, Positions,
Sector_Exposure) intact and up-to-date by populating the raw data sheets only.

Sheets written:
  Trade_Log    — one row per trade open/close event
  Market_Data  — daily close prices per ticker
  Daily_Cash   — daily USDT balance snapshots
  Daily_Units  — open position size per ticker per day
  Reference_Data — ticker metadata (written once per new pair)
"""
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

import openpyxl

from src.strategy.risk_manager import TradeSetup

logger = logging.getLogger(__name__)

_DEFAULT_PATH = Path(os.getenv(
    "EXCEL_PATH",
    os.path.expanduser("~/Desktop/My Portfolio_BUILT.xlsx"),
))


class ExcelLogger:
    def __init__(self, path=None) -> None:
        self.path = Path(path) if path else _DEFAULT_PATH
        if not self.path.exists():
            raise FileNotFoundError(f"Portfolio file not found: {self.path}")

    # ── Internal helpers ───────────────────────────────────────────────

    def _load(self) -> openpyxl.Workbook:
        return openpyxl.load_workbook(self.path)

    def _save(self, wb: openpyxl.Workbook) -> None:
        wb.save(self.path)

    @staticmethod
    def _next_empty_row(ws) -> int:
        """First row in column A that has no value, starting from row 2."""
        for i in range(2, ws.max_row + 10):
            if ws.cell(i, 1).value is None:
                return i
        return ws.max_row + 1

    @staticmethod
    def _max_trade_id(ws) -> int:
        max_id = 0
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[0] and isinstance(row[0], int):
                max_id = max(max_id, row[0])
        return max_id

    @staticmethod
    def _ticker(symbol: str) -> str:
        """Convert 'BTC/USDT:USDT' -> 'BTCUSDT'."""
        return symbol.replace("/USDT:USDT", "USDT").replace("/", "")

    # ── Public API ─────────────────────────────────────────────────────

    def log_trade_open(
        self,
        setup: TradeSetup,
        account_balance: float,
        order_id: str = "",
    ) -> int:
        """
        Append a trade-open row to Trade_Log.
        Returns the assigned Trade_ID.
        """
        wb  = self._load()
        ws  = wb["Trade_Log"]
        row = self._next_empty_row(ws)
        tid = self._max_trade_id(ws) + 1
        qty = round(setup.position_size_usdt / setup.entry_price, 6)
        fee = round(setup.position_size_usdt * 0.00055, 6)

        ws.cell(row, 1).value  = tid
        ws.cell(row, 2).value  = datetime.utcnow().replace(tzinfo=None)
        ws.cell(row, 3).value  = self._ticker(setup.symbol)
        ws.cell(row, 4).value  = "Long" if setup.direction == "long" else "Short"
        ws.cell(row, 5).value  = qty
        ws.cell(row, 6).value  = round(setup.entry_price, 6)
        ws.cell(row, 7).value  = round(setup.position_size_usdt, 4)
        ws.cell(row, 8).value  = fee
        ws.cell(row, 9).value  = round(setup.margin_required, 4)
        ws.cell(row, 10).value = round(account_balance - setup.margin_required, 4)
        ws.cell(row, 11).value = (
            f"Lev:{setup.leverage}x SL:{setup.stop_loss:.4f} "
            f"TP1:{setup.tp1:.4f} TP2:{setup.tp2:.4f} "
            f"Risk:${setup.risk_amount:.2f} ID:{order_id}"
        )
        self._save(wb)
        logger.info("Excel: logged trade open %s %s @ %.4f", setup.direction, setup.symbol, setup.entry_price)
        return tid

    def log_trade_close(
        self,
        symbol: str,
        action: str,
        qty: float,
        exit_price: float,
        pnl: float,
        account_balance: float,
        notes: str = "",
    ) -> None:
        """Append a trade-close row to Trade_Log."""
        wb  = self._load()
        ws  = wb["Trade_Log"]
        row = self._next_empty_row(ws)
        tid = self._max_trade_id(ws) + 1
        fee = round(abs(qty * exit_price) * 0.00055, 6)

        ws.cell(row, 1).value  = tid
        ws.cell(row, 2).value  = datetime.utcnow().replace(tzinfo=None)
        ws.cell(row, 3).value  = self._ticker(symbol)
        ws.cell(row, 4).value  = action
        ws.cell(row, 5).value  = round(qty, 6)
        ws.cell(row, 6).value  = round(exit_price, 6)
        ws.cell(row, 7).value  = round(qty * exit_price, 4)
        ws.cell(row, 8).value  = fee
        ws.cell(row, 9).value  = round(pnl, 4)
        ws.cell(row, 10).value = round(account_balance, 4)
        ws.cell(row, 11).value = notes
        self._save(wb)
        logger.info("Excel: logged trade close %s pnl=%.4f", symbol, pnl)

    def log_daily_snapshot(self, balance: float, positions: Dict[str, float]) -> None:
        """
        Write today's cash balance and open position sizes.

        Args:
            balance: Current USDT balance
            positions: {symbol: open_qty} for all open positions
        """
        wb    = self._load()
        today = datetime.utcnow().replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)

        # Daily_Cash
        ws_cash = wb["Daily_Cash"]
        row = self._next_empty_row(ws_cash)
        ws_cash.cell(row, 1).value = today
        ws_cash.cell(row, 2).value = round(balance, 4)

        # Daily_Units — dynamic columns per ticker
        ws_units = wb["Daily_Units"]
        for sym, qty in positions.items():
            ticker = self._ticker(sym)
            col = None
            for c in range(2, ws_units.max_column + 2):
                if ws_units.cell(1, c).value == ticker:
                    col = c
                    break
            if col is None:
                col = ws_units.max_column + 1
                ws_units.cell(1, col).value = ticker
            row_u = self._next_empty_row(ws_units)
            ws_units.cell(row_u, 1).value = today
            ws_units.cell(row_u, col).value = round(qty, 6)

        self._save(wb)
        logger.info("Excel: daily snapshot bal=%.2f positions=%d", balance, len(positions))

    def ensure_reference_data(self, symbol: str, sector: str = "Crypto") -> None:
        """Add ticker metadata to Reference_Data if not already present."""
        wb     = self._load()
        ws     = wb["Reference_Data"]
        ticker = self._ticker(symbol)
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[0] == ticker:
                self._save(wb)
                return
        row = self._next_empty_row(ws)
        ws.cell(row, 1).value = ticker
        ws.cell(row, 2).value = ticker
        ws.cell(row, 3).value = sector
        ws.cell(row, 4).value = "Cryptocurrency"
        ws.cell(row, 5).value = "Global"
        ws.cell(row, 6).value = 1.0
        self._save(wb)
        logger.info("Excel: added reference data for %s", ticker)
