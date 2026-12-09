import json
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import models
from app.database import Base, engine, get_db
from app.config import settings
from app.schemas import BacktestRequest, IndicatorsRequest, MarketAnalysisRequest, SavedSimulation, SimulationRequest
from app.services.ai_analyst import explain_market_metrics
from app.services.backtest import Candle, run_sma_backtest
from app.services.indicators import atr, bollinger_bands, macd, rsi, sma
from app.services.market_data import fetch_kraken_ohlc, generate_demo_candles
from app.services.market_storage import get_market_candles, save_market_candles
from app.services.simulation import simulate_scenario


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="Automated Trading Bot",
    description="Market analysis and paper-simulation development platform.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#171d23">
<title>Automated Trading Bot</title>
<style>
:root{color-scheme:dark;--bg:#151a20;--panel:#1d252d;--panel2:#222c35;--line:#34414c;--text:#e7edf1;--muted:#9baab5;--accent:#8bd5ca;--good:#8bd5a8;--bad:#e69b9b;--radius:13px}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
button,input,select{font:inherit}button{cursor:pointer;border:1px solid var(--line);border-radius:9px;background:#29343e;color:var(--text);padding:9px 13px}button:hover{border-color:var(--accent)}button.primary{background:#29423f;border-color:#456d66;color:#c7f2e9}button:disabled{opacity:.45;cursor:not-allowed}
.app{display:grid;grid-template-columns:220px minmax(0,1fr);min-height:100vh}.side{background:#192027;border-right:1px solid var(--line);padding:24px 16px;position:sticky;top:0;height:100vh}.brand{font-size:15px;font-weight:750;letter-spacing:.02em;margin:0 8px 5px}.subbrand{color:var(--muted);font-size:11px;margin:0 8px 28px}.nav{display:grid;gap:6px}.nav a{color:var(--muted);text-decoration:none;padding:10px 12px;border-radius:8px}.nav a.active,.nav a:hover{background:#29343e;color:var(--text)}.mode{margin:28px 5px 0;padding:12px;border:1px solid var(--line);border-radius:10px;color:var(--accent);font-size:12px}
main{width:100%;max-width:1440px;padding:28px clamp(16px,3vw,42px);margin:auto}.top{display:flex;align-items:center;justify-content:space-between;gap:14px;margin-bottom:24px}.eyebrow{color:var(--accent);font-size:11px;font-weight:700;letter-spacing:.12em}.top h1{font-size:25px;margin:3px 0}.muted{color:var(--muted)}.actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-bottom:18px}.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:18px;min-width:0}.metric-label{color:var(--muted);font-size:12px}.metric{font-size:25px;font-weight:700;margin-top:5px;overflow-wrap:anywhere}.section{margin:26px 0 12px;display:flex;align-items:end;justify-content:space-between;gap:12px}.section h2{font-size:17px;margin:0}.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.field{background:#141a20;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px;min-width:130px}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:left;padding:11px 10px;border-bottom:1px solid var(--line)}th{font-size:11px;color:var(--muted);font-weight:600}td{font-size:13px}tbody tr:hover{background:#242e37}.link{color:var(--accent);background:none;border:0;padding:0;text-align:left}.tag{display:inline-block;border:1px solid #456d66;color:var(--accent);border-radius:20px;padding:2px 8px;font-size:11px}.empty,.error{padding:22px;text-align:center;color:var(--muted)}.error{color:var(--bad)}.detail-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.detail-box{background:var(--panel2);padding:12px;border-radius:9px;min-width:0}.detail-box small{display:block;color:var(--muted);margin-bottom:3px}.explanation{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--panel2);padding:15px;border-radius:9px;margin-top:12px}.compare-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}.notice{font-size:12px;color:var(--muted);margin-top:10px}.hidden{display:none!important}.status{font-size:12px;color:var(--muted)}.positive{color:var(--good)}.negative{color:var(--bad)}
@media(max-width:760px){.app{display:block}.side{position:static;height:auto;padding:14px 16px;border-right:0;border-bottom:1px solid var(--line)}.brand{display:inline-block;margin:0 12px 0 0}.subbrand{display:inline-block;margin:0}.nav{display:flex;overflow:auto;margin-top:12px}.nav a{white-space:nowrap;padding:7px 10px}.mode{display:none}main{padding:20px 14px}.grid{grid-template-columns:1fr 1fr}.grid .card:last-child{grid-column:1/-1}.top{align-items:flex-start;flex-direction:column}.detail-grid,.compare-grid{grid-template-columns:1fr}.section{align-items:flex-start;flex-direction:column}}
@media(max-width:420px){.grid{grid-template-columns:1fr}.grid .card:last-child{grid-column:auto}.metric{font-size:22px}}
</style>
</head>
<body>
<div class="app">
<aside class="side">
  <div class="brand">Automated Trading Bot</div><div class="subbrand">MARKET ANALYSIS CONSOLE</div>
  <nav class="nav"><a class="active" href="#overview">概要</a><a href="#history">分析履歴</a><a href="#compare">比較</a></nav>
  <div class="mode">● SIMULATION MODE<br><span class="muted">公開データ・学習用分析のみ</span></div>
</aside>
<main>
<header class="top">
  <div><div class="eyebrow">MARKET WORKSPACE</div><h1>分析ダッシュボード</h1><div class="status" id="health">システム状態を確認中…</div></div>
  <div class="actions"><button id="refresh" class="primary">↻ 更新</button><a href="/docs" style="color:var(--accent)">API Docs ↗</a></div>
</header>
<section id="overview">
  <div class="grid">
    <div class="card"><div class="metric-label">保存済み分析</div><div class="metric" id="total">—</div></div>
    <div class="card"><div class="metric-label">表示中の銘柄</div><div class="metric" id="symbol-count">—</div></div>
    <div class="card"><div class="metric-label">最新の分析</div><div class="metric" id="latest">—</div></div>
  </div>
</section>
<section id="history">
  <div class="section"><div><div class="eyebrow">RECORDS</div><h2>分析履歴</h2></div>
    <div class="toolbar"><input class="field" id="filter" maxlength="20" placeholder="銘柄で絞り込み (例 XBTUSD)"><button id="apply-filter">適用</button><button id="clear-filter">解除</button></div>
  </div>
  <div class="card table-wrap"><table><thead><tr><th>ID</th><th>日時</th><th>銘柄</th><th>分析時価格</th><th>変動率</th><th>モデル</th><th>詳細</th></tr></thead><tbody id="history-body"><tr><td colspan="7" class="empty">読み込み中…</td></tr></tbody></table><div class="notice">最大200件を取得します。詳細から価格スナップショット照合を実行できます。</div></div>
</section>
<section id="detail-section" class="hidden">
  <div class="section"><div><div class="eyebrow">ANALYSIS DETAIL</div><h2>分析詳細 <span id="detail-id" class="muted"></span></h2></div><button id="close-detail">閉じる</button></div>
  <div class="card"><div class="detail-grid" id="detail-metrics"></div><h3>AIによる説明</h3><div id="explanation" class="explanation"></div>
  <div class="section"><h2>公開市場データとの価格照合</h2><div class="toolbar"><select id="market-interval" class="field"><option value="1">1分足</option><option value="5">5分足</option><option value="15">15分足</option><option value="30">30分足</option><option value="60" selected>1時間足</option><option value="240">4時間足</option><option value="1440">日足</option></select><button id="market-check">保存済みデータと照合</button></div></div>
  <div id="market-result" class="notice">照合結果はここに表示されます。</div>
  </div>
</section>
<section id="compare">
  <div class="section"><div><div class="eyebrow">COMPARISON</div><h2>分析結果を比較</h2></div></div>
  <div class="card">
    <div class="toolbar"><label>銘柄 <select id="compare-symbol" class="field"><option value="">履歴から選択</option></select></label><label>1件目 <select id="first-id" class="field"><option value="">選択</option></select></label><label>2件目 <select id="second-id" class="field"><option value="">選択</option></select></label><button id="compare-button" class="primary">比較する</button></div>
    <div class="notice">同一銘柄の保存済み分析2件を比較します。比較対象が2件未満の銘柄は選択できません。</div>
    <div id="compare-result" class="hidden"></div>
  </div>
</section>
<footer class="notice" style="margin:28px 0">この画面は市場データの閲覧・AI分析履歴・仮想検証用です。取引所口座への接続、注文、入出金、実資金の運用は行いません。</footer>
</main>
</div>
<script>
const $ = (id) => document.getElementById(id);
let records = [];
let selectedRecord = null;
const fmt = (value, digits=2) => value === null || value === undefined ? "—" : Number(value).toLocaleString("ja-JP",{maximumFractionDigits:digits});
const dateFmt = value => value ? new Date(value).toLocaleString("ja-JP") : "—";
const node = (tag, text, cls) => { const el=document.createElement(tag); if(text!==undefined) el.textContent=text; if(cls) el.className=cls; return el; };
async function api(path) {
  const response = await fetch(path,{headers:{Accept:"application/json"}});
  const data = await response.json().catch(()=>({detail:"応答を読み取れません"}));
  if(!response.ok) throw new Error(data.detail || "API request failed ("+response.status+")");
  return data;
}
function showError(target,message){$(target).replaceChildren(node("div",message,"error"));}
async function loadHealth(){
  try{const h=await api("/health");$("health").textContent="● "+h.status+" / "+h.mode;$("health").style.color="var(--good)";}
  catch(e){$("health").textContent="● API接続エラー: "+e.message;$("health").style.color="var(--bad)";}
}
async function loadHistory(){
  const symbol=$("filter").value.trim().toUpperCase();
  const path="/api/analysis/history?limit=200"+(symbol?"&symbol="+encodeURIComponent(symbol):"");
  $("history-body").replaceChildren(Object.assign(node("tr"),{ }));
  try{
    const data=await api(path); records=data.items||[];
    $("total").textContent=fmt(data.count,0);
    $("symbol-count").textContent=fmt(new Set(records.map(r=>r.symbol)).size,0);
    $("latest").textContent=records.length?dateFmt(records[0].created_at):"データなし";
    renderHistory(); populateCompare();
  }catch(e){showError("history-body",e.message);}
}
function renderHistory(){
  const body=$("history-body");body.replaceChildren();
  if(!records.length){const tr=node("tr");const td=node("td","保存済みの分析はありません。","empty");td.colSpan=7;tr.append(td);body.append(tr);return;}
  for(const r of records){
    const tr=node("tr");
    [r.id,dateFmt(r.created_at),r.symbol,fmt(r.last_price,8),fmt(r.change_pct)+"%",r.model||"—"].forEach(v=>tr.append(node("td",String(v))));
    const td=node("td");const b=node("button","詳細","link");b.addEventListener("click",()=>openDetail(r.id));td.append(b);tr.append(td);body.append(tr);
  }
}
async function openDetail(id){
  try{
    const r=await api("/api/analysis/history/"+encodeURIComponent(id));selectedRecord=r;
    $("detail-id").textContent="#"+r.id;$("detail-section").classList.remove("hidden");
    const metrics=[["日時",dateFmt(r.created_at)],["銘柄",r.symbol],["分析時価格",fmt(r.last_price,8)],["変動率",fmt(r.change_pct)+"%"],["出来高",fmt(r.volume,4)],["AIモデル",r.model||"—"]];
    const box=$("detail-metrics");box.replaceChildren();
    for(const [k,v] of metrics){const d=node("div",undefined,"detail-box");d.append(node("small",k),node("strong",v));box.append(d);}
    $("explanation").textContent=r.explanation||"説明は保存されていません。";
    const indicators=node("div",undefined,"detail-box");indicators.append(node("small","保存された指標"));
    for(const [k,v] of Object.entries(r.indicators||{})){indicators.append(node("div",k+": "+fmt(v,6)));}
    box.append(indicators);$("market-result").textContent="照合結果はここに表示されます。";
    $("detail-section").scrollIntoView({behavior:"smooth",block:"start"});
  }catch(e){alert("詳細を取得できません: "+e.message);}
}
function populateCompare(){
  const symbols=[...new Set(records.map(r=>r.symbol))].filter(s=>records.filter(r=>r.symbol===s).length>=2);
  const select=$("compare-symbol");const previous=select.value;select.replaceChildren(new Option("銘柄を選択",""));
  symbols.forEach(s=>select.add(new Option(s,s)));
  if(symbols.includes(previous))select.value=previous;
  updateCompareOptions();
}
function updateCompareOptions(){
  const symbol=$("compare-symbol").value;const matching=records.filter(r=>r.symbol===symbol);
  for(const id of ["first-id","second-id"]){const el=$(id),old=el.value;el.replaceChildren(new Option("分析を選択",""));matching.forEach(r=>el.add(new Option("#"+r.id+" · "+dateFmt(r.created_at),String(r.id))));if(matching.some(r=>String(r.id)===old))el.value=old;}
}
function renderCompare(data){
  const root=$("compare-result");root.classList.remove("hidden");root.replaceChildren();
  const summary=node("div",undefined,"compare-grid");
  for(const [label,r] of [["1件目",data.first],["2件目",data.second]]){
    const card=node("div",undefined,"detail-box");card.append(node("small",label+" · "+dateFmt(r.created_at)),node("strong",r.symbol+" / "+fmt(r.last_price,8)));card.append(node("div","変動率 "+fmt(r.change_pct)+"%"),node("div","出来高 "+fmt(r.volume,4)));summary.append(card);
  }
  root.append(summary,node("h3","差分（2件目 − 1件目）"));
  const changes=data.changes;const rows=[["価格差",fmt(changes.last_price.difference,8)],["価格差（1件目比）",fmt(changes.last_price.change_pct)+"%"],["変動率の差",fmt(changes.change_pct)+"ポイント"],["出来高の差",fmt(changes.volume,4)]];
  const table=node("div",undefined,"detail-grid");rows.forEach(([k,v])=>{const d=node("div",undefined,"detail-box");d.append(node("small",k),node("strong",v));table.append(d);});root.append(table);
  const ind=node("div",undefined,"detail-box");ind.append(node("h3","指標の差分"));
  for(const [k,v] of Object.entries(changes.indicators||{})){ind.append(node("div",k+": "+(v.difference===null?"比較不可":fmt(v.difference,6))));}
  root.append(ind);
}
async function runCompare(){
  const a=$("first-id").value,b=$("second-id").value;
  if(!a||!b||a===b){showError("compare-result","異なる分析履歴を2件選択してください。");$("compare-result").classList.remove("hidden");return;}
  try{const data=await api("/api/analysis/compare?first_id="+encodeURIComponent(a)+"&second_id="+encodeURIComponent(b));renderCompare(data);}
  catch(e){showError("compare-result",e.message);$("compare-result").classList.remove("hidden");}
}
async function runMarketCheck(){
  if(!selectedRecord)return;
  const button=$("market-check");button.disabled=true;$("market-result").textContent="照合中…";
  try{
    const data=await api("/api/analysis/history/"+selectedRecord.id+"/market-check?interval="+encodeURIComponent($("market-interval").value));
    $("market-result").replaceChildren();
    const rows=[["分析時価格",fmt(data.analysis_price,8)],["保存済み公開市場価格",fmt(data.latest_stored_market_price,8)],["価格差",fmt(data.price_difference,8)],["分析時価格比",fmt(data.difference_pct_from_analysis)+"%"],["市場データ日時",dateFmt(data.market_candle_timestamp)]];
    rows.forEach(([k,v])=>{const p=node("p");p.append(node("strong",k+"："),document.createTextNode(v));$("market-result").append(p);});
    $("market-result").append(node("p",data.note,"notice"));
  }catch(e){$("market-result").textContent="照合できません: "+e.message+"。先に /api/market/ohlc で公開OHLCデータを取得・保存してください。";}
  finally{button.disabled=false;}
}
$("refresh").addEventListener("click",()=>{loadHealth();loadHistory();});
$("apply-filter").addEventListener("click",loadHistory);
$("clear-filter").addEventListener("click",()=>{$("filter").value="";loadHistory();});
$("filter").addEventListener("keydown",e=>{if(e.key==="Enter")loadHistory();});
$("compare-symbol").addEventListener("change",updateCompareOptions);
$("compare-button").addEventListener("click",runCompare);
$("market-check").addEventListener("click",runMarketCheck);
$("close-detail").addEventListener("click",()=>$("detail-section").classList.add("hidden"));
loadHealth();loadHistory();
</script>
</body>
</html>"""

@app.get("/health")
def health():
    return {"status": "ok", "mode": "simulation"}


@app.get("/api/market/demo")
def demo_market():
    return generate_demo_candles()


@app.get("/api/market/ohlc")
def market_ohlc(
    pair: str = Query(default="XBTUSD", min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    interval: int = Query(default=60, ge=1),
    limit: int = Query(default=300, ge=1, le=720),
    db: Session = Depends(get_db),
):
    try:
        result = fetch_kraken_ohlc(pair=pair, interval=interval, limit=limit)
        result["saved_candle_count"] = save_market_candles(
            db=db,
            symbol=result["symbol"],
            interval_minutes=interval,
            candles=result["candles"],
            source=result["source"],
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/market/candles")
def stored_market_candles(
    pair: str = Query(default="XBTUSD", min_length=3, max_length=20, pattern=r"^[A-Za-z0-9]+$"),
    interval: int = Query(default=60, ge=1),
    limit: int = Query(default=300, ge=1, le=10000),
    db: Session = Depends(get_db),
):
    if interval not in {1, 5, 15, 30, 60, 240, 1440, 10080, 21600}:
        raise HTTPException(status_code=422, detail="unsupported Kraken OHLC interval")

    candles = get_market_candles(
        db=db,
        symbol=pair,
        interval_minutes=interval,
        limit=limit,
    )
    return {
        "symbol": pair.upper(),
        "source": "database",
        "interval_minutes": interval,
        "returned_candle_count": len(candles),
        "candles": candles,
        "real_orders_enabled": False,
    }


@app.post("/api/simulations", response_model=SavedSimulation)
def create_simulation(
    request: SimulationRequest,
    db: Session = Depends(get_db),
):
    result = simulate_scenario(**request.model_dump())
    record = models.SimulationRun(
        **result,
        fee_rate_pct=request.fee_rate_pct,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return SavedSimulation(id=record.id, created_at=record.created_at, **result)


@app.get("/api/simulations", response_model=list[SavedSimulation])
def list_simulations(db: Session = Depends(get_db)):
    records = (
        db.query(models.SimulationRun)
        .order_by(models.SimulationRun.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        SavedSimulation(
            id=record.id,
            created_at=record.created_at,
            initial_cash=record.initial_cash,
            invested_amount=record.invested_amount,
            exposure_pct=record.exposure_pct,
            price_change_pct=record.price_change_pct,
            entry_fee=record.entry_fee,
            exit_fee=record.exit_fee,
            ending_value=record.ending_value,
            profit_loss=record.profit_loss,
            profit_loss_pct=record.profit_loss_pct,
        )
        for record in records
    ]


@app.post("/api/analysis")
def analyze_market(request: MarketAnalysisRequest, db: Session = Depends(get_db)):
    payload = request.model_dump()
    indicators = {key: value for key, value in (payload["indicators"] or {}).items() if value is not None}
    payload["indicators"] = indicators
    try:
        explanation = explain_market_metrics(**payload)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Groq API request failed") from exc

    record = models.AnalysisRecord(
        symbol=request.symbol.upper(), last_price=request.last_price,
        change_pct=request.change_pct, volume=request.volume,
        indicators_json=json.dumps(indicators, ensure_ascii=False, allow_nan=False),
        explanation=explanation, model_name=settings.groq_model,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {"id": record.id, "created_at": record.created_at, "symbol": record.symbol,
            "analysis_scope": "educational_market_explanation", "real_orders_enabled": False,
            "explanation": explanation}


def _analysis_record_response(record: models.AnalysisRecord):
    return {"id": record.id, "created_at": record.created_at, "symbol": record.symbol,
            "last_price": record.last_price, "change_pct": record.change_pct,
            "volume": record.volume, "indicators": json.loads(record.indicators_json),
            "model": record.model_name, "explanation": record.explanation}


@app.get("/api/analysis/history")
def list_analysis_history(symbol: str | None = Query(default=None, min_length=2, max_length=20),
                          limit: int = Query(default=50, ge=1, le=200),
                          db: Session = Depends(get_db)):
    query = db.query(models.AnalysisRecord)
    if symbol:
        query = query.filter(models.AnalysisRecord.symbol == symbol.upper())
    records = query.order_by(models.AnalysisRecord.created_at.desc(),
                             models.AnalysisRecord.id.desc()).limit(limit).all()
    return {"count": len(records), "items": [_analysis_record_response(item) for item in records],
            "real_orders_enabled": False}


@app.get("/api/analysis/history/{analysis_id}")
def get_analysis_history(analysis_id: int, db: Session = Depends(get_db)):
    record = db.query(models.AnalysisRecord).filter(models.AnalysisRecord.id == analysis_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="analysis record not found")
    return _analysis_record_response(record)


@app.get("/api/analysis/compare")
def compare_analysis_history(first_id: int = Query(ge=1), second_id: int = Query(ge=1),
                            db: Session = Depends(get_db)):
    records = db.query(models.AnalysisRecord).filter(models.AnalysisRecord.id.in_([first_id, second_id])).all()
    by_id = {item.id: item for item in records}
    if first_id not in by_id or second_id not in by_id:
        raise HTTPException(status_code=404, detail="one or both analysis records were not found")
    first, second = by_id[first_id], by_id[second_id]
    if first.symbol != second.symbol:
        raise HTTPException(status_code=422, detail="analysis records must use the same symbol")
    old_values, new_values = json.loads(first.indicators_json), json.loads(second.indicators_json)
    indicator_changes = {}
    for key in sorted(set(old_values) | set(new_values)):
        old, new = old_values.get(key), new_values.get(key)
        indicator_changes[key] = {"first": old, "second": new,
                                  "difference": new - old if old is not None and new is not None else None}
    difference = second.last_price - first.last_price
    return {"symbol": first.symbol, "first": _analysis_record_response(first),
            "second": _analysis_record_response(second),
            "changes": {"last_price": {"difference": difference,
                        "change_pct": difference / first.last_price * 100},
                        "change_pct": second.change_pct - first.change_pct,
                        "volume": second.volume - first.volume,
                        "indicators": indicator_changes},
            "real_orders_enabled": False}


@app.get("/api/analysis/history/{analysis_id}/market-check")
def check_analysis_against_market(analysis_id: int, interval: int = Query(default=60, ge=1),
                                  db: Session = Depends(get_db)):
    if interval not in {1, 5, 15, 30, 60, 240, 1440, 10080, 21600}:
        raise HTTPException(status_code=422, detail="unsupported Kraken OHLC interval")
    record = db.query(models.AnalysisRecord).filter(models.AnalysisRecord.id == analysis_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="analysis record not found")
    candles = get_market_candles(db=db, symbol=record.symbol, interval_minutes=interval, limit=1)
    if not candles:
        raise HTTPException(status_code=404, detail="no stored public market candle is available for this symbol and interval")
    latest = candles[-1]
    difference = latest["close"] - record.last_price
    return {"analysis_id": record.id, "symbol": record.symbol,
            "analysis_price": record.last_price, "latest_stored_market_price": latest["close"],
            "price_difference": difference,
            "difference_pct_from_analysis": difference / record.last_price * 100,
            "analysis_created_at": record.created_at,
            "market_candle_timestamp": latest["timestamp"],
            "note": "Price snapshot comparison only; this does not validate the AI explanation.",
            "real_orders_enabled": False}

@app.post("/api/backtests")
def create_backtest(
    request: BacktestRequest,
    db: Session = Depends(get_db),
):
    candles = [Candle(**candle.model_dump()) for candle in request.candles]
    parameters = request.model_dump(exclude={"candles"})
    try:
        result = run_sma_backtest(candles=candles, **parameters)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record = models.BacktestRun(
        initial_cash=result["initial_cash"],
        ending_equity=result["ending_equity"],
        total_return_pct=result["total_return_pct"],
        max_drawdown_pct=result["max_drawdown_pct"],
        trade_count=result["trade_count"],
        result_json=json.dumps(result, ensure_ascii=False),
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {
        "id": record.id,
        "created_at": record.created_at,
        "result": result,
    }


@app.get("/api/backtests")
def list_backtests(db: Session = Depends(get_db)):
    records = (
        db.query(models.BacktestRun)
        .order_by(models.BacktestRun.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": record.id,
            "created_at": record.created_at,
            "result": json.loads(record.result_json),
        }
        for record in records
    ]


@app.post("/api/market/indicators")
def calculate_market_indicators(request: IndicatorsRequest):
    candles = request.candles
    closes = [candle.close for candle in candles]
    sma_values = sma(closes, request.sma_period)
    rsi_values = rsi(closes, request.rsi_period)
    macd_values = macd(
        closes,
        request.macd_fast_period,
        request.macd_slow_period,
        request.macd_signal_period,
    )
    bands = bollinger_bands(closes, request.bollinger_period, request.bollinger_stddev)
    atr_values = atr(
        [candle.high for candle in candles],
        [candle.low for candle in candles],
        closes,
        request.atr_period,
    )

    return {
        "symbol_data_source": "user_supplied_candles",
        "real_orders_enabled": False,
        "parameters": {
            "sma_period": request.sma_period,
            "rsi_period": request.rsi_period,
            "macd_fast_period": request.macd_fast_period,
            "macd_slow_period": request.macd_slow_period,
            "macd_signal_period": request.macd_signal_period,
            "bollinger_period": request.bollinger_period,
            "bollinger_stddev": request.bollinger_stddev,
            "atr_period": request.atr_period,
        },
        "indicators": [
            {
                "timestamp": candle.timestamp,
                "close": candle.close,
                "sma": sma_values[index],
                "rsi": rsi_values[index],
                "macd": macd_values["macd"][index],
                "macd_signal": macd_values["signal"][index],
                "macd_histogram": macd_values["histogram"][index],
                "bollinger_upper": bands["upper"][index],
                "bollinger_middle": bands["middle"][index],
                "bollinger_lower": bands["lower"][index],
                "atr": atr_values[index],
            }
            for index, candle in enumerate(candles)
        ],
    }
