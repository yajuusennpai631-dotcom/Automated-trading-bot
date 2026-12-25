#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自動売買BOT v2（仮想売買専用）

- 実弾注文は一切出ません。取引所への注文API・APIキー・秘密鍵は扱いません。
- 価格取得はキー不要の公開APIのみ。失敗時は合成サンプル価格で動きます。
- Python標準ライブラリのみで動作します（pip install 不要）。

使い方:
  python bot.py serve            # ローカルWebダッシュボード起動
  python bot.py backtest         # 合成データでバックテスト
  python bot.py tick --offline   # 仮想売買チェックを1回実行（オフライン）
"""
import argparse
import csv
import io
import json
import math
import os
import random
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
STATE_PATH = os.environ.get(
    "AUTOTRADER_STATE_PATH",
    os.path.join(BASE_DIR, "output", "paper_state.json"))
JST = timezone(timedelta(hours=9))

DEFAULT_CONFIG = {
    "initial_cash_jpy": 1000000,
    "order_amount_jpy": 100000,
    "fee_rate": 0.001,
    "slippage_rate": 0.0005,
    "strategy": "trend",
    "trend": {"ma_fast": 5, "ma_slow": 20, "rsi_period": 14,
              "rsi_buy_below": 35, "rsi_sell_above": 65,
              "macd_fast": 12, "macd_slow": 26, "macd_signal": 9},
    "grid": {"lower_ratio": 0.90, "upper_ratio": 1.10, "levels": 10},
    "dca": {"interval_bars": 10, "amount_jpy": 20000},
    "ai": {"buy_score": 25, "sell_score": -25},
    "arbitrage": {"min_spread_pct": 0.35, "cooldown_bars": 5},
    "scalping": {"ma_fast": 3, "ma_slow": 8, "take_profit_pct": 0.3,
                 "stop_loss_pct": 0.2},
    "market_making": {"spread_pct": 0.4},
    # LLM接続の差し込み口（既定OFF・未接続。APIキーは保存も送信もしない）
    "llm": {"enabled": False, "endpoint": "", "model": ""},
    "safety": {
        "daily_loss_limit_pct": 2.0,
        "weekly_loss_limit_pct": 5.0,
        "max_drawdown_pct": 15.0,
        "max_consecutive_losses": 3,
        "max_orders_per_day": 20,
        "confirmation_count": 2,
        "price_jump_pct": 5.0,
    },
    "price_source": {
        "url": "https://api.bitflyer.com/v1/ticker?product_code=BTC_JPY",
        "label": "bitFlyer公開API（BTC/JPY、キー不要）",
    },
    "tick_interval_seconds": 15,
    "port": 8765,
}

STRATEGY_LABELS = {
    "trend": "ルールベース（MA+RSI+MACD多数決）",
    "grid": "グリッド",
    "dca": "DCA（積立）",
    "ai": "AI判定（内蔵エンジン）",
    "arbitrage": "裁定取引（仮想・両建て）",
    "scalping": "スキャルピング（仮想指値）",
    "market_making": "マーケットメイキング（仮想指値）",
}


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            user = json.load(f)
        for key, val in user.items():
            if isinstance(val, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(val)
            else:
                cfg[key] = val
    return cfg


# ---------------------------------------------------------------- 指標
def sma(values, period):
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def ema_series(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(values, period=14):
    if len(values) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(values)):
        diff = values[i] - values[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def macd_histogram(values, fast=12, slow=26, signal=9):
    if len(values) < slow + signal:
        return None
    ef = ema_series(values, fast)
    es = ema_series(values, slow)
    macd_line = [a - b for a, b in zip(ef, es)]
    sig = ema_series(macd_line, signal)
    return macd_line[-1] - sig[-1]


# ---------------------------------------------------------------- 戦略
class TrendStrategy:
    """MA・RSI・MACD の3指標で多数決（2つ一致で売買シグナル）。"""
    name = "trend"
    needs_confirmation = True

    def __init__(self, cfg):
        self.cfg = cfg["trend"]

    def signal(self, prices, state):
        c = self.cfg
        fast = sma(prices, c["ma_fast"])
        slow = sma(prices, c["ma_slow"])
        r = rsi(prices, c["rsi_period"])
        hist = macd_histogram(prices, c["macd_fast"], c["macd_slow"], c["macd_signal"])
        if fast is None or slow is None or r is None or hist is None:
            return "hold", "指標の計算に必要な価格履歴がまだ足りません"
        votes = []
        votes.append(("MA", "buy" if fast > slow else "sell" if fast < slow else "hold"))
        votes.append(("RSI", "buy" if r < c["rsi_buy_below"]
                      else "sell" if r > c["rsi_sell_above"] else "hold"))
        votes.append(("MACD", "buy" if hist > 0 else "sell" if hist < 0 else "hold"))
        buys = sum(1 for _, v in votes if v == "buy")
        sells = sum(1 for _, v in votes if v == "sell")
        detail = "、".join(f"{n}={v}" for n, v in votes) + f"（RSI={r:.1f}）"
        if buys >= 2 and buys > sells:
            return "buy", f"多数決で買い {buys}/3: {detail}"
        if sells >= 2 and sells > buys:
            return "sell", f"多数決で売り {sells}/3: {detail}"
        return "hold", f"多数決が成立せず様子見: {detail}"


class GridStrategy:
    """価格帯を分割し、一段下がったら買い、一段上がったら売る。"""
    name = "grid"
    needs_confirmation = False

    def __init__(self, cfg):
        self.cfg = cfg["grid"]

    def _level(self, price, anchor):
        lower = anchor * self.cfg["lower_ratio"]
        upper = anchor * self.cfg["upper_ratio"]
        step = (upper - lower) / self.cfg["levels"]
        idx = int((price - lower) // step)
        return max(0, min(self.cfg["levels"] - 1, idx))

    def signal(self, prices, state):
        price = prices[-1]
        if "grid_anchor" not in state:
            state["grid_anchor"] = price
            state["grid_level"] = self._level(price, price)
            return "hold", f"グリッド基準価格を設定: {price:,.0f}円"
        anchor = state["grid_anchor"]
        if price > anchor * self.cfg["upper_ratio"] or \
                price < anchor * self.cfg["lower_ratio"]:
            state["grid_anchor"] = price
            state["grid_level"] = self._level(price, price)
            return "hold", f"価格がグリッド範囲を外れたため基準を置き直し: {price:,.0f}円"
        level = self._level(price, anchor)
        prev = state["grid_level"]
        state["grid_level"] = level
        if level < prev:
            return "buy", f"グリッド一段下へ移動（{prev}→{level}）のため買い"
        if level > prev:
            return "sell", f"グリッド一段上へ移動（{prev}→{level}）のため売り"
        return "hold", f"グリッド同じ段（{level}）のため様子見"


class DcaStrategy:
    """一定間隔ごとに同額を買い続ける積立。"""
    name = "dca"
    needs_confirmation = False

    def __init__(self, cfg):
        self.cfg = cfg["dca"]

    def signal(self, prices, state):
        count = state.get("dca_count", 0)
        state["dca_count"] = count + 1
        interval = max(1, int(self.cfg["interval_bars"]))
        if count % interval == 0:
            state["exec_amount"] = float(self.cfg.get("amount_jpy", 20000))
            return "buy", f"DCA積立タイミング（{interval}回に1回、{state['exec_amount']:,.0f}円）"
        return "hold", f"DCA次回まであと{interval - (count % interval)}回"


def llm_judge(cfg, features):
    """LLM接続の差し込み口。既定OFF・未接続のため常にNoneを返す。

    将来つなぐ場合も、APIキーをこのアプリに保存・送信する設計にはしない
    （キーは接続先側の安全な仕組みで扱う前提）。現在は内蔵判定エンジンが
    キーなしで判定する。
    """
    llm = cfg.get("llm", {})
    if not llm.get("enabled") or not llm.get("endpoint"):
        return None
    return None  # 未接続: 実装する場合はここに差し込む（既定では何もしない）


class AiStrategy:
    """内蔵の判定エンジン（キー不要）。

    トレンド・モメンタム・RSI・MACD・ボラティリティを材料に
    -100〜+100 のスコアを付け、理由付きで判定する。
    LLM接続は llm_judge() の差し込み口のみで既定OFF。
    """
    name = "ai"
    needs_confirmation = True

    def __init__(self, cfg):
        self.cfg = cfg
        self.ai_cfg = cfg["ai"]

    def score(self, prices):
        if len(prices) < 35:
            return None, "判定に必要な価格履歴がまだ足りません"
        fast = sma(prices, 5)
        slow = sma(prices, 20)
        r = rsi(prices, 14)
        hist = macd_histogram(prices)
        returns = [(prices[i] / prices[i - 1] - 1) for i in range(len(prices) - 14, len(prices))]
        vol = (sum((x - sum(returns) / len(returns)) ** 2 for x in returns) / len(returns)) ** 0.5
        momentum = prices[-1] / prices[-8] - 1
        parts = []
        trend_pts = max(-30.0, min(30.0, (fast / slow - 1) * 3000))
        parts.append(("トレンド", trend_pts))
        mom_pts = max(-25.0, min(25.0, momentum * 800))
        parts.append(("モメンタム", mom_pts))
        rsi_pts = max(-20.0, min(20.0, (50 - r) * 0.8)) if r is not None else 0.0
        parts.append(("RSI逆張り", rsi_pts))
        macd_pts = 15.0 if (hist or 0) > 0 else -15.0 if (hist or 0) < 0 else 0.0
        parts.append(("MACD", macd_pts))
        # ボラティリティが高いときは判定を弱める（リスク調整）
        damp = 1.0 if vol < 0.02 else max(0.4, 0.02 / vol)
        score = sum(p for _, p in parts) * damp
        detail = "、".join(f"{n}{p:+.0f}" for n, p in parts)
        detail += f"、変動率{vol*100:.2f}%で調整x{damp:.2f}、総合{score:+.0f}点"
        return score, detail

    def signal(self, prices, state):
        score, detail = self.score(prices)
        if score is None:
            return "hold", detail
        llm = llm_judge(self.cfg, {"score": score})
        suffix = "（LLM未接続・内蔵判定）" if llm is None else "（LLM判定併用）"
        if score >= self.ai_cfg["buy_score"]:
            return "buy", f"AI判定スコア{score:+.0f}点で買い: {detail}{suffix}"
        if score <= self.ai_cfg["sell_score"]:
            return "sell", f"AI判定スコア{score:+.0f}点で売り: {detail}{suffix}"
        return "hold", f"AI判定スコア{score:+.0f}点で様子見: {detail}{suffix}"


# 裁定用の合成取引所オフセット（実価格が取れない環境でも動く架空データ）
_ARB_EXCHANGES = [
    ("bitFlyer", 0.000), ("Coincheck", 0.0012), ("bitbank", -0.0010),
    ("Zaif", 0.0020), ("Kraken換算", -0.0018), ("Coinbase換算", 0.0006),
]


class ArbitrageStrategy:
    """複数取引所の価格差を検出し、仮想で両建て（安く買って高く売る）する。

    バックテスト・オフライン時は合成の取引所価格（架空）を使う。
    ダッシュボードの取引所一覧では実価格（取れたもの）と合成を明示する。
    """
    name = "arbitrage"
    needs_confirmation = False

    def __init__(self, cfg):
        self.cfg = cfg["arbitrage"]

    def exchange_prices(self, base_price, bar_index):
        out = []
        for i, (name, offset) in enumerate(_ARB_EXCHANGES):
            wave = math.sin(bar_index / 7.0 + i * 1.7) * 0.0022
            out.append((name, base_price * (1 + offset + wave)))
        return out

    def signal(self, prices, state):
        bar = state.get("arb_bar", 0)
        state["arb_bar"] = bar + 1
        cooldown = state.get("arb_cooldown", 0)
        if cooldown > 0:
            state["arb_cooldown"] = cooldown - 1
            return "hold", f"裁定クールダウン中（あと{cooldown}回）"
        quotes = self.exchange_prices(prices[-1], bar)
        buy_name, buy_price = min(quotes, key=lambda x: x[1])
        sell_name, sell_price = max(quotes, key=lambda x: x[1])
        spread_pct = (sell_price / buy_price - 1) * 100
        if spread_pct >= self.cfg["min_spread_pct"]:
            state["arb_cooldown"] = int(self.cfg["cooldown_bars"])
            state["arb_buy"] = {"exchange": buy_name, "price": buy_price}
            state["arb_sell"] = {"exchange": sell_name, "price": sell_price}
            return ("arbitrage",
                    f"価格差{spread_pct:.2f}%: {buy_name}で買い→{sell_name}で売り（仮想両建て）")
        return "hold", f"価格差{spread_pct:.2f}%が基準{self.cfg['min_spread_pct']}%未満のため様子見"


def synthetic_orderbook(price, levels=5, spread_pct=0.1):
    """合成の板情報（架空）。買い板・売り板を段階的に並べる。"""
    half = price * spread_pct / 200.0
    bids = [[round(price - half - i * price * 0.0005, 2), round(0.05 + i * 0.03, 4)]
            for i in range(levels)]
    asks = [[round(price + half + i * price * 0.0005, 2), round(0.05 + i * 0.03, 4)]
            for i in range(levels)]
    return {"bids": bids, "asks": asks, "source": "fallback"}


class ScalpingStrategy:
    """短期MAの勢いで入り、利確/損切り幅で素早く出る仮想スキャルピング。

    板の最良気配（合成板）を見て、スプレッドが広すぎるときは入らない。
    """
    name = "scalping"
    needs_confirmation = False

    def __init__(self, cfg):
        self.cfg = cfg["scalping"]

    def signal(self, prices, state):
        price = prices[-1]
        entry = state.get("scalp_entry")
        if entry:
            change_pct = (price / entry - 1) * 100
            if change_pct >= self.cfg["take_profit_pct"]:
                state["scalp_entry"] = None
                state["exec_price"] = price
                return "sell", f"スキャル利確 {change_pct:+.2f}%（目標{self.cfg['take_profit_pct']}%）"
            if change_pct <= -self.cfg["stop_loss_pct"]:
                state["scalp_entry"] = None
                state["exec_price"] = price
                return "sell", f"スキャル損切り {change_pct:+.2f}%（上限-{self.cfg['stop_loss_pct']}%）"
            return "hold", f"スキャル保有中 {change_pct:+.2f}%（利確/損切り待ち）"
        fast = sma(prices, self.cfg["ma_fast"])
        slow = sma(prices, self.cfg["ma_slow"])
        if fast is None or slow is None or len(prices) < 3:
            return "hold", "スキャル判定に必要な価格履歴がまだ足りません"
        book = synthetic_orderbook(price)
        spread_pct = (book["asks"][0][0] - book["bids"][0][0]) / price * 100
        momentum = prices[-1] / prices[-3] - 1
        if fast > slow and momentum > 0.0005 and spread_pct <= 0.2:
            state["scalp_entry"] = price
            state["exec_price"] = book["asks"][0][0]  # 仮想指値（売り板最良）で約定想定
            return "buy", (f"スキャル買い: 短期MA上向き、勢い{momentum*100:+.2f}%、"
                           f"板スプレッド{spread_pct:.2f}%")
        return "hold", f"スキャル様子見: 勢い{momentum*100:+.2f}%、板スプレッド{spread_pct:.2f}%"


class MarketMakingStrategy:
    """現在価格の上下に仮想指値を置き、価格が触れたら約定する想定で回す。"""
    name = "market_making"
    needs_confirmation = False

    def __init__(self, cfg):
        self.cfg = cfg["market_making"]

    def signal(self, prices, state):
        price = prices[-1]
        half = self.cfg["spread_pct"] / 200.0
        phase = state.get("mm_phase", "quote_buy")
        if phase == "quote_buy":
            limit = price * (1 - half)
            state["mm_limit"] = limit
            state["mm_phase"] = "wait_buy"
            return "hold", f"マーケットメイキング買い指値を提示: {limit:,.0f}円"
        if phase == "wait_buy":
            if price <= state["mm_limit"]:
                state["exec_price"] = state["mm_limit"]
                state["mm_entry"] = state["mm_limit"]
                state["mm_phase"] = "quote_sell"
                return "buy", f"買い指値{state['mm_limit']:,.0f}円に価格が触れて仮想約定"
            if price > state["mm_limit"] * 1.02:
                state["mm_limit"] = price * (1 - half)
                return "hold", f"価格が離れたため買い指値を置き直し: {state['mm_limit']:,.0f}円"
            return "hold", f"買い指値{state['mm_limit']:,.0f}円で待機中"
        if phase == "quote_sell":
            # 売り指値は買値＋スプレッドで固定する（追いかけない）
            entry = state.get("mm_entry", price)
            limit = entry * (1 + self.cfg["spread_pct"] / 100.0)
            state["mm_limit"] = limit
            state["mm_phase"] = "wait_sell"
            return "hold", f"マーケットメイキング売り指値を提示: {limit:,.0f}円（買値+{self.cfg['spread_pct']}%）"
        # wait_sell
        if price >= state["mm_limit"]:
            state["exec_price"] = state["mm_limit"]
            state["mm_phase"] = "quote_buy"
            return "sell", f"売り指値{state['mm_limit']:,.0f}円に価格が触れて仮想約定"
        entry = state.get("mm_entry", price)
        if price <= entry * 0.95:
            state["exec_price"] = price
            state["mm_phase"] = "quote_buy"
            return "sell", "在庫リスク回避のため買値-5%で仮想売り（損切り）"
        return "hold", f"売り指値{state['mm_limit']:,.0f}円で待機中"


def make_strategy(name, cfg):
    table = {"trend": TrendStrategy, "grid": GridStrategy, "dca": DcaStrategy,
             "ai": AiStrategy, "arbitrage": ArbitrageStrategy,
             "scalping": ScalpingStrategy,
             "market_making": MarketMakingStrategy}
    if name not in table:
        raise ValueError(f"未知の戦略です: {name}")
    return table[name](cfg)


# ---------------------------------------------------------------- 合成データ
def synthetic_daily_prices(days=365, seed=42, base=10_000_000.0):
    """決定的な合成の日次価格（架空データ）。バックテスト・オフライン用。"""
    rng = random.Random(seed)
    start = datetime(2025, 1, 1, tzinfo=JST)
    price = base
    out = []
    for i in range(days):
        drift = math.sin(i / 28.0) * 0.0025 + math.sin(i / 9.0) * 0.001
        shock = rng.gauss(0, 0.009)
        price = max(price * (1 + drift + shock), base * 0.05)
        ts = int((start + timedelta(days=i)).timestamp())
        out.append((ts, round(price, 2)))
    return out


def synthetic_seed_history(points=60, base=10_000_000.0):
    """ダッシュボード初期表示用の合成の価格履歴（架空データ）。"""
    rng = random.Random(7)
    now = int(time.time())
    price = base
    out = []
    for i in range(points):
        price = max(price * (1 + math.sin(i / 6.0) * 0.004 + rng.gauss(0, 0.003)), 1.0)
        out.append({"ts": now - (points - i) * 3600, "price": round(price, 2)})
    return out


# ---------------------------------------------------------------- エンジン
class PaperEngine:
    """仮想売買エンジン。安全装置・二重売買防止・照合をここで一元管理する。"""

    def __init__(self, cfg, strategy_name=None):
        self.cfg = cfg
        self.initial_cash = float(cfg["initial_cash_jpy"])
        self.cash = self.initial_cash
        self.qty = 0.0
        self.avg_cost = 0.0
        self.realized_pnl = 0.0
        self.total_fees = 0.0
        self.trades = []
        self.equity_history = []
        self.safety_events = []
        self.strategy_name = strategy_name or cfg.get("strategy", "trend")
        self.strategy = make_strategy(self.strategy_name, cfg)
        self.strategy_state = {}
        self.price_history = []          # [{"ts":..., "price":...}]
        self.last_price = None
        self.last_decision = "まだ判断していません"
        self.peak_equity = self.initial_cash
        self.consecutive_losses = 0
        self.halted = False
        self.halt_reason = ""
        self.halt_until_bar = None   # 一時停止の解除予定（bar番号）。Noneは手動解除のみ
        self.bar_count = 0
        self.emergency_stopped = False
        self.pending_signal = None
        self.pending_count = 0
        self.processed_timestamps = []
        self.current_day = None
        self.day_start_equity = self.initial_cash
        self.orders_today = 0
        self.current_week = None
        self.week_start_equity = self.initial_cash
        self.mode = "sample"             # sample（合成） / live（公開API）
        self.mode_note = "合成サンプル価格（架空データ）"

    # ---- 基本計算
    def equity(self, price=None):
        p = self.last_price if price is None else price
        if p is None:
            return self.cash
        return self.cash + self.qty * p

    def set_strategy(self, name):
        self.strategy_name = name
        self.strategy = make_strategy(name, self.cfg)
        self.strategy_state = {}
        self.pending_signal = None
        self.pending_count = 0
        self.last_decision = f"戦略を「{STRATEGY_LABELS[name]}」に切り替えました"

    def emergency_stop(self):
        self.emergency_stopped = True
        self.halted = True
        self.halt_reason = "緊急停止スイッチが押されました"
        self._log_safety(self.halt_reason)

    def reset_halt(self):
        self.emergency_stopped = False
        self.halted = False
        self.halt_reason = ""
        self.halt_until_bar = None
        self.consecutive_losses = 0
        self.pending_signal = None
        self.pending_count = 0
        self.last_decision = "停止状態を解除しました（手動リセット）"

    def _log_safety(self, reason):
        # 数字だけ違う同じ理由は連続記録しない
        def key(text):
            return "".join(ch for ch in text if not (ch.isdigit() or ch in ".%+-"))
        if not self.safety_events or key(self.safety_events[-1]["reason"]) != key(reason):
            self.safety_events.append(
                {"ts": int(time.time()), "reason": reason})
            if len(self.safety_events) > 200:
                self.safety_events = self.safety_events[-200:]

    # ---- 期間（日・週）の切り替え
    def _update_periods(self, ts, equity_now):
        dt = datetime.fromtimestamp(ts, tz=JST)
        day = dt.strftime("%Y-%m-%d")
        week = dt.strftime("%G-W%V")
        if self.current_day != day:
            self.current_day = day
            self.day_start_equity = equity_now
            self.orders_today = 0
        if self.current_week != week:
            self.current_week = week
            self.week_start_equity = equity_now

    # ---- 照合チェック（仮想ポジションと取引記録の突き合わせ）
    def reconcile(self):
        cash = self.initial_cash
        qty = 0.0
        for t in self.trades:
            if t["action"] == "buy":
                cash -= t["gross_jpy"] + t["fee_jpy"]
                qty += t["qty"]
            else:
                cash += t["gross_jpy"] - t["fee_jpy"]
                qty -= t["qty"]
        tol = max(1e-6, self.initial_cash * 1e-9)
        ok = abs(cash - self.cash) <= tol and abs(qty - self.qty) <= 1e-9
        return ok, {"expected_cash": cash, "actual_cash": self.cash,
                    "expected_qty": qty, "actual_qty": self.qty}

    # ---- 安全装置チェック。戻り値: (取引してよいか, 止めた理由のリスト)
    def safety_check(self, ts, price, prev_price):
        s = self.cfg["safety"]
        blocks = []
        equity_now = self.equity(price)
        # 一時停止のクールダウンが明けたら自動で再開を試みる
        # （条件がまだ続いていれば下のチェックで再び止まる）
        if (self.halted and not self.emergency_stopped
                and self.halt_until_bar is not None
                and self.bar_count >= self.halt_until_bar):
            self.halted = False
            self.halt_reason = ""
            self.halt_until_bar = None
            self.consecutive_losses = 0
            self._log_safety("一時停止のクールダウンが明けたため自動再開を試みます")
        if self.emergency_stopped:
            blocks.append("緊急停止中です")
        if self.halted and not self.emergency_stopped:
            blocks.append(f"停止中です: {self.halt_reason}")
        # 価格急変
        if prev_price and prev_price > 0:
            jump = abs(price - prev_price) / prev_price * 100
            if jump >= s["price_jump_pct"]:
                blocks.append(f"価格急変 {jump:.2f}%（上限{s['price_jump_pct']}%）のため一時停止")
                self._halt(blocks[-1], cooldown_bars=3)
        # ドローダウン
        if self.peak_equity > 0:
            dd = (self.peak_equity - equity_now) / self.peak_equity * 100
            if dd >= s["max_drawdown_pct"]:
                blocks.append(f"ドローダウン {dd:.2f}%（上限{s['max_drawdown_pct']}%）のため停止")
                self._halt(blocks[-1], cooldown_bars=14)
        # 日次・週次損失（その期間だけ止める）
        if self.day_start_equity > 0:
            daily = (equity_now - self.day_start_equity) / self.day_start_equity * 100
            if daily <= -s["daily_loss_limit_pct"]:
                blocks.append(f"日次損失 {daily:.2f}%（上限-{s['daily_loss_limit_pct']}%）のため本日は停止")
        if self.week_start_equity > 0:
            weekly = (equity_now - self.week_start_equity) / self.week_start_equity * 100
            if weekly <= -s["weekly_loss_limit_pct"]:
                blocks.append(f"週次損失 {weekly:.2f}%（上限-{s['weekly_loss_limit_pct']}%）のため停止")
                self._halt(blocks[-1], cooldown_bars=7)
        # 連敗
        if self.consecutive_losses >= s["max_consecutive_losses"]:
            blocks.append(f"連敗 {self.consecutive_losses}回（上限{s['max_consecutive_losses']}回）のため停止")
            self._halt(blocks[-1], cooldown_bars=7)
        # 1日の注文数
        if self.orders_today >= s["max_orders_per_day"]:
            blocks.append(f"本日の注文数 {self.orders_today}件（上限{s['max_orders_per_day']}件）のため本日は停止")
        # 照合
        ok, _detail = self.reconcile()
        if not ok:
            blocks.append("照合チェック不一致（記録とポジションが合いません）のため停止")
            self._halt(blocks[-1])
        for b in blocks:
            self._log_safety(b)
        return (len(blocks) == 0), blocks

    def _halt(self, reason, cooldown_bars=None):
        if not self.halted:
            self.halted = True
            self.halt_reason = reason
            self.halt_until_bar = (self.bar_count + cooldown_bars
                                   if cooldown_bars else None)

    def safety_status(self):
        """ダッシュボード表示用に各安全装置の現在値を返す。"""
        s = self.cfg["safety"]
        eq = self.equity()
        dd = (self.peak_equity - eq) / self.peak_equity * 100 if self.peak_equity else 0.0
        daily = (eq - self.day_start_equity) / self.day_start_equity * 100 if self.day_start_equity else 0.0
        weekly = (eq - self.week_start_equity) / self.week_start_equity * 100 if self.week_start_equity else 0.0
        ok, _ = self.reconcile()
        return [
            {"name": "日次損失上限", "value": f"{daily:+.2f}%", "limit": f"-{s['daily_loss_limit_pct']}%",
             "ok": daily > -s["daily_loss_limit_pct"]},
            {"name": "週次損失上限", "value": f"{weekly:+.2f}%", "limit": f"-{s['weekly_loss_limit_pct']}%",
             "ok": weekly > -s["weekly_loss_limit_pct"]},
            {"name": "ドローダウン上限", "value": f"{dd:.2f}%", "limit": f"{s['max_drawdown_pct']}%",
             "ok": dd < s["max_drawdown_pct"]},
            {"name": "連敗停止", "value": f"{self.consecutive_losses}連敗", "limit": f"{s['max_consecutive_losses']}回",
             "ok": self.consecutive_losses < s["max_consecutive_losses"]},
            {"name": "1日注文数上限", "value": f"{self.orders_today}件", "limit": f"{s['max_orders_per_day']}件",
             "ok": self.orders_today < s["max_orders_per_day"]},
            {"name": "シグナル連続確認", "value": f"{self.pending_count}回連続", "limit": f"{s['confirmation_count']}回で実行",
             "ok": True},
            {"name": "価格急変で一時停止", "value": "監視中", "limit": f"{s['price_jump_pct']}%",
             "ok": not self.halted},
            {"name": "ポジション照合", "value": "一致" if ok else "不一致", "limit": "記録と一致",
             "ok": ok},
            {"name": "緊急停止スイッチ", "value": "停止中" if self.emergency_stopped else "通常",
             "limit": "手動", "ok": not self.emergency_stopped},
        ]

    # ---- 売買の実行（仮想）
    def _execute(self, ts, action, price, reason, amount=None):
        fee_rate = float(self.cfg["fee_rate"])
        slip = float(self.cfg["slippage_rate"])
        amount = float(amount or self.cfg["order_amount_jpy"])
        if action == "buy":
            exec_price = price * (1 + slip)
            gross = amount
            fee = gross * fee_rate
            if self.cash < gross + fee:
                return None, "仮想現金が足りないため買いを見送りました"
            qty = gross / exec_price
            new_qty = self.qty + qty
            self.avg_cost = (self.qty * self.avg_cost + gross + fee) / new_qty
            self.qty = new_qty
            self.cash -= gross + fee
            realized = 0.0
        else:
            exec_price = price * (1 - slip)
            if self.qty <= 0:
                return None, "保有がないため売りを見送りました"
            qty = min(self.qty, amount / exec_price)
            gross = qty * exec_price
            fee = gross * fee_rate
            realized = (exec_price - self.avg_cost) * qty - fee
            self.qty -= qty
            if self.qty < 1e-12:
                self.qty = 0.0
                self.avg_cost = 0.0
            self.cash += gross - fee
            self.realized_pnl += realized
            if realized < 0:
                self.consecutive_losses += 1
            elif realized > 0:
                self.consecutive_losses = 0
        self.total_fees += fee
        self.orders_today += 1
        trade = {
            "ts": ts, "strategy": self.strategy_name, "action": action,
            "price": exec_price, "qty": qty,
            "gross_jpy": gross, "fee_jpy": fee,
            "realized_pnl_jpy": realized,
            "cash_after": self.cash, "qty_after": self.qty,
            "reason": reason,
        }
        self.trades.append(trade)
        return trade, None

    def _execute_arbitrage(self, ts, reason):
        """裁定の仮想両建て: 安い取引所で買い、高い取引所で同量を売る。"""
        buy = self.strategy_state.pop("arb_buy", None)
        sell = self.strategy_state.pop("arb_sell", None)
        if not buy or not sell:
            return None, "裁定の価格情報が不足しているため見送りました"
        fee_rate = float(self.cfg["fee_rate"])
        amount = float(self.cfg["order_amount_jpy"])
        buy_gross = amount
        buy_fee = buy_gross * fee_rate
        if self.cash < buy_gross + buy_fee:
            return None, "仮想現金が足りないため裁定を見送りました"
        qty = buy_gross / buy["price"]
        new_qty = self.qty + qty
        self.avg_cost = (self.qty * self.avg_cost + buy_gross + buy_fee) / new_qty
        self.qty = new_qty
        self.cash -= buy_gross + buy_fee
        self.trades.append({
            "ts": ts, "strategy": self.strategy_name, "action": "buy",
            "price": buy["price"], "qty": qty,
            "gross_jpy": buy_gross, "fee_jpy": buy_fee,
            "realized_pnl_jpy": 0.0, "cash_after": self.cash,
            "qty_after": self.qty,
            "reason": f"{reason}（買い: {buy['exchange']}）",
        })
        sell_gross = qty * sell["price"]
        sell_fee = sell_gross * fee_rate
        realized = (sell["price"] - self.avg_cost) * qty - sell_fee
        self.qty -= qty
        if self.qty < 1e-12:
            self.qty = 0.0
            self.avg_cost = 0.0
        self.cash += sell_gross - sell_fee
        self.realized_pnl += realized
        if realized < 0:
            self.consecutive_losses += 1
        elif realized > 0:
            self.consecutive_losses = 0
        self.total_fees += buy_fee + sell_fee
        self.orders_today += 2
        trade = {
            "ts": ts, "strategy": self.strategy_name, "action": "sell",
            "price": sell["price"], "qty": qty,
            "gross_jpy": sell_gross, "fee_jpy": sell_fee,
            "realized_pnl_jpy": realized,
            "cash_after": self.cash, "qty_after": self.qty,
            "reason": f"{reason}（売り: {sell['exchange']}）",
        }
        self.trades.append(trade)
        return trade, None

    # ---- 1本分の価格を処理する（バックテスト・仮想売買共通）
    def process_bar(self, ts, price):
        ts = int(ts)
        price = float(price)
        if ts in self.processed_timestamps:
            self.last_decision = "同じ時刻の価格は処理済みのため二重売買を防ぎました"
            return {"duplicate": True, "trade": None, "decision": self.last_decision}
        prev_price = self.last_price
        self.bar_count += 1
        self.processed_timestamps.append(ts)
        if len(self.processed_timestamps) > 5000:
            self.processed_timestamps = self.processed_timestamps[-5000:]
        self.price_history.append({"ts": ts, "price": price})
        if len(self.price_history) > 2000:
            self.price_history = self.price_history[-2000:]
        self.last_price = price
        equity_now = self.equity(price)
        self._update_periods(ts, equity_now)
        self.peak_equity = max(self.peak_equity, equity_now)

        allowed, blocks = self.safety_check(ts, price, prev_price)
        trade = None
        if not allowed:
            self.last_decision = "安全装置により見送り: " + " / ".join(blocks)
        else:
            prices = [p["price"] for p in self.price_history]
            action, reason = self.strategy.signal(prices, self.strategy_state)
            exec_price = self.strategy_state.pop("exec_price", price)
            exec_amount = self.strategy_state.pop("exec_amount", None)
            if action == "arbitrage":
                trade, err = self._execute_arbitrage(ts, reason)
                self.last_decision = err or f"{reason} → 仮想両建てを実行"
            elif action == "hold":
                self.pending_signal = None
                self.pending_count = 0
                self.last_decision = reason
            elif self.strategy.needs_confirmation:
                need = int(self.cfg["safety"]["confirmation_count"])
                if self.pending_signal == action:
                    self.pending_count += 1
                else:
                    self.pending_signal = action
                    self.pending_count = 1
                if self.pending_count >= need:
                    trade, err = self._execute(ts, action, exec_price, reason, amount=exec_amount)
                    self.last_decision = err or f"{reason} → 仮想{ '買い' if action=='buy' else '売り'}を実行"
                    self.pending_signal = None
                    self.pending_count = 0
                else:
                    self.last_decision = (f"{reason}（確認 {self.pending_count}/{need}回目、"
                                          "次も同じ判断なら実行）")
            else:
                trade, err = self._execute(ts, action, exec_price, reason, amount=exec_amount)
                self.last_decision = err or f"{reason} → 仮想{'買い' if action=='buy' else '売り'}を実行"
        equity_now = self.equity(price)
        self.peak_equity = max(self.peak_equity, equity_now)
        self.equity_history.append({
            "ts": ts, "price": price, "cash": round(self.cash, 2),
            "qty": self.qty, "equity": round(equity_now, 2),
        })
        if len(self.equity_history) > 5000:
            self.equity_history = self.equity_history[-5000:]
        return {"duplicate": False, "trade": trade, "decision": self.last_decision}

    # ---- 状態の保存・復元（秘密情報は含まない）
    def to_dict(self):
        return {
            "strategy_name": self.strategy_name,
            "strategy_state": self.strategy_state,
            "cash": self.cash, "qty": self.qty, "avg_cost": self.avg_cost,
            "realized_pnl": self.realized_pnl, "total_fees": self.total_fees,
            "trades": self.trades, "equity_history": self.equity_history[-500:],
            "safety_events": self.safety_events[-100:],
            "price_history": self.price_history[-500:],
            "last_price": self.last_price, "last_decision": self.last_decision,
            "peak_equity": self.peak_equity,
            "consecutive_losses": self.consecutive_losses,
            "halted": self.halted, "halt_reason": self.halt_reason,
            "halt_until_bar": self.halt_until_bar, "bar_count": self.bar_count,
            "emergency_stopped": self.emergency_stopped,
            "pending_signal": self.pending_signal,
            "pending_count": self.pending_count,
            "processed_timestamps": self.processed_timestamps[-500:],
            "current_day": self.current_day,
            "day_start_equity": self.day_start_equity,
            "orders_today": self.orders_today,
            "current_week": self.current_week,
            "week_start_equity": self.week_start_equity,
            "mode": self.mode, "mode_note": self.mode_note,
        }

    @classmethod
    def from_dict(cls, cfg, data):
        eng = cls(cfg, data.get("strategy_name"))
        for key in ("strategy_state", "cash", "qty", "avg_cost", "realized_pnl",
                    "total_fees", "trades", "equity_history", "safety_events",
                    "price_history", "last_price", "last_decision", "peak_equity",
                    "consecutive_losses", "halted", "halt_reason", "halt_until_bar", "bar_count",
                    "emergency_stopped", "pending_signal", "pending_count",
                    "processed_timestamps", "current_day", "day_start_equity",
                    "orders_today", "current_week", "week_start_equity",
                    "mode", "mode_note"):
            if key in data:
                setattr(eng, key, data[key])
        return eng

    def save_state(self, path=STATE_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    @classmethod
    def load_state(cls, cfg, path=STATE_PATH):
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    return cls.from_dict(cfg, json.load(f))
            except (ValueError, OSError):
                pass
        eng = cls(cfg)
        eng.price_history = synthetic_seed_history()
        eng.last_price = eng.price_history[-1]["price"]
        eng.processed_timestamps = [p["ts"] for p in eng.price_history]
        eng.last_decision = "合成サンプル価格で初期化しました（架空データ）"
        return eng


# ---------------------------------------------------------------- バックテスト
def run_backtest(cfg, strategy_name, prices=None):
    if prices is None:
        prices = synthetic_daily_prices()
    eng = PaperEngine(cfg, strategy_name)
    for ts, price in prices:
        eng.process_bar(ts, price)
    final = eng.equity()
    sells = [t for t in eng.trades if t["action"] == "sell"]
    wins = [t for t in sells if t["realized_pnl_jpy"] > 0]
    peak, max_dd = eng.initial_cash, 0.0
    for e in eng.equity_history:
        peak = max(peak, e["equity"])
        if peak > 0:
            max_dd = max(max_dd, (peak - e["equity"]) / peak * 100)
    summary = {
        "strategy": strategy_name,
        "strategy_label": STRATEGY_LABELS[strategy_name],
        "data_note": "合成サンプルデータ（架空）での結果です。実際の成績ではありません",
        "bars": len(prices),
        "initial_cash_jpy": round(eng.initial_cash, 2),
        "final_equity_jpy": round(final, 2),
        "return_pct": round((final / eng.initial_cash - 1) * 100, 2),
        "buy_and_hold_return_pct": round((prices[-1][1] / prices[0][1] - 1) * 100, 2) if prices else None,
        "trades": len(eng.trades),
        "buys": len([t for t in eng.trades if t["action"] == "buy"]),
        "sells": len(sells),
        "win_rate_pct": round(len(wins) / len(sells) * 100, 1) if sells else None,
        "realized_pnl_jpy": round(eng.realized_pnl, 2),
        "total_fees_jpy": round(eng.total_fees, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "halted": eng.halted,
        "halt_reason": eng.halt_reason,
        "safety_events": len(eng.safety_events),
    }
    return eng, summary


def trades_csv(trades):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["timestamp", "datetime_jst", "strategy", "action", "price_jpy",
                "qty", "gross_jpy", "fee_jpy", "realized_pnl_jpy",
                "cash_after_jpy", "qty_after", "reason"])
    for t in trades:
        dt = datetime.fromtimestamp(t["ts"], tz=JST).strftime("%Y-%m-%d %H:%M:%S")
        w.writerow([t["ts"], dt, t["strategy"], t["action"], t["price"],
                    f"{t['qty']:.8f}", t["gross_jpy"], t["fee_jpy"],
                    t["realized_pnl_jpy"], t["cash_after"],
                    f"{t['qty_after']:.8f}", t["reason"]])
    return buf.getvalue()


def equity_csv(history):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["timestamp", "datetime_jst", "price_jpy", "cash_jpy", "qty", "equity_jpy"])
    for e in history:
        dt = datetime.fromtimestamp(e["ts"], tz=JST).strftime("%Y-%m-%d %H:%M:%S")
        w.writerow([e["ts"], dt, e["price"], e["cash"], f"{e['qty']:.8f}", e["equity"]])
    return buf.getvalue()


# ---------------------------------------------------------------- 価格取得（公開APIのみ）
def fetch_public_price(cfg, timeout=8):
    """キー不要の公開APIから現在価格を取得する。失敗したら例外を投げる。"""
    url = cfg["price_source"]["url"]
    req = urllib.request.Request(url, headers={"User-Agent": "crypto-autotrader-v2 (paper trading)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    # bitFlyer ticker: {"ltp": ...} / 一般形にも対応
    for key in ("ltp", "last", "price", "last_price"):
        if key in data:
            price = float(data[key])
            if not math.isfinite(price) or price <= 0:
                raise ValueError("公開APIの価格が異常値のため使いません")
            return price
    raise ValueError("公開APIの応答から価格を取り出せませんでした")


def next_sample_price(engine):
    """オフライン用の合成の次価格（架空データ、決定的）。"""
    n = len(engine.price_history)
    base = engine.last_price or 10_000_000.0
    change = math.sin(n / 5.0) * 0.004 + ((n * 37) % 11 - 5) * 0.0012
    return round(base * (1 + change), 2)


def paper_tick(engine, cfg, offline=False):
    """最新価格（公開API or 合成）で仮想売買チェックを1回行う。"""
    ts = int(time.time())
    if offline:
        price = next_sample_price(engine)
        engine.mode = "sample"
        engine.mode_note = "合成サンプル価格（架空データ、オフライン）"
    else:
        try:
            price = fetch_public_price(cfg)
            engine.mode = "live"
            engine.mode_note = cfg["price_source"]["label"] + " の現在価格"
        except Exception as exc:  # ネットワーク不可でも止まらず合成で続行
            price = next_sample_price(engine)
            engine.mode = "sample"
            engine.mode_note = f"公開API取得に失敗したため合成サンプル価格で代行（{type(exc).__name__}）"
    # 価格ソースが切り替わった直後は、合成履歴と実価格の段差で
    # 「価格急変」誤判定にならないよう履歴を実価格に合わせて縮尺する
    if engine.last_price and engine.price_history and \
            abs(price / engine.last_price - 1) > 0.05 and not offline:
        ratio = price / engine.last_price
        for point in engine.price_history:
            point["price"] = round(point["price"] * ratio, 2)
        engine.last_price = engine.price_history[-1]["price"]
        engine.mode_note += "（合成履歴を実価格に合わせて調整）"
    result = engine.process_bar(ts, price)
    result["price"] = price
    result["mode"] = engine.mode
    return result


# ---------------------------------------------------------------- CLI
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="自動売買BOT v2（仮想売買専用・実弾注文は出ません）")
    sub = parser.add_subparsers(dest="command")
    p_serve = sub.add_parser("serve", help="ローカルWebダッシュボードを起動")
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--no-browser", action="store_true")
    p_bt = sub.add_parser("backtest", help="合成データでバックテスト")
    p_bt.add_argument("--strategy", default=None,
                      choices=list(STRATEGY_LABELS.keys()) + ["all"])
    p_tick = sub.add_parser("tick", help="仮想売買チェックを1回実行")
    p_tick.add_argument("--offline", action="store_true",
                        help="公開APIを使わず合成価格で実行")
    sub.add_parser("strategies", help="戦略一覧を表示")
    args = parser.parse_args(argv)
    cfg = load_config()

    if args.command == "strategies":
        for key, label in STRATEGY_LABELS.items():
            print(f"{key}: {label}")
        return 0

    if args.command == "backtest":
        names = list(STRATEGY_LABELS.keys()) if args.strategy in (None, "all") \
            else [args.strategy]
        os.makedirs(os.path.join(BASE_DIR, "output"), exist_ok=True)
        for name in names:
            eng, summary = run_backtest(cfg, name)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            with open(os.path.join(BASE_DIR, "output", f"backtest_{name}_trades.csv"),
                      "w", encoding="utf-8", newline="") as f:
                f.write(trades_csv(eng.trades))
            with open(os.path.join(BASE_DIR, "output", f"backtest_{name}_equity.csv"),
                      "w", encoding="utf-8", newline="") as f:
                f.write(equity_csv(eng.equity_history))
        print("CSVを output/ に書き出しました（合成サンプルデータ・架空の結果です）")
        return 0

    if args.command == "tick":
        eng = PaperEngine.load_state(cfg)
        result = paper_tick(eng, cfg, offline=args.offline)
        try:
            eng.save_state()
        except OSError:
            pass
        print(f"価格: {result['price']:,.0f}円（{eng.mode_note}）")
        print(f"判断: {result['decision']}")
        print(f"仮想資産: {eng.equity():,.0f}円 / 現金: {eng.cash:,.0f}円 / "
              f"保有: {eng.qty:.8f}")
        return 0

    # 既定は serve
    from server import run_server
    port = args.port if getattr(args, "port", None) else \
        int(os.environ.get("PORT", cfg.get("port", 8765)))
    host = getattr(args, "host", None) or os.environ.get("HOST") or \
        ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    if not getattr(args, "no_browser", False) and host == "127.0.0.1":
        threading.Timer(1.0, lambda: webbrowser.open(
            f"http://127.0.0.1:{port}/")).start()
    print(f"ダッシュボード: http://{host}:{port}/ （仮想売買専用）")
    run_server(cfg, host, port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
