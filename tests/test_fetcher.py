import pandas as pd
import pytest


def test_fetch_returns_dataframe():
    from src.data.fetcher import fetch_ohlcv_cached
    df = fetch_ohlcv_cached("BTC/USDT:USDT", "1h", limit=10)
    assert isinstance(df, pd.DataFrame)
    assert list(df.columns) == ['open', 'high', 'low', 'close', 'volume']
    assert len(df) == 10


def test_fetch_5yr_btc_4h():
    from src.data.fetcher import fetch_ohlcv_cached
    df = fetch_ohlcv_cached("BTC/USDT:USDT", "4h", since="2020-01-01")
    assert len(df) > 10000
