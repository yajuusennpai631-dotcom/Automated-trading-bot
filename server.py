#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自動売買BOT v2 ダッシュボード＋APIサーバー（仮想売買専用）

- 実弾注文は一切出しません。取引所の注文API・APIキーは扱いません。
- Python標準ライブラリのみ。外部CDN・外部フォントは使いません。
- Botループ停止中・アイドル時は外部APIを叩きません（費用配慮）。
- 操作系POSTは管理トークン（環境変数 AUTOTRADER_ADMIN_TOKEN）必須。
  未設定の場合はループバック接続のみ許可します（公開URLで無防備にしないため）。
- 閲覧系GETは環境変数 AUTOTRADER_PUBLIC_VIEW（既定 "1"=公開）で切替できます。
  "0" のときはデータ系GETにも管理トークンが必要です（/health と画面自体は公開）。

起動:
  python server.py            # PORT環境変数（Railway）または config の port
"""
import hmac
import json
import math
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from bot import (STRATEGY_LABELS, PaperEngine, equity_csv, load_config,
                 paper_tick, run_backtest, trades_csv)

try:
    from exchanges import fetch_all_tickers, list_exchanges
except Exception:  # exchanges.py 未配置でもダッシュボード自体は動かす
    def list_exchanges():
        return []

    def fetch_all_tickers(base_price_jpy=None, timeout=3.0):
        return []

MAX_BODY_BYTES = 16 * 1024
MIN_TICK_INTERVAL = 10          # 価格取得間隔の下限（秒）
POST_RATE_LIMIT = 30            # 操作系POST: IPごと 30回/分
LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
STARTED_AT = time.time()


def _downsample(points, limit):
    """時系列を最大 limit 点に間引く（先頭と末尾は必ず残す）。"""
    if len(points) <= limit:
        return list(points)
    step = (len(points) - 1) / (limit - 1)
    out, seen = [], set()
    for i in range(limit):
        idx = round(i * step)
        if idx not in seen:
            seen.add(idx)
            out.append(points[idx])
    return out


class AppState:
    """エンジンとBotループの状態。engine操作は lock で直列化する。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.state_path = os.environ.get("AUTOTRADER_STATE_PATH") or None
        self.engine = self._load_engine()
        self.bot_running = False
        self._stop_event = threading.Event()
        self._bot_thread = None
        self.last_tick_at = 0.0
        self.last_backtest = None       # (engine, summary)
        self._post_hits = {}            # ip -> deque[timestamp]

    # ---- 状態の読み書き（失敗しても落とさない） ----
    def _load_engine(self):
        try:
            if self.state_path:
                return PaperEngine.load_state(self.cfg, self.state_path)
            return PaperEngine.load_state(self.cfg)
        except Exception:
            return PaperEngine(self.cfg)

    def save(self):
        try:
            if self.state_path:
                self.engine.save_state(self.state_path)
            else:
                self.engine.save_state()
        except Exception:
            pass  # Railwayでは再デプロイで消える前提。保存失敗で落とさない

    # ---- Botループ（開始中だけ外部価格を取りに行く） ----
    def tick_interval(self):
        try:
            return max(MIN_TICK_INTERVAL,
                       float(self.cfg.get("tick_interval_seconds", 15)))
        except (TypeError, ValueError):
            return 15.0

    def do_tick(self, offline=False):
        """仮想売買チェック1回。呼び出し側で lock を保持すること。"""
        result = paper_tick(self.engine, self.cfg, offline=offline)
        self.last_tick_at = time.time()
        self.save()
        return result

    def start_bot(self):
        with self.lock:
            if self.bot_running:
                return False
            self.bot_running = True
            self._stop_event.clear()
            self._bot_thread = threading.Thread(
                target=self._bot_loop, name="paper-bot", daemon=True)
            self._bot_thread.start()
            return True

    def stop_bot(self):
        with self.lock:
            was = self.bot_running
            self.bot_running = False
            self._stop_event.set()
            return was

    def _bot_loop(self):
        while not self._stop_event.is_set():
            try:
                with self.lock:
                    if not self.bot_running:
                        break
                    self.do_tick(offline=False)
            except Exception:
                pass  # 1回の失敗でループを止めない（次回に再試行）
            self._stop_event.wait(self.tick_interval())

    # ---- レート制限 ----
    def allow_post(self, ip):
        now = time.time()
        hits = self._post_hits.setdefault(ip, deque())
        while hits and hits[0] < now - 60:
            hits.popleft()
        if len(hits) >= POST_RATE_LIMIT:
            return False
        hits.append(now)
        return True

    # ---- 表示用ペイロード ----
    def state_payload(self):
        e = self.engine
        equity = e.equity()
        return {
            "server_time": int(time.time()),
            "bot_running": self.bot_running,
            "tick_interval_seconds": self.tick_interval(),
            "order_amount_jpy": self.cfg.get("order_amount_jpy"),
            "price": e.last_price,
            "mode": e.mode,
            "mode_note": e.mode_note,
            "strategy": e.strategy_name,
            "strategy_label": STRATEGY_LABELS.get(e.strategy_name,
                                                  e.strategy_name),
            "initial_cash": round(e.initial_cash, 2),
            "cash": round(e.cash, 2),
            "qty": e.qty,
            "avg_cost": round(e.avg_cost, 2),
            "equity": round(equity, 2),
            "pnl_jpy": round(equity - e.initial_cash, 2),
            "pnl_pct": round((equity / e.initial_cash - 1) * 100, 2)
                       if e.initial_cash else 0.0,
            "realized_pnl": round(e.realized_pnl, 2),
            "total_fees": round(e.total_fees, 2),
            "halted": e.halted,
            "halt_reason": e.halt_reason,
            "emergency_stopped": e.emergency_stopped,
            "last_decision": e.last_decision,
            "safety": e.safety_status(),
            "safety_events": list(e.safety_events[-10:]),
            "trades": list(reversed(e.trades[-20:])),
            "trades_total": len(e.trades),
            "price_history": _downsample(e.price_history, 200),
            "equity_history": _downsample(e.equity_history, 200),
        }

    def summary_payload(self):
        e = self.engine
        equity = e.equity()
        return {
            "server_time": int(time.time()),
            "bot_running": self.bot_running,
            "price": e.last_price,
            "mode": e.mode,
            "mode_note": e.mode_note,
            "strategy": e.strategy_name,
            "cash": round(e.cash, 2),
            "qty": e.qty,
            "equity": round(equity, 2),
            "pnl_jpy": round(equity - e.initial_cash, 2),
            "halted": e.halted,
            "halt_reason": e.halt_reason,
            "emergency_stopped": e.emergency_stopped,
            "last_decision": e.last_decision,
            "trades_total": len(e.trades),
        }


# ---------------------------------------------------------------- 認証
def _admin_token():
    return os.environ.get("AUTOTRADER_ADMIN_TOKEN") or ""


def _public_view():
    return os.environ.get("AUTOTRADER_PUBLIC_VIEW", "1") != "0"


class Handler(BaseHTTPRequestHandler):
    server_version = "PaperTrader/2.0"
    protocol_version = "HTTP/1.1"

    # ---- 共通 ----
    @property
    def app(self):
        return self.server.app_state

    def log_message(self, fmt, *args):  # アクセスログは出さない（軽量化）
        pass

    def _send(self, code, body, content_type, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; base-uri 'none'; form-action 'self'")
        for key, val in (extra_headers or {}).items():
            self.send_header(key, val)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _error(self, code, message):
        self._json(code, {"ok": False, "error": message})

    def _is_admin(self):
        token = _admin_token()
        if token:
            given = self.headers.get("X-Admin-Token") or ""
            if not given:
                auth = self.headers.get("Authorization") or ""
                if auth.startswith("Bearer "):
                    given = auth[7:]
            return bool(given) and hmac.compare_digest(given, token)
        # トークン未設定時: 公開環境（PORT環境変数あり、Railway等）では
        # リバースプロキシ経由でループバックに見える恐れがあるため全面拒否。
        # ローカル実行時のみループバックからの操作を許可する。
        if os.environ.get("PORT"):
            return False
        return self.client_address[0] in LOOPBACK

    def _require_admin(self):
        if self._is_admin():
            return True
        if _admin_token():
            self._error(403, "管理トークンが必要です（X-Admin-Tokenヘッダ）")
        else:
            self._error(403, "管理トークン未設定のため、この操作は"
                             "サーバーと同じPCからのみ可能です")
        return False

    def _require_view(self):
        if _public_view() or self._is_admin():
            return True
        self._error(403, "閲覧にも管理トークンが必要です")
        return False

    def _read_json_body(self):
        """JSON bodyを読む。不正なら (None, エラー文) を返す。"""
        length = self.headers.get("Content-Length")
        if length is None or length == "0":
            return {}, None
        try:
            size = int(length)
        except ValueError:
            return None, "Content-Lengthが不正です"
        if size < 0 or size > MAX_BODY_BYTES:
            return None, "リクエストが大きすぎます"
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" not in ctype:
            return None, "Content-Type: application/json が必要です"
        raw = self.rfile.read(size)
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return None, "JSONとして読めません"
        if not isinstance(data, dict):
            return None, "JSONオブジェクトを送ってください"
        return data, None

    # ---- GET ----
    def do_GET(self):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        try:
            if path == "/":
                self._send(200, DASHBOARD_HTML, "text/html; charset=utf-8",
                           {"Cache-Control": "no-cache"})
            elif path == "/health":
                with self.app.lock:
                    self._json(200, {
                        "status": "ok",
                        "bot_running": self.app.bot_running,
                        "mode": self.app.engine.mode,
                        "uptime_seconds": int(time.time() - STARTED_AT),
                        "paper_trading_only": True,
                    })
            elif path == "/manifest.webmanifest":
                self._send(200, MANIFEST_JSON,
                           "application/manifest+json; charset=utf-8")
            elif path == "/icon.svg":
                self._send(200, ICON_SVG, "image/svg+xml; charset=utf-8",
                           {"Cache-Control": "public, max-age=86400"})
            elif path == "/sw.js":
                self._send(200, SERVICE_WORKER_JS,
                           "text/javascript; charset=utf-8",
                           {"Cache-Control": "no-cache",
                            "Service-Worker-Allowed": "/"})
            elif path == "/api/events":
                if self._require_view():
                    self._sse()
            elif path in ("/api/state", "/api/strategies", "/api/exchanges",
                          "/api/history", "/api/config", "/api/backtest",
                          "/api/trades.csv", "/api/equity.csv"):
                if self._require_view():
                    self._api_get(path, query)
            else:
                self._error(404, "見つかりません")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # 内部エラーでもJSONで返す
            try:
                self._error(500, f"サーバー内部エラー（{type(exc).__name__}）")
            except Exception:
                pass

    def _api_get(self, path, query):
        app = self.app
        if path == "/api/state":
            with app.lock:
                self._json(200, app.state_payload())
        elif path == "/api/strategies":
            with app.lock:
                current = app.engine.strategy_name
            self._json(200, {
                "current": current,
                "strategies": [{"id": k, "label": v}
                               for k, v in STRATEGY_LABELS.items()],
            })
        elif path == "/api/exchanges":
            self._exchanges()
        elif path == "/api/history":
            with app.lock:
                e = app.engine
                self._json(200, {
                    "trades": list(reversed(e.trades[-200:])),
                    "trades_total": len(e.trades),
                    "equity_history": _downsample(e.equity_history, 365),
                    "safety_events": list(e.safety_events[-50:]),
                })
        elif path == "/api/config":
            cfg = app.cfg
            self._json(200, {
                "strategy": cfg.get("strategy"),
                "initial_cash_jpy": cfg.get("initial_cash_jpy"),
                "order_amount_jpy": cfg.get("order_amount_jpy"),
                "fee_rate": cfg.get("fee_rate"),
                "slippage_rate": cfg.get("slippage_rate"),
                "tick_interval_seconds": app.tick_interval(),
                "safety": cfg.get("safety", {}),
                "price_source_label": (cfg.get("price_source") or {})
                                      .get("label", ""),
                "paper_trading_only": True,
            })
        elif path == "/api/backtest":
            strategy = (query.get("strategy") or ["trend"])[0]
            if strategy not in STRATEGY_LABELS:
                self._error(400, "strategyは7種のいずれかを指定してください")
                return
            engine, summary = run_backtest(app.cfg, strategy)
            with app.lock:
                app.last_backtest = (engine, summary)
            self._json(200, {
                "summary": summary,
                "equity_history": _downsample(engine.equity_history, 365),
                "trades": list(reversed(engine.trades[-50:])),
            })
        elif path in ("/api/trades.csv", "/api/equity.csv"):
            with app.lock:
                if app.last_backtest:
                    engine, source = app.last_backtest[0], "backtest"
                else:
                    engine, source = app.engine, "paper"
                if path == "/api/trades.csv":
                    body, name = trades_csv(engine.trades), "trades.csv"
                else:
                    body, name = equity_csv(engine.equity_history), "equity.csv"
            self._send(200, body, "text/csv; charset=utf-8", {
                "Content-Disposition": f'attachment; filename="{name}"',
                "X-Data-Source": source,
                "Cache-Control": "no-store",
            })

    def _exchanges(self):
        # fetch_all_tickers 側のTTL60秒キャッシュに任せ、外部APIを乱打しない
        try:
            exchanges = list_exchanges()
        except Exception:
            exchanges = []
        with self.app.lock:
            base = self.app.engine.last_price
        try:
            tickers = fetch_all_tickers(base_price_jpy=base, timeout=3.0)
        except Exception:
            tickers = []
        by_id = {t.get("exchange_id"): t for t in tickers
                 if isinstance(t, dict)}
        rows = []
        for ex in exchanges:
            t = by_id.get(ex.get("id"), {})
            rows.append({
                "id": ex.get("id"), "name": ex.get("name"),
                "quote_currency": ex.get("quote_currency"),
                "capabilities": ex.get("capabilities", {}),
                "public_endpoint": ex.get("public_endpoint"),
                "note": ex.get("note", ""),
                "price": t.get("price"),
                "currency": t.get("currency") or ex.get("quote_currency"),
                "source": t.get("source", "fallback"),
                "price_note": t.get("note", ""),
                "ts": t.get("ts"),
            })
        self._json(200, {"exchanges": rows, "count": len(rows),
                         "paper_trading_only": True})

    def _sse(self):
        """5秒ごとに状態の要約を送る。外部価格取得はしない。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:
                with self.app.lock:
                    payload = self.app.summary_payload()
                line = "data: " + json.dumps(payload, ensure_ascii=False)
                self.wfile.write((line + "\n\n").encode("utf-8"))
                self.wfile.flush()
                time.sleep(5)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # 切断時は静かに終了

    # ---- POST（操作系: 管理トークン＋レート制限） ----
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if not self.app.allow_post(self.client_address[0]):
                self._error(429, "操作が多すぎます。少し待ってください")
                return
            if not self._require_admin():
                return
            body, err = self._read_json_body()
            if err:
                self._error(400, err)
                return
            handler = {
                "/api/start": self._post_start,
                "/api/stop": self._post_stop,
                "/api/tick": self._post_tick,
                "/api/strategy": self._post_strategy,
                "/api/emergency": self._post_emergency,
                "/api/reset": self._post_reset,
                "/api/settings": self._post_settings,
            }.get(path)
            if handler is None:
                self._error(404, "見つかりません")
                return
            handler(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            try:
                self._error(500, f"サーバー内部エラー（{type(exc).__name__}）")
            except Exception:
                pass

    def _ok_state(self, extra=None):
        with self.app.lock:
            payload = {"ok": True, "state": self.app.state_payload()}
        if extra:
            payload.update(extra)
        self._json(200, payload)

    def _post_start(self, body):
        started = self.app.start_bot()
        self._ok_state({"started": started,
                        "message": "仮想売買Botを開始しました" if started
                                   else "すでに稼働中です"})

    def _post_stop(self, body):
        stopped = self.app.stop_bot()
        self._ok_state({"stopped": stopped,
                        "message": "仮想売買Botを停止しました" if stopped
                                   else "すでに停止中です"})

    def _post_tick(self, body):
        offline = body.get("offline", False)
        if not isinstance(offline, bool):
            self._error(400, "offlineはtrue/falseで指定してください")
            return
        app = self.app
        with app.lock:
            wait = MIN_TICK_INTERVAL - (time.time() - app.last_tick_at)
            if not offline and wait > 0:
                self._error(429, f"価格取得は{MIN_TICK_INTERVAL}秒間隔までです"
                                 f"（あと約{math.ceil(wait)}秒）")
                return
            result = app.do_tick(offline=offline)
        self._ok_state({"result": result})

    def _post_strategy(self, body):
        name = body.get("strategy")
        if name not in STRATEGY_LABELS:
            self._error(400, "strategyは7種のいずれかを指定してください")
            return
        app = self.app
        with app.lock:
            app.engine.set_strategy(name)
            app.cfg["strategy"] = name
            app.save()
        self._ok_state({"message": f"戦略を「{STRATEGY_LABELS[name]}」"
                                   "に切り替えました"})

    def _post_emergency(self, body):
        app = self.app
        with app.lock:
            app.engine.emergency_stop()
            app.stop_bot()
            app.save()
        self._ok_state({"message": "緊急停止しました（仮想売買も止まります）"})

    def _post_reset(self, body):
        clear = body.get("clear", False)
        if not isinstance(clear, bool):
            self._error(400, "clearはtrue/falseで指定してください")
            return
        app = self.app
        with app.lock:
            if clear:
                old = app.engine
                fresh = PaperEngine(app.cfg, old.strategy_name)
                # 価格の文脈だけ引き継ぎ、残高・履歴は初期化する
                fresh.last_price = old.last_price
                fresh.price_history = list(old.price_history[-200:])
                fresh.mode, fresh.mode_note = old.mode, old.mode_note
                fresh.last_decision = "仮想残高と履歴を初期化しました"
                app.engine = fresh
                message = "停止を解除し、仮想残高と履歴を初期化しました"
            else:
                app.engine.reset_halt()
                message = "停止状態を解除しました"
            app.save()
        self._ok_state({"message": message})

    def _post_settings(self, body):
        updates = {}
        if "order_amount_jpy" in body:
            val = body["order_amount_jpy"]
            if (isinstance(val, bool) or not isinstance(val, (int, float))
                    or not math.isfinite(val)
                    or not 1000 <= val <= 10_000_000):
                self._error(400, "order_amount_jpyは1,000〜10,000,000円の"
                                 "範囲で指定してください")
                return
            updates["order_amount_jpy"] = float(val)
        if "tick_interval_seconds" in body:
            val = body["tick_interval_seconds"]
            if (isinstance(val, bool) or not isinstance(val, (int, float))
                    or not math.isfinite(val) or not 1 <= val <= 3600):
                self._error(400, "tick_interval_secondsは1〜3600秒の範囲で"
                                 "指定してください")
                return
            # 価格取得間隔の下限10秒に丸める
            updates["tick_interval_seconds"] = max(MIN_TICK_INTERVAL, val)
        if not updates:
            self._error(400, "order_amount_jpy か tick_interval_seconds を"
                             "指定してください")
            return
        app = self.app
        with app.lock:
            app.cfg.update(updates)
            if getattr(app.engine, "cfg", None) is not app.cfg:
                app.engine.cfg.update(updates)
            app.save()
        self._ok_state({"settings": updates,
                        "message": "設定を更新しました"})


# ---------------------------------------------------------------- PWA資産
MANIFEST_JSON = json.dumps({
    "name": "自動売買BOT v2（仮想売買）",
    "short_name": "仮想BOT",
    "description": "仮想売買専用ダッシュボード。実弾注文は出ません。",
    "lang": "ja",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#10141c",
    "theme_color": "#10141c",
    "icons": [{"src": "/icon.svg", "sizes": "any",
               "type": "image/svg+xml", "purpose": "any"}],
}, ensure_ascii=False)

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
<rect width="512" height="512" rx="96" fill="#10141c"/>
<polyline points="64,368 176,272 256,320 448,128" fill="none"
 stroke="#4cc38a" stroke-width="36" stroke-linecap="round"
 stroke-linejoin="round"/>
<circle cx="448" cy="128" r="30" fill="#4cc38a"/>
<text x="256" y="464" font-size="64" fill="#e8ecf3" text-anchor="middle"
 font-family="sans-serif">仮想</text>
</svg>
"""

# シェル（画面）だけキャッシュし、/api/ は一切キャッシュしない
SERVICE_WORKER_JS = """
const CACHE = "paper-bot-shell-v1";
const SHELL = ["/", "/manifest.webmanifest", "/icon.svg"];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL))
    .then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return;
  e.respondWith(
    fetch(e.request).then((res) => {
      if (SHELL.includes(url.pathname)) {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy));
      }
      return res;
    }).catch(() => caches.match(e.request))
  );
});
"""


# ---------------------------------------------------------------- 画面
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#10141c">
<title>自動売買BOT v2（仮想売買専用）</title>
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<style>
:root{--bg:#10141c;--card:#171d29;--card2:#1d2536;--text:#e8ecf3;
--muted:#9aa7bd;--accent:#4cc38a;--warn:#e5a13d;--danger:#e5484d;
--border:#2a3448}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font-family:-apple-system,"Hiragino Kaku Gothic ProN","Noto Sans JP",
sans-serif;line-height:1.55}
.wrap{max-width:1080px;margin:0 auto;padding:16px}
.banner{background:#3a2c12;border:1px solid var(--warn);color:#ffd9a0;
border-radius:12px;padding:12px 16px;font-weight:700;margin-bottom:16px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--muted);font-size:13px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
gap:12px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--border);
border-radius:14px;padding:14px 16px;margin-bottom:16px}
.grid .card{margin-bottom:0}
.label{color:var(--muted);font-size:12px}
.value{font-size:22px;font-weight:700;word-break:break-all}
.small{font-size:13px;color:var(--muted)}
.pos{color:var(--accent)} .neg{color:var(--danger)}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;
font-size:12px;font-weight:700;background:var(--card2);
border:1px solid var(--border)}
.badge.live{color:var(--accent)} .badge.sample{color:var(--warn)}
.badge.run{color:var(--accent)} .badge.stop{color:var(--muted)}
.badge.halt{color:var(--danger)}
h2{font-size:16px;margin:0 0 12px}
.btns{display:flex;flex-wrap:wrap;gap:8px}
button{background:var(--card2);color:var(--text);border:1px solid
var(--border);border-radius:10px;padding:10px 16px;font-size:14px;
cursor:pointer;min-height:44px}
button:hover{border-color:var(--accent)}
button:disabled{opacity:.45;cursor:default}
button.primary{background:var(--accent);color:#0b1510;font-weight:700;
border-color:var(--accent)}
button.danger{background:var(--danger);color:#fff;font-weight:700;
border-color:var(--danger)}
select,input{background:var(--card2);color:var(--text);
border:1px solid var(--border);border-radius:10px;padding:10px 12px;
font-size:14px;min-height:44px;max-width:100%}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 6px;border-bottom:1px solid var(--border);
text-align:right;white-space:nowrap}
th{color:var(--muted);font-weight:600}
td:first-child,th:first-child{text-align:left;white-space:normal}
.scroll{overflow-x:auto}
canvas{width:100%;height:180px;display:block}
#msg{min-height:22px;font-size:14px;margin:8px 0}
.ok-dot{color:var(--accent)} .ng-dot{color:var(--danger)}
a{color:var(--accent)}
@media (max-width:560px){.value{font-size:18px}h1{font-size:19px}
.wrap{padding:12px}button{flex:1 1 auto}}
</style>
</head>
<body>
<div class="wrap">
<div class="banner">仮想売買専用・実弾注文は出ません・利益を保証するものではありません</div>
<h1>自動売買BOT v2 ダッシュボード</h1>
<div class="sub">仮想通貨の仮想売買（ペーパートレード）です。実際の注文・送金は一切行いません。</div>

<div class="grid">
<div class="card"><div class="label">現在価格（BTC/JPY想定）</div>
<div class="value" id="price">-</div>
<div class="small"><span class="badge" id="modeBadge">-</span>
<span id="modeNote"></span></div></div>
<div class="card"><div class="label">仮想資産（評価額）</div>
<div class="value" id="equity">-</div>
<div class="small" id="pnl">-</div></div>
<div class="card"><div class="label">仮想現金</div>
<div class="value" id="cash">-</div>
<div class="small" id="initialCash"></div></div>
<div class="card"><div class="label">保有数量</div>
<div class="value" id="qty">-</div>
<div class="small" id="avgCost"></div></div>
<div class="card"><div class="label">確定損益 / 手数料合計</div>
<div class="value" id="realized">-</div>
<div class="small" id="fees"></div></div>
<div class="card"><div class="label">Bot状態</div>
<div class="value"><span class="badge stop" id="botBadge">停止中</span></div>
<div class="small" id="haltNote"></div></div>
</div>

<div class="card">
<h2>操作</h2>
<div class="row">
<label class="small" for="strategySelect">戦略</label>
<select id="strategySelect"></select>
<button id="strategyBtn">戦略を切り替える</button>
</div>
<div class="btns">
<button class="primary" id="startBtn">開始</button>
<button id="stopBtn">停止</button>
<button id="tickBtn">今すぐチェック</button>
<button id="tickOfflineBtn">今すぐチェック（合成価格）</button>
<button class="danger" id="emergencyBtn">緊急停止</button>
<button id="resetBtn">停止解除</button>
<button id="clearBtn">残高・履歴を初期化</button>
</div>
<div id="msg" role="status"></div>
<div class="row">
<label class="small" for="tokenInput">管理トークン</label>
<input id="tokenInput" type="password" autocomplete="off"
 placeholder="操作に必要な場合のみ入力（このタブ内だけ保持）" size="32">
<button id="tokenBtn">保存</button>
</div>
<div class="small">トークンは sessionStorage にだけ保持し、操作リクエストの
ヘッダで送ります。取引所のAPIキーは入力も保存もしません。</div>
<div class="row">
<label class="small" for="orderAmount">1回の注文額（円）</label>
<input id="orderAmount" type="number" min="1000" max="10000000" step="1000">
<label class="small" for="tickInterval">チェック間隔（秒・最低10）</label>
<input id="tickInterval" type="number" min="10" max="3600" step="5">
<button id="settingsBtn">設定を更新</button>
</div>
</div>

<div class="card">
<h2>直近の判断理由</h2>
<div id="lastDecision">-</div>
<div class="small" id="updatedAt"></div>
</div>

<div class="card"><h2>価格チャート</h2>
<canvas id="priceChart"></canvas></div>
<div class="card"><h2>仮想資産の推移</h2>
<canvas id="equityChart"></canvas></div>

<div class="card">
<h2>安全装置の状態</h2>
<div class="scroll"><table><thead><tr>
<th>装置</th><th>現在値</th><th>上限・条件</th><th>状態</th>
</tr></thead><tbody id="safetyBody"></tbody></table></div>
<div class="small" id="safetyEvents"></div>
</div>

<div class="card">
<h2>取引履歴（直近20件・仮想）</h2>
<div class="scroll"><table><thead><tr>
<th>日時</th><th>売買</th><th>価格</th><th>数量</th><th>金額</th>
<th>確定損益</th><th>理由</th>
</tr></thead><tbody id="tradesBody"></tbody></table></div>
<div class="small" id="tradesTotal"></div>
</div>

<div class="card">
<h2>バックテスト（合成サンプルデータ）</h2>
<div class="row">
<select id="backtestSelect"></select>
<button id="backtestBtn">バックテスト実行</button>
<a href="/api/trades.csv">取引CSV</a>
<a href="/api/equity.csv">資産推移CSV</a>
</div>
<div class="small">CSVは直近のバックテスト結果（未実行なら現在の仮想売買）です。
合成データの結果は実際の成績ではありません。</div>
<div id="backtestResult" style="margin-top:10px"></div>
<canvas id="backtestChart"></canvas>
</div>

<div class="card">
<h2>取引所一覧（価格は公開情報・注文はしません）</h2>
<div class="row"><button id="exchangesBtn">価格を更新</button>
<span class="small" id="exchangesNote"></span></div>
<div class="scroll"><table><thead><tr>
<th>取引所</th><th>価格</th><th>通貨</th><th>取得</th>
<th>成行</th><th>OHLCV</th><th>板</th><th>テストネット</th>
</tr></thead><tbody id="exchangesBody"></tbody></table></div>
</div>

<div class="small">この画面はホーム画面に追加できます（PWA対応）。
Bot停止中は外部へ価格を取りに行かないため、表示は最後の状態のままです。</div>
</div>
"""

DASHBOARD_HTML += """<script>
"use strict";
const $ = (id) => document.getElementById(id);
const yen = (v) => v == null ? "-" :
  Math.round(v).toLocaleString("ja-JP") + "円";
const num = (v, d) => v == null ? "-" :
  Number(v).toLocaleString("ja-JP",
    {minimumFractionDigits: d, maximumFractionDigits: d});
const dt = (ts) => ts ? new Date(ts * 1000).toLocaleString("ja-JP") : "-";
let lastState = null;

function token() { return sessionStorage.getItem("adminToken") || ""; }
function headers(json) {
  const h = {};
  if (json) h["Content-Type"] = "application/json";
  if (token()) h["X-Admin-Token"] = token();
  return h;
}
function showMsg(text, isError) {
  const el = $("msg");
  el.textContent = text;
  el.style.color = isError ? "var(--danger)" : "var(--accent)";
}
async function api(path, options) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}
async function post(path, body) {
  const data = await api(path, {method: "POST", headers: headers(true),
    body: JSON.stringify(body || {})});
  if (data.state) render(data.state);
  showMsg(data.message || "完了しました", false);
  return data;
}
function guard(fn) {
  return async () => {
    try { await fn(); }
    catch (e) { showMsg(e.message, true); }
  };
}

function cell(row, text) {
  const td = document.createElement("td");
  td.textContent = text == null ? "-" : String(text);
  row.appendChild(td);
  return td;
}

function drawChart(canvas, points, color) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  const vals = points.map((p) => p.value).filter((v) => v != null);
  ctx.fillStyle = "#9aa7bd"; ctx.font = "12px sans-serif";
  if (vals.length < 2) {
    ctx.fillText("データがまだ少ないです", 8, 20);
    return;
  }
  let min = Math.min(...vals), max = Math.max(...vals);
  if (min === max) { min *= 0.999; max *= 1.001; }
  const pad = 8, top = 18, bottom = h - 18;
  ctx.fillText(num(max, 0), pad, 12);
  ctx.fillText(num(min, 0), pad, h - 4);
  ctx.beginPath();
  points.forEach((p, i) => {
    const x = pad + (w - pad * 2) * i / (points.length - 1);
    const y = top + (bottom - top) * (1 - (p.value - min) / (max - min));
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.stroke();
}

function render(s) {
  lastState = s;
  $("price").textContent = yen(s.price);
  const badge = $("modeBadge");
  badge.textContent = s.mode === "live" ? "実価格" : "合成価格";
  badge.className = "badge " + (s.mode === "live" ? "live" : "sample");
  $("modeNote").textContent = s.mode_note || "";
  $("equity").textContent = yen(s.equity);
  const pnl = $("pnl");
  pnl.textContent = "損益 " + yen(s.pnl_jpy) +
    "（" + (s.pnl_pct >= 0 ? "+" : "") + num(s.pnl_pct, 2) + "%）";
  pnl.className = "small " + (s.pnl_jpy >= 0 ? "pos" : "neg");
  $("cash").textContent = yen(s.cash);
  $("initialCash").textContent = "初期資金 " + yen(s.initial_cash);
  $("qty").textContent = num(s.qty, 8) + " BTC";
  $("avgCost").textContent = s.qty > 0 ?
    "平均取得価格 " + yen(s.avg_cost) : "保有なし";
  $("realized").textContent = yen(s.realized_pnl);
  $("fees").textContent = "手数料合計 " + yen(s.total_fees);
  const bot = $("botBadge");
  if (s.emergency_stopped || s.halted) {
    bot.textContent = "安全停止中"; bot.className = "badge halt";
  } else if (s.bot_running) {
    bot.textContent = "稼働中"; bot.className = "badge run";
  } else {
    bot.textContent = "停止中"; bot.className = "badge stop";
  }
  $("haltNote").textContent = s.halt_reason || "";
  $("lastDecision").textContent = s.last_decision || "-";
  $("updatedAt").textContent = "更新 " + dt(s.server_time) +
    " / 戦略: " + (s.strategy_label || s.strategy);
  if (document.activeElement !== $("strategySelect"))
    $("strategySelect").value = s.strategy;
  if (document.activeElement !== $("orderAmount") && s.order_amount_jpy)
    $("orderAmount").value = s.order_amount_jpy;
  if (document.activeElement !== $("tickInterval"))
    $("tickInterval").value = s.tick_interval_seconds;

  const sb = $("safetyBody"); sb.replaceChildren();
  (s.safety || []).forEach((item) => {
    const tr = document.createElement("tr");
    cell(tr, item.name); cell(tr, item.value); cell(tr, item.limit);
    const st = cell(tr, item.ok ? "● 正常" : "● 停止条件");
    st.className = item.ok ? "ok-dot" : "ng-dot";
    sb.appendChild(tr);
  });
  $("safetyEvents").textContent = (s.safety_events || []).length ?
    "直近の安全イベント: " + s.safety_events.map(
      (e) => dt(e.ts) + " " + (e.reason || "")).join(" / ") : "";

  const tb = $("tradesBody"); tb.replaceChildren();
  (s.trades || []).forEach((t) => {
    const tr = document.createElement("tr");
    cell(tr, dt(t.ts));
    cell(tr, t.action === "buy" ? "買い" : "売り");
    cell(tr, yen(t.price));
    cell(tr, num(t.qty, 8));
    cell(tr, yen(t.gross_jpy));
    cell(tr, t.action === "sell" ? yen(t.realized_pnl_jpy) : "-");
    cell(tr, t.reason).style.whiteSpace = "normal";
    tb.appendChild(tr);
  });
  if (!(s.trades || []).length) {
    const tr = document.createElement("tr");
    cell(tr, "まだ取引はありません");
    tb.appendChild(tr);
  }
  $("tradesTotal").textContent = "取引合計 " + s.trades_total + "件（仮想）";

  drawChart($("priceChart"),
    (s.price_history || []).map((p) => ({value: p.price})), "#4cc38a");
  drawChart($("equityChart"),
    (s.equity_history || []).map((p) => ({value: p.equity})), "#6ea8fe");
}

async function refresh() {
  render(await api("/api/state", {headers: headers(false)}));
}

async function loadStrategies() {
  const data = await api("/api/strategies", {headers: headers(false)});
  [$("strategySelect"), $("backtestSelect")].forEach((sel) => {
    sel.replaceChildren();
    data.strategies.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.id; opt.textContent = s.label;
      sel.appendChild(opt);
    });
    sel.value = data.current;
  });
}

async function loadExchanges() {
  const data = await api("/api/exchanges", {headers: headers(false)});
  const tb = $("exchangesBody"); tb.replaceChildren();
  const mark = (v) => v ? "○" : "×";
  data.exchanges.forEach((ex) => {
    const tr = document.createElement("tr");
    cell(tr, ex.name);
    cell(tr, ex.price == null ? "-" : num(ex.price, 0));
    cell(tr, ex.currency);
    const src = cell(tr, ex.source === "live" ? "実価格" : "代替値");
    src.className = ex.source === "live" ? "ok-dot" : "";
    const cap = ex.capabilities || {};
    cell(tr, mark(cap.market_order));
    cell(tr, mark(cap.ohlcv));
    cell(tr, mark(cap.orderbook));
    cell(tr, mark(cap.testnet));
    tb.appendChild(tr);
  });
  $("exchangesNote").textContent = data.count + "取引所 / 更新 " +
    new Date().toLocaleTimeString("ja-JP") +
    "（代替値は実価格が取れないときの参考値です）";
}

async function runBacktest() {
  const strategy = $("backtestSelect").value;
  showMsg("バックテスト実行中です", false);
  const data = await api("/api/backtest?strategy=" +
    encodeURIComponent(strategy), {headers: headers(false)});
  const s = data.summary;
  const box = $("backtestResult"); box.replaceChildren();
  const lines = [
    s.strategy_label + " / " + s.data_note,
    "期間 " + s.bars + "本 / 初期 " + yen(s.initial_cash_jpy) +
      " → 最終 " + yen(s.final_equity_jpy) + "（" +
      (s.return_pct >= 0 ? "+" : "") + num(s.return_pct, 2) + "%）",
    "取引 " + s.trades + "件（買い" + s.buys + " / 売り" + s.sells +
      "）勝率 " + (s.win_rate_pct == null ? "-" : num(s.win_rate_pct, 1) + "%"),
    "確定損益 " + yen(s.realized_pnl_jpy) + " / 手数料 " +
      yen(s.total_fees_jpy) + " / 最大ドローダウン " +
      num(s.max_drawdown_pct, 2) + "%",
    s.halted ? "安全装置で停止: " + s.halt_reason : "安全装置の停止なし",
  ];
  lines.forEach((line) => {
    const div = document.createElement("div");
    div.textContent = line;
    box.appendChild(div);
  });
  drawChart($("backtestChart"),
    data.equity_history.map((p) => ({value: p.equity})), "#e5a13d");
  showMsg("バックテストが終わりました", false);
}

$("startBtn").onclick = guard(() => post("/api/start"));
$("stopBtn").onclick = guard(() => post("/api/stop"));
$("tickBtn").onclick = guard(() => post("/api/tick", {offline: false}));
$("tickOfflineBtn").onclick =
  guard(() => post("/api/tick", {offline: true}));
$("strategyBtn").onclick = guard(() =>
  post("/api/strategy", {strategy: $("strategySelect").value}));
$("emergencyBtn").onclick = guard(async () => {
  if (confirm("緊急停止します。仮想売買Botも止まります。よいですか"))
    await post("/api/emergency");
});
$("resetBtn").onclick = guard(() => post("/api/reset", {clear: false}));
$("clearBtn").onclick = guard(async () => {
  if (confirm("仮想残高と取引履歴を初期化します。よいですか"))
    await post("/api/reset", {clear: true});
});
$("settingsBtn").onclick = guard(() => post("/api/settings", {
  order_amount_jpy: Number($("orderAmount").value),
  tick_interval_seconds: Number($("tickInterval").value),
}));
$("tokenBtn").onclick = () => {
  const v = $("tokenInput").value.trim();
  if (v) sessionStorage.setItem("adminToken", v);
  else sessionStorage.removeItem("adminToken");
  $("tokenInput").value = "";
  showMsg(v ? "トークンをこのタブに保存しました" : "トークンを消しました",
    false);
  guard(refresh)();
};
$("backtestBtn").onclick = guard(runBacktest);
$("exchangesBtn").onclick = guard(loadExchanges);
window.addEventListener("resize", () => { if (lastState) render(lastState); });

// SSEで自動更新。失敗したら5秒ポーリングへ切り替える
let sseCount = 0, polling = null;
function startPolling() {
  if (polling) return;
  polling = setInterval(() => guard(refresh)(), 5000);
}
function startSse() {
  if (token()) { startPolling(); return; }  // EventSourceはヘッダを送れない
  let es;
  try { es = new EventSource("/api/events"); }
  catch (e) { startPolling(); return; }
  es.onmessage = (ev) => {
    try {
      const s = JSON.parse(ev.data);
      if (lastState) {
        render(Object.assign({}, lastState, s));
        if (++sseCount % 6 === 0) guard(refresh)();  // 30秒ごとに全体更新
      }
    } catch (e) { /* 壊れたイベントは無視 */ }
  };
  es.onerror = () => { es.close(); startPolling(); };
}

(async () => {
  try {
    await loadStrategies();
    await refresh();
    startSse();
    guard(loadExchanges)();
  } catch (e) {
    showMsg("読み込みに失敗しました: " + e.message +
      "（閲覧にトークンが必要な設定かもしれません）", true);
    startPolling();
  }
  if ("serviceWorker" in navigator)
    navigator.serviceWorker.register("/sw.js").catch(() => {});
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- 起動
def run_server(cfg, host, port):
    app = AppState(cfg)
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.app_state = app
    httpd.daemon_threads = True
    print(f"仮想売買ダッシュボード: http://{host}:{port}/ "
          f"（実弾注文は出ません）", flush=True)
    if not _admin_token():
        print("注意: AUTOTRADER_ADMIN_TOKEN 未設定のため、操作は"
              "ループバック接続のみ許可します", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop_bot()
        with app.lock:
            app.save()
        httpd.server_close()


if __name__ == "__main__":
    _cfg = load_config()
    # RailwayはPORTを渡す。その場合は外部から届くよう0.0.0.0で待つ
    _port = int(os.environ.get("PORT") or _cfg.get("port", 8765))
    _host = os.environ.get("HOST") or (
        "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    run_server(_cfg, _host, _port)
