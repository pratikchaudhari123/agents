"""Read-only evidence adapters for the existing BTC research specialist."""
from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD/ticker"
GEMINI = "https://api.gemini.com/v1/trades/btcusd?limit_trades=1"
DELTA = "https://api.india.delta.exchange/v2/tickers/BTCUSD"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_market_json(url):
    request = Request(url, headers={"User-Agent": "KrishnaJarvis/1.0", "Accept": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=8) as response:
        return json.loads(response.read(512_000))


def utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def spot_prices(now):
    primary = get_market_json(COINBASE)
    trade = get_market_json(GEMINI)[0]
    prices = (float(primary["price"]), float(trade["price"]))
    times = (datetime.fromisoformat(primary["time"].replace("Z", "+00:00")).timestamp(),
             float(trade["timestampms"]) / 1000)
    if not all(math.isfinite(p) and p > 0 for p in prices):
        raise ValueError("Invalid BTC spot price")
    if not all(-15 <= now - stamp <= 180 for stamp in times):
        raise ValueError("BTC spot quote is stale or future-dated")
    spread = abs(prices[0] - prices[1]) / prices[0]
    if spread > .015:
        raise ValueError("Independent spot quotes disagree by more than 1.5%")
    return {
        "price_usd": prices[0], "trade_at": utc(times[0]), "source": COINBASE,
        "independent_price_usd": prices[1], "independent_trade_at": utc(times[1]),
        "independent_source": GEMINI, "difference_pct": spread * 100,
    }


def local_resources():
    desktop = Path.home() / "Desktop"
    result = []
    for name in ("BTC_AI_SYSTEM", "BTC_TRADING_DATA", "BTC_V1", "scalpmind-ai"):
        root = desktop / name
        if root.resolve() != root or not root.is_dir():
            continue
        result.append({"name": name, "location": str(root), "kind": "project",
                       "permission": "read-only", "git_repository": (root / ".git").is_dir()})
    provider = desktop / "scalpmind-ai/src/delta_provider.py"
    if provider.resolve() == provider and provider.is_file():
        result.append({"name": "ScalpMind Delta provider", "location": str(provider),
                       "kind": "source adapter found", "permission": "metadata only; credentials and code execution unused"})
    return result


def historical_evidence(include_series=False):
    desktop = Path.home() / "Desktop"
    schemas = (
        ("BTC_AI_SYSTEM", "timeframe", "timestamp", "(select timestamp, max(id) id from candles where timeframe='1m' group by timestamp) latest using (id)", "cast(candles.timestamp as integer)"),
        ("BTC_TRADING_DATA", "resolution", "datetime_utc", "", "candles.datetime_utc"),
    )
    results = []
    for folder, interval, timestamp, join, order in schemas:
        db = desktop / folder / "data/btc_market.db"
        if db.resolve() != db or not db.is_file():
            continue
        source = {"location": str(db), "permission": "SQLite read-only", "interval": "1m"}
        try:
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                if folder == "BTC_AI_SYSTEM":
                    query = f'SELECT candles.{timestamp}, candles.close FROM candles JOIN {join} ORDER BY {order} DESC LIMIT 120'
                else:
                    query = f"SELECT {timestamp},close FROM candles WHERE {interval}='1m' AND symbol='BTCUSD' ORDER BY {order} DESC LIMIT 120"
                rows = conn.execute(query).fetchall()
            values = [float(row[1]) for row in rows]
            if len(rows) < 2 or not all(math.isfinite(v) and v > 0 for v in values):
                raise ValueError("Not enough valid historical closes")
            source.update(state="verified", sample=len(rows), first=str(rows[-1][0]), last=str(rows[0][0]),
                          low_close=min(values), high_close=max(values),
                          average_close=sum(values)/len(values),
                          change_pct=(values[0]/values[-1]-1)*100)
            if include_series:
                source["series"] = [{"at": str(row[0]), "close": float(row[1])} for row in reversed(rows)]
        except (sqlite3.Error, OSError, ValueError, TypeError) as error:
            source.update(state="unavailable", error=type(error).__name__)
        results.append(source)
    return results
