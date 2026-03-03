import shutil
import os
from pathlib import Path
import openpyxl
import pytest

SRC_EXCEL = os.path.expanduser("~/Desktop/My Portfolio_BUILT.xlsx")
TEST_EXCEL = "/tmp/test_portfolio_actf.xlsx"

@pytest.fixture(autouse=True)
def setup_excel():
    if not os.path.exists(SRC_EXCEL):
        pytest.skip("My Portfolio_BUILT.xlsx not found on Desktop")
    shutil.copy(SRC_EXCEL, TEST_EXCEL)
    yield
    Path(TEST_EXCEL).unlink(missing_ok=True)

def test_log_trade_open_writes_row():
    from src.portfolio.excel_logger import ExcelLogger
    from src.strategy.risk_manager import TradeSetup
    logger = ExcelLogger(TEST_EXCEL)
    setup = TradeSetup("BTC/USDT:USDT","long",50000,49000,52000,53000,100,5,20,10)
    tid = logger.log_trade_open(setup, account_balance=1000.0, order_id="ord1")
    wb = openpyxl.load_workbook(TEST_EXCEL)
    ws = wb["Trade_Log"]
    last = max(i for i in range(1, ws.max_row + 1) if ws.cell(i, 1).value is not None)
    assert ws.cell(last, 3).value == "BTCUSDT"
    assert ws.cell(last, 4).value in ("Long", "Short")
    assert isinstance(tid, int)

def test_log_trade_close_writes_row():
    from src.portfolio.excel_logger import ExcelLogger
    logger = ExcelLogger(TEST_EXCEL)
    logger.log_trade_close(trade_id=1, symbol="BTC/USDT:USDT", action="Close Long", qty=0.002, exit_price=52000.0, pnl=40.0, balance=1040.0, notes="tp2")
    wb = openpyxl.load_workbook(TEST_EXCEL)
    ws = wb["Trade_Log"]
    last = max(i for i in range(1, ws.max_row + 1) if ws.cell(i, 1).value is not None)
    assert ws.cell(last, 4).value == "Close Long"

def test_log_daily_snapshot():
    from src.portfolio.excel_logger import ExcelLogger
    logger = ExcelLogger(TEST_EXCEL)
    logger.log_daily_snapshot(balance=1050.0, positions={})
    wb = openpyxl.load_workbook(TEST_EXCEL)
    ws = wb["Daily_Cash"]
    last = max(i for i in range(1, ws.max_row + 1) if ws.cell(i, 1).value is not None)
    assert ws.cell(last, 2).value == 1050.0

def test_ensure_reference_data_adds_ticker():
    from src.portfolio.excel_logger import ExcelLogger
    logger = ExcelLogger(TEST_EXCEL)
    logger.ensure_reference_data("SOL/USDT:USDT")
    wb = openpyxl.load_workbook(TEST_EXCEL)
    ws = wb["Reference_Data"]
    tickers = [ws.cell(r, 1).value for r in range(2, ws.max_row + 1)]
    assert "SOLUSDT" in tickers

def test_ensure_reference_data_no_duplicate():
    from src.portfolio.excel_logger import ExcelLogger
    logger = ExcelLogger(TEST_EXCEL)
    logger.ensure_reference_data("BTC/USDT:USDT")
    logger.ensure_reference_data("BTC/USDT:USDT")
    wb = openpyxl.load_workbook(TEST_EXCEL)
    ws = wb["Reference_Data"]
    tickers = [ws.cell(r, 1).value for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value]
    assert tickers.count("BTCUSDT") <= 1
