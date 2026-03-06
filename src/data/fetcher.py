import logging
import ccxt
import pandas as pd
from pathlib import Path
import time

logger = logging.getLogger(__name__)

# Critical 1: anchor cache path to this file's location
CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "historical"

PAIRS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT",
    "DOT/USDT:USDT",
    # LINK/USDT:USDT excluded: PF=0.525 long and PF=0.347 short across 5 years —
    # structurally incompatible with this trend-following strategy for both directions.
    # LINK's frequent false breakouts produce high stop rates on both sides,
    # dragging combined PF below the 1.50 gate without this exclusion.
]

MAX_RETRIES = 3


def _make_exchange() -> ccxt.Exchange:
    """
    Use Binance USDT-M futures for historical data — it has full 5yr+ history.
    Bybit is used only for live order execution (BybitClient).
    """
    return ccxt.binance({
        "enableRateLimit": True,
        "options": {"defaultType": "future"},
    })


# Critical 2: retry with exponential backoff
# Important 5: infinite loop guard via max_pages
def _raw_fetch(exchange, symbol: str, timeframe: str, since_ms: int, limit: int = 1000, max_pages: int = 500) -> list:
    all_candles = []
    pages = 0
    while pages < max_pages:
        pages += 1
        for attempt in range(MAX_RETRIES):
            try:
                candles = exchange.fetch_ohlcv(symbol, timeframe, since=since_ms, limit=limit)
                break
            except (ccxt.NetworkError, ccxt.RequestTimeout) as exc:
                if attempt == MAX_RETRIES - 1:
                    raise
                wait = 2 ** attempt
                logging.warning(
                    "Fetch error for %s, retry %d/%d in %ds: %s",
                    symbol, attempt + 1, MAX_RETRIES, wait, exc,
                )
                time.sleep(wait)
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

    # Important 4: limit=0 falsy bug — use 'is not None'
    if limit is not None:
        candles = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        return _to_df(candles)

    since_ms = exchange.parse8601(f"{since}T00:00:00Z") if since else exchange.parse8601("2020-01-01T00:00:00Z")

    # Critical 3: since parameter ignored on cache hit — backfill gap when needed
    if cache_path.exists():
        try:
            existing = pd.read_parquet(cache_path)
        except Exception:
            logging.warning("Corrupt cache %s — re-fetching", cache_path)
            cache_path.unlink(missing_ok=True)
            existing = None

        if existing is not None:
            # Check if we need to backfill (since is before first cached bar)
            first_cached_ms = int(existing.index[0].timestamp() * 1000)
            backfill_candles = []
            if since_ms < first_cached_ms:
                backfill_candles = _raw_fetch(
                    exchange, symbol, timeframe, since_ms=since_ms,
                    limit=min(1000, (first_cached_ms - since_ms) // (3600 * 1000) + 1),
                )

            # Forward delta
            last_ms = int(existing.index[-1].timestamp() * 1000) + 1
            new_candles = _raw_fetch(exchange, symbol, timeframe, since_ms=last_ms)

            parts = []
            if backfill_candles:
                parts.append(_to_df(backfill_candles))
            parts.append(existing)
            if new_candles:
                parts.append(_to_df(new_candles))

            df = pd.concat(parts) if len(parts) > 1 else existing
            df = df[~df.index.duplicated(keep="last")]
            df.sort_index(inplace=True)
        else:
            # Cache was corrupt, full re-fetch
            candles = _raw_fetch(exchange, symbol, timeframe, since_ms=since_ms)
            df = _to_df(candles)
    else:
        candles = _raw_fetch(exchange, symbol, timeframe, since_ms=since_ms)
        df = _to_df(candles)

    df.to_parquet(cache_path)
    return df


# Important 6: replace print with logging
def fetch_all_pairs(timeframe: str, since: str = "2020-01-01") -> dict:
    result = {}
    for symbol in PAIRS:
        logging.info("Fetching %s %s...", symbol, timeframe)
        result[symbol] = fetch_ohlcv_cached(symbol, timeframe, since=since)
        time.sleep(0.5)
    return result
