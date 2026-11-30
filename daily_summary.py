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
