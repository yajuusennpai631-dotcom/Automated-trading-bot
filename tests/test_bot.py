#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自動テスト: 7戦略・安全装置・二重売買防止・照合などを検証する。

実行: python3 -m unittest discover -s tests -v
"""
import copy
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bot import (DEFAULT_CONFIG, STRATEGY_LABELS, PaperEngine, llm_judge,
                 run_backtest, synthetic_orderbook)
import exchanges

JST = timezone(timedelta(hours=9))
BASE_TS = int(datetime(2025, 1, 6, 12, 0, tzinfo=JST).timestamp())  # 月曜昼


def make_cfg(**safety_overrides):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["safety"].update(safety_overrides)
    return cfg


def feed(engine, prices, start_ts=BASE_TS, step=86400):
    results = []
    for i, price in enumerate(prices):
        results.append(engine.process_bar(start_ts + i * step, price))
    return results


def seed_history(engine, prices, end_ts=BASE_TS - 86400):
    engine.price_history = [
        {"ts": end_ts - (len(prices) - 1 - i) * 86400, "price": p}
        for i, p in enumerate(prices)]
    engine.last_price = prices[-1]
    engine.processed_timestamps = [p["ts"] for p in engine.price_history]


class TestStrategies(unittest.TestCase):
    def test_trend_majority_and_confirmation(self):
        eng = PaperEngine(make_cfg(), "trend")
        seed_history(eng, [10000 * (1.01 ** i) for i in range(40)])
        r1 = eng.process_bar(BASE_TS, 10000 * (1.01 ** 40))
        self.assertIsNone(r1["trade"], "1回目のシグナルではまだ実行しない")
        self.assertIn("確認 1/2", r1["decision"])
        r2 = eng.process_bar(BASE_TS + 86400, 10000 * (1.01 ** 41))
        self.assertIsNotNone(r2["trade"], "2回連続で実行する")
        self.assertEqual(r2["trade"]["action"], "buy")

    def test_grid_buy_low_sell_high(self):
        eng = PaperEngine(make_cfg(), "grid")
        feed(eng, [10000, 9800, 10200])
        actions = [t["action"] for t in eng.trades]
        self.assertEqual(actions, ["buy", "sell"])

    def test_dca_interval(self):
        cfg = make_cfg()
        cfg["dca"] = {"interval_bars": 3, "amount_jpy": 20000}
        eng = PaperEngine(cfg, "dca")
        feed(eng, [10000] * 7)
        self.assertEqual(len(eng.trades), 3)
        self.assertTrue(all(t["action"] == "buy" for t in eng.trades))

    def test_ai_engine_scores_and_trades(self):
        eng = PaperEngine(make_cfg(), "ai")
        seed_history(eng, [10000 * (1.008 ** i) for i in range(45)])
        feed(eng, [10000 * (1.008 ** (45 + i)) for i in range(4)])
        self.assertGreaterEqual(len(eng.trades), 1)
        self.assertIn("AI判定", eng.trades[0]["reason"])

    def test_llm_hook_disabled_by_default(self):
        self.assertIsNone(llm_judge(make_cfg(), {"score": 50}))

    def test_arbitrage_paired_trade(self):
        eng = PaperEngine(make_cfg(), "arbitrage")
        feed(eng, [10000] * 80)
        self.assertGreaterEqual(len(eng.trades), 2)
        first, second = eng.trades[0], eng.trades[1]
        self.assertEqual((first["action"], second["action"]), ("buy", "sell"))
        self.assertEqual(first["ts"], second["ts"], "両建ては同じ時刻に記録される")
        self.assertIn("両建て", first["reason"])

    def test_scalping_take_profit(self):
        eng = PaperEngine(make_cfg(), "scalping")
        prices = [10000 * (1.001 ** i) for i in range(15)]
        feed(eng, prices)
        actions = [t["action"] for t in eng.trades]
        self.assertIn("buy", actions)
        self.assertIn("sell", actions)

    def test_market_making_limit_fills(self):
        eng = PaperEngine(make_cfg(), "market_making")
        feed(eng, [10000, 9950, 9960, 10050])
        actions = [t["action"] for t in eng.trades]
        self.assertEqual(actions, ["buy", "sell"])
        self.assertIn("指値", eng.trades[0]["reason"])

    def test_all_strategies_backtest(self):
        self.assertEqual(len(STRATEGY_LABELS), 7)
        for name in STRATEGY_LABELS:
            eng, summary = run_backtest(make_cfg(), name)
            self.assertGreater(summary["trades"], 0, f"{name} が取引していない")
            self.assertIn("buy_and_hold_return_pct", summary)
            ok, _ = eng.reconcile()
            self.assertTrue(ok, f"{name} の照合が合わない")


class TestSafety(unittest.TestCase):
    def _dca_engine(self):
        eng = PaperEngine(make_cfg(), "dca")
        eng.process_bar(BASE_TS, 10000)  # 初回買い＋期間初期化
        return eng

    def test_daily_loss_limit(self):
        eng = self._dca_engine()
        eng.day_start_equity = eng.equity() / 0.97  # 日次-3%相当
        trades_before = len(eng.trades)
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("日次損失", r["decision"])
        self.assertEqual(len(eng.trades), trades_before)

    def test_weekly_loss_limit(self):
        eng = self._dca_engine()
        eng.week_start_equity = eng.equity() / 0.93  # 週次-7%相当
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("週次損失", r["decision"])

    def test_drawdown_limit(self):
        eng = self._dca_engine()
        eng.peak_equity = eng.equity() * 1.25  # DD20%相当
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("ドローダウン", r["decision"])
        self.assertTrue(eng.halted)

    def test_consecutive_losses_stop(self):
        eng = self._dca_engine()
        eng.consecutive_losses = 3
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("連敗", r["decision"])

    def test_daily_order_limit(self):
        eng = self._dca_engine()
        eng.orders_today = 20
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("注文数", r["decision"])

    def test_price_jump_pause(self):
        eng = PaperEngine(make_cfg(), "dca")
        eng.process_bar(BASE_TS, 10000)
        r = eng.process_bar(BASE_TS + 3600, 10600)  # +6%急変
        self.assertIn("価格急変", r["decision"])
        self.assertTrue(eng.halted)

    def test_reconciliation_mismatch_halts(self):
        eng = self._dca_engine()
        eng.cash += 100000  # 記録と合わない状態を作る
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("照合", r["decision"])
        self.assertTrue(eng.halted)

    def test_emergency_stop(self):
        eng = self._dca_engine()
        eng.emergency_stop()
        trades_before = len(eng.trades)
        r = eng.process_bar(BASE_TS + 3600, 10000)
        self.assertIn("緊急停止", r["decision"])
        self.assertEqual(len(eng.trades), trades_before)
        eng.reset_halt()
        self.assertFalse(eng.halted)


class TestEngineBasics(unittest.TestCase):
    def test_double_trade_prevention(self):
        eng = PaperEngine(make_cfg(), "dca")
        r1 = eng.process_bar(BASE_TS, 10000)
        self.assertIsNotNone(r1["trade"])
        r2 = eng.process_bar(BASE_TS, 10000)
        self.assertTrue(r2["duplicate"])
        self.assertEqual(len(eng.trades), 1)

    def test_fee_and_slippage(self):
        eng = PaperEngine(make_cfg(), "dca")
        r = eng.process_bar(BASE_TS, 10000)
        trade = r["trade"]
        self.assertAlmostEqual(trade["price"], 10000 * 1.0005, places=6)
        self.assertAlmostEqual(trade["fee_jpy"], trade["gross_jpy"] * 0.001, places=6)

    def test_state_save_and_load(self):
        cfg = make_cfg()
        eng = PaperEngine(cfg, "grid")
        feed(eng, [10000, 9800])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            eng.save_state(path)
            loaded = PaperEngine.load_state(cfg, path)
        self.assertEqual(loaded.strategy_name, "grid")
        self.assertEqual(len(loaded.trades), len(eng.trades))
        self.assertAlmostEqual(loaded.cash, eng.cash)
        ok, _ = loaded.reconcile()
        self.assertTrue(ok)

    def test_synthetic_orderbook_shape(self):
        book = synthetic_orderbook(10000)
        self.assertLess(book["bids"][0][0], book["asks"][0][0])
        self.assertEqual(book["source"], "fallback")


class TestExchanges(unittest.TestCase):
    def test_fifteen_exchanges_with_capabilities(self):
        items = exchanges.list_exchanges()
        self.assertEqual(len(items), 15)
        for item in items:
            for key in ("id", "name", "quote_currency", "capabilities",
                        "public_endpoint", "note"):
                self.assertIn(key, item)
            for cap in ("market_order", "ohlcv", "orderbook", "testnet"):
                self.assertIn(cap, item["capabilities"])

    def test_balance_reconciliation_is_virtual(self):
        adapter = exchanges.ExchangeAdapter("bitflyer")
        result = adapter.fetch_balance_reconciliation(1000000, 0.05)
        self.assertEqual(result["source"], "virtual")
        self.assertEqual(result["cash"], 1000000)


if __name__ == "__main__":
    unittest.main()
