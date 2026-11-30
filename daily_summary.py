"""보유 주식 + 비트코인 120일 이평선 및 핵심 보조지표(RSI, 20MA, 거래량) 요약을 카카오톡으로 전송."""
import json
import os
import sys

import pandas as pd
import requests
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

# 카카오톡 기본 텍스트 템플릿 글자 수 제한 (최대 200자, 안전을 위해 195자로 설정)
KAKAO_TEXT_LIMIT = 195


def arrow(pct: float) -> str:
    """등락률 부호에 따른 화살표 반환"""
    return "▲" if pct > 0 else "▼" if pct < 0 else "-"


def fmt_price(price: float, currency: str) -> str:
    """통화에 맞춘 가격 포맷팅"""
    return f"{price:,.0f}원" if currency == "KRW" else f"${price:,.2f}"


def calc_rsi(series: pd.Series, period: int = 14) -> float:
    """Wilder's Smoothing 방식의 RSI(14) 계산"""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    return float(rsi.iloc[-1])


def analyze_indicators(
    last: float,
    prev: float,
    ma120_curr: float,
    ma120_prev: float,
    ma20_curr: float,
    rsi: float,
    vol_ratio: float,
) -> str:
    """
    120일 이평선 + 20일 이평선 + RSI(14) + 거래량 비율 종합 분석
    """
    diff_120 = (last / ma120_curr - 1) * 100
    is_bull_align = last > ma20_curr > ma120_curr  # 정배열 여부

    # 1. 기본 120선 위치 및 돌파 상태 판별
    if prev <= ma120_prev and last > ma120_curr:
        if vol_ratio >= 1.5 and rsi < 70:
            status = "🔥강력상향돌파(거래량↑)"
        else:
            status = "🚨120선 상향돌파"
    elif prev >= ma120_prev and last < ma120_curr:
        status = "💧120선 하향돌파(매도검토)"
    elif last > ma120_curr:
        if rsi >= 70:
            status = "⚠️120선위(단기과열)"
        elif is_bull_align:
            status = "📈정배열상승"
        else:
            status = "120선위(단기조정)"
    else:
        if rsi <= 30:
            status = "💎120선아래(과매도반등주목)"
        else:
            status = "❄️120선아래"

    # 2. 상세 보조지표 문자열 조립 (이격도, RSI, 거래량배수)
    return f"[{status} {diff_120:+.1f}% | RSI:{rsi:.0f} | 거래:{vol_ratio:.1f}x]"


def stock_line(name: str, ticker: str, currency: str) -> str:
    """개별 주식의 현재가, 등락률 및 종합 보조지표 상태 반환"""
    try:
        hist = yf.Ticker(ticker).history(period="1y").dropna()
        if len(hist) < 121:
            return f"{name}: 데이터 부족"

        closes = hist["Close"]
        volumes = hist["Volume"]

        last = float(closes.iloc[-1])
        prev = float(closes.iloc[-2])
        pct = (last / prev - 1) * 100

        # 이동평균선 (120일, 20일)
        ma120 = closes.rolling(window=120).mean()
        ma20 = closes.rolling(window=20).mean()

        # RSI (14일)
        rsi = calc_rsi(closes, 14)

        # 거래량 비율 (당일 거래량 / 최근 20일 평균 거래량)
        vol_avg20 = float(volumes.rolling(window=20).mean().iloc[-1])
        vol_curr = float(volumes.iloc[-1])
        vol_ratio = (vol_curr / vol_avg20) if vol_avg20 > 0 else 1.0

        info = analyze_indicators(
            last=last,
            prev=prev,
            ma120_curr=float(ma120.iloc[-1]),
            ma120_prev=float(ma120.iloc[-2]),
            ma20_curr=float(ma20.iloc[-1]),
            rsi=rsi,
            vol_ratio=vol_ratio,
        )
        return f"{name} {fmt_price(last, currency)}({arrow(pct)}{abs(pct):.1f}%)\n ↳{info}"

    except Exception as e:
        print(f"[warn] {ticker}: {e}", file=sys.stderr)
        return f"{name} 조회 실패"


def btc_line() -> str:
    """업비트 API를 이용한 비트코인 현재가 및 종합 보조지표 상태 반환"""
    try:
        # 1. 현재가 및 24시간 등락률
        ticker_res = requests.get(
            "https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=10
        )
        ticker_res.raise_for_status()
        ticker_data = ticker_res.json()[0]
        last = float(ticker_data["trade_price"])
        pct = float(ticker_data["signed_change_rate"]) * 100

        # 2. 일봉 캔들 150개 조회 (RSI 안정화 및 120일 이평선 계산용)
        candle_res = requests.get(
            "https://api.upbit.com/v1/candles/days",
            params={"market": "KRW-BTC", "count": 150},
            timeout=10,
        )
        candle_res.raise_for_status()
        # 업비트는 최신순으로 반환하므로 과거->최신 순으로 역순 정렬
        candles = list(reversed(candle_res.json()))

        closes = pd.Series([float(c["trade_price"]) for c in candles])
        volumes = pd.Series([float(c["candle_acc_trade_volume"]) for c in candles])

        prev = float(closes.iloc[-2])
        ma120 = closes.rolling(window=120).mean()
        ma20 = closes.rolling(window=20).mean()
        rsi = calc_rsi(closes, 14)

        vol_avg20 = float(volumes.rolling(window=20).mean().iloc[-1])
        vol_curr = float(volumes.iloc[-1])
        vol_ratio = (vol_curr / vol_avg20) if vol_avg20 > 0 else 1.0

        info = analyze_indicators(
            last=last,
            prev=prev,
            ma120_curr=float(ma120.iloc[-1]),
            ma120_prev=float(ma120.iloc[-2]),
            ma20_curr=float(ma20.iloc[-1]),
            rsi=rsi,
            vol_ratio=vol_ratio,
        )
        return f"BTC {last:,.0f}원({arrow(pct)}{abs(pct):.1f}%)\n ↳{info}"

    except Exception as e:
        print(f"[warn] BTC: {e}", file=sys.stderr)
        return "BTC 조회 실패"


def build_messages() -> list[str]:
    """카카오톡 전송용 메시지 리스트 생성 (글자 수 제한 자동 분할)"""
    kr = [stock_line(*h) for h in HOLDINGS if h[2] == "KRW"]
    us = [stock_line(*h) for h in HOLDINGS if h[2] == "USD"]
    sections = [
        "[한국 주식]\n" + "\n".join(kr),
        "[미국 주식]\n" + "\n".join(us),
        "[비트코인]\n" + btc_line(),
    ]

    messages, cur = [], ""
    for sec in sections:
        for chunk in split_long(sec):
            if cur and len(cur) + 2 + len(chunk) > KAKAO_TEXT_LIMIT:
                messages.append(cur)
                cur = chunk
            else:
                cur = f"{cur}\n\n{chunk}" if cur else chunk
    if cur:
        messages.append(cur)
    return messages


def split_long(sec: str) -> list[str]:
    """섹션 길이가 제한을 넘을 경우 줄 단위로 분할"""
    if len(sec) <= KAKAO_TEXT_LIMIT:
        return [sec]
    header, *lines = sec.split("\n")
    out, cur = [], header
    for line in lines:
        if len(cur) + 1 + len(line) > KAKAO_TEXT_LIMIT:
            out.append(cur)
            cur = f"{header}(계속)\n{line}"
        else:
            cur += "\n" + line
    out.append(cur)
    return out


def refresh_access_token() -> str:
    """카카오 액세스 토큰 갱신"""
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
            "[알림] 새 refresh_token이 발급되었습니다. "
            "KAKAO_REFRESH_TOKEN 값을 아래로 교체하세요:\n" + body["refresh_token"],
            file=sys.stderr,
        )
    return body["access_token"]


def send_kakao(access_token: str, text: str) -> None:
    """카카오톡 나에게 보내기 API 호출"""
    template = {
        "object_type": "text",
        "text": text,
        "link": {
            "web_url": "https://finance.yahoo.com",
            "mobile_web_url": "https://finance.yahoo.com",
        },
    }
    r = requests.post(
        "https://kapi.kakao.com/v2/api/talk/memo/default/send",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=10,
    )
    r.raise_for_status()


if __name__ == "__main__":
    token = refresh_access_token()
    messages = build_messages()
    for msg in messages:
        send_kakao(token, msg)
    print(f"전송 완료 (총 {len(messages)}건의 메시지)")
