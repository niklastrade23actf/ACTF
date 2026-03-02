import ccxt
import pandas as pd
from pathlib import Path
import time

CACHE_DIR = Path("data/historical")
PAIRS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "DOT/USDT:USDT",
]


def _make_exchange() -> ccxt.bybit:
    return ccxt.bybit({"enableRateLimit": True})


def _raw_fetch(exchange, symbol: str, timeframe: str, since_ms: int, limit: int = 1000) -> list:
    all_candles = []
    while True:
        candles = exchange.fetch_ohlcv(symbol, timeframe, since=since_ms, limit=limit)
        if not candles:
            break
        all_candles.extend(candles)
        since_ms = candles[-1][0] + 1
        if len(candles) < limit:
            break
        time.sleep(0.3)
    return all_candles


def _to_df(candles: list) -> pd.DataFrame:
    df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df.set_index("timestamp", inplace=True)
    df = df[~df.index.duplicated(keep="last")]
    df.sort_index(inplace=True)
    return df


def fetch_ohlcv_cached(symbol: str, timeframe: str, since: str = None, limit: int = None) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_symbol = symbol.replace("/", "_").replace(":", "_")
    cache_path = CACHE_DIR / f"{safe_symbol}_{timeframe}.parquet"
    exchange = _make_exchange()

    if limit:
        candles = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        return _to_df(candles)

    since_ms = exchange.parse8601(f"{since}T00:00:00Z") if since else exchange.parse8601("2020-01-01T00:00:00Z")

    if cache_path.exists():
        existing = pd.read_parquet(cache_path)
        last_ms = int(existing.index[-1].timestamp() * 1000) + 1
        new_candles = _raw_fetch(exchange, symbol, timeframe, since_ms=last_ms)
        if new_candles:
            new_df = _to_df(new_candles)
            df = pd.concat([existing, new_df])
            df = df[~df.index.duplicated(keep="last")]
            df.sort_index(inplace=True)
        else:
            df = existing
    else:
        candles = _raw_fetch(exchange, symbol, timeframe, since_ms=since_ms)
        df = _to_df(candles)

    df.to_parquet(cache_path)
    return df


def fetch_all_pairs(timeframe: str, since: str = "2020-01-01") -> dict:
    result = {}
    for symbol in PAIRS:
        print(f"Fetching {symbol} {timeframe}...")
        result[symbol] = fetch_ohlcv_cached(symbol, timeframe, since=since)
        time.sleep(0.5)
    return result
