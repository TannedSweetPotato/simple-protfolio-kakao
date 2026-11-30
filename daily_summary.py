"""보유 주식 + 비트코인 보조지표(120선, 20선, RSI, 거래량, ADX, ATR) 요약 및 실제 주가 웹앱(docs/index.html) 생성."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone, timedelta

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import yfinance as yf

# (표시 이름, yfinance 티커, 통화)
HOLDINGS = [
    ("삼성전자", "005930.KS", "KRW"),
    ("SK하이닉스", "000660.KS", "KRW"),
    ("AXP", "AXP", "USD"),
    ("GOOG", "GOOG", "USD"),
    ("NVDA", "NVDA", "USD"),
    ("PLTR", "PLTR", "USD"),
    ("TQQQ", "TQQQ", "USD"),
    ("TSLA", "TSLA", "USD"),
    ("SPXL", "SPXL", "USD"),
]

KAKAO_TEXT_LIMIT = 195


def get_http_session() -> requests.Session:
    """해외(GitHub Actions) -> 국내(카카오) 통신 지연을 대비한 자동 재시도 세션"""
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


HTTP = get_http_session()


def get_dashboard_url() -> str:
    """GitHub 리포지토리 정보로부터 GitHub Pages 웹앱 URL 자동 조립"""
    repo = os.environ.get("GITHUB_REPOSITORY", "")  # 예: username/simple-protfolio-kakao
    if "/" in repo:
        owner, repo_name = repo.split("/", 1)
        return f"https://{owner}.github.io/{repo_name}/"
    return "https://finance.yahoo.com"


def arrow(pct: float) -> str:
    return "▲" if pct > 0 else "▼" if pct < 0 else "-"


def fmt_price(price: float, currency: str) -> str:
    return f"{price:,.0f}원" if currency == "KRW" else f"${price:,.2f}"


def fmt_price_diff(diff: float, currency: str) -> str:
    sign = "+" if diff >= 0 else "-"
    abs_val = abs(diff)
    return f"{sign}{abs_val:,.0f}원" if currency == "KRW" else f"{sign}${abs_val:,.2f}"


def calc_rsi_series(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def calc_atr_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(com=period - 1, min_periods=period).mean()


def calc_adx_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    atr = calc_atr_series(high, low, close, period).replace(0, 1e-9)
    plus_di = 100 * (plus_dm.ewm(com=period - 1, min_periods=period).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(com=period - 1, min_periods=period).mean() / atr)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
    return dx.ewm(com=period - 1, min_periods=period).mean()


def fetch_stock_df(ticker: str) -> pd.DataFrame:
    """Yahoo Finance Chart API 직접 호출 후 실패 시 yfinance 폴백으로 1년 일봉 조회"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    headers = {"User-Agent": "Mozilla/5.0"}
    params = {"range": "1y", "interval": "1d"}
    try:
        r = HTTP.get(url, headers=headers, params=params, timeout=20)
        if r.ok:
            data = r.json()
            res = data["chart"]["result"][0]
            timestamps = res["timestamp"]
            quote = res["indicators"]["quote"][0]
            df = pd.DataFrame({
                "Date": [datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") for ts in timestamps],
                "Open": quote["open"],
                "High": quote["high"],
                "Low": quote["low"],
                "Close": quote["close"],
                "Volume": quote["volume"],
            }).dropna()
            if len(df) >= 121:
                return df
    except Exception as e:
        print(f"[info] Direct chart API fallback for {ticker}: {e}", file=sys.stderr)

    hist = yf.Ticker(ticker).history(period="1y").dropna()
    if isinstance(hist.columns, pd.MultiIndex):
        hist.columns = hist.columns.get_level_values(0)
    hist = hist.reset_index()
    date_col = "Date" if "Date" in hist.columns else hist.columns[0]
    hist["Date"] = pd.to_datetime(hist[date_col]).dt.strftime("%Y-%m-%d")
    return hist[["Date", "Open", "High", "Low", "Close", "Volume"]].dropna()


def fetch_btc_df() -> tuple[pd.DataFrame, float, float]:
    """업비트 KRW-BTC 일봉 200일 + 현재가 조회"""
    ticker_res = HTTP.get(
        "https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=20
    )
    ticker_res.raise_for_status()
    t_data = ticker_res.json()[0]
    last_price = float(t_data["trade_price"])
    pct = float(t_data["signed_change_rate"]) * 100

    candle_res = HTTP.get(
        "https://api.upbit.com/v1/candles/days",
        params={"market": "KRW-BTC", "count": 200},
        timeout=20,
    )
    candle_res.raise_for_status()
    candles = list(reversed(candle_res.json()))
    df = pd.DataFrame({
        "Date": [c["candle_date_time_kst"][:10] for c in candles],
        "Open": [float(c["opening_price"]) for c in candles],
        "High": [float(c["high_price"]) for c in candles],
        "Low": [float(c["low_price"]) for c in candles],
        "Close": [float(c["trade_price"]) for c in candles],
        "Volume": [float(c["candle_acc_trade_volume"]) for c in candles],
    })
    return df, last_price, pct


def analyze_indicators(
    last: float,
    prev: float,
    ma120_curr: float,
    ma120_prev: float,
    ma20_curr: float,
    rsi: float,
    vol_ratio: float,
    adx: float,
    atr: float,
    currency: str,
) -> dict:
    """120선·20선·RSI·거래량·ADX·ATR 종합 분석 및 액션 반환"""
    diff_120_pct = (last / ma120_curr - 1) * 100
    diff_120_amt = last - ma120_curr
    is_bull_align = last > ma20_curr > ma120_curr
    stop_price = last - 2.0 * atr

    if prev <= ma120_prev and last > ma120_curr:
        if vol_ratio >= 1.5 and 30 < rsi < 70 and last > ma20_curr and adx >= 25:
            action = "✅ 매수 타이밍"
            status = "🔥강력상향돌파"
            comment = "120선 돌파+거래량 1.5x+ADX25↑ 모두 충족! 적극 매수"
        elif rsi >= 70:
            action = "⏸️ 관망 (과열)"
            status = "⚠️과열돌파"
            comment = "120선 돌파했으나 RSI 과열(70↑), 눌림목 대기 권장"
        else:
            action = "👀 분할 매수 검토"
            status = "🚨120선돌파"
            comment = "120선 상향 돌파, 거래량·ADX 추세 강도 확인 후 진입"
    elif prev >= ma120_prev and last < ma120_curr:
        action = "🚨 매도 타이밍"
        status = "💧120선이탈"
        comment = "120선 지지 이탈! 리스크 관리 및 비중 축소 권장"
    elif last > ma120_curr:
        if is_bull_align and vol_ratio >= 1.5 and rsi < 70 and adx >= 25:
            action = "✅ 추가 매수 / 보유"
            status = "📈정배열+강한추세"
            comment = "정배열 상승 + ADX 추세 강함, 트레일링 스톱 유지"
        elif rsi >= 75 and last < ma20_curr:
            action = "💰 익절(매도) 타이밍"
            status = "⚠️과열후이탈"
            comment = "과매수 후 20일선 이탈, 수익 실현 권장"
        elif is_bull_align:
            action = "✊ 보유 유지"
            status = "📈정배열순항"
            comment = f"20선·120선 정배열 유지 중 (손절선: {fmt_price(stop_price, currency)})"
        else:
            action = "⏸️ 관망 (단기 조정)"
            status = "120선위(조정)"
            comment = "120선 위 상승 추세이나 20일선 하회, 재안착 확인 필요"
    else:
        if rsi <= 30 and vol_ratio >= 1.5:
            action = "💎 단기 반등 매수 검토"
            status = "💎침체반등"
            comment = "RSI 30 이하 과매도권 + 저가 매수 거래량 유입"
        elif last < ma20_curr and rsi > 30:
            action = "🛑 매도 / 현금 관망"
            status = "❄️하락추세"
            comment = "120선·20선 모두 하회, 추세 전환 전까지 관망"
        else:
            action = "⏸️ 관망 (반등 시도)"
            status = "🌱120선아래"
            comment = "20일선 회복 시도 중, 120일선 돌파 시 매수 전환"

    pos_str = "위" if diff_120_pct >= 0 else "아래"
    text = (
        f"👉 {action} [{status}]\n"
        f"• 120선({fmt_price(ma120_curr, currency)}): {abs(diff_120_pct):.1f}% {pos_str} ({fmt_price_diff(diff_120_amt, currency)})\n"
        f"• RSI {rsi:.0f} | 거래량 {vol_ratio:.1f}x | ADX {adx:.0f}\n"
        f"💡 {comment}"
    )
    return {
        "action": action,
        "status": status,
        "comment": comment,
        "text": text,
    }


def process_asset(name: str, ticker: str, currency: str, is_btc: bool = False) -> tuple[str, dict | None]:
    """개별 종목 분석 결과 텍스트 + 웹앱용 시계열 데이터 반환"""
    try:
        if is_btc:
            df, last, pct = fetch_btc_df()
        else:
            df = fetch_stock_df(ticker)
            if len(df) < 121:
                return f"■ {name}: 데이터 부족", None
            last = float(df["Close"].iloc[-1])
            prev_c = float(df["Close"].iloc[-2])
            pct = (last / prev_c - 1) * 100

        closes = df["Close"]
        highs = df["High"]
        lows = df["Low"]
        volumes = df["Volume"]

        ma120 = closes.rolling(window=120).mean()
        ma20 = closes.rolling(window=20).mean()
        rsi = calc_rsi_series(closes, 14)
        atr = calc_atr_series(highs, lows, closes, 14)
        adx = calc_adx_series(highs, lows, closes, 14)
        vol_avg20 = volumes.rolling(window=20).mean()
        vol_ratio_series = volumes / vol_avg20.replace(0, 1e-9)

        prev = float(closes.iloc[-2])
        ma120_curr = float(ma120.iloc[-1])
        ma120_prev = float(ma120.iloc[-2])
        ma20_curr = float(ma20.iloc[-1])
        rsi_curr = float(rsi.iloc[-1])
        vol_curr = float(vol_ratio_series.iloc[-1])
        adx_curr = float(adx.iloc[-1])
        atr_curr = float(atr.iloc[-1])

        res = analyze_indicators(
            last=last,
            prev=prev,
            ma120_curr=ma120_curr,
            ma120_prev=ma120_prev,
            ma20_curr=ma20_curr,
            rsi=rsi_curr,
            vol_ratio=vol_curr,
            adx=adx_curr,
            atr=atr_curr,
            currency=currency,
        )

        msg_block = f"■ {name} {fmt_price(last, currency)} ({arrow(pct)}{abs(pct):.1f}%)\n{res['text']}"

        # 웹 대시보드용 시계열 데이터 정리 (최근 180일)
        sub = df.tail(180).copy()
        sub_idx = sub.index
        web_item = {
            "id": ticker,
            "name": name,
            "currency": currency,
            "last": round(last, 2),
            "pct": round(pct, 2),
            "action": res["action"],
            "status": res["status"],
            "comment": res["comment"],
            "dates": sub["Date"].tolist(),
            "closes": [round(float(x), 2) for x in closes.loc[sub_idx]],
            "ma120": [round(float(x), 2) if pd.notna(x) else None for x in ma120.loc[sub_idx]],
            "ma20": [round(float(x), 2) if pd.notna(x) else None for x in ma20.loc[sub_idx]],
            "rsi": [round(float(x), 1) if pd.notna(x) else None for x in rsi.loc[sub_idx]],
            "volRatio": [round(float(x), 2) if pd.notna(x) else 1.0 for x in vol_ratio_series.loc[sub_idx]],
            "adx": [round(float(x), 1) if pd.notna(x) else 20.0 for x in adx.loc[sub_idx]],
            "atr": [round(float(x), 2) if pd.notna(x) else 0.0 for x in atr.loc[sub_idx]],
        }
        return msg_block, web_item

    except Exception as e:
        print(f"[warn] {name}({ticker}) 조회 실패: {e}", file=sys.stderr)
        return f"■ {name}: 조회 일시 오류", None


def build_web_dashboard(web_items: list[dict]) -> None:
    """실제 주가 및 1,000만 원 백테스트 타점이 반영된 docs/index.html 생성"""
    if not web_items:
        return
    os.makedirs("docs", exist_ok=True)
    kst_now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M KST")
    payload_json = json.dumps({"updatedAt": kst_now, "items": web_items}, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>실시간 포트폴리오 백테스트 & 매수·매도 타점 대시보드</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen">
  <div class="max-w-6xl mx-auto px-4 py-6">
    <header class="flex flex-col md:flex-row md:items-center md:justify-between gap-2 border-b border-slate-800 pb-4 mb-6">
      <div>
        <h1 class="text-xl md:text-2xl font-bold text-white">📊 보유 종목 실제 주가 & 백테스트 타점</h1>
        <p class="text-xs text-slate-400 mt-1">1회 1,000만 원 투입 기준 | 120선·20선·RSI·거래량·ADX(≥25)·2×ATR 청산 적용</p>
      </div>
      <div class="text-xs text-emerald-400 bg-slate-900 border border-slate-800 px-3 py-1.5 rounded-lg">
        업데이트: <span id="updatedAt"></span>
      </div>
    </header>

    <!-- 종목 선택 버튼 -->
    <div id="tickerTabs" class="flex flex-wrap gap-2 mb-6"></div>

    <!-- 선택 종목 요약 카드 -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="text-xs text-slate-400">현재가 (전일비)</div>
        <div id="cardPrice" class="text-lg font-bold mt-1">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="text-xs text-slate-400">현재 행동 판단</div>
        <div id="cardAction" class="text-base font-bold text-amber-400 mt-1">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="text-xs text-slate-400">백테스트 누적 손익 (1천만/회)</div>
        <div id="cardPnl" class="text-lg font-bold mt-1">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="text-xs text-slate-400">승률 / 총 매매횟수</div>
        <div id="cardWinRate" class="text-lg font-bold mt-1">-</div>
      </div>
    </div>

    <!-- 차트 & 매매 내역 -->
    <div class="grid grid-cols-1 lg:grid-cols-3 gap-6 mb-8">
      <div class="lg:col-span-2 bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="flex items-center justify-between mb-3">
          <h2 id="chartTitle" class="font-semibold text-sm text-slate-200">일봉 차트 & 매수(▲)/매도(▼) 타점</h2>
          <span class="text-xs text-slate-400">▲ 매수(1,000만) | ▼ 매도</span>
        </div>
        <div class="h-80">
          <canvas id="priceChart"></canvas>
        </div>
        <p id="cardComment" class="text-xs text-slate-300 bg-slate-950/70 border border-slate-800 rounded-lg p-3 mt-3"></p>
      </div>

      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4 flex flex-col">
        <h3 class="font-semibold text-sm text-slate-200 mb-3">🧾 시점별 매수·매도 수익 내역</h3>
        <div id="tradeList" class="space-y-2 overflow-y-auto max-h-96 text-xs"></div>
      </div>
    </div>

    <!-- 전체 종목 비교 테이블 -->
    <div class="bg-slate-900 border border-slate-800 rounded-xl p-4 overflow-x-auto">
      <h3 class="font-semibold text-sm text-slate-200 mb-3">📋 전 종목 현재 시그널 & 백테스트 요약</h3>
      <table class="w-full text-left text-xs">
        <thead class="text-slate-400 border-b border-slate-800">
          <tr>
            <th class="py-2 px-2">종목</th>
            <th class="py-2 px-2">현재가</th>
            <th class="py-2 px-2">현재 판단</th>
            <th class="py-2 px-2">매매횟수</th>
            <th class="py-2 px-2">누적손익(만원)</th>
          </tr>
        </thead>
        <tbody id="summaryTable" class="divide-y divide-slate-800"></tbody>
      </table>
    </div>
  </div>

  <script>
    const RAW_DATA = {payload_json};
    document.getElementById("updatedAt").textContent = RAW_DATA.updatedAt;

    const UNIT_KRW = 10000000; // 1,000만 원
    let chartInstance = null;

    function fmtMoney(val, currency) {{
      if (currency === "KRW") return Math.round(val).toLocaleString() + "원";
      return "$" + Number(val).toLocaleString(undefined, {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
    }}

    function runBacktest(item) {{
      const trades = [];
      let inPos = false;
      let entryPrice = 0;
      let entryDate = "";
      let highestSinceEntry = 0;

      for (let i = 1; i < item.closes.length; i++) {{
        const c = item.closes[i];
        const prevC = item.closes[i - 1];
        const m120 = item.ma120[i];
        const prevM120 = item.ma120[i - 1];
        const m20 = item.ma20[i];
        const rsi = item.rsi[i];
        const vol = item.volRatio[i];
        const adx = item.adx[i];
        const atr = item.atr[i];
        const date = item.dates[i];

        if (!m120 || !m20) continue;

        if (!inPos) {{
          const crossUp = prevC <= prevM120 && c > m120;
          const bullPullback = c > m120 && c > m20 && adx >= 25 && vol >= 1.5 && rsi < 70;
          if ((crossUp && vol >= 1.3 && rsi < 72) || bullPullback) {{
            inPos = true;
            entryPrice = c;
            entryDate = date;
            highestSinceEntry = c;
          }}
        }} else {{
          if (c > highestSinceEntry) highestSinceEntry = c;
          const stopAtr = highestSinceEntry - 2.0 * atr;
          const crossDown = c < m120;
          const trailExit = (rsi >= 75 && c < m20) || (atr > 0 && c < stopAtr && c < m20);

          if (crossDown || trailExit) {{
            const retPct = ((c - entryPrice) / entryPrice) * 100;
            const pnlKrw = UNIT_KRW * (retPct / 100);
            trades.push({{
              entryDate,
              entryPrice,
              exitDate: date,
              exitPrice: c,
              retPct,
              pnlKrw,
              reason: crossDown ? "120선 이탈 청산" : "20선/2×ATR 트레일링 익절"
            }});
            inPos = false;
          }}
        }}
      }}

      if (inPos) {{
        const lastC = item.closes[item.closes.length - 1];
        const lastD = item.dates[item.dates.length - 1];
        const retPct = ((lastC - entryPrice) / entryPrice) * 100;
        const pnlKrw = UNIT_KRW * (retPct / 100);
        trades.push({{
          entryDate,
          entryPrice,
          exitDate: lastD + " (보유중)",
          exitPrice: lastC,
          retPct,
          pnlKrw,
          reason: "현재 포지션 유지 중 평가손익"
        }});
      }}

      const totalPnl = trades.reduce((acc, t) => acc + t.pnlKrw, 0);
      const wins = trades.filter(t => t.pnlKrw > 0).length;
      const winRate = trades.length ? (wins / trades.length) * 100 : 0;
      return {{ trades, totalPnl, winRate }};
    }}

    const results = RAW_DATA.items.map(item => ({{
      item,
      bt: runBacktest(item)
    }}));

    function selectTicker(idx) {{
      const {{ item, bt }} = results[idx];
      document.querySelectorAll(".tab-btn").forEach((b, i) => {{
        b.className = i === idx
          ? "tab-btn px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500 text-slate-950"
          : "tab-btn px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 text-slate-300 border border-slate-800 hover:border-slate-600";
      }});

      const pctSign = item.pct >= 0 ? "+" : "";
      document.getElementById("cardPrice").textContent = `${{fmtMoney(item.last, item.currency)}} (${{pctSign}}${{item.pct}}%)`;
      document.getElementById("cardAction").textContent = item.action;
      const pnlMan = Math.round(bt.totalPnl / 10000);
      const pnlEl = document.getElementById("cardPnl");
      pnlEl.textContent = `${{pnlMan >= 0 ? "+" : ""}}${{pnlMan.toLocaleString()}}만 원`;
      pnlEl.className = `text-lg font-bold mt-1 ${{pnlMan >= 0 ? "text-emerald-400" : "text-rose-400"}}`;
      document.getElementById("cardWinRate").textContent = `${{bt.winRate.toFixed(0)}}% (${{bt.trades.length}}회)`;
      document.getElementById("chartTitle").textContent = `${{item.name}} (${{item.id}}) 실제 일봉 & 매수·매도 타점`;
      document.getElementById("cardComment").textContent = `💡 ${{item.comment}}`;

      // 매수/매도 마커 포인트 생성
      const buyPoints = item.dates.map((d, i) => {{
        const found = bt.trades.find(t => t.entryDate === d);
        return found ? found.entryPrice : null;
      }});
      const sellPoints = item.dates.map((d, i) => {{
        const found = bt.trades.find(t => t.exitDate.startsWith(d));
        return found ? found.exitPrice : null;
      }});

      const ctx = document.getElementById("priceChart").getContext("2d");
      if (chartInstance) chartInstance.destroy();
      chartInstance = new Chart(ctx, {{
        type: "line",
        data: {{
          labels: item.dates,
          datasets: [
            {{
              label: "종가",
              data: item.closes,
              borderColor: "#38bdf8",
              borderWidth: 2,
              pointRadius: 0,
              tension: 0.1,
              order: 3
            }},
            {{
              label: "20일선",
              data: item.ma20,
              borderColor: "#fbbf24",
              borderWidth: 1.2,
              pointRadius: 0,
              borderDash: [4, 4],
              order: 4
            }},
            {{
              label: "120일선",
              data: item.ma120,
              borderColor: "#a855f7",
              borderWidth: 1.5,
              pointRadius: 0,
              order: 5
            }},
            {{
              label: "매수(▲)",
              data: buyPoints,
              borderColor: "#10b981",
              backgroundColor: "#10b981",
              pointStyle: "triangle",
              pointRadius: 8,
              showLine: false,
              order: 1
            }},
            {{
              label: "매도(▼)",
              data: sellPoints,
              borderColor: "#f43f5e",
              backgroundColor: "#f43f5e",
              pointStyle: "triangle",
              rotation: 180,
              pointRadius: 8,
              showLine: false,
              order: 2
            }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          plugins: {{
            legend: {{ labels: {{ color: "#cbd5e1", font: {{ size: 11 }} }} }}
          }},
          scales: {{
            x: {{ ticks: {{ color: "#64748b", maxTicksLimit: 8 }}, grid: {{ color: "#1e293b" }} }},
            y: {{ ticks: {{ color: "#64748b" }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

      const listEl = document.getElementById("tradeList");
      if (!bt.trades.length) {{
        listEl.innerHTML = `<div class="text-slate-400 py-6 text-center">조건을 충족한 매매 신호가 없습니다.</div>`;
      }} else {{
        listEl.innerHTML = bt.trades.map((t, i) => {{
          const m = Math.round(t.pnlKrw / 10000);
          const color = m >= 0 ? "text-emerald-400" : "text-rose-400";
          return `
            <div class="bg-slate-950 border border-slate-800 rounded-lg p-2.5">
              <div class="flex justify-between font-semibold">
                <span>#${{i + 1}} ${{t.entryDate}} → ${{t.exitDate}}</span>
                <span class="${{color}}">${{m >= 0 ? "+" : ""}}${{m.toLocaleString()}}만원 (${{t.retPct >= 0 ? "+" : ""}}${{t.retPct.toFixed(1)}}%)</span>
              </div>
              <div class="text-slate-400 mt-1">매수 ${{fmtMoney(t.entryPrice, item.currency)}} / 매도 ${{fmtMoney(t.exitPrice, item.currency)}}</div>
              <div class="text-slate-500 mt-0.5">${{t.reason}}</div>
            </div>
          `;
        }}).join("");
      }}
    }}

    // 탭 & 요약 테이블 초기화
    const tabsEl = document.getElementById("tickerTabs");
    const tableEl = document.getElementById("summaryTable");
    results.forEach(({{ item, bt }}, idx) => {{
      const btn = document.createElement("button");
      btn.textContent = item.name;
      btn.onclick = () => selectTicker(idx);
      tabsEl.appendChild(btn);

      const pnlMan = Math.round(bt.totalPnl / 10000);
      const tr = document.createElement("tr");
      tr.className = "hover:bg-slate-800/50 cursor-pointer";
      tr.onclick = () => selectTicker(idx);
      tr.innerHTML = `
        <td class="py-2.5 px-2 font-semibold text-white">${{item.name}}</td>
        <td class="py-2.5 px-2">${{fmtMoney(item.last, item.currency)}}</td>
        <td class="py-2.5 px-2 text-amber-300">${{item.action}}</td>
        <td class="py-2.5 px-2">${{bt.trades.length}}회</td>
        <td class="py-2.5 px-2 font-bold ${{pnlMan >= 0 ? "text-emerald-400" : "text-rose-400"}}">${{pnlMan >= 0 ? "+" : ""}}${{pnlMan.toLocaleString()}}만 원</td>
      `;
      tableEl.appendChild(tr);
    }});

    if (results.length > 0) selectTicker(0);
  </script>
</body>
</html>
"""
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[info] docs/index.html 생성 완료 ({len(web_items)}개 종목)")


def build_messages_and_web(market: str = "all") -> list[str]:
    """시장 구분(kr, us, btc, all)에 따라 알림 메시지 생성 및 전체 종목 웹앱 갱신"""
    web_items = []
    kr_msgs, us_msgs, btc_msgs = [], [], []

    # 웹앱에는 항상 10개 전 종목 데이터가 들어가도록 전체 조회
    for name, ticker, currency in HOLDINGS:
        msg, w_item = process_asset(name, ticker, currency, is_btc=False)
        if w_item:
            web_items.append(w_item)
        if currency == "KRW":
            kr_msgs.append(msg)
        else:
            us_msgs.append(msg)

    btc_msg, btc_w_item = process_asset("BTC", "KRW-BTC", "KRW", is_btc=True)
    if btc_w_item:
        web_items.append(btc_w_item)
    btc_msgs.append(btc_msg)

    # 실제 주가 기반 웹앱(docs/index.html) 생성
    build_web_dashboard(web_items)

    sections = []
    if market in ("all", "kr"):
        sections.append(("[한국 주식]", kr_msgs))
    if market in ("all", "us"):
        sections.append(("[미국 주식]", us_msgs))
    if market in ("all", "btc"):
        sections.append(("[비트코인]", btc_msgs))

    messages, cur = [], ""
    for header, items in sections:
        for idx, item in enumerate(items):
            prefix = f"{header}\n" if idx == 0 else f"{header}(계속)\n"
            block = prefix + item
            if cur and len(cur) + 2 + len(block) > KAKAO_TEXT_LIMIT:
                messages.append(cur)
                cur = block
            elif not cur:
                cur = block
            else:
                candidate = f"{cur}\n\n{item}"
                if len(candidate) <= KAKAO_TEXT_LIMIT:
                    cur = candidate
                else:
                    messages.append(cur)
                    cur = f"{header}(계속)\n{item}"
    if cur:
        messages.append(cur)

    # 마지막 안내 말풍선에 실제 주가 웹앱 링크 추가
    dashboard_url = get_dashboard_url()
    messages.append(f"📊 실제 주가 차트·백테스트 타점 웹앱 보기\n{dashboard_url}")
    return messages


def refresh_access_token() -> str:
    data = {
        "grant_type": "refresh_token",
        "client_id": os.environ["KAKAO_REST_API_KEY"],
        "refresh_token": os.environ["KAKAO_REFRESH_TOKEN"],
    }
    if os.environ.get("KAKAO_CLIENT_SECRET"):
        data["client_secret"] = os.environ["KAKAO_CLIENT_SECRET"]
    r = HTTP.post("https://kauth.kakao.com/oauth/token", data=data, timeout=25)
    if not r.ok:
        print("[토큰 갱신 실패]", r.status_code, r.text, file=sys.stderr)
    r.raise_for_status()
    body = r.json()
    if "refresh_token" in body:
        print(
            "[알림] 새 refresh_token이 발급되었습니다. "
            "KAKAO_REFRESH_TOKEN 값을 아래로 교체하세요:\n" + body["refresh_token"],
            file=sys.stderr,
        )
    return body["access_token"]


def send_kakao(access_token: str, text: str, url: str) -> None:
    template = {
        "object_type": "text",
        "text": text,
        "link": {
            "web_url": url,
            "mobile_web_url": url,
        },
        "button_title": "📊 실제 주가 차트 보기",
    }
    r = HTTP.post(
        "https://kapi.kakao.com/v2/api/talk/memo/default/send",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=25,
    )
    r.raise_for_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="주식/BTC 보조지표 카카오톡 알림 및 웹앱 생성")
    parser.add_argument(
        "--market",
        choices=["all", "kr", "us", "btc"],
        default="all",
        help="조회할 시장 선택 (kr: 한국장, us: 미국장, btc: 비트코인, all: 전체)",
    )
    args = parser.parse_args()

    messages = build_messages_and_web(market=args.market)
    dashboard_url = get_dashboard_url()

    try:
        token = refresh_access_token()
        for msg in messages:
            send_kakao(token, msg, dashboard_url)
        print(f"[{args.market.upper()}] 카카오톡 전송 완료 (총 {len(messages)}건)")
    except Exception as e:
        print(f"[warn] 카카오톡 전송 중 네트워크 오류 발생 (웹앱은 정상 생성됨): {e}", file=sys.stderr)
