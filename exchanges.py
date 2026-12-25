"""取引所アダプタ層（仮想売買専用・公開価格の取得のみ）。

15取引所分の統一インターフェースを提供する。ccxt互換を意識した形だが、
依存はPython標準ライブラリのみで、ccxt自体は使わない。

安全上の前提（このモジュールの守る範囲）:
- 実弾注文の送信コードは一切含まない。capabilities["market_order"] は
  「取引所側にその能力があるか」を表に持つだけの参考情報で、注文は
  仮想約定エンジン（bot.py側）が受ける。
- APIキー・秘密鍵は入力も保存もしない。価格取得はキー不要の公開APIへの
  GETのみで、外部への送信（POST等）は行わない。
- 公開APIに到達できない場合は合成フォールバック価格を返し、
  source="fallback" と note の「合成サンプル価格（架空）」で明示する。
  実価格と偽らない。
- 例外は握ってフォールバックする。呼び出し側を落とさない。

対象ペアは全取引所 BTC 建て（BTC/JPY・BTC/USD・BTC/USDT）で統一する。
"""

from __future__ import annotations

import copy
import json
import random
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

__all__ = ["EXCHANGES", "ExchangeAdapter", "fetch_all_tickers", "list_exchanges"]

_USER_AGENT = "crypto-autotrader-v2/1.0 (paper-trading; public price only)"
_DEFAULT_TIMEOUT = 3.0
_DEFAULT_BASE_PRICE_JPY = 10_000_000.0
# フォールバック合成価格で USD/USDT 建てへ換算する際の参考レート（架空の目安）。
_REFERENCE_JPY_PER_USD = 155.0
_CACHE_TTL_SECONDS = 60.0

_FALLBACK_NOTE = "合成サンプル価格（架空）"
_LIVE_NOTE = "公開APIから取得（キー不要）"


def _caps(market_order=True, ohlcv=True, orderbook=True, testnet=False):
    return {
        "market_order": bool(market_order),
        "ohlcv": bool(ohlcv),
        "orderbook": bool(orderbook),
        "testnet": bool(testnet),
    }


# public_endpoint はキー不要で叩ける公開tickerのURL（BTC建て）。
# capabilities は取引所側の能力の参考表であり、注文送信には使わない。
EXCHANGES: list[dict] = [
    {
        "id": "binance",
        "name": "Binance",
        "quote_currency": "USDT",
        "capabilities": _caps(testnet=True),
        # 本家 api.binance.com は地域制限（HTTP 451）を受ける環境があるため、
        # 公開データ専用ミラー data-api.binance.vision を使う。
        "public_endpoint": "https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT",
        "note": "BTC/USDT。公開データ専用ミラー経由（本家は地域制限あり）。",
    },
    {
        "id": "coinbase",
        "name": "Coinbase",
        "quote_currency": "USD",
        "capabilities": _caps(),
        "public_endpoint": "https://api.exchange.coinbase.com/products/BTC-USD/ticker",
        "note": "BTC/USD。",
    },
    {
        "id": "kraken",
        "name": "Kraken",
        "quote_currency": "USD",
        "capabilities": _caps(),
        "public_endpoint": "https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
        "note": "BTC/USD（ペア名はXBTUSD）。",
    },
    {
        "id": "bitstamp",
        "name": "Bitstamp",
        "quote_currency": "USD",
        "capabilities": _caps(),
        "public_endpoint": "https://www.bitstamp.net/api/v2/ticker/btcusd/",
        "note": "BTC/USD。",
    },
    {
        "id": "bitfinex",
        "name": "Bitfinex",
        "quote_currency": "USD",
        "capabilities": _caps(),
        "public_endpoint": "https://api-pub.bitfinex.com/v2/ticker/tBTCUSD",
        "note": "BTC/USD。応答は配列で最終価格は index 6。",
    },
    {
        "id": "kucoin",
        "name": "KuCoin",
        "quote_currency": "USDT",
        "capabilities": _caps(testnet=True),
        "public_endpoint": "https://api.kucoin.com/api/v1/market/orderbook/level1?symbol=BTC-USDT",
        "note": "BTC/USDT。level1の price を最終価格として使う。",
    },
    {
        "id": "bybit",
        "name": "Bybit",
        "quote_currency": "USDT",
        "capabilities": _caps(testnet=True),
        "public_endpoint": "https://api.bybit.com/v5/market/tickers?category=spot&symbol=BTCUSDT",
        "note": "BTC/USDT。環境により403で弾かれることがあり、その場合は合成価格に落ちる。",
    },
    {
        "id": "okx",
        "name": "OKX",
        "quote_currency": "USDT",
        "capabilities": _caps(testnet=True),
        "public_endpoint": "https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT",
        "note": "BTC/USDT。",
    },
    {
        "id": "gateio",
        "name": "Gate.io",
        "quote_currency": "USDT",
        "capabilities": _caps(testnet=True),
        "public_endpoint": "https://api.gateio.ws/api/v4/spot/tickers?currency_pair=BTC_USDT",
        "note": "BTC/USDT。",
    },
    {
        "id": "mexc",
        "name": "MEXC",
        "quote_currency": "USDT",
        "capabilities": _caps(),
        "public_endpoint": "https://api.mexc.com/api/v3/ticker/price?symbol=BTCUSDT",
        "note": "BTC/USDT。",
    },
    {
        "id": "htx",
        "name": "HTX",
        "quote_currency": "USDT",
        "capabilities": _caps(),
        "public_endpoint": "https://api.huobi.pro/market/detail/merged?symbol=btcusdt",
        "note": "BTC/USDT（旧Huobi）。tick.close を最終価格として使う。",
    },
    {
        "id": "bitflyer",
        "name": "bitFlyer",
        "quote_currency": "JPY",
        "capabilities": _caps(ohlcv=False),
        "public_endpoint": "https://api.bitflyer.com/v1/ticker?product_code=BTC_JPY",
        "note": "BTC/JPY。ltp が最終価格。公式OHLCVはないためローソク足は合成。",
    },
    {
        "id": "coincheck",
        "name": "Coincheck",
        "quote_currency": "JPY",
        "capabilities": _caps(ohlcv=False),
        "public_endpoint": "https://coincheck.com/api/ticker",
        "note": "BTC/JPY。公式OHLCVはないためローソク足は合成。",
    },
    {
        "id": "zaif",
        "name": "Zaif",
        "quote_currency": "JPY",
        "capabilities": _caps(ohlcv=False),
        "public_endpoint": "https://api.zaif.jp/api/1/ticker/btc_jpy",
        "note": "BTC/JPY。ローソク足は合成。",
    },
    {
        "id": "bitbank",
        "name": "bitbank",
        "quote_currency": "JPY",
        "capabilities": _caps(),
        "public_endpoint": "https://public.bitbank.cc/btc_jpy/ticker",
        "note": "BTC/JPY。data.last が最終価格。",
    },
]

_BY_ID = {entry["id"]: entry for entry in EXCHANGES}
_INDEX = {entry["id"]: i for i, entry in enumerate(EXCHANGES)}


def list_exchanges() -> list[dict]:
    """EXCHANGES のコピーを返す（呼び出し側の変更が元表に波及しない）。"""
    return copy.deepcopy(EXCHANGES)


# ---------------------------------------------------------------------------
# 公開API取得の共通部（GETのみ・キーなし）
# ---------------------------------------------------------------------------

def _get_json(url: str, timeout: float):
    """公開エンドポイントへGETしてJSONを返す。失敗時は例外を投げる。"""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    return json.loads(body.decode("utf-8"))


def _as_positive_float(value) -> float:
    price = float(value)
    if price <= 0:
        raise ValueError("price must be positive")
    return price


# ticker応答から最終価格を取り出す関数。キーは取引所id。
_TICKER_PARSERS = {
    "binance": lambda d: _as_positive_float(d["price"]),
    "coinbase": lambda d: _as_positive_float(d["price"]),
    "kraken": lambda d: _as_positive_float(
        next(iter(d["result"].values()))["c"][0]
    ),
    "bitstamp": lambda d: _as_positive_float(d["last"]),
    "bitfinex": lambda d: _as_positive_float(d[6]),
    "kucoin": lambda d: _as_positive_float(d["data"]["price"]),
    "bybit": lambda d: _as_positive_float(d["result"]["list"][0]["lastPrice"]),
    "okx": lambda d: _as_positive_float(d["data"][0]["last"]),
    "gateio": lambda d: _as_positive_float(d[0]["last"]),
    "mexc": lambda d: _as_positive_float(d["price"]),
    "htx": lambda d: _as_positive_float(d["tick"]["close"]),
    "bitflyer": lambda d: _as_positive_float(d["ltp"]),
    "coincheck": lambda d: _as_positive_float(d["last"]),
    "zaif": lambda d: _as_positive_float(d["last"]),
    "bitbank": lambda d: _as_positive_float(d["data"]["last"]),
}


def _deterministic_offset(exchange_id: str) -> float:
    """取引所ごとに固定の小さなオフセット（-0.5%〜+0.5%）。

    合成価格が全取引所で同額にならないよう、表の並び順から決定的に作る。
    """
    return (((_INDEX[exchange_id] * 37) % 11) - 5) / 1000.0


def _fallback_price(exchange_id: str, base_price_jpy: float | None) -> float:
    base = _DEFAULT_BASE_PRICE_JPY if base_price_jpy is None else float(base_price_jpy)
    if base <= 0:
        base = _DEFAULT_BASE_PRICE_JPY
    quote = _BY_ID[exchange_id]["quote_currency"]
    price = base if quote == "JPY" else base / _REFERENCE_JPY_PER_USD
    price *= 1.0 + _deterministic_offset(exchange_id)
    return round(price, 0) if quote == "JPY" else round(price, 2)


def _seed_for(exchange_id: str) -> int:
    # hash() はプロセスごとに変わるため使わず、idのバイト列から決定的に作る。
    return sum((i + 1) * b for i, b in enumerate(exchange_id.encode("utf-8")))


# ---------------------------------------------------------------------------
# OHLCV / 板の公開エンドポイント（簡単に取れる取引所だけ実取得、他は合成）
# ---------------------------------------------------------------------------

def _ohlcv_live(exchange_id: str, limit: int, timeout: float) -> list[dict] | None:
    """公開APIでローソク足が取れる取引所だけ実取得する。無理なら None。"""
    try:
        if exchange_id == "binance":
            url = (
                "https://data-api.binance.vision/api/v3/klines"
                f"?symbol=BTCUSDT&interval=1h&limit={limit}"
            )
            rows = _get_json(url, timeout)
            return [
                {
                    "ts": int(r[0]) // 1000,
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]),
                    "source": "live",
                }
                for r in rows
            ]
        if exchange_id == "coinbase":
            # 応答は [time, low, high, open, close, volume] の降順。
            url = "https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600"
            rows = _get_json(url, timeout)
            bars = [
                {
                    "ts": int(r[0]),
                    "open": float(r[3]),
                    "high": float(r[2]),
                    "low": float(r[1]),
                    "close": float(r[4]),
                    "volume": float(r[5]),
                    "source": "live",
                }
                for r in rows[:limit]
            ]
            bars.reverse()
            return bars
        if exchange_id == "kraken":
            url = "https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=60"
            data = _get_json(url, timeout)
            rows = next(iter(data["result"].values()))
            return [
                {
                    "ts": int(r[0]),
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[6]),
                    "source": "live",
                }
                for r in rows[-limit:]
            ]
        if exchange_id == "okx":
            url = (
                "https://www.okx.com/api/v5/market/candles"
                f"?instId=BTC-USDT&bar=1H&limit={limit}"
            )
            rows = _get_json(url, timeout)["data"]
            bars = [
                {
                    "ts": int(r[0]) // 1000,
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]),
                    "source": "live",
                }
                for r in rows
            ]
            bars.reverse()  # OKXは新しい順で返す
            return bars
    except Exception:
        return None
    return None


def _pairs(rows, limit: int = 20) -> list[list[float]]:
    """[[price, qty], ...] 形式へ正規化する（価格・数量が正のものだけ）。"""
    out = []
    for row in rows[:limit]:
        try:
            price, qty = float(row[0]), float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if price > 0 and qty > 0:
            out.append([price, qty])
    return out


def _orderbook_live(exchange_id: str, timeout: float) -> tuple[list, list] | None:
    """公開APIで板が取れる取引所だけ実取得する。無理なら None。

    戻り値は (bids, asks)。各要素は [price, qty]。
    """
    try:
        if exchange_id == "binance":
            data = _get_json(
                "https://data-api.binance.vision/api/v3/depth?symbol=BTCUSDT&limit=20",
                timeout,
            )
            return _pairs(data["bids"]), _pairs(data["asks"])
        if exchange_id == "coinbase":
            data = _get_json(
                "https://api.exchange.coinbase.com/products/BTC-USD/book?level=2",
                timeout,
            )
            return _pairs(data["bids"]), _pairs(data["asks"])
        if exchange_id == "kraken":
            data = _get_json(
                "https://api.kraken.com/0/public/Depth?pair=XBTUSD&count=20",
                timeout,
            )
            book = next(iter(data["result"].values()))
            return _pairs(book["bids"]), _pairs(book["asks"])
        if exchange_id == "okx":
            data = _get_json(
                "https://www.okx.com/api/v5/market/books?instId=BTC-USDT&sz=20",
                timeout,
            )
            book = data["data"][0]
            return _pairs(book["bids"]), _pairs(book["asks"])
        if exchange_id == "bitflyer":
            data = _get_json(
                "https://api.bitflyer.com/v1/board?product_code=BTC_JPY", timeout
            )
            bids = _pairs([(b["price"], b["size"]) for b in data["bids"]])
            asks = _pairs([(a["price"], a["size"]) for a in data["asks"]])
            return bids, asks
        if exchange_id == "coincheck":
            data = _get_json("https://coincheck.com/api/order_books", timeout)
            return _pairs(data["bids"]), _pairs(data["asks"])
        if exchange_id == "zaif":
            data = _get_json("https://api.zaif.jp/api/1/depth/btc_jpy", timeout)
            return _pairs(data["bids"]), _pairs(data["asks"])
        if exchange_id == "bitbank":
            data = _get_json("https://public.bitbank.cc/btc_jpy/depth", timeout)
            book = data["data"]
            return _pairs(book["bids"]), _pairs(book["asks"])
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# アダプタ本体
# ---------------------------------------------------------------------------

class ExchangeAdapter:
    """1取引所分のアダプタ。価格取得のみで、注文・残高照会の実通信はしない。"""

    def __init__(self, exchange_id: str, timeout: float = _DEFAULT_TIMEOUT):
        if exchange_id not in _BY_ID:
            raise ValueError(f"unknown exchange_id: {exchange_id!r}")
        self.exchange_id = exchange_id
        self.meta = _BY_ID[exchange_id]
        self.timeout = float(timeout)

    # -- ticker ------------------------------------------------------------
    def fetch_ticker(
        self, base_price_jpy: float | None = None, timeout: float | None = None
    ) -> dict:
        """現在価格を返す。公開API失敗時は合成価格（source="fallback"）。"""
        endpoint = self.meta["public_endpoint"]
        parser = _TICKER_PARSERS.get(self.exchange_id)
        if endpoint and parser is not None:
            try:
                data = _get_json(endpoint, self.timeout if timeout is None else timeout)
                price = parser(data)
                return {
                    "exchange_id": self.exchange_id,
                    "name": self.meta["name"],
                    "price": price,
                    "currency": self.meta["quote_currency"],
                    "source": "live",
                    "note": _LIVE_NOTE,
                    "ts": int(time.time()),
                }
            except Exception:
                pass  # 落とさず合成価格へ
        return {
            "exchange_id": self.exchange_id,
            "name": self.meta["name"],
            "price": _fallback_price(self.exchange_id, base_price_jpy),
            "currency": self.meta["quote_currency"],
            "source": "fallback",
            "note": _FALLBACK_NOTE,
            "ts": int(time.time()),
        }

    # -- OHLCV -------------------------------------------------------------
    def fetch_ohlcv(
        self,
        limit: int = 50,
        base_price_jpy: float | None = None,
        timeout: float | None = None,
    ) -> list[dict]:
        """1時間足を古い順に返す。実取得できない取引所・失敗時は合成生成。

        合成の場合は各バーの source="fallback"（架空の値動き）。
        アンカー価格は現在価格（実価格が取れればそれ、無理なら合成価格）。
        """
        limit = max(1, min(int(limit), 500))
        live = _ohlcv_live(
            self.exchange_id, limit, self.timeout if timeout is None else timeout
        )
        if live:
            return live[-limit:]

        anchor = self.fetch_ticker(base_price_jpy=base_price_jpy, timeout=timeout)["price"]
        rng = random.Random(_seed_for(self.exchange_id))
        now_hour = int(time.time()) // 3600 * 3600
        # 終端が現在価格付近に来るよう、ランダムウォークを作ってから寄せる。
        closes = []
        price = anchor
        for _ in range(limit):
            closes.append(price)
            price /= 1.0 + rng.uniform(-0.004, 0.004)
        closes.reverse()

        bars = []
        prev_close = closes[0] / (1.0 + rng.uniform(-0.002, 0.002))
        for i, close in enumerate(closes):
            open_ = prev_close
            high = max(open_, close) * (1.0 + rng.uniform(0.0, 0.0015))
            low = min(open_, close) * (1.0 - rng.uniform(0.0, 0.0015))
            bars.append(
                {
                    "ts": now_hour - (limit - 1 - i) * 3600,
                    "open": round(open_, 2),
                    "high": round(high, 2),
                    "low": round(low, 2),
                    "close": round(close, 2),
                    "volume": round(rng.uniform(1.0, 100.0), 4),
                    "source": "fallback",
                }
            )
            prev_close = close
        return bars

    # -- 板 ----------------------------------------------------------------
    def fetch_orderbook(
        self,
        base_price_jpy: float | None = None,
        timeout: float | None = None,
        depth: int = 20,
    ) -> dict:
        """板を返す。実取得できない取引所・失敗時は現在価格の上下に合成。

        合成の場合は source="fallback"（架空の指値）。
        """
        depth = max(1, min(int(depth), 100))
        live = _orderbook_live(
            self.exchange_id, self.timeout if timeout is None else timeout
        )
        if live is not None:
            bids, asks = live
            if bids and asks:
                return {
                    "exchange_id": self.exchange_id,
                    "bids": bids[:depth],
                    "asks": asks[:depth],
                    "source": "live",
                }

        anchor = self.fetch_ticker(base_price_jpy=base_price_jpy, timeout=timeout)["price"]
        rng = random.Random(_seed_for(self.exchange_id) + 1)
        step = anchor * 0.0002  # 1段あたり約0.02%
        bids = []
        asks = []
        for i in range(1, depth + 1):
            qty_bid = round(rng.uniform(0.01, 1.5), 4)
            qty_ask = round(rng.uniform(0.01, 1.5), 4)
            bids.append([round(anchor - step * i, 2), qty_bid])
            asks.append([round(anchor + step * i, 2), qty_ask])
        return {
            "exchange_id": self.exchange_id,
            "bids": bids,
            "asks": asks,
            "source": "fallback",
        }

    # -- 残高照合（仮想） ----------------------------------------------------
    def fetch_balance_reconciliation(self, virtual_cash, virtual_qty) -> dict:
        """仮想残高の形だけを返す。実口座への照会はしない（キー不要）。

        呼び出し側が持つ仮想売買の現金・数量をそのまま整形して返す。
        """
        return {
            "exchange_id": self.exchange_id,
            "cash": float(virtual_cash),
            "qty": float(virtual_qty),
            "source": "virtual",
            "note": "仮想残高（実口座への照会なし・APIキー不使用）",
        }


# ---------------------------------------------------------------------------
# 全取引所まとめて取得（並行＋TTLキャッシュ）
# ---------------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict = {"key": None, "expires_at": 0.0, "value": None}


def fetch_all_tickers(
    base_price_jpy: float | None = None, timeout: float = _DEFAULT_TIMEOUT
) -> list[dict]:
    """15取引所のtickerを並行取得する（EXCHANGESの並び順で返す）。

    外部APIを乱打しないよう、全体でTTL 60秒のキャッシュを持つ。
    base_price_jpy が変われば合成価格も変わるため、キャッシュキーに含める。
    """
    key = None if base_price_jpy is None else float(base_price_jpy)
    now = time.monotonic()
    with _cache_lock:
        if (
            _cache["value"] is not None
            and _cache["key"] == key
            and now < _cache["expires_at"]
        ):
            return copy.deepcopy(_cache["value"])

    def _one(entry: dict) -> dict:
        return ExchangeAdapter(entry["id"], timeout=timeout).fetch_ticker(
            base_price_jpy=base_price_jpy
        )

    with ThreadPoolExecutor(max_workers=len(EXCHANGES)) as pool:
        results = list(pool.map(_one, EXCHANGES))

    with _cache_lock:
        _cache["key"] = key
        _cache["expires_at"] = time.monotonic() + _CACHE_TTL_SECONDS
        _cache["value"] = copy.deepcopy(results)
    return results


if __name__ == "__main__":
    for ticker in fetch_all_tickers():
        print(
            f"{ticker['exchange_id']:>10}  {ticker['price']:>14,.2f} "
            f"{ticker['currency']:<4}  {ticker['source']:<8}  {ticker['note']}"
        )
