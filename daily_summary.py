"""보유 주식 + 비트코인 보조지표 분석 카카오톡 전송 및 GitHub Pages용 실제 주가 대시보드(docs/index.html) 생성."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

# (ID, 표시 이름, yfinance 티커, 통화)
HOLDINGS = [
    ("005930", "삼성전자", "005930.KS", "KRW"),
    ("000660", "SK하이닉스", "000660.KS", "KRW"),
    ("AXP", "AXP", "AXP", "USD"),
    ("GOOG", "GOOG", "GOOG", "USD"),
    ("NVDA", "NVDA", "NVDA", "USD"),
    ("PLTR", "PLTR", "PLTR", "USD"),
    ("TQQQ", "TQQQ", "TQQQ", "USD"),
    ("TSLA", "TSLA", "TSLA", "USD"),
    ("SPXL", "SPXL", "SPXL", "USD"),
]

KAKAO_TEXT_LIMIT = 195  # 카카오톡 기본 텍스트 템플릿 제한(200자) 안전선
KST = timezone(timedelta(hours=9))


def get_dashboard_url() -> str:
    """GitHub Actions 환경변수에서 본인 리포지토리의 GitHub Pages 주소를 자동 조합"""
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
    """Wilder's Smoothing 기반 RSI 시리즈 계산"""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss
    return (100 - (100 / (1 + rs))).fillna(50)


def calc_atr_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """ATR(14) 평균 진폭 계산"""
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.rolling(window=period, min_periods=1).mean()


def calc_adx_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """ADX(14) 추세 강도 지수 계산"""
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)

    atr = calc_atr_series(high, low, close, period).replace(0, 1e-9)
    plus_di = 100 * (plus_dm.ewm(alpha=1 / period, min_periods=period).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(alpha=1 / period, min_periods=period).mean() / atr)
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)).fillna(20)
    return dx.ewm(alpha=1 / period, min_periods=period).mean().fillna(20)


def analyze_indicators(
    last: float,
    prev: float,
    ma120_curr: float,
    ma120_prev: float,
    ma20_curr: float,
    ma20_prev: float,
    rsi: float,
    vol_ratio: float,
    adx: float,
    atr: float,
    currency: str,
) -> str:
    """
    (1) 종목별 SUMMARY
    (2) 매수 / 매도 판단 근거 (120선, 20선, RSI, 거래량, ADX, ATR 기준/현재값)
    (3) 매수 / 매도 / 관망 타이밍 결론
    """
    diff_120_pct = (last / ma120_curr - 1) * 100
    diff_120_amt = last - ma120_curr
    is_bull_align = last > ma20_curr > ma120_curr
    is_ma20_up = ma20_curr > ma20_prev

    # (3) 행동 타이밍 및 (1) 요약 코멘트 결정
    if prev <= ma120_prev and last > ma120_curr:
        if vol_ratio >= 1.3 and adx >= 24 and rsi < 72 and is_ma20_up:
            action = "✅ 매수 타이밍입니다!"
            summary = "120선 돌파+거래량/ADX 추세 모두 충족! 적극 진입 구간"
        elif rsi >= 72:
            action = "⏸️ 관망 (단기 과열)"
            summary = "120선은 돌파했으나 RSI 과열(72↑), 눌림목 대기"
        else:
            action = "👀 분할 매수 / 관망"
            summary = "120선 돌파했으나 거래량(1.3x↑) 또는 추세강도(ADX 24↑) 보강 필요"
    elif prev >= ma120_prev and last < ma120_curr:
        action = "🚨 매도 타이밍입니다!"
        summary = "120일 생명선 하향 이탈! 리스크 관리 및 현금화 권장"
    elif last > ma120_curr:
        if is_bull_align and vol_ratio >= 1.3 and adx >= 24 and rsi < 72:
            action = "✅ 매수 / 추세 보유 타이밍입니다!"
            summary = "20·120선 정배열 상승 + 강한 추세(ADX)·수급 유입"
        elif rsi >= 75:
            action = "💰 분할 매도(익절) 타이밍입니다!"
            summary = "단기 과열권(RSI 75↑) 도달, 일부 수익 실현 검토"
        elif last < ma20_curr:
            action = "⚠️ 비중 축소 / 관망 타이밍입니다!"
            summary = "120선 위이나 20일선 단기 이탈, 재안착 확인 필요"
        else:
            action = "✊ 보유 유지 (관망)"
            summary = "정배열 상승 추세 순항 중, 손절선(2×ATR) 지키며 홀딩"
    else:
        if rsi <= 32 and vol_ratio >= 1.4 and last > prev:
            action = "💎 단기 반등 매수 검토 (역추세)"
            summary = "과매도권(RSI 32↓) 저가 매수 거래량 유입, 짧은 반등 노림"
        else:
            action = "🛑 매도 / 현금 관망 타이밍입니다!"
            summary = "120선 아래 약세 구간, 120선 안착 전까지 관망 유지"

    pos_str = "위" if diff_120_pct >= 0 else "아래"
    stop_price = last - (2 * atr)

    # (2) 판단 근거 상세 (Target vs Spec)
    basis = (
        f"• 120선({fmt_price(ma120_curr, currency)}): {abs(diff_120_pct):.1f}% {pos_str} ({fmt_price_diff(diff_120_amt, currency)})\n"
        f"• 추세/모멘텀: {'20선위' if last > ma20_curr else '20선아래'} | ADX {adx:.0f}(기준24↑) | RSI {rsi:.0f}(72↑과열/32↓침체)\n"
        f"• 거래량: {vol_ratio:.1f}x(기준1.3x↑) | 손절기준(2ATR): {fmt_price(stop_price, currency)}"
    )

    return f"👉 {action}\n📝 요약: {summary}\n{basis}"


def fetch_stock_dataset(stock_id: str, name: str, ticker: str, currency: str) -> dict | None:
    """yfinance에서 실제 1년 일봉 데이터를 가져와 백테스트용 dict 및 카톡 텍스트 생성"""
    try:
        hist = yf.Ticker(ticker).history(period="1y").dropna()
        if len(hist) < 121:
            return None

        dates = [idx.strftime("%Y-%m-%d") for idx in hist.index]
        closes = hist["Close"]
        highs = hist["High"]
        lows = hist["Low"]
        volumes = hist["Volume"]

        ma120 = closes.rolling(window=120).mean().bfill()
        ma20 = closes.rolling(window=20).mean().bfill()
        rsi = calc_rsi_series(closes, 14)
        atr14 = calc_atr_series(highs, lows, closes, 14)
        adx14 = calc_adx_series(highs, lows, closes, 14)
        vol_avg20 = volumes.rolling(window=20, min_periods=1).mean().replace(0, 1)
        vol_ratio_series = (volumes / vol_avg20).fillna(1.0)

        last = float(closes.iloc[-1])
        prev = float(closes.iloc[-2])
        pct = (last / prev - 1) * 100

        kakao_info = analyze_indicators(
            last=last,
            prev=prev,
            ma120_curr=float(ma120.iloc[-1]),
            ma120_prev=float(ma120.iloc[-2]),
            ma20_curr=float(ma20.iloc[-1]),
            ma20_prev=float(ma20.iloc[-2]),
            rsi=float(rsi.iloc[-1]),
            vol_ratio=float(vol_ratio_series.iloc[-1]),
            adx=float(adx14.iloc[-1]),
            atr=float(atr14.iloc[-1]),
            currency=currency,
        )
        kakao_text = f"■ {name} {fmt_price(last, currency)} ({arrow(pct)}{abs(pct):.1f}%)\n{kakao_info}"

        round_fn = (lambda v: int(round(v))) if currency == "KRW" else (lambda v: round(float(v), 2))
        return {
            "id": stock_id,
            "name": name,
            "ticker": ticker,
            "market": currency,
            "kakao_text": kakao_text,
            "dates": dates,
            "prices": [round_fn(v) for v in closes],
            "ma20": [round_fn(v) for v in ma20],
            "ma120": [round_fn(v) for v in ma120],
            "rsi": [int(round(v)) for v in rsi],
            "adx14": [int(round(v)) for v in adx14],
            "atr14": [round_fn(v) for v in atr14],
            "volumes": [round(float(v), 2) for v in vol_ratio_series],
        }
    except Exception as e:
        print(f"[warn] {ticker}: {e}", file=sys.stderr)
        return None


def fetch_btc_dataset() -> dict | None:
    """업비트 API에서 비트코인 실제 200일 일봉 데이터를 가져와 백테스트용 dict 및 카톡 텍스트 생성"""
    try:
        ticker_res = requests.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=10)
        ticker_res.raise_for_status()
        t_data = ticker_res.json()[0]
        last = float(t_data["trade_price"])
        pct = float(t_data["signed_change_rate"]) * 100

        candle_res = requests.get(
            "https://api.upbit.com/v1/candles/days",
            params={"market": "KRW-BTC", "count": 200},
            timeout=10,
        )
        candle_res.raise_for_status()
        candles = list(reversed(candle_res.json()))

        dates = [c["candle_date_time_kst"][:10] for c in candles]
        closes = pd.Series([float(c["trade_price"]) for c in candles])
        highs = pd.Series([float(c["high_price"]) for c in candles])
        lows = pd.Series([float(c["low_price"]) for c in candles])
        volumes = pd.Series([float(c["candle_acc_trade_volume"]) for c in candles])
        closes.iloc[-1] = last  # 실시간 현재가 반영

        ma120 = closes.rolling(window=120).mean().bfill()
        ma20 = closes.rolling(window=20).mean().bfill()
        rsi = calc_rsi_series(closes, 14)
        atr14 = calc_atr_series(highs, lows, closes, 14)
        adx14 = calc_adx_series(highs, lows, closes, 14)
        vol_avg20 = volumes.rolling(window=20, min_periods=1).mean().replace(0, 1)
        vol_ratio_series = (volumes / vol_avg20).fillna(1.0)

        kakao_info = analyze_indicators(
            last=last,
            prev=float(closes.iloc[-2]),
            ma120_curr=float(ma120.iloc[-1]),
            ma120_prev=float(ma120.iloc[-2]),
            ma20_curr=float(ma20.iloc[-1]),
            ma20_prev=float(ma20.iloc[-2]),
            rsi=float(rsi.iloc[-1]),
            vol_ratio=float(vol_ratio_series.iloc[-1]),
            adx=float(adx14.iloc[-1]),
            atr=float(atr14.iloc[-1]),
            currency="KRW",
        )
        kakao_text = f"■ BTC {last:,.0f}원 ({arrow(pct)}{abs(pct):.1f}%)\n{kakao_info}"

        return {
            "id": "BTC",
            "name": "비트코인(BTC)",
            "ticker": "KRW-BTC",
            "market": "KRW",
            "kakao_text": kakao_text,
            "dates": dates,
            "prices": [int(round(v)) for v in closes],
            "ma20": [int(round(v)) for v in ma20],
            "ma120": [int(round(v)) for v in ma120],
            "rsi": [int(round(v)) for v in rsi],
            "adx14": [int(round(v)) for v in adx14],
            "atr14": [int(round(v)) for v in atr14],
            "volumes": [round(float(v), 2) for v in vol_ratio_series],
        }
    except Exception as e:
        print(f"[warn] BTC: {e}", file=sys.stderr)
        return None


def update_web_dashboard(all_datasets: list[dict]) -> None:
    """실제 시세 데이터를 docs/index.html 웹앱 파일에 주입하여 저장"""
    html_path = Path("docs/index.html")
    if not html_path.exists():
        print("[warn] docs/index.html 템플릿이 없어 웹 대시보드 갱신을 건너뜁니다.", file=sys.stderr)
        return

    updated_at = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    payload = {
        "updatedAt": updated_at,
        "stocks": [
            {k: v for k, v in d.items() if k != "kakao_text"}
            for d in all_datasets
        ],
    }
    json_str = json.dumps(payload, ensure_ascii=False)

    content = html_path.read_text(encoding="utf-8")
    start_marker = "/* __REAL_DATA_START__ */"
    end_marker = "/* __REAL_DATA_END__ */"
    if start_marker in content and end_marker in content:
        before = content.split(start_marker)[0]
        after = content.split(end_marker)[1]
        new_content = f"{before}{start_marker}\n        const EMBEDDED_REAL_DATA = {json_str};\n        {end_marker}{after}"
        html_path.write_text(new_content, encoding="utf-8")
        print(f"[웹앱 갱신 완료] docs/index.html ({len(all_datasets)}개 종목 실제 시세 반영)")


def build_messages(datasets_by_id: dict[str, dict], market: str = "all") -> list[str]:
    """선택된 시장(kr, us, btc, all)의 카카오톡 메시지 분할 조립"""
    sections = []
    if market in ("all", "kr"):
        kr_items = [
            datasets_by_id[h[0]]["kakao_text"] if h[0] in datasets_by_id else f"{h[1]} 조회 실패"
            for h in HOLDINGS if h[2] == "KRW"
        ]
        sections.append(("[한국 주식]", kr_items))
    if market in ("all", "us"):
        us_items = [
            datasets_by_id[h[0]]["kakao_text"] if h[0] in datasets_by_id else f"{h[1]} 조회 실패"
            for h in HOLDINGS if h[2] == "USD"
        ]
        sections.append(("[미국 주식]", us_items))
    if market in ("all", "btc"):
        btc_item = datasets_by_id["BTC"]["kakao_text"] if "BTC" in datasets_by_id else "BTC 조회 실패"
        sections.append(("[비트코인]", [btc_item]))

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
    return messages


def refresh_access_token() -> str:
    data = {
        "grant_type": "refresh_token",
        "client_id": os.environ["KAKAO_REST_API_KEY"],
        "refresh_token": os.environ["KAKAO_REFRESH_TOKEN"],
    }
    if os.environ.get("KAKAO_CLIENT_SECRET"):
        data["client_secret"] = os.environ["KAKAO_CLIENT_SECRET"]
    r = requests.post("https://kauth.kakao.com/oauth/token", data=data, timeout=10)
    if not r.ok:
        print("[토큰 갱신 실패]", r.status_code, r.text, file=sys.stderr)
    r.raise_for_status()
    body = r.json()
    if "refresh_token" in body:
        print(
            "[알림] 새 refresh_token 발급됨:\n" + body["refresh_token"],
            file=sys.stderr,
        )
    return body["access_token"]


def send_kakao(access_token: str, text: str, web_url: str) -> None:
    """실제 주가 웹앱 링크 버튼이 포함된 카카오톡 메시지 전송"""
    template = {
        "object_type": "text",
        "text": text,
        "link": {
            "web_url": web_url,
            "mobile_web_url": web_url,
        },
        "button_title": "📊 실제 주가 백테스트 차트 보기",
    }
    r = requests.post(
        "https://kapi.kakao.com/v2/api/talk/memo/default/send",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=10,
    )
    r.raise_for_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="실제 주가 지표 알림 및 웹앱 데이터 갱신")
    parser.add_argument(
        "--market",
        choices=["all", "kr", "us", "btc"],
        default="all",
        help="카톡 발송 시장 선택 (웹앱 데이터는 항상 전 종목 최신화)",
    )
    args = parser.parse_args()

    # 1. 웹앱(docs/index.html) 최신화를 위해 전 종목 실제 1년 일봉 수집
    all_datasets = []
    for h in HOLDINGS:
        ds = fetch_stock_dataset(*h)
        if ds:
            all_datasets.append(ds)
    btc_ds = fetch_btc_dataset()
    if btc_ds:
        all_datasets.append(btc_ds)

    if all_datasets:
        update_web_dashboard(all_datasets)

    # 2. 선택된 시장의 카카오톡 메시지 발송 (실제 주가 웹앱 링크 포함)
    datasets_map = {d["id"]: d for d in all_datasets}
    dashboard_url = get_dashboard_url()
    token = refresh_access_token()
    messages = build_messages(datasets_map, market=args.market)
    for msg in messages:
        send_kakao(token, msg, dashboard_url)
    print(f"[{args.market.upper()}] 전송 완료 (총 {len(messages)}건 / 링크: {dashboard_url})")
