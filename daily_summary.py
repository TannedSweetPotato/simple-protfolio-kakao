"""보유 주식 + 비트코인 요약을 카카오톡 '나에게 보내기'로 전송."""
import json
import os
import sys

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

KAKAO_TEXT_LIMIT = 200  # 기본 텍스트 템플릿 글자 수 제한


def arrow(pct: float) -> str:
    return "▲" if pct > 0 else "▼" if pct < 0 else "-"


def fmt_price(price: float, currency: str) -> str:
    return f"{price:,.0f}원" if currency == "KRW" else f"${price:,.2f}"


def stock_line(name: str, ticker: str, currency: str) -> str:
    try:
        closes = yf.Ticker(ticker).history(period="7d")["Close"].dropna()
        last, prev = float(closes.iloc[-1]), float(closes.iloc[-2])
        pct = (last / prev - 1) * 100
        return f"{name} {fmt_price(last, currency)} {arrow(pct)}{abs(pct):.1f}%"
    except Exception as e:  # 한 종목 실패해도 나머지는 전송
        print(f"[warn] {ticker}: {e}", file=sys.stderr)
        return f"{name} 조회 실패"


def btc_line() -> str:
    try:
        r = requests.get(
            "https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=10
        )
        r.raise_for_status()
        d = r.json()[0]
        pct = d["signed_change_rate"] * 100  # 24시간 기준
        return f"BTC {d['trade_price']:,.0f}원 {arrow(pct)}{abs(pct):.1f}%"
    except Exception as e:
        print(f"[warn] BTC: {e}", file=sys.stderr)
        return "BTC 조회 실패"


def build_messages() -> list[str]:
    kr = [stock_line(*h) for h in HOLDINGS if h[2] == "KRW"]
    us = [stock_line(*h) for h in HOLDINGS if h[2] == "USD"]
    sections = [
        "[한국 주식]\n" + "\n".join(kr),
        "[미국 주식]\n" + "\n".join(us),
        "[비트코인]\n" + btc_line(),
    ]
    # 200자 제한에 맞게 섹션 단위로 묶고, 넘으면 줄 단위로 분할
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
        # 리프레시 토큰 만료가 임박하면 새 토큰이 내려옴 -> Secret 교체 필요
        print(
            "[알림] 새 refresh_token이 발급되었습니다. "
            "KAKAO_REFRESH_TOKEN 값을 아래로 교체하세요:\n" + body["refresh_token"],
            file=sys.stderr,
        )
    return body["access_token"]


def send_kakao(access_token: str, text: str) -> None:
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
    for msg in build_messages():
        send_kakao(token, msg)
    print("전송 완료")
