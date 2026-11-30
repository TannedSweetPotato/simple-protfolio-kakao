"""보유 주식 + 비트코인 최근 3년 데이터 수집, 종목군별 최적화 매매 판단 및 인터랙티브 웹앱(docs/index.html) 생성."""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import yfinance as yf

# (표시 이름, yfinance 티커, 통화, 자산군: lev | growth | value)
HOLDINGS = [
    ("삼성전자", "005930.KS", "KRW", "value"),
    ("SK하이닉스", "000660.KS", "KRW", "growth"),
    ("AXP", "AXP", "USD", "value"),
    ("GOOG", "GOOG", "USD", "growth"),
    ("NVDA", "NVDA", "USD", "growth"),
    ("PLTR", "PLTR", "USD", "lev"),
    ("TQQQ", "TQQQ", "USD", "lev"),
    ("TSLA", "TSLA", "USD", "lev"),
    ("SPXL", "SPXL", "USD", "lev"),
]

KAKAO_TEXT_LIMIT = 195


def get_http_session() -> requests.Session:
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
    repo = os.environ.get("GITHUB_REPOSITORY", "")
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


def fetch_stock_df_3y(ticker: str) -> pd.DataFrame:
    """Yahoo Finance Chart API 직접 호출 후 실패 시 yfinance 폴백으로 최근 3년 일봉 조회"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    headers = {"User-Agent": "Mozilla/5.0"}
    params = {"range": "3y", "interval": "1d"}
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
            if len(df) >= 200:
                return df
    except Exception as e:
        print(f"[info] Direct chart API fallback for {ticker}: {e}", file=sys.stderr)

    hist = yf.Ticker(ticker).history(period="3y").dropna()
    if isinstance(hist.columns, pd.MultiIndex):
        hist.columns = hist.columns.get_level_values(0)
    hist = hist.reset_index()
    date_col = "Date" if "Date" in hist.columns else hist.columns[0]
    hist["Date"] = pd.to_datetime(hist[date_col]).dt.strftime("%Y-%m-%d")
    return hist[["Date", "Open", "High", "Low", "Close", "Volume"]].dropna()


def fetch_btc_df_3y() -> tuple[pd.DataFrame, float, float]:
    """업비트 KRW-BTC 최근 약 3년(약 1,000일) 일봉 페이징 조회 + 현재가"""
    ticker_res = HTTP.get(
        "https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=20
    )
    ticker_res.raise_for_status()
    t_data = ticker_res.json()[0]
    last_price = float(t_data["trade_price"])
    pct = float(t_data["signed_change_rate"]) * 100

    all_candles = []
    to_param = None
    # 200개씩 5번 요청 -> 약 1,000일(약 2.8~3년) 일봉 확보
    for _ in range(5):
        params = {"market": "KRW-BTC", "count": 200}
        if to_param:
            params["to"] = to_param
        res = HTTP.get("https://api.upbit.com/v1/candles/days", params=params, timeout=20)
        res.raise_for_status()
        batch = res.json()
        if not batch:
            break
        all_candles.extend(batch)
        to_param = batch[-1]["candle_date_time_utc"]
        time.sleep(0.15)

    # 중복 제거 및 과거 -> 최신 정렬
    seen = set()
    unique_candles = []
    for c in reversed(all_candles):
        d = c["candle_date_time_kst"][:10]
        if d not in seen:
            seen.add(d)
            unique_candles.append(c)

    df = pd.DataFrame({
        "Date": [c["candle_date_time_kst"][:10] for c in unique_candles],
        "Open": [float(c["opening_price"]) for c in unique_candles],
        "High": [float(c["high_price"]) for c in unique_candles],
        "Low": [float(c["low_price"]) for c in unique_candles],
        "Close": [float(c["trade_price"]) for c in unique_candles],
        "Volume": [float(c["candle_acc_trade_volume"]) for c in unique_candles],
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
    group: str,
) -> dict:
    """
    자산군(lev: 레버리지/초고변동, growth: 대형성장, value: 가치/경기민감)별 3년 최적화 매수·매도 판단
    """
    diff_120_pct = (last / ma120_curr - 1) * 100
    diff_120_amt = last - ma120_curr
    is_bull_align = last > ma20_curr > ma120_curr
    atr_mult = 2.5 if group == "lev" else 2.0
    stop_price = last - atr_mult * atr

    # 명확한 행동 라벨 (signal_type: buy | sell | hold | wait)
    if group == "lev":
        # 초고변동·레버리지군: 20일선과 ATR 트레일링 중심
        if is_bull_align and adx >= 25 and vol_ratio >= 1.5 and 40 <= rsi <= 68:
            action = "✅ 매수 진입"
            signal_type = "buy"
            comment = "정배열+ADX25↑+수급유입 충족! 단기 추세 매수 적기"
        elif rsi >= 78:
            action = "💰 분할 익절 (50% 매도)"
            signal_type = "sell"
            comment = "RSI 78↑ 초과열 구간, 절반 수익 실현 후 20일선 추적"
        elif last < ma20_curr or last < ma120_curr:
            action = "🚨 매도 실행 (미보유 시 진입금지)"
            signal_type = "sell"
            comment = "20일선/120선 이탈! 고변동 자산은 즉시 청산 후 현금 보유"
        elif is_bull_align:
            action = "✊ 보유 유지"
            signal_type = "hold"
            comment = f"20선 위 상승 파동 순항 중 (청산 기준선: {fmt_price(max(ma20_curr, stop_price), currency)})"
        else:
            action = "⏸️ 관망 (진입 대기)"
            signal_type = "wait"
            comment = "추세 강도 부족 또는 조정 구간, 20일선·120선 회복 대기"

    elif group == "growth":
        # 대형 추세 성장주: 120선 추세 홀딩 우선
        if (prev <= ma120_prev and last > ma120_curr and vol_ratio >= 1.3) or (
            is_bull_align and adx >= 22 and vol_ratio >= 1.4 and rsi < 68
        ):
            action = "✅ 매수 진입"
            signal_type = "buy"
            comment = "120선 돌파 또는 정배열 눌림목 반등! 추세 매수 유효"
        elif last < ma120_curr:
            action = "🚨 매도 실행 (미보유 시 진입금지)"
            signal_type = "sell"
            comment = "120일 장기 추세선 이탈! 보유분 정리 및 신규 매수 보류"
        elif rsi >= 76 and last < ma20_curr:
            action = "💰 익절 매도"
            signal_type = "sell"
            comment = "과열권 진입 후 20일선 이탈, 수익 확정 권장"
        elif last > ma120_curr:
            action = "✊ 보유 유지"
            signal_type = "hold"
            comment = f"120선 위 상승 추세 유효, 홀딩 우선 (손절선: {fmt_price(stop_price, currency)})"
        else:
            action = "⏸️ 관망 (진입 대기)"
            signal_type = "wait"
            comment = "방향성 탐색 구간, 120선 안착 확인 후 진입"

    else:
        # 가치·경기민감 대형주(삼성전자, AXP): 과매도 역추세 + 120선 돌파 병행
        if rsi <= 30 and vol_ratio >= 1.5:
            action = "💎 역추세 분할 매수"
            signal_type = "buy"
            comment = "RSI 30↓ 과매도 + 저가 매수 거래량 유입! 120선 목표 반등 매수"
        elif prev <= ma120_prev and last > ma120_curr and adx >= 22:
            action = "✅ 추세 전환 매수"
            signal_type = "buy"
            comment = "120일선 상향 돌파 + ADX 추세 확인, 신규 매수 유효"
        elif last < ma120_curr and last < ma20_curr and rsi > 32:
            action = "🚨 매도 실행 (미보유 시 진입금지)"
            signal_type = "sell"
            comment = "120선·20선 동시 하회 약세장, 보유 시 매도 / 미보유 시 현금 대기"
        elif is_bull_align and rsi < 68:
            action = "✊ 보유 유지"
            signal_type = "hold"
            comment = "정배열 완만한 상승 흐름 유지 중"
        elif rsi >= 68:
            action = "💰 목표가 익절 매도"
            signal_type = "sell"
            comment = "단기 과열권(RSI 68↑) 도달, 박스권 상단 수익 실현 권장"
        else:
            action = "⏸️ 관망 (진입 대기)"
            signal_type = "wait"
            comment = "뚜렷한 매수/매도 신호 없음, 120선 돌파 또는 RSI 30↓ 대기"

    pos_str = "위" if diff_120_pct >= 0 else "아래"
    text = (
        f"👉 {action}\n"
        f"• 120선({fmt_price(ma120_curr, currency)}): {abs(diff_120_pct):.1f}% {pos_str} ({fmt_price_diff(diff_120_amt, currency)})\n"
        f"• RSI {rsi:.0f} | 거래량 {vol_ratio:.1f}x | ADX {adx:.0f}\n"
        f"💡 {comment}"
    )
    return {
        "action": action,
        "signalType": signal_type,
        "comment": comment,
        "text": text,
    }


def process_asset(
    name: str, ticker: str, currency: str, group: str, is_btc: bool = False
) -> tuple[str, dict | None]:
    try:
        if is_btc:
            df, last, pct = fetch_btc_df_3y()
        else:
            df = fetch_stock_df_3y(ticker)
            if len(df) < 130:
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
            group=group,
        )

        msg_block = f"■ {name} {fmt_price(last, currency)} ({arrow(pct)}{abs(pct):.1f}%)\n{res['text']}"

        # 3년치 전체 데이터(120일선 계산 완료 구간부터 최대 760거래일) 웹 대시보드 전달
        valid_df = df.iloc[119:].copy()
        idx = valid_df.index
        web_item = {
            "id": ticker,
            "name": name,
            "currency": currency,
            "group": group,
            "last": round(last, 2),
            "pct": round(pct, 2),
            "action": res["action"],
            "signalType": res["signalType"],
            "comment": res["comment"],
            "dates": valid_df["Date"].tolist(),
            "closes": [round(float(x), 2) for x in closes.loc[idx]],
            "highs": [round(float(x), 2) for x in highs.loc[idx]],
            "lows": [round(float(x), 2) for x in lows.loc[idx]],
            "ma120": [round(float(x), 2) if pd.notna(x) else None for x in ma120.loc[idx]],
            "ma20": [round(float(x), 2) if pd.notna(x) else None for x in ma20.loc[idx]],
            "rsi": [round(float(x), 1) if pd.notna(x) else 50.0 for x in rsi.loc[idx]],
            "volRatio": [round(float(x), 2) if pd.notna(x) else 1.0 for x in vol_ratio_series.loc[idx]],
            "adx": [round(float(x), 1) if pd.notna(x) else 20.0 for x in adx.loc[idx]],
            "atr": [round(float(x), 2) if pd.notna(x) else 0.0 for x in atr.loc[idx]],
        }
        return msg_block, web_item

    except Exception as e:
        print(f"[warn] {name}({ticker}) 조회 실패: {e}", file=sys.stderr)
        return f"■ {name}: 조회 일시 오류", None


def build_web_dashboard(web_items: list[dict]) -> None:
    """최근 3년 실제 주가 + 핀치줌/스와이프 + RSI/거래량/ADX 동기화 차트 웹앱 생성"""
    if not web_items:
        return
    os.makedirs("docs", exist_ok=True)
    kst_now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M KST")
    payload_json = json.dumps({"updatedAt": kst_now, "items": web_items}, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>3년 포트폴리오 백테스트 & 실시간 보조지표 대시보드</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/hammerjs@2.0.8/hammer.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-zoom@2.0.1/dist/chartjs-plugin-zoom.min.js"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen select-none">
  <div class="max-w-7xl mx-auto px-3 md:px-6 py-5">
    <!-- 헤더 -->
    <header class="flex flex-col md:flex-row md:items-center md:justify-between gap-2 border-b border-slate-800 pb-4 mb-5">
      <div>
        <h1 class="text-lg md:text-2xl font-bold text-white">📊 3년 실제 주가 백테스트 & 보조지표 대시보드</h1>
        <p class="text-xs text-slate-400 mt-1">1회 1,000만 원 투입 기준 | 자산군별(레버리지·성장·가치) 맞춤 전략 | 차트 핀치줌 & 좌우 스와이프 지원</p>
      </div>
      <div class="text-xs text-emerald-400 bg-slate-900 border border-slate-800 px-3 py-1.5 rounded-lg self-start md:self-auto">
        업데이트: <span id="updatedAt"></span>
      </div>
    </header>

    <!-- (2) 가시성이 강화된 종목 선택 그리드 버튼 -->
    <section class="mb-6">
      <div class="flex items-center justify-between mb-2">
        <span class="text-xs font-semibold text-slate-300">📌 종목 선택 (터치하여 차트 및 3년 타점 전환)</span>
        <span class="text-[11px] text-slate-400">초록: 매수 / 빨강: 매도 / 파랑: 보유 / 회색: 관망</span>
      </div>
      <div id="tickerTabs" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-5 gap-2.5"></div>
    </section>

    <!-- 선택 종목 핵심 요약 카드 -->
    <section class="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-5">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5">
        <div class="text-xs text-slate-400">현재가 (전일비)</div>
        <div id="cardPrice" class="text-base md:text-lg font-bold mt-1">-</div>
        <div id="cardGroup" class="text-[11px] text-slate-400 mt-0.5">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5">
        <div class="text-xs text-slate-400">현재 행동 판단</div>
        <div id="cardAction" class="text-sm md:text-base font-bold mt-1">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5">
        <div class="text-xs text-slate-400">3년 누적 손익 (1천만/회)</div>
        <div id="cardPnl" class="text-base md:text-lg font-bold mt-1">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5">
        <div class="text-xs text-slate-400">승률 / 총 매매횟수</div>
        <div id="cardWinRate" class="text-base md:text-lg font-bold mt-1">-</div>
      </div>
    </section>

    <!-- (3)(4) 메인 일봉 차트 + 하단 보조지표(거래량, RSI, ADX) 동기화 차트 & 매매 내역 -->
    <section class="grid grid-cols-1 lg:grid-cols-3 gap-5 mb-8">
      <div class="lg:col-span-2 bg-slate-900 border border-slate-800 rounded-xl p-3.5 md:p-4">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
          <div>
            <h2 id="chartTitle" class="font-bold text-sm md:text-base text-white">일봉 차트 & 매수(▲)/매도(▼)</h2>
            <p class="text-[11px] text-slate-400">손가락 핀치(확대/축소) 및 좌우 드래그(이동) 시 X·Y축과 하단 지표가 자동 연동됩니다</p>
          </div>
          <div class="flex items-center gap-1.5">
            <button onclick="zoomPreset(90)" class="px-2.5 py-1 text-xs bg-slate-800 hover:bg-slate-700 rounded-md text-slate-200">최근 3개월</button>
            <button onclick="zoomPreset(250)" class="px-2.5 py-1 text-xs bg-slate-800 hover:bg-slate-700 rounded-md text-slate-200">최근 1년</button>
            <button onclick="resetAllZoom()" class="px-2.5 py-1 text-xs bg-emerald-600 hover:bg-emerald-500 rounded-md text-white font-semibold">전체(3년)</button>
          </div>
        </div>

        <!-- 메인 일봉 + 이동평균선 + 매수/매도 타점 차트 -->
        <div class="h-64 md:h-72 w-full">
          <canvas id="priceChart"></canvas>
        </div>

        <!-- 하단 서브 차트 1: 거래량 배수 (20일 평균 대비) -->
        <div class="mt-3 pt-2 border-t border-slate-800/80">
          <div class="flex justify-between text-[11px] text-slate-400 mb-1">
            <span>📊 거래량 배수 (20일 평균 = 1.0x | 돌파 기준 1.5x)</span>
            <span id="latestVol" class="text-sky-400 font-semibold">-</span>
          </div>
          <div class="h-24 w-full">
            <canvas id="volChart"></canvas>
          </div>
        </div>

        <!-- 하단 서브 차트 2: RSI (14) -->
        <div class="mt-3 pt-2 border-t border-slate-800/80">
          <div class="flex justify-between text-[11px] text-slate-400 mb-1">
            <span>📈 RSI (14) — 70↑ 과열 / 30↓ 침체</span>
            <span id="latestRsi" class="text-amber-400 font-semibold">-</span>
          </div>
          <div class="h-24 w-full">
            <canvas id="rsiChart"></canvas>
          </div>
        </div>

        <!-- 하단 서브 차트 3: ADX (14) 추세 강도 -->
        <div class="mt-3 pt-2 border-t border-slate-800/80">
          <div class="flex justify-between text-[11px] text-slate-400 mb-1">
            <span>🧭 ADX (14) 추세 강도 — 25↑ 추세 유효</span>
            <span id="latestAdx" class="text-purple-400 font-semibold">-</span>
          </div>
          <div class="h-24 w-full">
            <canvas id="adxChart"></canvas>
          </div>
        </div>

        <p id="cardComment" class="text-xs text-slate-200 bg-slate-950 border border-slate-800 rounded-lg p-3 mt-3"></p>
      </div>

      <!-- 우측: 3년간 매수·매도 타점별 수익 내역 -->
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4 flex flex-col">
        <h3 class="font-bold text-sm text-white mb-1">🧾 3년간 시점별 매수·매도 수익 내역</h3>
        <p class="text-[11px] text-slate-400 mb-3">각 거래당 1,000만 원 정액 진입 기준 실현 손익</p>
        <div id="tradeList" class="space-y-2.5 overflow-y-auto max-h-[640px] pr-1 text-xs"></div>
      </div>
    </section>

    <!-- 전 종목 3년 백테스트 종합 비교표 -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 overflow-x-auto">
      <h3 class="font-bold text-sm text-white mb-3">📋 전 종목 현재 판단 & 3년 백테스트 요약</h3>
      <table class="w-full text-left text-xs">
        <thead class="text-slate-400 border-b border-slate-800">
          <tr>
            <th class="py-2.5 px-2">종목</th>
            <th class="py-2.5 px-2">자산군</th>
            <th class="py-2.5 px-2">현재가</th>
            <th class="py-2.5 px-2">현재 행동 판단</th>
            <th class="py-2.5 px-2">3년 매매</th>
            <th class="py-2.5 px-2">승률</th>
            <th class="py-2.5 px-2">3년 누적손익</th>
          </tr>
        </thead>
        <tbody id="summaryTable" class="divide-y divide-slate-800"></tbody>
      </table>
    </section>
  </div>

  <script>
    const RAW_DATA = {payload_json};
    document.getElementById("updatedAt").textContent = RAW_DATA.updatedAt;

    const UNIT_KRW = 10000000; // 1,000만 원
    let charts = {{ price: null, vol: null, rsi: null, adx: null }};
    let currentItem = null;

    const GROUP_LABEL = {{
      lev: "초고변동·레버리지",
      growth: "대형 추세 성장주",
      value: "가치·경기민감 대형주"
    }};

    function fmtMoney(val, currency) {{
      if (currency === "KRW") return Math.round(val).toLocaleString() + "원";
      return "$" + Number(val).toLocaleString(undefined, {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
    }}

    function runBacktest3Y(item) {{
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
          let shouldBuy = false;
          if (item.group === "lev") {{
            shouldBuy = (c > m20 && m20 > m120 && adx >= 25 && vol >= 1.4 && rsi >= 40 && rsi <= 68);
          }} else if (item.group === "growth") {{
            const crossUp = prevC <= prevM120 && c > m120 && vol >= 1.3;
            const pullback = c > m20 && m20 > m120 && adx >= 22 && vol >= 1.3 && rsi < 66;
            shouldBuy = crossUp || pullback;
          }} else {{
            const oversold = rsi <= 30 && vol >= 1.5;
            const crossUp = prevC <= prevM120 && c > m120 && adx >= 22;
            shouldBuy = oversold || crossUp;
          }}

          if (shouldBuy) {{
            inPos = true;
            entryPrice = c;
            entryDate = date;
            highestSinceEntry = c;
          }}
        }} else {{
          if (c > highestSinceEntry) highestSinceEntry = c;
          let shouldSell = false;
          let reason = "";

          if (item.group === "lev") {{
            const stopAtr = highestSinceEntry - 2.5 * atr;
            if (c < m20 || c < m120) {{
              shouldSell = true;
              reason = "20일선/120선 이탈 청산";
            }} else if (rsi >= 78 && c < stopAtr) {{
              shouldSell = true;
              reason = "과열(RSI 78↑) 후 ATR 트레일링 익절";
            }}
          }} else if (item.group === "growth") {{
            if (c < m120) {{
              shouldSell = true;
              reason = "120일선 하향 이탈 청산";
            }} else if (rsi >= 76 && c < m20) {{
              shouldSell = true;
              reason = "과열권(RSI 76↑) 후 20일선 이탈 익절";
            }}
          }} else {{
            if (c < m120 && c < m20 && entryPrice >= m120) {{
              shouldSell = true;
              reason = "120선 추세 이탈 손절/청산";
            }} else if (rsi >= 68) {{
              shouldSell = true;
              reason = "단기 과열(RSI 68↑) 목표 익절";
            }}
          }}

          if (shouldSell) {{
            const retPct = ((c - entryPrice) / entryPrice) * 100;
            const pnlKrw = UNIT_KRW * (retPct / 100);
            trades.push({{
              entryDate,
              entryPrice,
              exitDate: date,
              exitPrice: c,
              retPct,
              pnlKrw,
              reason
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
      bt: runBacktest3Y(item)
    }}));

    // X축 줌/팬 시 Y축 자동 스케일 및 하단 3개 서브 차트 X축 동기화
    function syncChartsAndAutoScaleY(sourceChart) {{
      const xScale = sourceChart.scales.x;
      const minIdx = Math.max(0, Math.floor(xScale.min));
      const maxIdx = Math.min(currentItem.closes.length - 1, Math.ceil(xScale.max));

      // 1. 메인 가격 차트 Y축(최고가/최저가) 동적 재계산
      let minY = Infinity;
      let maxY = -Infinity;
      for (let i = minIdx; i <= maxIdx; i++) {{
        const c = currentItem.closes[i];
        const m20 = currentItem.ma20[i];
        const m120 = currentItem.ma120[i];
        if (c != null) {{ minY = Math.min(minY, c); maxY = Math.max(maxY, c); }}
        if (m20 != null) {{ minY = Math.min(minY, m20); maxY = Math.max(maxY, m20); }}
        if (m120 != null) {{ minY = Math.min(minY, m120); maxY = Math.max(maxY, m120); }}
      }}
      if (minY < Infinity && maxY > -Infinity) {{
        const pad = (maxY - minY) * 0.06 || maxY * 0.02;
        charts.price.options.scales.y.min = minY - pad;
        charts.price.options.scales.y.max = maxY + pad;
        charts.price.update("none");
      }}

      // 2. 서브 차트(거래량, RSI, ADX) X축 범위 동기화
      ["vol", "rsi", "adx"].forEach(key => {{
        if (charts[key] && charts[key] !== sourceChart) {{
          charts[key].options.scales.x.min = minIdx;
          charts[key].options.scales.x.max = maxIdx;
          charts[key].update("none");
        }}
      }});
    }}

    function zoomPreset(days) {{
      if (!currentItem || !charts.price) return;
      const total = currentItem.dates.length;
      const minIdx = Math.max(0, total - days);
      const maxIdx = total - 1;
      charts.price.options.scales.x.min = minIdx;
      charts.price.options.scales.x.max = maxIdx;
      charts.price.update("none");
      syncChartsAndAutoScaleY(charts.price);
    }}

    function resetAllZoom() {{
      if (!currentItem || !charts.price) return;
      charts.price.options.scales.x.min = 0;
      charts.price.options.scales.x.max = currentItem.dates.length - 1;
      charts.price.update("none");
      syncChartsAndAutoScaleY(charts.price);
    }}

    function getBadgeStyle(signalType) {{
      if (signalType === "buy") return "bg-emerald-500/20 text-emerald-300 border-emerald-500/40";
      if (signalType === "sell") return "bg-rose-500/20 text-rose-300 border-rose-500/40";
      if (signalType === "hold") return "bg-sky-500/20 text-sky-300 border-sky-500/40";
      return "bg-slate-800 text-slate-300 border-slate-700";
    }}

    function selectTicker(idx) {{
      const {{ item, bt }} = results[idx];
      currentItem = item;

      // 종목 버튼 활성 상태 스타일 업데이트
      document.querySelectorAll(".ticker-card-btn").forEach((btn, i) => {{
        if (i === idx) {{
          btn.className = "ticker-card-btn text-left p-3 rounded-xl border-2 border-emerald-400 bg-slate-800/90 shadow-lg shadow-emerald-950/40 transition";
        }} else {{
          btn.className = "ticker-card-btn text-left p-3 rounded-xl border border-slate-800 bg-slate-900/90 hover:border-slate-600 transition";
        }}
      }});

      const pctSign = item.pct >= 0 ? "+" : "";
      document.getElementById("cardPrice").textContent = `${{fmtMoney(item.last, item.currency)}} (${{pctSign}}${{item.pct}}%)`;
      document.getElementById("cardGroup").textContent = `자산군: ${{GROUP_LABEL[item.group]}}`;
      const actionEl = document.getElementById("cardAction");
      actionEl.textContent = item.action;
      actionEl.className = `text-sm md:text-base font-bold mt-1 ${{
        item.signalType === "buy" ? "text-emerald-400" :
        item.signalType === "sell" ? "text-rose-400" :
        item.signalType === "hold" ? "text-sky-400" : "text-amber-300"
      }}`;

      const pnlMan = Math.round(bt.totalPnl / 10000);
      const pnlEl = document.getElementById("cardPnl");
      pnlEl.textContent = `${{pnlMan >= 0 ? "+" : ""}}${{pnlMan.toLocaleString()}}만 원`;
      pnlEl.className = `text-base md:text-lg font-bold mt-1 ${{pnlMan >= 0 ? "text-emerald-400" : "text-rose-400"}}`;
      document.getElementById("cardWinRate").textContent = `${{bt.winRate.toFixed(0)}}% (${{bt.trades.length}}회)`;
      document.getElementById("chartTitle").textContent = `${{item.name}} (${{item.id}}) 3년 일봉 & 매수·매도 타점`;
      document.getElementById("cardComment").textContent = `💡 ${{item.comment}}`;

      const lastIdx = item.dates.length - 1;
      document.getElementById("latestVol").textContent = `현재 ${{item.volRatio[lastIdx]}}x`;
      document.getElementById("latestRsi").textContent = `현재 ${{item.rsi[lastIdx]}}`;
      document.getElementById("latestAdx").textContent = `현재 ${{item.adx[lastIdx]}}`;

      // 매수/매도 마커
      const buyPoints = item.dates.map(d => {{
        const found = bt.trades.find(t => t.entryDate === d);
        return found ? found.entryPrice : null;
      }});
      const sellPoints = item.dates.map(d => {{
        const found = bt.trades.find(t => t.exitDate.startsWith(d));
        return found ? found.exitPrice : null;
      }});

      Object.values(charts).forEach(c => {{ if (c) c.destroy(); }});

      const zoomOptions = {{
        pan: {{
          enabled: true,
          mode: "x",
          onPan: ({{ chart }}) => syncChartsAndAutoScaleY(chart)
        }},
        zoom: {{
          wheel: {{ enabled: true }},
          pinch: {{ enabled: true }},
          mode: "x",
          onZoom: ({{ chart }}) => syncChartsAndAutoScaleY(chart)
        }}
      }};

      // 1. 메인 가격 차트
      charts.price = new Chart(document.getElementById("priceChart").getContext("2d"), {{
        type: "line",
        data: {{
          labels: item.dates,
          datasets: [
            {{ label: "종가", data: item.closes, borderColor: "#38bdf8", borderWidth: 1.8, pointRadius: 0, tension: 0.05, order: 3 }},
            {{ label: "20일선", data: item.ma20, borderColor: "#fbbf24", borderWidth: 1.2, pointRadius: 0, borderDash: [4, 4], order: 4 }},
            {{ label: "120일선", data: item.ma120, borderColor: "#a855f7", borderWidth: 1.5, pointRadius: 0, order: 5 }},
            {{ label: "매수(▲)", data: buyPoints, borderColor: "#10b981", backgroundColor: "#10b981", pointStyle: "triangle", pointRadius: 8, showLine: false, order: 1 }},
            {{ label: "매도(▼)", data: sellPoints, borderColor: "#f43f5e", backgroundColor: "#f43f5e", pointStyle: "triangle", rotation: 180, pointRadius: 8, showLine: false, order: 2 }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          interaction: {{ mode: "index", intersect: false }},
          plugins: {{
            legend: {{ labels: {{ color: "#cbd5e1", font: {{ size: 11 }}, boxWidth: 12 }} }},
            zoom: zoomOptions
          }},
          scales: {{
            x: {{ ticks: {{ color: "#64748b", maxTicksLimit: 8 }}, grid: {{ color: "#1e293b" }} }},
            y: {{ position: "right", ticks: {{ color: "#94a3b8" }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

      // 2. 거래량 배수 서브 차트
      charts.vol = new Chart(document.getElementById("volChart").getContext("2d"), {{
        type: "bar",
        data: {{
          labels: item.dates,
          datasets: [{{
            label: "거래량 배수",
            data: item.volRatio,
            backgroundColor: item.volRatio.map(v => v >= 1.5 ? "#38bdf8" : "#334155")
          }}]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          plugins: {{ legend: {{ display: false }}, zoom: zoomOptions }},
          scales: {{
            x: {{ display: false }},
            y: {{ position: "right", ticks: {{ color: "#64748b", font: {{ size: 10 }}, maxTicksLimit: 3 }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

      // 3. RSI 서브 차트
      charts.rsi = new Chart(document.getElementById("rsiChart").getContext("2d"), {{
        type: "line",
        data: {{
          labels: item.dates,
          datasets: [
            {{ label: "RSI", data: item.rsi, borderColor: "#fbbf24", borderWidth: 1.5, pointRadius: 0 }},
            {{ label: "과열(70)", data: item.dates.map(() => 70), borderColor: "rgba(244,63,94,0.45)", borderWidth: 1, borderDash: [3, 3], pointRadius: 0 }},
            {{ label: "침체(30)", data: item.dates.map(() => 30), borderColor: "rgba(16,185,129,0.45)", borderWidth: 1, borderDash: [3, 3], pointRadius: 0 }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          plugins: {{ legend: {{ display: false }}, zoom: zoomOptions }},
          scales: {{
            x: {{ display: false }},
            y: {{ position: "right", min: 0, max: 100, ticks: {{ color: "#64748b", font: {{ size: 10 }}, stepSize: 35 }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

      // 4. ADX 서브 차트
      charts.adx = new Chart(document.getElementById("adxChart").getContext("2d"), {{
        type: "line",
        data: {{
          labels: item.dates,
          datasets: [
            {{ label: "ADX", data: item.adx, borderColor: "#c084fc", borderWidth: 1.5, pointRadius: 0 }},
            {{ label: "추세기준(25)", data: item.dates.map(() => 25), borderColor: "rgba(192,132,252,0.45)", borderWidth: 1, borderDash: [3, 3], pointRadius: 0 }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          plugins: {{ legend: {{ display: false }}, zoom: zoomOptions }},
          scales: {{
            x: {{ ticks: {{ color: "#64748b", maxTicksLimit: 8, font: {{ size: 10 }} }}, grid: {{ color: "#1e293b" }} }},
            y: {{ position: "right", min: 0, ticks: {{ color: "#64748b", font: {{ size: 10 }}, maxTicksLimit: 3 }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

      // 매매 내역 리스트 렌더링
      const listEl = document.getElementById("tradeList");
      if (!bt.trades.length) {{
        listEl.innerHTML = `<div class="text-slate-400 py-8 text-center">조건을 충족한 매매 신호가 없습니다.</div>`;
      }} else {{
        listEl.innerHTML = bt.trades.slice().reverse().map((t, revIdx) => {{
          const tradeNo = bt.trades.length - revIdx;
          const m = Math.round(t.pnlKrw / 10000);
          const color = m >= 0 ? "text-emerald-400" : "text-rose-400";
          return `
            <div class="bg-slate-950 border border-slate-800 rounded-lg p-3">
              <div class="flex justify-between items-center font-bold">
                <span class="text-slate-200">#${{tradeNo}} ${{t.entryDate}} → ${{t.exitDate}}</span>
                <span class="${{color}}">${{m >= 0 ? "+" : ""}}${{m.toLocaleString()}}만 (${{t.retPct >= 0 ? "+" : ""}}${{t.retPct.toFixed(1)}}%)</span>
              </div>
              <div class="text-slate-400 mt-1">매수 ${{fmtMoney(t.entryPrice, item.currency)}} → 매도 ${{fmtMoney(t.exitPrice, item.currency)}}</div>
              <div class="text-slate-500 mt-0.5">${{t.reason}}</div>
            </div>
          `;
        }}).join("");
      }}
    }}

    // 종목 그리드 버튼 및 하단 테이블 생성
    const tabsEl = document.getElementById("tickerTabs");
    const tableEl = document.getElementById("summaryTable");
    results.forEach(({{ item, bt }}, idx) => {{
      const pctSign = item.pct >= 0 ? "+" : "";
      const pctColor = item.pct >= 0 ? "text-emerald-400" : "text-rose-400";
      const badgeCls = getBadgeStyle(item.signalType);

      const btn = document.createElement("button");
      btn.onclick = () => selectTicker(idx);
      btn.innerHTML = `
        <div class="flex items-center justify-between">
          <span class="font-bold text-sm text-white">${{item.name}}</span>
          <span class="text-xs font-semibold ${{pctColor}}">${{pctSign}}${{item.pct}}%</span>
        </div>
        <div class="mt-1.5">
          <span class="inline-block text-[11px] px-2 py-0.5 rounded border ${{badgeCls}} font-medium">${{item.action}}</span>
        </div>
      `;
      tabsEl.appendChild(btn);

      const pnlMan = Math.round(bt.totalPnl / 10000);
      const tr = document.createElement("tr");
      tr.className = "hover:bg-slate-800/60 cursor-pointer";
      tr.onclick = () => {{ selectTicker(idx); window.scrollTo({{ top: 0, behavior: "smooth" }}); }};
      tr.innerHTML = `
        <td class="py-2.5 px-2 font-bold text-white">${{item.name}}</td>
        <td class="py-2.5 px-2 text-slate-400">${{GROUP_LABEL[item.group]}}</td>
        <td class="py-2.5 px-2">${{fmtMoney(item.last, item.currency)}}</td>
        <td class="py-2.5 px-2 font-semibold">${{item.action}}</td>
        <td class="py-2.5 px-2">${{bt.trades.length}}회</td>
        <td class="py-2.5 px-2">${{bt.winRate.toFixed(0)}}%</td>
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
    print(f"[info] docs/index.html 생성 완료 ({len(web_items)}개 종목, 최근 3년 데이터)")


def build_messages_and_web(market: str = "all") -> list[str]:
    web_items = []
    kr_msgs, us_msgs, btc_msgs = [], [], []

    for name, ticker, currency, group in HOLDINGS:
        msg, w_item = process_asset(name, ticker, currency, group, is_btc=False)
        if w_item:
            web_items.append(w_item)
        if currency == "KRW":
            kr_msgs.append(msg)
        else:
            us_msgs.append(msg)

    btc_msg, btc_w_item = process_asset("BTC", "KRW-BTC", "KRW", "lev", is_btc=True)
    if btc_w_item:
        web_items.append(btc_w_item)
    btc_msgs.append(btc_msg)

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

    dashboard_url = get_dashboard_url()
    messages.append(f"📊 3년 실제 주가 차트·백테스트 타점 웹앱 보기\n{dashboard_url}")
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
        "button_title": "📊 3년 차트·지표 웹앱 열기",
    }
    r = HTTP.post(
        "https://kapi.kakao.com/v2/api/talk/memo/default/send",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=25,
    )
    r.raise_for_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="3년 주식/BTC 보조지표 카카오톡 알림 및 웹앱 생성")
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
