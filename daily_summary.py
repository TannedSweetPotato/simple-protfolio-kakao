"""보유 주식 + 비트코인 120일 이평선 및 핵심 보조지표(RSI, 20MA, 거래량) 요약을 카카오톡으로 전송."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone, timedelta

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


def fmt_price_diff(diff: float, currency: str) -> str:
    """통화에 맞춘 가격 차이(이격 금액) 포맷팅"""
    sign = "+" if diff >= 0 else "-"
    abs_val = abs(diff)
    return f"{sign}{abs_val:,.0f}원" if currency == "KRW" else f"{sign}${abs_val:,.2f}"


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
    currency: str,
) -> str:
    """
    120일 이평선(이격률+이격금액) + 20일 이평선 + RSI(기준포함) + 거래량(기준포함) 종합 분석
    """
    diff_120_pct = (last / ma120_curr - 1) * 100
    diff_120_amt = last - ma120_curr
    is_bull_align = last > ma20_curr > ma120_curr  # 정배열 여부

    # 1. 3가지 기준(120선+20선 정배열, 거래량, RSI) 종합 최종 액션 판별
    if prev <= ma120_prev and last > ma120_curr:
        if vol_ratio >= 1.5 and 30 < rsi < 70 and last > ma20_curr:
            action_banner = "✅ 매수 타이밍입니다!"
            status = "🔥강력상향돌파"
            comment = "120선 돌파+거래량 폭발+적정RSI 모두 충족! 적극 매수"
        elif rsi >= 70:
            action_banner = "⏸️ 관망 (단기 과열)"
            status = "⚠️과열상향돌파"
            comment = "120선은 넘었으나 RSI 과열(70↑), 눌림목 대기 권장"
        else:
            action_banner = "👀 분할 매수 검토"
            status = "🚨120선 상향돌파"
            comment = "120선 돌파했으나 거래량 부족(1.5x 미만), 속임수 주의"
    elif prev >= ma120_prev and last < ma120_curr:
        action_banner = "🚨 매도 타이밍입니다!"
        status = "💧120선 하향돌파"
        if vol_ratio >= 1.5:
            comment = "투매 동반 120선 이탈! 즉각 비중 축소 및 리스크 관리"
        else:
            comment = "120선 지지 실패, 추세 이탈에 따른 매도 실행 권장"
    elif last > ma120_curr:
        if is_bull_align and vol_ratio >= 1.5 and rsi < 70:
            action_banner = "✅ 추가 매수 / 보유 타이밍입니다!"
            status = "📈정배열+수급유입"
            comment = "정배열 상승 추세에 거래량까지 실린 최상의 흐름"
        elif rsi >= 70:
            action_banner = "💰 분할 익절(매도) 타이밍입니다!"
            status = "⚠️120선위(과열)"
            comment = "추세는 좋으나 RSI 70 돌파 과매수 구간, 일부 수익 실현"
        elif is_bull_align:
            action_banner = "✊ 보유 유지 타이밍입니다."
            status = "📈정배열상승"
            comment = "20일선·120일선 정배열 순항 중, 추세 유지"
        else:
            action_banner = "⏸️ 관망 (단기 조정)"
            status = "120선위(조정)"
            comment = "120선 위 상승 추세이나 20일선 이탈, 재안착 확인 필요"
    else:
        if rsi <= 30 and vol_ratio >= 1.5:
            action_banner = "💎 단기 반등 매수 검토 (역추세)"
            status = "💎120선아래(침체반등)"
            comment = "RSI 30 이하 과매도권에 저가 매수 거래량 유입"
        elif last < ma20_curr and rsi > 30:
            action_banner = "🛑 매도 / 현금 관망 타이밍입니다!"
            status = "❄️120선아래(약세)"
            comment = "120선·20선 모두 하회하는 하락 추세, 진입 금지"
        else:
            action_banner = "⏸️ 관망 (추세 전환 대기)"
            status = "🌱120선아래(반등시도)"
            comment = "20일선 단기 회복 시도 중, 120일선 돌파 시 매수 전환"

    # 2. Target(현재 수치)과 Spec(판단 기준) 및 120선 이격 상세 조립
    pos_str = "위" if diff_120_pct >= 0 else "아래"
    ma120_line = (
        f"• 120선({fmt_price(ma120_curr, currency)}): "
        f"{abs(diff_120_pct):.1f}% {pos_str} ({fmt_price_diff(diff_120_amt, currency)})"
    )
    ma20_status = "20선위" if last > ma20_curr else "20선아래"
    spec_line = (
        f"• RSI: {rsi:.0f} (기준: 70↑과열/30↓침체)\n"
        f"• 거래량: {vol_ratio:.1f}x (기준: 1.5x↑ 돌파유효) | {ma20_status}"
    )

    return f"👉 {action_banner}\n[{status}]\n{ma120_line}\n{spec_line}\n💡 {comment}"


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
            currency=currency,
        )
        return f"■ {name} {fmt_price(last, currency)} ({arrow(pct)}{abs(pct):.1f}%)\n{info}"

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
            currency="KRW",
        )
        return f"■ BTC {last:,.0f}원 ({arrow(pct)}{abs(pct):.1f}%)\n{info}"

    except Exception as e:
        print(f"[warn] BTC: {e}", file=sys.stderr)
        return "BTC 조회 실패"


def build_messages(market: str = "all") -> list[str]:
    """
    시장 구분(kr, us, btc, all)에 맞춰 카카오톡 전송용 메시지 리스트 생성
    """
    sections = []
    if market in ("all", "kr"):
        kr = [stock_line(*h) for h in HOLDINGS if h[2] == "KRW"]
        sections.append(("[한국 주식]", kr))
    if market in ("all", "us"):
        us = [stock_line(*h) for h in HOLDINGS if h[2] == "USD"]
        sections.append(("[미국 주식]", us))
    if market in ("all", "btc"):
        sections.append(("[비트코인]", [btc_line()]))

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
                # 같은 섹션 내에서는 헤더 중복 없이 종목만 이어붙임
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
    parser = argparse.ArgumentParser(description="주식/BTC 보조지표 카카오톡 알림")
    parser.add_argument(
        "--market",
        choices=["all", "kr", "us", "btc"],
        default="all",
        help="조회할 시장 선택 (kr: 한국장, us: 미국장, btc: 비트코인, all: 전체)",
    )
    args = parser.parse_args()

    token = refresh_access_token()
    messages = build_messages(market=args.market)
    for msg in messages:
        send_kakao(token, msg)
    print(f"[{args.market.upper()}] 전송 완료 (총 {len(messages)}건의 메시지)")
