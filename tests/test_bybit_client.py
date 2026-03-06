from unittest.mock import MagicMock, patch
from src.exchange.bybit_client import BybitClient
from src.strategy.risk_manager import TradeSetup

def _make_setup():
    return TradeSetup(
        symbol="BTC/USDT:USDT", direction="long",
        entry_price=50000.0, stop_loss=49000.0,
        tp1=52000.0, tp2=53000.0,
        position_size_usdt=100.0, leverage=5,
        margin_required=20.0, risk_amount=10.0,
    )

@patch("src.exchange.bybit_client.ccxt.bybit")
def test_get_balance(MockEx):
    mx = MagicMock()
    MockEx.return_value = mx
    mx.fetch_balance.return_value = {"USDT": {"total": 1000.0}}
    c = BybitClient(api_key="x", api_secret="x", testnet=True)
    c.exchange = mx
    assert c.get_usdt_balance() == 1000.0

@patch("src.exchange.bybit_client.ccxt.bybit")
def test_open_trade_returns_order(MockEx):
    mx = MagicMock()
    MockEx.return_value = mx
    mx.create_order.return_value = {"id": "123", "status": "closed"}
    c = BybitClient(api_key="x", api_secret="x", testnet=True)
    c.exchange = mx
    order = c.open_trade(_make_setup())
    assert order is not None
    assert order["id"] == "123"

@patch("src.exchange.bybit_client.ccxt.bybit")
def test_open_trade_returns_none_on_error(MockEx):
    mx = MagicMock()
    MockEx.return_value = mx
    mx.create_order.side_effect = Exception("network error")
    c = BybitClient(api_key="x", api_secret="x", testnet=True)
    c.exchange = mx
    assert c.open_trade(_make_setup()) is None

@patch("src.exchange.bybit_client.ccxt.bybit")
def test_get_open_positions(MockEx):
    mx = MagicMock()
    MockEx.return_value = mx
    mx.fetch_positions.return_value = [{"contracts": 0.1, "symbol": "BTC/USDT:USDT"}]
    c = BybitClient(api_key="x", api_secret="x", testnet=True)
    c.exchange = mx
    positions = c.get_open_positions()
    assert isinstance(positions, list)
    assert len(positions) == 1

@patch("src.exchange.bybit_client.ccxt.bybit")
def test_fetch_ohlcv_live(MockEx):
    mx = MagicMock()
    MockEx.return_value = mx
    mx.fetch_ohlcv.return_value = [
        [1700000000000, 50000, 51000, 49000, 50500, 1000.0],
    ]
    c = BybitClient(api_key="x", api_secret="x", testnet=True)
    c.exchange = mx
    df = c.fetch_ohlcv_live("BTC/USDT:USDT", "1h", limit=1)
    import pandas as pd
    assert isinstance(df, pd.DataFrame)
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]


def test_fetch_closed_pnl_returns_most_recent_record():
    """fetch_closed_pnl should return exit_price, realized_pnl and close_reason."""
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c.exchange = MagicMock()
    c.exchange.private_get_v5_position_closed_pnl.return_value = {
        "result": {"list": [
            {"avgExitPrice": "45000.0", "closedPnl": "150.75", "closeType": "TakeProfit"},
            {"avgExitPrice": "40000.0", "closedPnl": "-30.0",  "closeType": "StopLoss"},
        ]}
    }
    result = c.fetch_closed_pnl("BTC/USDT:USDT")
    assert result is not None
    assert result["exit_price"]    == 45000.0
    assert result["realized_pnl"]  == 150.75
    assert result["close_reason"]  == "TakeProfit"


def test_fetch_closed_pnl_returns_none_when_list_empty():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c.exchange = MagicMock()
    c.exchange.private_get_v5_position_closed_pnl.return_value = {"result": {"list": []}}
    assert c.fetch_closed_pnl("BTC/USDT:USDT") is None


def test_fetch_closed_pnl_returns_none_on_api_error():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c.exchange = MagicMock()
    c.exchange.private_get_v5_position_closed_pnl.side_effect = Exception("network error")
    assert c.fetch_closed_pnl("BTC/USDT:USDT") is None  # never raises


def test_modify_stop_loss_calls_trading_stop_endpoint():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock, call
    c = BybitClient()
    c.exchange = MagicMock()
    c.exchange.private_post_v5_position_trading_stop.return_value = {"retCode": 0}

    result = c.modify_stop_loss("BTC/USDT:USDT", "long", 42000.0)

    assert result is True
    c.exchange.private_post_v5_position_trading_stop.assert_called_once_with({
        "category": "linear",
        "symbol": "BTCUSDT",
        "stopLoss": "42000.0",
        "slTriggerBy": "MarkPrice",
        "positionIdx": 0,
    })


def test_modify_stop_loss_returns_false_on_api_error():
    from src.exchange.bybit_client import BybitClient
    from unittest.mock import MagicMock
    c = BybitClient()
    c.exchange = MagicMock()
    c.exchange.private_post_v5_position_trading_stop.side_effect = Exception("rejected")
    assert c.modify_stop_loss("BTC/USDT:USDT", "long", 42000.0) is False  # never raises
