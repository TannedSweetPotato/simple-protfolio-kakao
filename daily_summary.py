"""보유 주식 + 비트코인 3년 백테스트, 캔들스틱 차트, 영문뉴스 한글번역+3줄요약, 종목별/공통 일정, 3년 거시지표, 긴급변동 카톡알림 생성."""
import argparse
import html as html_lib
import io
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import yfinance as yf

# (표시 이름, yfinance 티커, 통화, 자산군: lev | growth | value, ETF 여부)
HOLDINGS = [
    ("삼성전자", "005930.KS", "KRW", "value", False),
    ("SK하이닉스", "000660.KS", "KRW", "growth", False),
    ("AXP", "AXP", "USD", "value", False),
    ("GOOG", "GOOG", "USD", "growth", False),
    ("NVDA", "NVDA", "USD", "growth", False),
    ("PLTR", "PLTR", "USD", "lev", False),
    ("TQQQ", "TQQQ", "USD", "lev", True),
    ("TSLA", "TSLA", "USD", "lev", False),
    ("SPXL", "SPXL", "USD", "lev", True),
    ("SOXL", "SOXL", "USD", "lev", True),
    ("ANT", "ANT", "USD", "growth", False),
]

CUSTOM_TICKER_FILE = "custom_tickers.json"


def load_saved_custom_holdings() -> list[tuple[str, str, str, str, bool]]:
    if not os.path.exists(CUSTOM_TICKER_FILE):
        return []
    try:
        with open(CUSTOM_TICKER_FILE, "r", encoding="utf-8") as f:
            rows = json.load(f)
        out = []
        for r in rows:
            ticker_u = str(r["ticker"]).upper()
            out.append((
                str(r["name"]),
                ticker_u,
                str(r.get("currency") or ("KRW" if ticker_u.endswith((".KS", ".KQ")) else "USD")),
                str(r.get("group") or "growth"),
                bool(r.get("is_etf", False)),
            ))
        return out
    except Exception:
        return []


def append_tickers_to_holdings(raw_specs: str) -> int:
    """형식: 'COIN:코인베이스:growth:false, 000270.KS:기아:value:false'"""
    if not raw_specs or not raw_specs.strip():
        return 0

    existing_tickers = {t for _, t, _, _, _ in HOLDINGS}
    saved = []
    if os.path.exists(CUSTOM_TICKER_FILE):
        try:
            with open(CUSTOM_TICKER_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            saved = []
    saved_tickers = {str(x.get("ticker", "")).upper() for x in saved}

    added = 0
    for part in raw_specs.split(","):
        token = part.strip()
        if not token:
            continue
        cols = [c.strip() for c in token.split(":")]
        ticker = cols[0].upper()
        if not ticker or ticker in existing_tickers or ticker in saved_tickers:
            continue
        name = cols[1] if len(cols) >= 2 and cols[1] else ticker
        group = cols[2] if len(cols) >= 3 and cols[2] in ("lev", "growth", "value") else "growth"
        is_etf = (cols[3].lower() == "true") if len(cols) >= 4 else False
        currency = "KRW" if ticker.endswith((".KS", ".KQ")) else "USD"

        saved.append({
            "name": name,
            "ticker": ticker,
            "currency": currency,
            "group": group,
            "is_etf": is_etf,
        })
        saved_tickers.add(ticker)
        added += 1

    if added > 0:
        os.makedirs("docs", exist_ok=True)
        with open(CUSTOM_TICKER_FILE, "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False, indent=2)
    return added


NEWS_QUERIES = {
    "삼성전자": {
        "ko": '("삼성전자" OR "삼전") (실적 OR 주주총회 OR 배당 OR 반도체 OR 관세 OR 노조 OR 소송 OR 투자)',
        "en": '("Samsung Electronics") (earnings OR shareholder OR AGM OR semiconductor OR tariff OR lawsuit OR Foundry)',
    },
    "SK하이닉스": {
        "ko": '("SK하이닉스") (실적 OR 주주총회 OR HBM OR 엔비디아 OR 투자 OR 관세 OR 배당)',
        "en": '("SK Hynix") (earnings OR HBM OR Nvidia OR shareholder OR memory OR tariff)',
    },
    "AXP": {
        "ko": '("아메리칸익스프레스" OR "아멕스") (실적 OR 금리 OR 소비 OR 주주총회 OR 배당)',
        "en": '("American Express" OR "AXP") (earnings OR Fed OR consumer OR shareholder OR dividend OR regulation)',
    },
    "GOOG": {
        "ko": '("구글" OR "알파벳") (실적 OR AI OR 반독점 OR 소송 OR 주주총회 OR 규제)',
        "en": '("Alphabet" OR "Google") (earnings OR antitrust OR DOJ OR AI OR shareholder OR lawsuit OR regulation)',
    },
    "NVDA": {
        "ko": '("엔비디아") (실적 OR 블랙웰 OR 루빈 OR 수출통제 OR 관세 OR 주주총회)',
        "en": '("Nvidia" OR "NVDA") (earnings OR Blackwell OR Rubin OR export OR tariff OR shareholder OR antitrust)',
    },
    "PLTR": {
        "ko": '("팔란티어") (실적 OR 국방부 OR 계약 OR AI OR 주주총회)',
        "en": '("Palantir" OR "PLTR") (earnings OR Pentagon OR defense OR contract OR AI OR shareholder)',
    },
    "TQQQ": {
        "ko": '("나스닥" OR "연준" OR "금리" OR "빅테크") (FOMC OR CPI OR 관세 OR 경기침체 OR 실적)',
        "en": '("Nasdaq 100" OR "Federal Reserve" OR "Powell") (FOMC OR CPI OR rates OR tariff OR tech earnings)',
    },
    "TSLA": {
        "ko": '("테슬라") (실적 OR 로보택시 OR FSD OR 리콜 OR 주주총회 OR 머스크 OR 관세)',
        "en": '("Tesla" OR "TSLA") (earnings OR Robotaxi OR FSD OR recall OR shareholder OR Musk OR tariff OR NHTSA)',
    },
    "SPXL": {
        "ko": '("S&P500" OR "미국 증시" OR "연준") (FOMC OR 금리 OR CPI OR 고용 OR 관세)',
        "en": '("S&P 500" OR "Federal Reserve" OR "Wall Street") (FOMC OR inflation OR rates OR tariff OR economy)',
    },
    "SOXL": {
        "ko": '("반도체" OR "필라델피아 반도체" OR "SOXL") (실적 OR 엔비디아 OR TSMC OR 관세 OR 수출통제)',
        "en": '("semiconductor" OR "SOXL" OR "chipmakers") (earnings OR Nvidia OR TSMC OR tariff OR export control)',
    },
    "ANT": {
        "ko": '("앤트로픽" OR "Anthropic" OR "클로드") (실적 OR 상장 OR IPO OR AI OR 나스닥 OR 규제)',
        "en": '("Anthropic" OR "ANT" OR "Claude") (earnings OR IPO OR Nasdaq OR AI OR regulation OR enterprise)',
    },
    "BTC": {
        "ko": '("비트코인" OR "BTC") (SEC OR ETF OR 연준 OR 규제 OR 해킹 OR 금리 OR 트럼프)',
        "en": '("Bitcoin" OR "BTC") (SEC OR ETF OR Federal Reserve OR regulation OR hack OR macro OR institutional)',
    },
}

TIER1_SOURCES = [
    "reuters", "bloomberg", "wall street journal", "wsj", "financial times",
    "cnbc", "associated press", "ap news", "sec.gov", "federal reserve",
    "연합뉴스", "연합인포맥스", "한국경제", "매일경제", "서울경제", "금융감독원", "dart",
]
TIER2_SOURCES = [
    "yahoo finance", "marketwatch", "barron's", "forbes", "fortune",
    "business insider", "techcrunch", "the verge", "nikkei",
    "조선비즈", "머니투데이", "이데일리", "전자신문", "헤럴드경제", "아시아경제", "파이낸셜뉴스",
    "coindesk", "cointelegraph", "the block", "decrypt",
]

IMPORTANCE_RULES = [
    ("주총·지배구조", 28, ["주주총회", "주총", "배당", "자사주", "이사회", "액면분할", "shareholder", "agm", "dividend", "buyback", "board", "proxy"]),
    ("실적·가이던스", 26, ["실적", "어닝", "매출", "영업이익", "가이던스", "컨센서스", "earnings", "revenue", "guidance", "profit", "eps", "quarterly"]),
    ("사건·사고·규제", 25, ["리콜", "소송", "반독점", "해킹", "사고", "화재", "파업", "조사", "제재", "과징금", "recall", "lawsuit", "antitrust", "doj", "sec", "hack", "crash", "probe", "fine", "strike"]),
    ("정치·거시경제", 23, ["연준", "금리", "fomc", "cpi", "인플레이션", "관세", "수출통제", "대통령", "의회", "fed", "powell", "rates", "tariff", "inflation", "sanction", "export control", "congress"]),
    ("계약·신기술", 18, ["수주", "계약", "인수", "합병", "출시", "양산", "ai", "contract", "deal", "acquisition", "merger", "launch", "partnership"]),
]

KAKAO_TEXT_LIMIT = 195
ALERT_STATE_PATH = "docs/alert_state.json"


def get_http_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.0,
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


def clean_html_text(raw: str) -> str:
    text = html_lib.unescape(raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def translate_en_to_ko(text: str) -> str:
    if not text or not re.search(r"[A-Za-z]", text):
        return text
    try:
        url = "https://translate.googleapis.com/translate_a/single"
        params = {
            "client": "gtx",
            "sl": "en",
            "tl": "ko",
            "dt": "t",
            "q": text[:350],
        }
        r = requests.get(url, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        if r.ok:
            data = r.json()
            translated = "".join(seg[0] for seg in data[0] if seg and seg[0])
            if translated.strip():
                return translated.strip()
    except Exception:
        pass
    return text


def build_three_line_summary(
    ko_title: str, raw_summary: str, source: str, category: str, asset_name: str, lang: str
) -> list[str]:
    clean_sum = raw_summary
    if lang == "en" and re.search(r"[A-Za-z]{4,}", clean_sum):
        clean_sum = translate_en_to_ko(clean_sum)

    line1 = f"핵심 이슈: {ko_title}"

    if clean_sum and len(clean_sum) > 18 and clean_sum not in ko_title:
        trimmed = clean_sum if len(clean_sum) <= 95 else clean_sum[:92] + "..."
        line2 = f"주요 내용: {trimmed} ({source} 보도)"
    else:
        line2 = f"보도 출처: 글로벌/국내 주요 매체({source})를 통해 확인된 {asset_name} 관련 공식 동향"

    impact_map = {
        "실적·가이던스": "시장 영향: 분기 실적 수치 및 향후 가이던스 변화에 따른 단기 변동성 확대 주시",
        "주총·지배구조": "시장 영향: 주주환원(배당·자사주) 및 지배구조 결정에 따른 중장기 수급 변수",
        "사건·사고·규제": "시장 영향: 규제 리스크·법적 분쟁·운영 차질 여부에 따른 하방 압력 점검 필요",
        "정치·거시경제": "시장 영향: 금리·관세·정책 변화가 밸류에이션과 섹터 전반의 투자심리에 직결",
        "계약·신기술": "시장 영향: 신규 수주 및 기술 경쟁력 강화로 중장기 매출 성장 모멘텀 부각",
    }
    line3 = impact_map.get(category, f"시장 영향: {asset_name} 단기 수급 및 추세 전환 여부 확인 필요")
    return [line1, line2, line3]


def classify_source_trust(source_name: str, title: str) -> tuple[bool, int, str]:
    src_low = source_name.lower()
    title_low = title.lower()

    for s in TIER1_SOURCES:
        if s in src_low:
            return True, 30, "1티어 주요언론/공시"
    for s in TIER2_SOURCES:
        if s in src_low:
            return True, 20, "공신력 경제·전문지"

    official_sns_markers = ["x(트위터)", "공식 x", "on x:", "posted on x", "sec filing", "official statement"]
    if any(m in title_low for m in official_sns_markers):
        return True, 18, "공식 채널/SNS 발표"

    return False, 0, ""


def score_and_categorize_news(title: str, summary: str, source_trust_score: int, pub_dt: datetime | None) -> tuple[int, str]:
    combined = f"{title} {summary}".lower()
    best_cat = "시장·산업 동향"
    best_kw_score = 10

    for cat, weight, keywords in IMPORTANCE_RULES:
        hits = sum(1 for kw in keywords if kw in combined)
        if hits > 0:
            score = weight + min(hits * 4, 12)
            if score > best_kw_score:
                best_kw_score = score
                best_cat = cat

    recency_bonus = 0
    if pub_dt:
        age_hours = max(0.0, (datetime.now(timezone.utc) - pub_dt).total_seconds() / 3600.0)
        if age_hours <= 24:
            recency_bonus = 18
        elif age_hours <= 72:
            recency_bonus = 10
        elif age_hours <= 168:
            recency_bonus = 4

    total_score = min(100, source_trust_score + best_kw_score + recency_bonus)
    return total_score, best_cat


def fetch_google_news_rss(query: str, lang: str = "en", limit: int = 20) -> list[dict]:
    encoded_q = urllib.parse.quote(f"{query} when:7d")
    if lang == "ko":
        url = f"https://news.google.com/rss/search?q={encoded_q}&hl=ko&gl=KR&ceid=KR:ko"
    else:
        url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-US&gl=US&ceid=US:en"

    items = []
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        if not r.ok:
            return items
        root = ET.fromstring(r.content)
        for item_el in root.findall(".//item")[:limit]:
            raw_title = item_el.findtext("title") or ""
            link = (item_el.findtext("link") or "").strip()
            pub_date_str = item_el.findtext("pubDate") or ""
            source_el = item_el.find("source")
            source_name = (source_el.text or "").strip() if source_el is not None else ""

            if " - " in raw_title:
                parts = raw_title.rsplit(" - ", 1)
                clean_title = parts[0].strip()
                if not source_name:
                    source_name = parts[1].strip()
            else:
                clean_title = raw_title.strip()

            desc_raw = item_el.findtext("description") or ""
            summary = clean_html_text(desc_raw)
            if summary.startswith(clean_title):
                summary = summary[len(clean_title):].strip(" -·|")
            if len(summary) < 15 or summary == source_name:
                summary = ""

            pub_dt = None
            pub_label = ""
            if pub_date_str:
                try:
                    pub_dt = parsedate_to_datetime(pub_date_str)
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                    kst_dt = pub_dt.astimezone(timezone(timedelta(hours=9)))
                    pub_label = kst_dt.strftime("%m/%d %H:%M")
                except Exception:
                    pub_label = ""

            items.append({
                "title": clean_title,
                "summary": summary,
                "source": source_name,
                "link": link,
                "pubDt": pub_dt,
                "pubLabel": pub_label,
                "lang": lang,
            })
    except Exception as e:
        print(f"[warn] 뉴스 RSS 수집 지연 ({lang}): {e}", file=sys.stderr)
    return items


def fetch_curated_news_for_asset(name: str) -> list[dict]:
    q_cfg = NEWS_QUERIES.get(name)
    if not q_cfg:
        return []

    raw_list = []
    raw_list.extend(fetch_google_news_rss(q_cfg["en"], lang="en", limit=25))
    raw_list.extend(fetch_google_news_rss(q_cfg["ko"], lang="ko", limit=20))

    candidates = []
    seen_titles = set()
    for art in raw_list:
        is_trusted, trust_score, trust_badge = classify_source_trust(art["source"], art["title"])
        if not is_trusted:
            continue

        norm_key = re.sub(r"[^a-z0-9가-힣]", "", art["title"].lower())[:28]
        if not norm_key or norm_key in seen_titles:
            continue
        seen_titles.add(norm_key)

        imp_score, category = score_and_categorize_news(
            art["title"], art["summary"], trust_score, art["pubDt"]
        )
        candidates.append({
            "rawTitle": art["title"],
            "rawSummary": art["summary"],
            "source": art["source"],
            "trustBadge": trust_badge,
            "category": category,
            "importance": imp_score,
            "pubLabel": art["pubLabel"],
            "link": art["link"],
            "lang": art["lang"],
        })

    candidates.sort(key=lambda x: x["importance"], reverse=True)
    top_items = candidates[:6]

    curated = []
    for item in top_items:
        ko_title = (
            translate_en_to_ko(item["rawTitle"])
            if item["lang"] == "en"
            else item["rawTitle"]
        )
        three_lines = build_three_line_summary(
            ko_title=ko_title,
            raw_summary=item["rawSummary"],
            source=item["source"],
            category=item["category"],
            asset_name=name,
            lang=item["lang"],
        )
        curated.append({
            "title": ko_title,
            "origTitle": item["rawTitle"] if item["lang"] == "en" and ko_title != item["rawTitle"] else "",
            "lines": three_lines,
            "source": item["source"],
            "trustBadge": item["trustBadge"],
            "category": item["category"],
            "importance": item["importance"],
            "pubLabel": item["pubLabel"],
            "link": item["link"],
            "lang": item["lang"],
        })
        if item["lang"] == "en":
            time.sleep(0.05)

    return curated


def fetch_asset_specific_events(name: str, ticker: str, is_btc: bool = False, is_etf: bool = False) -> list[dict]:
    """선택된 종목에 직접 해당되는 전용 일정만 수집 (시장 공통 지수 일정은 별도 고정 섹션으로 분리)"""
    events = []
    today_str = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")

    if not is_btc and not is_etf:
        try:
            t_obj = yf.Ticker(ticker)
            cal = t_obj.calendar
            if isinstance(cal, dict):
                e_dates = cal.get("Earnings Date") or []
                for ed in e_dates:
                    d_str = str(ed)[:10]
                    status = "예정" if d_str >= today_str else "발표완료"
                    eps_est = cal.get("Earnings Average")
                    note = f"월가 컨센서스 예상 EPS: {eps_est}" if eps_est is not None else "분기 실적 및 가이던스 발표"
                    events.append({
                        "date": d_str,
                        "type": "📊 실적 발표",
                        "title": f"{name} 분기 실적 발표 ({status})",
                        "detail": note,
                        "isUpcoming": d_str >= today_str,
                    })
                ex_div = cal.get("Ex-Dividend Date")
                if ex_div:
                    d_str = str(ex_div)[:10]
                    events.append({
                        "date": d_str,
                        "type": "💰 배당 일정",
                        "title": f"{name} 배당락일 (Ex-Dividend Date)",
                        "detail": "배당 수령 기준일 전일(한국은 영업일 기준 D-2)까지 보유 필요",
                        "isUpcoming": d_str >= today_str,
                    })
        except Exception:
            pass

    if is_etf:
        base_map = {
            "TQQQ": "나스닥 100 (QQQ 3배 레버리지)",
            "SPXL": "S&P 500 (SPY 3배 레버리지)",
            "SOXL": "ICE 반도체 지수 (SOXX 3배 레버리지)",
        }
        base_index = base_map.get(name, "기초지수 3배 레버리지")
        events.append({
            "date": "분기말 (3·6·9·12월 중순)",
            "type": "💸 ETF 분배금",
            "title": f"{name} 분기 분배금 배당락일",
            "detail": f"분배금 기준일 및 {base_index} 일일 리밸런싱 변동성 점검",
            "isUpcoming": True,
        })

    if name in ("삼성전자", "SK하이닉스"):
        events.append({
            "date": "매월 1일·11일·21일 (09:00 KST)",
            "type": "🚢 반도체 수출입",
            "title": f"관세청 한국 메모리 반도체 수출 잠정치 ({name} 직결)",
            "detail": "10일 단위 D램·낸드·HBM 수출 증감률 선행 확인",
            "isUpcoming": True,
        })
        events.append({
            "date": "분기말 영업일 기준 D-2",
            "type": "🏦 분기 배당",
            "title": f"{name} 분기 배당 기준일 및 주주환원 공시",
            "detail": "DART 전자공시 배당 기준일 및 자사주 매입·소각 공시 확인",
            "isUpcoming": True,
        })
    elif name == "BTC":
        events.append({
            "date": "미국 영업일 장마감 후 (매일 오전)",
            "type": "🪙 현물 ETF 수급",
            "title": "미국 비트코인 현물 ETF(IBIT·FBTC 등) 일일 순유입/순유출",
            "detail": "블랙록·피델리티 등 미국 기관 현물 ETF 자금 유입 강도 점검",
            "isUpcoming": True,
        })
        events.append({
            "date": "수시 (미국 SEC·의회)",
            "type": "⚖️ 가상자산 규제·정책",
            "title": "미 SEC 가상자산 현물/옵션 승인 및 스테이블코인·준비금 법안",
            "detail": "미국 행정부 및 SEC의 디지털자산 규제 완화/집행 이슈",
            "isUpcoming": True,
        })

    return events


def get_global_market_common_events() -> list[dict]:
    """종목 선택과 무관하게 하단에 고정 표시되는 시장 공통 주요 지수·거시 일정"""
    return [
        {
            "date": "매월 중순 (20:30 / 21:30 KST)",
            "type": "🏛️ 미국 물가지표",
            "title": "미국 소비자물가지수(CPI) & 생산자물가지수(PPI) 발표",
            "detail": "인플레이션 둔화/반등 여부에 따라 연준 금리 경로 및 나스닥·S&P500 방향성 결정",
        },
        {
            "date": "연 8회 (새벽 03:00 / 04:00 KST)",
            "type": "🏦 연준 통화정책",
            "title": "미국 FOMC 기준금리 결정 & 파월 연준 의장 기자회견",
            "detail": "기준금리 점도표(Dot Plot) 및 양적긴축(QT) 속도 조절 여부 발표",
        },
        {
            "date": "매월 첫째 주 금요일 (21:30 / 22:30 KST)",
            "type": "👷 미국 고용보고서",
            "title": "미국 비농업부문 고용지수(NFP) & 실업률 발표",
            "detail": "미국 경기 침체 여부와 연준의 금리 인하 시점을 가늠하는 핵심 고용 지표",
        },
        {
            "date": "매월 말경 (21:30 / 22:30 KST)",
            "type": "💳 연준 선호 물가",
            "title": "미국 개인소비지출(PCE) 물가지수 발표",
            "detail": "연준(Fed)이 통화정책 결정 시 가장 중요하게 참고하는 근원(Core) PCE 물가",
        },
    ]


def fetch_fred_series_3y(series_code: str, yoy: bool = False) -> list[dict]:
    """FRED CSV + DBnomics 이중 백업으로 최근 3년(36개월) 거시지표 안정적 수집"""
    rows = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/csv,application/json,*/*",
    }

    try:
        start_date = (datetime.now(timezone.utc) - timedelta(days=365 * 5)).strftime("%Y-%m-%d")
        csv_url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_code}&cosd={start_date}"
        r_csv = HTTP.get(csv_url, headers=headers, timeout=12)
        if r_csv.ok and len(r_csv.text) > 20:
            df_csv = pd.read_csv(io.StringIO(r_csv.text))
            if len(df_csv.columns) >= 2:
                date_col, val_col = df_csv.columns[0], df_csv.columns[1]
                df_csv[val_col] = pd.to_numeric(df_csv[val_col], errors="coerce")
                df_csv = df_csv.dropna(subset=[val_col])
                rows = [
                    {"date": str(row[date_col])[:7], "raw": float(row[val_col])}
                    for _, row in df_csv.iterrows()
                ]
    except Exception as e:
        print(f"[info] FRED CSV fallback ({series_code}): {e}", file=sys.stderr)

    if len(rows) < 24:
        try:
            url = f"https://api.db.nomics.world/v22/series/FRED/{series_code}?observations=1"
            r = HTTP.get(url, headers=headers, timeout=12)
            if r.ok:
                data = r.json()
                docs = data.get("series", {}).get("docs", [])
                if docs:
                    periods = docs[0].get("period", [])
                    values = docs[0].get("value", [])
                    db_rows = []
                    for p, v in zip(periods, values):
                        if v is not None and str(v) not in ("NA", "nan", "None", "."):
                            try:
                                db_rows.append({"date": str(p)[:7], "raw": float(v)})
                            except ValueError:
                                continue
                    if len(db_rows) > len(rows):
                        rows = db_rows
        except Exception as e:
            print(f"[info] DBnomics fallback ({series_code}): {e}", file=sys.stderr)

    if not rows:
        return []

    df = pd.DataFrame(rows).drop_duplicates(subset=["date"], keep="last").sort_values("date")
    if yoy:
        df["val"] = df["raw"].pct_change(periods=12) * 100
        df = df.dropna(subset=["val"]).tail(36)
    else:
        df["val"] = df["raw"]
        df = df.tail(36)

    return [
        {"date": r["date"], "value": round(float(r["val"]), 2)}
        for _, r in df.iterrows()
    ]


def fetch_treasury_10y_3y() -> list[dict]:
    """Yahoo Finance(^TNX)에서 미국 10년물 국채금리 최근 3년 월별 추이 수집"""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%5ETNX"
    params = {"range": "3y", "interval": "1mo"}
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, params=params, timeout=7)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    timestamps = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]

    out = []
    seen = set()
    for ts, c in zip(timestamps, closes):
        if c is None:
            continue
        d_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")
        if d_str not in seen:
            seen.add(d_str)
            out.append({"date": d_str, "value": round(float(c), 2)})
    return out[-36:]


def fetch_jpy_krw_3y() -> list[dict]:
    """Yahoo Finance(JPYKRW=X)에서 100엔당 원화 환율 최근 3년 일별 추이 수집"""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/JPYKRW=X"
    params = {"range": "3y", "interval": "1d"}
    r = HTTP.get(url, headers={"User-Agent": "Mozilla/5.0"}, params=params, timeout=10)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    timestamps = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]

    out = []
    seen = set()
    for ts, c in zip(timestamps, closes):
        if c is None:
            continue
        d_str = datetime.fromtimestamp(ts, tz=ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
        if d_str not in seen:
            seen.add(d_str)
            out.append({"date": d_str, "value": round(float(c) * 100.0, 2)})
    return out


def fetch_usd_krw_3y() -> list[dict]:
    """Yahoo Finance(KRW=X)에서 원/달러 환율 최근 3년 일별 추이 수집"""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/KRW=X"
    params = {"range": "3y", "interval": "1d"}
    r = HTTP.get(url, headers={"User-Agent": "Mozilla/5.0"}, params=params, timeout=10)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    timestamps = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]

    out = []
    seen = set()
    for ts, c in zip(timestamps, closes):
        if c is None:
            continue
        d_str = datetime.fromtimestamp(ts, tz=ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
        if d_str not in seen:
            seen.add(d_str)
            out.append({"date": d_str, "value": round(float(c), 2)})
    return out


def fetch_macro_indicators_3y() -> list[dict]:
    """주가에 영향도가 큰 핵심 거시경제 지표 및 달러/엔화 환율 최근 3년 Trend 수집"""
    specs = [
        {
            "id": "CPIAUCSL",
            "shortName": "미국 CPI (YoY)",
            "name": "미국 소비자물가지수 (CPI YoY)",
            "unit": "%",
            "yoy": True,
            "color": "#f43f5e",
            "desc": "연준(Fed) 금리 경로와 인플레이션 둔화·재가속 여부를 가늠하는 핵심 소비자물가 지표 (전년동월비 %)",
        },
        {
            "id": "PPIACO",
            "shortName": "미국 PPI (YoY)",
            "name": "미국 생산자물가지수 (PPI YoY)",
            "unit": "%",
            "yoy": True,
            "color": "#fbbf24",
            "desc": "기업 원가 부담 및 향후 소비자물가(CPI) 방향을 선행적으로 보여주는 도매물가 지표 (전년동월비 %)",
        },
        {
            "id": "FEDFUNDS",
            "shortName": "FOMC 기준금리",
            "name": "미국 FOMC 기준금리 (Effective Fed Funds Rate)",
            "unit": "%",
            "yoy": False,
            "color": "#38bdf8",
            "desc": "연준 통화정책 기조와 주식 할인율·유동성 환경을 결정하는 기준금리 수준 (%)",
        },
        {
            "id": "PAYEMS",
            "shortName": "고용지수 (비농업 YoY)",
            "name": "미국 비농업 고용지수 (Nonfarm Payrolls YoY)",
            "unit": "%",
            "yoy": True,
            "color": "#34d399",
            "desc": "미국 실물경기와 노동시장 고용 모멘텀을 보여주는 비농업 고용자 수 전년동월비 증감률 (%)",
        },
        {
            "id": "UNRATE",
            "shortName": "미국 실업률",
            "name": "미국 공식 실업률 (Unemployment Rate)",
            "unit": "%",
            "yoy": False,
            "color": "#fb923c",
            "desc": "고용 둔화 속도 및 경기침체 리스크를 판단할 때 FOMC가 주목하는 핵심 노동지표 (%)",
        },
        {
            "id": "DGS10",
            "shortName": "미국 10년물 국채",
            "name": "미국 10년물 국채금리 (10Y Treasury Yield)",
            "unit": "%",
            "yoy": False,
            "color": "#a855f7",
            "desc": "성장주·테크주 밸류에이션과 채권·주식 간 자산배분 흐름에 직결되는 장기 시장금리 (%)",
        },
        {
            "id": "USDKRW",
            "shortName": "달러 환율 (USD/KRW)",
            "name": "미국 달러 환율 (USD/KRW · 1달러당 원화)",
            "unit": "원",
            "yoy": False,
            "color": "#22d3ee",
            "desc": "원화 약세/강세 흐름과 국내 투자자 실수령 환산 수익률에 직결되는 원/달러 환율 일별 추이 (원)",
        },
        {
            "id": "JPYKRW",
            "shortName": "엔화 환율 (100엔)",
            "name": "일본 엔화 환율 (JPY/KRW · 100엔당 원화)",
            "unit": "원",
            "yoy": False,
            "color": "#ec4899",
            "desc": "일본 여행·소비 및 글로벌 캐리 트레이드 유동성 흐름을 가늠하는 엔/원 환율 일별 추이 (100엔 기준)",
        },
    ]

    results = []
    for sp in specs:
        try:
            if sp["id"] == "DGS10":
                pts = fetch_treasury_10y_3y()
            elif sp["id"] == "JPYKRW":
                pts = fetch_jpy_krw_3y()
            elif sp["id"] == "USDKRW":
                pts = fetch_usd_krw_3y()
            else:
                pts = fetch_fred_series_3y(sp["id"], yoy=sp["yoy"])

            if pts:
                latest = pts[-1]["value"]
                prev = pts[-2]["value"] if len(pts) >= 2 else latest
                diff = round(latest - prev, 2)
                results.append({
                    "id": sp["id"],
                    "shortName": sp["shortName"],
                    "name": sp["name"],
                    "unit": sp["unit"],
                    "color": sp["color"],
                    "desc": sp["desc"],
                    "latest": latest,
                    "diff": diff,
                    "points": pts,
                })
        except Exception as e:
            print(f"[warn] 거시지표 {sp['id']} 수집 생략: {e}", file=sys.stderr)
    return results


def calc_rsi_series(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=1).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=1).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def calc_atr_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(com=period - 1, min_periods=1).mean()


def calc_adx_series(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    atr = calc_atr_series(high, low, close, period).replace(0, 1e-9)
    plus_di = 100 * (plus_dm.ewm(com=period - 1, min_periods=1).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(com=period - 1, min_periods=1).mean() / atr)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
    return dx.ewm(com=period - 1, min_periods=1).mean()


def fetch_stock_df_3y(ticker: str) -> pd.DataFrame:
    """거래소 현지 시간(한국 KST / 미국 뉴욕 EST) 기준 실제 체결 시가·고가·저가·종가 수집"""
    tz_name = "Asia/Seoul" if ticker.endswith((".KS", ".KQ")) else "America/New_York"
    local_tz = ZoneInfo(tz_name)

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    headers = {"User-Agent": "Mozilla/5.0"}
    params = {"range": "3y", "interval": "1d", "includeAdjustedClose": "false"}
    try:
        r = HTTP.get(url, headers=headers, params=params, timeout=12)
        if r.ok:
            data = r.json()
            res = data["chart"]["result"][0]
            timestamps = res["timestamp"]
            quote = res["indicators"]["quote"][0]
            df = pd.DataFrame({
                "Date": [datetime.fromtimestamp(ts, tz=local_tz).strftime("%Y-%m-%d") for ts in timestamps],
                "Open": quote["open"],
                "High": quote["high"],
                "Low": quote["low"],
                "Close": quote["close"],
                "Volume": quote["volume"],
            }).dropna()
            df = df.drop_duplicates(subset=["Date"], keep="last").reset_index(drop=True)
            if len(df) >= 3:
                return df
    except Exception as e:
        print(f"[info] Direct chart API fallback for {ticker}: {e}", file=sys.stderr)

    hist = yf.Ticker(ticker).history(period="3y", auto_adjust=False).dropna()
    if isinstance(hist.columns, pd.MultiIndex):
        hist.columns = hist.columns.get_level_values(0)
    hist = hist.reset_index()
    date_col = "Date" if "Date" in hist.columns else hist.columns[0]
    hist["Date"] = pd.to_datetime(hist[date_col]).dt.strftime("%Y-%m-%d")
    return hist[["Date", "Open", "High", "Low", "Close", "Volume"]].dropna()


def fetch_btc_df_3y() -> tuple[pd.DataFrame, float, float]:
    ticker_res = HTTP.get(
        "https://api.upbit.com/v1/ticker", params={"markets": "KRW-BTC"}, timeout=10
    )
    ticker_res.raise_for_status()
    t_data = ticker_res.json()[0]
    last_price = float(t_data["trade_price"])
    pct = float(t_data["signed_change_rate"]) * 100

    all_candles = []
    to_param = None
    for _ in range(5):
        params = {"market": "KRW-BTC", "count": 200}
        if to_param:
            params["to"] = to_param
        res = HTTP.get("https://api.upbit.com/v1/candles/days", params=params, timeout=10)
        res.raise_for_status()
        batch = res.json()
        if not batch:
            break
        all_candles.extend(batch)
        to_param = batch[-1]["candle_date_time_utc"]
        time.sleep(0.1)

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
    diff_120_pct = (last / ma120_curr - 1) * 100 if ma120_curr else 0.0
    diff_120_amt = last - ma120_curr
    is_bull_align = last > ma20_curr > ma120_curr
    atr_mult = 2.5 if group == "lev" else 2.0
    stop_price = last - atr_mult * atr

    if group == "lev":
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
    name: str, ticker: str, currency: str, group: str, is_btc: bool = False, is_etf: bool = False
) -> tuple[str, dict | None]:
    try:
        min_required = 5 if ticker == "ANT" else 130
        if is_btc:
            df, last, pct = fetch_btc_df_3y()
            source_label = "Upbit (KRW-BTC)"
        else:
            df = fetch_stock_df_3y(ticker)
            if len(df) < min_required:
                return f"■ {name}: 데이터 부족", None
            last = float(df["Close"].iloc[-1])
            prev_c = float(df["Close"].iloc[-2]) if len(df) >= 2 else last
            pct = (last / prev_c - 1) * 100 if prev_c else 0.0
            source_label = f"Yahoo Finance ({ticker}, 현지장 기준 실제체결가)"

        opens = df["Open"]
        closes = df["Close"]
        highs = df["High"]
        lows = df["Low"]
        volumes = df["Volume"]

        ma120 = closes.rolling(window=120, min_periods=1).mean()
        ma20 = closes.rolling(window=20, min_periods=1).mean()
        rsi = calc_rsi_series(closes, 14)
        atr = calc_atr_series(highs, lows, closes, 14)
        adx = calc_adx_series(highs, lows, closes, 14)
        vol_avg20 = volumes.rolling(window=20, min_periods=1).mean()
        vol_ratio_series = volumes / vol_avg20.replace(0, 1e-9)

        prev = float(closes.iloc[-2]) if len(closes) >= 2 else last
        ma120_curr = float(ma120.iloc[-1])
        ma120_prev = float(ma120.iloc[-2]) if len(ma120) >= 2 else ma120_curr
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

        curated_news = fetch_curated_news_for_asset(name)
        asset_events = fetch_asset_specific_events(name, ticker, is_btc=is_btc, is_etf=is_etf)

        top_news_hint = ""
        if curated_news:
            top_news_hint = f"\n📰 주요뉴스: [{curated_news[0]['source']}] {curated_news[0]['title'][:34]}..."

        msg_block = f"■ {name} {fmt_price(last, currency)} ({arrow(pct)}{abs(pct):.1f}%)\n{res['text']}{top_news_hint}"

        start_slice = min(119, max(0, len(df) - 1)) if len(df) <= 130 else 119
        valid_df = df.iloc[start_slice:].copy()
        idx = valid_df.index
        web_item = {
            "id": ticker,
            "name": name,
            "sourceLabel": source_label,
            "currency": currency,
            "group": group,
            "last": round(last, 2),
            "pct": round(pct, 2),
            "action": res["action"],
            "signalType": res["signalType"],
            "comment": res["comment"],
            "news": curated_news,
            "events": asset_events,
            "dates": valid_df["Date"].tolist(),
            "opens": [round(float(x), 2) for x in opens.loc[idx]],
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


def load_alert_state() -> dict:
    if os.path.exists(ALERT_STATE_PATH):
        try:
            with open(ALERT_STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                return {
                    "signals": data.get("signals", {}),
                    "sent_keys": data.get("sent_keys", {}),
                }
        except Exception:
            pass
    return {"signals": {}, "sent_keys": {}}


def save_alert_state(state: dict) -> None:
    os.makedirs("docs", exist_ok=True)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    state["sent_keys"] = {
        k: v for k, v in state.get("sent_keys", {}).items() if v >= cutoff
    }
    with open(ALERT_STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def detect_urgent_alerts(web_items: list[dict], dashboard_url: str) -> list[str]:
    """급등락/거래량 폭발, 매수·매도 신호 전환, 1티어 초대형 속보를 감지해 중복 없이 알림 메시지 생성"""
    state = load_alert_state()
    today_kst = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    now_iso = datetime.now(timezone.utc).isoformat()
    urgent_blocks = []

    for item in web_items:
        name = item["name"]
        pct = float(item.get("pct", 0.0))
        vol = float(item["volRatio"][-1]) if item.get("volRatio") else 1.0
        sig = item.get("signalType", "wait")
        reasons = []

        pct_limit = 7.0 if item.get("group") == "lev" else 4.0
        spike_key = f"spike:{today_kst}:{name}:{'up' if pct >= 0 else 'down'}"
        if abs(pct) >= pct_limit and spike_key not in state["sent_keys"]:
            reasons.append(f"급변동 {pct:+.1f}% (거래량 {vol:.1f}x)")
            state["sent_keys"][spike_key] = now_iso
        elif vol >= 2.5 and abs(pct) >= 2.0:
            vol_key = f"vol:{today_kst}:{name}"
            if vol_key not in state["sent_keys"]:
                reasons.append(f"거래량 급증 {vol:.1f}x ({pct:+.1f}%)")
                state["sent_keys"][vol_key] = now_iso

        prev_sig = state["signals"].get(name)
        if prev_sig and prev_sig != sig and sig in ("buy", "sell"):
            sig_key = f"sig:{today_kst}:{name}:{sig}"
            if sig_key not in state["sent_keys"]:
                reasons.append(f"신호 전환: {item['action']}")
                state["sent_keys"][sig_key] = now_iso
        state["signals"][name] = sig

        for news in item.get("news", []):
            title_clean = news.get("title", "")
            news_key = f"news:{name}:{title_clean[:25]}"
            if (
                news.get("importance", 0) >= 80
                and "1티어" in news.get("trustBadge", "")
                and news_key not in state["sent_keys"]
            ):
                reasons.append(f"속보[{news.get('category', '이슈')}]: {title_clean[:36]}...")
                state["sent_keys"][news_key] = now_iso
                break

        if reasons:
            header = f"🚨 [{name}] {fmt_price(item['last'], item['currency'])} ({pct:+.1f}%)"
            body = "\n".join(f"• {r}" for r in reasons)
            urgent_blocks.append(f"{header}\n{body}")

    save_alert_state(state)

    if not urgent_blocks:
        return []

    messages, cur = [], ""
    for blk in urgent_blocks:
        if not cur:
            cur = blk
        elif len(cur) + 2 + len(blk) <= KAKAO_TEXT_LIMIT:
            cur = f"{cur}\n\n{blk}"
        else:
            messages.append(cur)
            cur = blk
    if cur:
        messages.append(cur)

    messages.append(f"🚨 긴급 변동성 상세 차트·뉴스 확인\n{dashboard_url}")
    return messages


def build_web_dashboard(web_items: list[dict], macro_items: list[dict]) -> None:
    if not web_items:
        return
    os.makedirs("docs", exist_ok=True)
    kst_now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M KST")
    common_events = get_global_market_common_events()
    payload_json = json.dumps(
        {
            "updatedAt": kst_now,
            "items": web_items,
            "macro": macro_items,
            "commonEvents": common_events,
        },
        ensure_ascii=False,
    )

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>3년 포트폴리오 백테스트 · 캔들차트 · 뉴스 · 거시지표</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/hammerjs@2.0.8/hammer.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-zoom@2.0.1/dist/chartjs-plugin-zoom.min.js"></script>
  <style>
    .ticker-card-btn, .macro-card-btn {{
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      border: 1.5px solid #334155;
      border-radius: 14px;
      background-color: #0f172a;
      padding: 12px 14px;
      text-align: left;
      transition: all 0.18s ease;
      box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
    }}
    .ticker-card-btn:hover, .macro-card-btn:hover {{
      border-color: #64748b;
      background-color: #1e293b;
      transform: translateY(-1px);
    }}
    .ticker-card-btn.active, .macro-card-btn.active {{
      border: 2px solid #34d399;
      background-color: #1e293b;
      box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.18), 0 6px 14px rgba(0, 0, 0, 0.45);
    }}
    .chart-scroll-safe canvas {{
      touch-action: pan-y !important;
    }}
    .chart-zoom-active canvas {{
      touch-action: none !important;
      cursor: grab;
    }}
    .chart-zoom-active canvas:active {{
      cursor: grabbing;
    }}
  </style>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen">
  <div class="max-w-7xl mx-auto px-3 md:px-6 py-5">
    <header class="flex flex-col md:flex-row md:items-center md:justify-between gap-3 border-b border-slate-800 pb-4 mb-5">
      <div>
        <h1 class="text-lg md:text-2xl font-bold text-white">📊 3년 일봉 캔들차트 백테스트 · 뉴스 · 거시지표 대시보드</h1>
        <p class="text-xs text-slate-400 mt-1">시세 기준: 주식 Yahoo Finance (거래소 현지장 실제체결가) · 비트코인 Upbit | 1회 1,000만 원 정액 기준</p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <div class="text-xs text-slate-300 bg-slate-900 border border-slate-700 px-3 py-2 rounded-lg">
          기준시각: <span id="updatedAt" class="text-emerald-400 font-semibold"></span>
        </div>
        <button id="liveRefreshBtn" onclick="refreshLiveMarketData()" class="flex items-center gap-1.5 text-xs font-bold bg-emerald-600 hover:bg-emerald-500 active:scale-95 text-white px-3.5 py-2 rounded-lg shadow transition">
          <span id="refreshIcon">🔄</span>
          <span id="refreshLabel">실시간 시세 새로고침</span>
        </button>
      </div>
    </header>

    <section class="mb-6">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-2.5">
        <span class="text-xs font-bold text-slate-200">📌 종목 선택 (카드를 터치하면 캔들차트·타점·뉴스·전용일정 전환)</span>
        <div class="flex items-center gap-2 text-[11px] text-slate-400">
          <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-emerald-400"></span>매수</span>
          <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-rose-400"></span>매도</span>
          <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-sky-400"></span>보유</span>
          <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-full bg-slate-400"></span>관망</span>
        </div>
      </div>

      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5 mb-4">
        <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-2">
          <span class="text-xs font-bold text-emerald-300">➕ 티커 직접 입력으로 관심종목 추가 (브라우저 즉시 반영 + GitHub 연동)</span>
          <span id="customTickerStatus" class="text-[11px] text-slate-400">예: COIN, IONQ, 000270.KS</span>
        </div>
        <div class="flex flex-wrap gap-2">
          <input id="customTickerInput" type="text" placeholder="티커 입력 (예: COIN, 000270.KS)"
            class="flex-1 min-w-[160px] bg-slate-950 border border-slate-700 focus:border-emerald-400 rounded-lg px-3 py-2 text-xs text-white outline-none uppercase" />
          <input id="customNameInput" type="text" placeholder="표시명 (선택)"
            class="w-32 bg-slate-950 border border-slate-700 focus:border-emerald-400 rounded-lg px-3 py-2 text-xs text-white outline-none" />
          <select id="customGroupSelect" class="bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-2 text-xs text-slate-200">
            <option value="growth">대형 추세 성장주</option>
            <option value="lev">초고변동·레버리지</option>
            <option value="value">가치·경기민감 대형주</option>
          </select>
          <button type="button" onclick="addCustomTicker()"
            class="px-4 py-2 text-xs font-bold bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg transition">
            즉시 추가
          </button>
          <a id="githubSyncIssueLink" href="#" target="_blank" rel="noopener noreferrer"
            class="px-3.5 py-2 text-xs font-bold bg-sky-600 hover:bg-sky-500 text-white rounded-lg transition inline-flex items-center">
            🐙 GitHub 반영 Issue 열기
          </a>
          <button type="button" onclick="clearCustomTickers()"
            class="px-3 py-2 text-xs font-semibold bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-300 rounded-lg transition">
            초기화
          </button>
        </div>
      </div>

      <div id="tickerTabs" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-3"></div>
    </section>

    <section class="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-5">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5">
        <div class="text-xs text-slate-400">현재가 (전일비)</div>
        <div id="cardPrice" class="text-base md:text-lg font-bold mt-1">-</div>
        <div id="cardSource" class="text-[11px] text-slate-400 mt-0.5 truncate">-</div>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3.5">
        <div class="text-xs text-slate-400">현재 행동 판단</div>
        <div id="cardAction" class="text-sm md:text-base font-bold mt-1">-</div>
        <div id="cardGroup" class="text-[11px] text-slate-400 mt-0.5">-</div>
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

    <section class="grid grid-cols-1 lg:grid-cols-3 gap-5 mb-6">
      <div class="lg:col-span-2 bg-slate-900 border border-slate-800 rounded-xl p-3.5 md:p-4">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h2 id="chartTitle" class="font-bold text-sm md:text-base text-white">일봉 캔들차트 & 매수(▲)/매도(▼)</h2>
            <p id="touchModeHint" class="text-[11px] text-slate-300 mt-0.5">🔒 차트 잠금 상태 — 터치 시 시가·고가·저가·종가 팝업이 뜨고 페이지 위아래 스크롤이 됩니다</p>
          </div>
          <div class="flex flex-wrap items-center gap-1.5">
            <button id="toggleZoomModeBtn" onclick="toggleChartZoomMode()" class="px-3 py-1.5 text-xs font-bold rounded-lg border border-slate-600 bg-slate-800 text-slate-200 hover:bg-slate-700 transition">
              🔒 차트 잠금됨 (스크롤 켜기)
            </button>
            <button onclick="zoomPreset(60)" class="px-2.5 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md text-slate-200">3개월</button>
            <button onclick="zoomPreset(180)" class="px-2.5 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md text-slate-200">9개월</button>
            <button onclick="resetAllZoom()" class="px-2.5 py-1.5 text-xs bg-emerald-600 hover:bg-emerald-500 rounded-md text-white font-semibold">전체(3년)</button>
          </div>
        </div>

        <div id="chartInteractiveZone" class="chart-scroll-safe rounded-xl border-2 border-dashed border-slate-700/90 bg-slate-950/70 p-2.5 md:p-3.5 mx-1 sm:mx-2 transition-colors">
          <div class="flex flex-wrap items-center justify-between gap-1 text-[10px] text-slate-400 pb-1.5 mb-1.5 border-b border-slate-800/80">
            <span id="zoneBadge" class="font-semibold text-slate-300">🔒 차트 잠금됨 (양봉: 초록 / 음봉: 빨강)</span>
            <span>▲ 매수 | ▼ 매도</span>
          </div>

          <div class="h-72 md:h-80 w-full">
            <canvas id="priceChart"></canvas>
          </div>

          <div class="mt-3 pt-2 border-t border-slate-800/80">
            <div class="flex justify-between text-[11px] text-slate-400 mb-1">
              <span>📊 거래량 배수 (20일 평균 = 1.0x | 돌파 기준 1.5x)</span>
              <span id="latestVol" class="text-sky-400 font-semibold">-</span>
            </div>
            <div class="h-24 w-full">
              <canvas id="volChart"></canvas>
            </div>
          </div>

          <div class="mt-3 pt-2 border-t border-slate-800/80">
            <div class="flex justify-between text-[11px] text-slate-400 mb-1">
              <span>📈 RSI (14) — 70↑ 과열 / 30↓ 침체</span>
              <span id="latestRsi" class="text-amber-400 font-semibold">-</span>
            </div>
            <div class="h-24 w-full">
              <canvas id="rsiChart"></canvas>
            </div>
          </div>

          <div class="mt-3 pt-2 border-t border-slate-800/80">
            <div class="flex justify-between text-[11px] text-slate-400 mb-1">
              <span>🧭 ADX (14) 추세 강도 — 25↑ 추세 유효</span>
              <span id="latestAdx" class="text-purple-400 font-semibold">-</span>
            </div>
            <div class="h-24 w-full">
              <canvas id="adxChart"></canvas>
            </div>
          </div>
        </div>

        <p id="cardComment" class="text-xs text-slate-200 bg-slate-950 border border-slate-800 rounded-lg p-3 mt-3"></p>
      </div>

      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4 flex flex-col">
        <h3 class="font-bold text-sm text-white mb-1">🧾 3년간 시점별 매수·매도 수익 내역</h3>
        <p class="text-[11px] text-slate-400 mb-3">각 거래당 1,000만 원 정액 진입 기준 실현 손익</p>
        <div id="tradeList" class="space-y-2.5 overflow-y-auto max-h-[710px] pr-1 text-xs"></div>
      </div>
    </section>

    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 md:p-5 mb-6">
      <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1 mb-4">
        <div>
          <h3 id="newsSectionTitle" class="font-bold text-base text-white">📰 선택 종목 글로벌 주요 뉴스 브리핑 (중요도순 · 3줄 요약)</h3>
          <p class="text-xs text-slate-400 mt-0.5">Reuters · Bloomberg · WSJ · CNBC · 연합뉴스 · 한국경제 · 매일경제 필터링 및 영문 기사 자동 한글 번역</p>
        </div>
        <span class="text-[11px] text-amber-300 bg-amber-500/10 border border-amber-500/30 px-2.5 py-1 rounded-md self-start sm:self-auto">
          주총·실적·규제·사건사고 중요도순
        </span>
      </div>
      <div id="newsList" class="grid grid-cols-1 md:grid-cols-2 gap-3.5"></div>
    </section>

    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 md:p-5 mb-6">
      <div class="mb-3">
        <h3 id="eventsSectionTitle" class="font-bold text-base text-white">📅 선택 종목 전용 실적 발표일 & 핵심 일정</h3>
        <p class="text-xs text-slate-400 mt-0.5">위에서 선택한 종목에만 해당하는 분기 어닝, 배당락일 및 전용 수급·공시 일정</p>
      </div>
      <div id="eventsList" class="grid grid-cols-1 md:grid-cols-2 gap-3"></div>
    </section>

    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 md:p-5 mb-6">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
        <div>
          <h3 class="font-bold text-base text-white">🌐 주식 시장 핵심 거시경제 지표 최근 3년 Trend (일별 환율 · 연준/공식 데이터)</h3>
          <p class="text-xs text-slate-400 mt-0.5">CPI · PPI · FOMC 기준금리 · 고용지수 · 실업률 · 10년물 국채 · 달러/엔화 환율 카드를 선택하세요</p>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <button id="toggleMacroZoomBtn" onclick="toggleMacroZoomMode()" class="px-3 py-1.5 text-xs font-bold rounded-lg border border-slate-600 bg-slate-800 text-slate-200 hover:bg-slate-700 transition">
            🔒 지표 차트 잠금됨 (스크롤 켜기)
          </button>
          <button onclick="macroZoomPreset(60)" class="px-2.5 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md text-slate-200">60일</button>
          <button onclick="macroZoomPreset(180)" class="px-2.5 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md text-slate-200">180일</button>
          <button onclick="resetMacroZoom()" class="px-2.5 py-1.5 text-xs bg-emerald-600 hover:bg-emerald-500 rounded-md text-white font-semibold">전체(3년)</button>
        </div>
      </div>

      <div id="macroTabs" class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-3 mb-4"></div>

      <div id="macroInteractiveZone" class="chart-scroll-safe rounded-xl border-2 border-dashed border-slate-700/90 bg-slate-950/80 p-3.5 md:p-4 mx-1 sm:mx-2 transition-colors">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-2 pb-2 border-b border-slate-800/80">
          <div>
            <h4 id="macroChartTitle" class="text-sm md:text-base font-bold text-white">-</h4>
            <p id="macroChartDesc" class="text-[11px] text-slate-400 mt-0.5">-</p>
          </div>
          <div class="text-right">
            <span id="macroZoneBadge" class="inline-block text-[11px] font-semibold text-slate-300 bg-slate-900 border border-slate-700 px-2.5 py-1 rounded">
              🔒 지표 차트 잠금됨 (터치 시 일별 수치 팝업)
            </span>
          </div>
        </div>
        <div class="h-60 md:h-68 w-full">
          <canvas id="macroMainChart"></canvas>
        </div>
      </div>
    </section>

    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 md:p-5 mb-6">
      <div class="flex flex-wrap items-center justify-between gap-1 mb-3">
        <div>
          <h3 class="font-bold text-base text-white">🏛️ 글로벌 주식 시장 공통 주요 지표 · FOMC 발표 일정 (고정)</h3>
          <p class="text-xs text-slate-400 mt-0.5">전 종목 주가와 시장 유동성에 공통으로 영향을 미치는 미국 핵심 매크로 발표 캘린더</p>
        </div>
        <span class="text-[11px] text-sky-300 bg-sky-500/10 border border-sky-500/30 px-2.5 py-1 rounded-md">
          전 종목 공통 고정 일정
        </span>
      </div>
      <div id="commonEventsList" class="grid grid-cols-1 md:grid-cols-2 gap-3"></div>
    </section>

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

    const UNIT_KRW = 10000000;
    let charts = {{ price: null, vol: null, rsi: null, adx: null }};
    let currentIdx = 0;
    let currentItem = null;
    let isZoomModeEnabled = false;
    let savedXRange = null;

    let macroChart = null;
    let currentMacroIdx = 0;
    let isMacroZoomEnabled = false;
    let savedMacroRange = null;

    const GROUP_LABEL = {{
      lev: "초고변동·레버리지",
      growth: "대형 추세 성장주",
      value: "가치·경기민감 대형주"
    }};

    function fmtMoney(val, currency) {{
      if (val == null || isNaN(val)) return "-";
      if (currency === "KRW") return Math.round(val).toLocaleString() + "원";
      return "$" + Number(val).toLocaleString(undefined, {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
    }}

    const candlestickPlugin = {{
      id: "candlestickPlugin",
      beforeDatasetsDraw(chart) {{
        if (chart.canvas.id !== "priceChart" || !currentItem) return;
        const {{ ctx, chartArea, scales: {{ x, y }} }} = chart;
        if (!chartArea || !x || !y) return;

        const minIdx = Math.max(0, Math.floor(x.min));
        const maxIdx = Math.min(currentItem.closes.length - 1, Math.ceil(x.max));
        const visibleCount = Math.max(1, maxIdx - minIdx + 1);
        const slotWidth = chartArea.width / visibleCount;
        const bodyWidth = Math.max(2, Math.min(14, slotWidth * 0.64));

        ctx.save();
        ctx.beginPath();
        ctx.rect(chartArea.left, chartArea.top, chartArea.width, chartArea.height);
        ctx.clip();

        for (let i = minIdx; i <= maxIdx; i++) {{
          const open = currentItem.opens ? currentItem.opens[i] : currentItem.closes[i];
          const high = currentItem.highs ? currentItem.highs[i] : currentItem.closes[i];
          const low = currentItem.lows ? currentItem.lows[i] : currentItem.closes[i];
          const close = currentItem.closes[i];
          if (open == null || high == null || low == null || close == null) continue;

          const xCenter = x.getPixelForValue(i);
          const yHigh = y.getPixelForValue(high);
          const yLow = y.getPixelForValue(low);
          const yOpen = y.getPixelForValue(open);
          const yClose = y.getPixelForValue(close);

          const isUp = close >= open;
          const color = isUp ? "#10b981" : "#f43f5e";

          ctx.strokeStyle = color;
          ctx.lineWidth = visibleCount > 250 ? 1 : 1.3;
          ctx.beginPath();
          ctx.moveTo(xCenter, yHigh);
          ctx.lineTo(xCenter, yLow);
          ctx.stroke();

          const bodyTop = Math.min(yOpen, yClose);
          const bodyHeight = Math.max(1.5, Math.abs(yClose - yOpen));
          ctx.fillStyle = color;
          ctx.fillRect(xCenter - bodyWidth / 2, bodyTop, bodyWidth, bodyHeight);
        }}

        ctx.restore();
      }}
    }};

    function toggleChartZoomMode() {{
      isZoomModeEnabled = !isZoomModeEnabled;
      const zone = document.getElementById("chartInteractiveZone");
      const btn = document.getElementById("toggleZoomModeBtn");
      const hint = document.getElementById("touchModeHint");
      const badge = document.getElementById("zoneBadge");

      if (charts.price && charts.price.scales && charts.price.scales.x) {{
        savedXRange = {{
          min: charts.price.scales.x.min,
          max: charts.price.scales.x.max
        }};
      }}

      if (isZoomModeEnabled) {{
        zone.classList.remove("chart-scroll-safe", "border-dashed", "border-slate-700/90");
        zone.classList.add("chart-zoom-active", "border-solid", "border-emerald-400");
        btn.innerHTML = "🔓 차트 잠금 해제됨 (스크롤·줌 가능)";
        btn.className = "px-3 py-1.5 text-xs font-bold rounded-lg border border-emerald-400 bg-emerald-500/20 text-emerald-300 hover:bg-emerald-500/30 transition";
        hint.innerHTML = "🔓 잠금 해제됨 — 손가락으로 차트를 좌우로 드래그하거나 벌려 확대할 수 있습니다";
        hint.className = "text-[11px] text-emerald-300 mt-0.5 font-semibold";
        badge.innerHTML = "🔓 차트 잠금 해제됨 (좌우 스크롤·핀치줌 활성화)";
        badge.className = "font-bold text-emerald-300";
      }} else {{
        zone.classList.remove("chart-zoom-active", "border-solid", "border-emerald-400");
        zone.classList.add("chart-scroll-safe", "border-dashed", "border-slate-700/90");
        btn.innerHTML = "🔒 차트 잠금됨 (스크롤 켜기)";
        btn.className = "px-3 py-1.5 text-xs font-bold rounded-lg border border-slate-600 bg-slate-800 text-slate-200 hover:bg-slate-700 transition";
        hint.innerHTML = "🔒 차트 잠금 상태 — 터치 시 시가·고가·저가·종가 팝업이 뜨고 페이지 위아래 스크롤이 됩니다";
        hint.className = "text-[11px] text-slate-300 mt-0.5";
        badge.innerHTML = "🔒 차트 잠금됨 (양봉: 초록 / 음봉: 빨강)";
        badge.className = "font-semibold text-slate-300";
      }}

      renderAllCharts(currentIdx, savedXRange);
    }}

    function calcRsiArray(closes, period = 14) {{
      const rsi = new Array(closes.length).fill(50);
      let avgGain = 0, avgLoss = 0;
      for (let i = 1; i < closes.length; i++) {{
        const diff = closes[i] - closes[i - 1];
        const g = diff > 0 ? diff : 0;
        const l = diff < 0 ? -diff : 0;
        if (i <= period) {{
          avgGain += g / period;
          avgLoss += l / period;
          if (i === period) {{
            const rs = avgGain / (avgLoss || 1e-9);
            rsi[i] = Number((100 - 100 / (1 + rs)).toFixed(1));
          }}
        }} else {{
          avgGain = (avgGain * (period - 1) + g) / period;
          avgLoss = (avgLoss * (period - 1) + l) / period;
          const rs = avgGain / (avgLoss || 1e-9);
          rsi[i] = Number((100 - 100 / (1 + rs)).toFixed(1));
        }}
      }}
      return rsi;
    }}

    function evaluateLatestSignal(item) {{
      const n = item.closes.length;
      if (n < 2) return;
      const last = item.closes[n - 1];
      const prev = item.closes[n - 2];
      const m120 = item.ma120[n - 1] ?? last;
      const m120Prev = item.ma120[n - 2] ?? m120;
      const m20 = item.ma20[n - 1] ?? last;
      const rsi = item.rsi[n - 1];
      const vol = item.volRatio[n - 1];
      const adx = item.adx[n - 1];
      const atr = item.atr[n - 1] || 0;
      const isBull = last > m20 && m20 > m120;
      const stopPrice = last - (item.group === "lev" ? 2.5 : 2.0) * atr;

      if (item.group === "lev") {{
        if (isBull && adx >= 25 && vol >= 1.5 && rsi >= 40 && rsi <= 68) {{
          item.action = "✅ 매수 진입";
          item.signalType = "buy";
          item.comment = "정배열+ADX25↑+수급유입 충족! 단기 추세 매수 적기";
        }} else if (rsi >= 78) {{
          item.action = "💰 분할 익절 (50% 매도)";
          item.signalType = "sell";
          item.comment = "RSI 78↑ 초과열 구간, 절반 수익 실현 후 20일선 추적";
        }} else if (last < m20 || last < m120) {{
          item.action = "🚨 매도 실행 (미보유 시 진입금지)";
          item.signalType = "sell";
          item.comment = "20일선/120선 이탈! 고변동 자산은 즉시 청산 후 현금 보유";
        }} else if (isBull) {{
          item.action = "✊ 보유 유지";
          item.signalType = "hold";
          item.comment = `20선 위 상승 파동 순항 중 (청산 기준선: ${{fmtMoney(Math.max(m20, stopPrice), item.currency)}})`;
        }} else {{
          item.action = "⏸️ 관망 (진입 대기)";
          item.signalType = "wait";
          item.comment = "추세 강도 부족 또는 조정 구간, 20일선·120선 회복 대기";
        }}
      }} else if (item.group === "growth") {{
        if ((prev <= m120Prev && last > m120 && vol >= 1.3) || (isBull && adx >= 22 && vol >= 1.4 && rsi < 68)) {{
          item.action = "✅ 매수 진입";
          item.signalType = "buy";
          item.comment = "120선 돌파 또는 정배열 눌림목 반등! 추세 매수 유효";
        }} else if (last < m120) {{
          item.action = "🚨 매도 실행 (미보유 시 진입금지)";
          item.signalType = "sell";
          item.comment = "120일 장기 추세선 이탈! 보유분 정리 및 신규 매수 보류";
        }} else if (rsi >= 76 && last < m20) {{
          item.action = "💰 익절 매도";
          item.signalType = "sell";
          item.comment = "과열권 진입 후 20일선 이탈, 수익 확정 권장";
        }} else if (last > m120) {{
          item.action = "✊ 보유 유지";
          item.signalType = "hold";
          item.comment = `120선 위 상승 추세 유효, 홀딩 우선 (손절선: ${{fmtMoney(stopPrice, item.currency)}})`;
        }} else {{
          item.action = "⏸️ 관망 (진입 대기)";
          item.signalType = "wait";
          item.comment = "방향성 탐색 구간, 120선 안착 확인 후 진입";
        }}
      }} else {{
        if (rsi <= 30 && vol >= 1.5) {{
          item.action = "💎 역추세 분할 매수";
          item.signalType = "buy";
          item.comment = "RSI 30↓ 과매도 + 저가 매수 거래량 유입! 120선 목표 반등 매수";
        }} else if (prev <= m120Prev && last > m120 && adx >= 22) {{
          item.action = "✅ 추세 전환 매수";
          item.signalType = "buy";
          item.comment = "120일선 상향 돌파 + ADX 추세 확인, 신규 매수 유효";
        }} else if (last < m120 && last < m20 && rsi > 32) {{
          item.action = "🚨 매도 실행 (미보유 시 진입금지)";
          item.signalType = "sell";
          item.comment = "120선·20선 동시 하회 약세장, 보유 시 매도 / 미보유 시 현금 대기";
        }} else if (isBull && rsi < 68) {{
          item.action = "✊ 보유 유지";
          item.signalType = "hold";
          item.comment = "정배열 완만한 상승 흐름 유지 중";
        }} else if (rsi >= 68) {{
          item.action = "💰 목표가 익절 매도";
          item.signalType = "sell";
          item.comment = "단기 과열권(RSI 68↑) 도달, 박스권 상단 수익 실현 권장";
        }} else {{
          item.action = "⏸️ 관망 (진입 대기)";
          item.signalType = "wait";
          item.comment = "뚜렷한 매수/매도 신호 없음, 120선 돌파 또는 RSI 30↓ 대기";
        }}
      }}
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

    let results = RAW_DATA.items.map(item => ({{
      item,
      bt: runBacktest3Y(item)
    }}));

    async function fetchYahooLiveQuote(ticker) {{
      const target = `https://query1.finance.yahoo.com/v8/finance/chart/${{encodeURIComponent(ticker)}}?range=5d&interval=1d&includeAdjustedClose=false`;
      const proxies = [
        `https://api.allorigins.win/raw?url=${{encodeURIComponent(target)}}`,
        `https://corsproxy.io/?${{encodeURIComponent(target)}}`
      ];
      for (const url of proxies) {{
        try {{
          const res = await fetch(url, {{ cache: "no-store" }});
          if (!res.ok) continue;
          const data = await res.json();
          const meta = data.chart.result[0].meta;
          const price = Number(meta.regularMarketPrice);
          const prevClose = Number(meta.chartPreviousClose || meta.previousClose);
          if (price > 0) return {{ price, prevClose }};
        }} catch (e) {{}}
      }}
      return null;
    }}

    async function refreshLiveMarketData() {{
      const btn = document.getElementById("liveRefreshBtn");
      const label = document.getElementById("refreshLabel");
      const icon = document.getElementById("refreshIcon");
      btn.disabled = true;
      icon.classList.add("animate-spin");
      label.textContent = "실시간 시세 조회 중...";

      const todayStr = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
      let updatedCount = 0;

      await Promise.all(results.map(async ({{ item }}) => {{
        try {{
          if (item.id === "KRW-BTC") {{
            const res = await fetch("https://api.upbit.com/v1/ticker?markets=KRW-BTC", {{ cache: "no-store" }});
            if (res.ok) {{
              const arr = await res.json();
              const livePrice = Number(arr[0].trade_price);
              const livePct = Number((arr[0].signed_change_rate * 100).toFixed(2));
              if (livePrice > 0) {{
                applyLiveTickToItem(item, todayStr, livePrice, livePct);
                updatedCount++;
              }}
            }}
          }} else {{
            const q = await fetchYahooLiveQuote(item.id);
            if (q && q.price > 0) {{
              const basePrev = item.closes.length >= 2 ? item.closes[item.closes.length - 2] : q.prevClose;
              const livePct = basePrev > 0 ? Number((((q.price - basePrev) / basePrev) * 100).toFixed(2)) : item.pct;
              applyLiveTickToItem(item, todayStr, q.price, livePct);
              updatedCount++;
            }}
          }}
        }} catch (e) {{}}
      }}));

      results = results.map(({{ item }}) => ({{
        item,
        bt: runBacktest3Y(item)
      }}));

      const kstStr = new Date(Date.now() + 9 * 3600 * 1000).toISOString().replace("T", " ").slice(0, 16) + " KST (실시간 반영)";
      document.getElementById("updatedAt").textContent = kstStr;

      renderTabsAndSummaryTable();
      selectTicker(currentIdx);

      btn.disabled = false;
      icon.classList.remove("animate-spin");
      label.textContent = updatedCount > 0 ? `갱신 완료 (${{updatedCount}}종목)` : "실시간 시세 새로고침";
      setTimeout(() => {{ label.textContent = "실시간 시세 새로고침"; }}, 2500);
    }}

    function applyLiveTickToItem(item, dateStr, livePrice, livePct) {{
      const lastIdx = item.dates.length - 1;
      const p = Number(livePrice.toFixed(2));
      if (!item.opens) item.opens = [...item.closes];

      if (item.dates[lastIdx] === dateStr) {{
        item.closes[lastIdx] = p;
        item.highs[lastIdx] = Math.max(item.highs[lastIdx], p);
        item.lows[lastIdx] = Math.min(item.lows[lastIdx], p);
      }} else {{
        item.dates.push(dateStr);
        item.opens.push(p);
        item.closes.push(p);
        item.highs.push(p);
        item.lows.push(p);
        item.volRatio.push(item.volRatio[lastIdx] || 1.0);
        item.adx.push(item.adx[lastIdx] || 20.0);
        item.atr.push(item.atr[lastIdx] || 0);
      }}
      item.last = p;
      item.pct = livePct;

      const n = item.closes.length;
      const slice20 = item.closes.slice(Math.max(0, n - 20));
      const slice120 = item.closes.slice(Math.max(0, n - 120));
      const m20 = slice20.reduce((a, b) => a + b, 0) / slice20.length;
      const m120 = slice120.reduce((a, b) => a + b, 0) / slice120.length;
      if (item.dates[lastIdx] === dateStr) {{
        item.ma20[n - 1] = Number(m20.toFixed(2));
        item.ma120[n - 1] = Number(m120.toFixed(2));
      }} else {{
        item.ma20.push(Number(m20.toFixed(2)));
        item.ma120.push(Number(m120.toFixed(2)));
      }}
      item.rsi = calcRsiArray(item.closes, 14);
      evaluateLatestSignal(item);
    }}

    function syncChartsAndAutoScaleY(sourceChart) {{
      const xScale = sourceChart.scales.x;
      const minIdx = Math.max(0, Math.floor(xScale.min));
      const maxIdx = Math.min(currentItem.closes.length - 1, Math.ceil(xScale.max));

      let minY = Infinity;
      let maxY = -Infinity;
      for (let i = minIdx; i <= maxIdx; i++) {{
        const h = currentItem.highs ? currentItem.highs[i] : currentItem.closes[i];
        const l = currentItem.lows ? currentItem.lows[i] : currentItem.closes[i];
        const m20 = currentItem.ma20[i];
        const m120 = currentItem.ma120[i];
        if (h != null) maxY = Math.max(maxY, h);
        if (l != null) minY = Math.min(minY, l);
        if (m20 != null) {{ minY = Math.min(minY, m20); maxY = Math.max(maxY, m20); }}
        if (m120 != null) {{ minY = Math.min(minY, m120); maxY = Math.max(maxY, m120); }}
      }}
      if (minY < Infinity && maxY > -Infinity) {{
        const pad = (maxY - minY) * 0.06 || maxY * 0.02;
        charts.price.options.scales.y.min = minY - pad;
        charts.price.options.scales.y.max = maxY + pad;
        charts.price.update("none");
      }}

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
      return "bg-slate-800 text-slate-300 border-slate-600";
    }}

    function getCategoryBadge(cat) {{
      if (cat.includes("주총")) return "bg-purple-500/20 text-purple-300 border-purple-500/40";
      if (cat.includes("실적")) return "bg-emerald-500/20 text-emerald-300 border-emerald-500/40";
      if (cat.includes("사건") || cat.includes("사고")) return "bg-rose-500/20 text-rose-300 border-rose-500/40";
      if (cat.includes("정치") || cat.includes("거시")) return "bg-amber-500/20 text-amber-300 border-amber-500/40";
      return "bg-sky-500/20 text-sky-300 border-sky-500/40";
    }}

    function renderNews(item) {{
      document.getElementById("newsSectionTitle").textContent = `📰 ${{item.name}} (${{item.id}}) 글로벌 주요 뉴스 브리핑 (중요도순 · 3줄 요약)`;
      const newsEl = document.getElementById("newsList");
      const list = item.news || [];

      if (!list.length) {{
        newsEl.innerHTML = `<div class="col-span-2 text-center text-xs text-slate-400 py-8 bg-slate-950/60 rounded-lg border border-slate-800">최근 7일 내 공신력 매체 기준 주요 이슈가 집계되지 않았습니다.</div>`;
        return;
      }}

      newsEl.innerHTML = list.map((n, idx) => {{
        const linesHtml = (n.lines || []).map((ln, lIdx) => `
          <li class="flex items-start gap-1.5 text-xs text-slate-300 leading-relaxed">
            <span class="text-emerald-400 font-bold shrink-0">${{lIdx + 1}}.</span>
            <span>${{ln}}</span>
          </li>
        `).join("");

        const origHtml = n.origTitle
          ? `<div class="text-[11px] text-slate-400 italic mb-2">원제: ${{n.origTitle}}</div>`
          : "";

        return `
          <article class="bg-slate-950 border border-slate-800 hover:border-slate-600 rounded-xl p-4 flex flex-col justify-between transition">
            <div>
              <div class="flex flex-wrap items-center justify-between gap-1.5 mb-2">
                <div class="flex items-center gap-1.5">
                  <span class="text-[11px] font-bold px-2 py-0.5 rounded bg-slate-800 text-white">#${{idx + 1}}</span>
                  <span class="text-[11px] px-2 py-0.5 rounded border ${{getCategoryBadge(n.category)}} font-semibold">${{n.category}}</span>
                  <span class="text-[11px] text-emerald-400 font-medium">중요도 ${{n.importance}}점</span>
                </div>
                <span class="text-[11px] text-slate-400">${{n.pubLabel || ""}}</span>
              </div>
              <h4 class="text-sm font-bold text-white leading-snug mb-1">${{n.title}}</h4>
              ${{origHtml}}
              <ul class="space-y-1.5 bg-slate-900/80 border border-slate-800/90 rounded-lg p-3 mb-3">
                ${{linesHtml}}
              </ul>
            </div>
            <div class="flex items-center justify-between pt-2.5 border-t border-slate-800/80 text-[11px]">
              <div class="flex items-center gap-1.5">
                <span class="font-semibold text-slate-200">${{n.source}}</span>
                <span class="text-slate-500">· ${{n.trustBadge}}</span>
              </div>
              <a href="${{n.link}}" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded-md bg-sky-500/20 hover:bg-sky-500/30 text-sky-300 font-semibold border border-sky-500/30 transition">
                원문 보기 ↗
              </a>
            </div>
          </article>
        `;
      }}).join("");
    }}

    function renderAssetSpecificEvents(item) {{
      document.getElementById("eventsSectionTitle").textContent = `📅 ${{item.name}} (${{item.id}}) 전용 실적 발표일 & 핵심 일정`;
      const evEl = document.getElementById("eventsList");
      const list = item.events || [];
      if (!list.length) {{
        evEl.innerHTML = `<div class="col-span-2 text-center text-xs text-slate-400 py-6 bg-slate-950/60 rounded-lg border border-slate-800">${{item.name}} 종목의 개별 공시/실적 일정이 현재 집계되지 않았습니다. (하단 공통 매크로 일정 참고)</div>`;
        return;
      }}
      evEl.innerHTML = list.map(ev => `
        <div class="bg-slate-950 border ${{ev.isUpcoming ? "border-emerald-500/35" : "border-slate-800"}} rounded-xl p-3.5 flex items-start justify-between gap-3">
          <div>
            <div class="flex items-center gap-2 mb-1">
              <span class="text-[11px] font-bold px-2 py-0.5 rounded bg-slate-800 text-amber-300">${{ev.type}}</span>
              <span class="text-xs font-bold text-emerald-400">${{ev.date}}</span>
            </div>
            <div class="text-sm font-bold text-white">${{ev.title}}</div>
            <div class="text-xs text-slate-400 mt-1">${{ev.detail}}</div>
          </div>
        </div>
      `).join("");
    }}

    function renderCommonMarketEvents() {{
      const el = document.getElementById("commonEventsList");
      const list = RAW_DATA.commonEvents || [];
      el.innerHTML = list.map(ev => `
        <div class="bg-slate-950 border border-slate-800 rounded-xl p-3.5">
          <div class="flex items-center gap-2 mb-1">
            <span class="text-[11px] font-bold px-2 py-0.5 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30">${{ev.type}}</span>
            <span class="text-xs font-bold text-amber-300">${{ev.date}}</span>
          </div>
          <div class="text-sm font-bold text-white">${{ev.title}}</div>
          <div class="text-xs text-slate-400 mt-1">${{ev.detail}}</div>
        </div>
      `).join("");
    }}

    function toggleMacroZoomMode() {{
      isMacroZoomEnabled = !isMacroZoomEnabled;
      const zone = document.getElementById("macroInteractiveZone");
      const btn = document.getElementById("toggleMacroZoomBtn");
      const badge = document.getElementById("macroZoneBadge");

      if (macroChart && macroChart.scales && macroChart.scales.x) {{
        savedMacroRange = {{
          min: macroChart.scales.x.min,
          max: macroChart.scales.x.max
        }};
      }}

      if (isMacroZoomEnabled) {{
        zone.classList.remove("chart-scroll-safe", "border-dashed", "border-slate-700/90");
        zone.classList.add("chart-zoom-active", "border-solid", "border-emerald-400");
        btn.innerHTML = "🔓 지표 잠금 해제됨 (스크롤·줌 가능)";
        btn.className = "px-3 py-1.5 text-xs font-bold rounded-lg border border-emerald-400 bg-emerald-500/20 text-emerald-300 hover:bg-emerald-500/30 transition";
        badge.innerHTML = "🔓 잠금 해제됨 — 좌우 드래그·핀치줌 활성화";
        badge.className = "inline-block text-[11px] font-bold text-emerald-300 bg-emerald-500/15 border border-emerald-500/40 px-2.5 py-1 rounded";
      }} else {{
        zone.classList.remove("chart-zoom-active", "border-solid", "border-emerald-400");
        zone.classList.add("chart-scroll-safe", "border-dashed", "border-slate-700/90");
        btn.innerHTML = "🔒 지표 차트 잠금됨 (스크롤 켜기)";
        btn.className = "px-3 py-1.5 text-xs font-bold rounded-lg border border-slate-600 bg-slate-800 text-slate-200 hover:bg-slate-700 transition";
        badge.innerHTML = "🔒 지표 차트 잠금됨 (터치 시 일별 수치 팝업)";
        badge.className = "inline-block text-[11px] font-semibold text-slate-300 bg-slate-900 border border-slate-700 px-2.5 py-1 rounded";
      }}

      selectMacroIndicator(currentMacroIdx, savedMacroRange);
    }}

    function macroZoomPreset(days) {{
      const macros = RAW_DATA.macro || [];
      const m = macros[currentMacroIdx];
      if (!m || !macroChart) return;
      const total = m.points.length;
      macroChart.options.scales.x.min = Math.max(0, total - days);
      macroChart.options.scales.x.max = total - 1;
      macroChart.update("none");
    }}

    function resetMacroZoom() {{
      const macros = RAW_DATA.macro || [];
      const m = macros[currentMacroIdx];
      if (!m || !macroChart) return;
      macroChart.options.scales.x.min = 0;
      macroChart.options.scales.x.max = m.points.length - 1;
      macroChart.update("none");
    }}

    function renderMacroTabs() {{
      const tabsEl = document.getElementById("macroTabs");
      const macros = RAW_DATA.macro || [];
      if (!macros.length) {{
        tabsEl.innerHTML = `<div class="col-span-8 text-center text-xs text-slate-400 py-4">거시경제 지표 데이터가 없습니다.</div>`;
        return;
      }}

      tabsEl.innerHTML = macros.map((m, idx) => {{
        const sign = m.diff >= 0 ? "+" : "";
        const diffColor = m.diff > 0 ? "text-rose-400" : m.diff < 0 ? "text-emerald-400" : "text-slate-400";
        const diffUnit = m.unit === "원" ? "원" : "%p";
        return `
          <button type="button" class="macro-card-btn ${{idx === currentMacroIdx ? "active" : ""}}" onclick="selectMacroIndicator(${{idx}}, null)">
            <div class="flex items-center justify-between gap-1 w-full">
              <span class="font-bold text-xs text-white truncate">${{m.shortName || m.name}}</span>
              <span class="w-2.5 h-2.5 rounded-full shrink-0" style="background-color: ${{m.color}}"></span>
            </div>
            <div class="flex items-baseline justify-between mt-2 w-full">
              <span class="text-base font-extrabold text-white">${{Number(m.latest).toLocaleString()}}${{m.unit}}</span>
              <span class="text-[11px] font-semibold ${{diffColor}}">${{sign}}${{m.diff}}${{diffUnit}}</span>
            </div>
          </button>
        `;
      }}).join("");
    }}

    function selectMacroIndicator(idx, preserveRange = null) {{
      const macros = RAW_DATA.macro || [];
      if (!macros.length) return;
      currentMacroIdx = idx;
      const m = macros[idx];

      document.querySelectorAll(".macro-card-btn").forEach((btn, i) => {{
        if (i === idx) btn.classList.add("active");
        else btn.classList.remove("active");
      }});

      document.getElementById("macroChartTitle").textContent = `${{m.name}} — 최근 3년 추이 (현재 ${{Number(m.latest).toLocaleString()}}${{m.unit}})`;
      document.getElementById("macroChartDesc").textContent = m.desc;

      if (macroChart) macroChart.destroy();

      const totalLen = m.points.length;
      const defaultSpan = totalLen > 400 ? Math.min(180, totalLen - 1) : totalLen - 1;
      const minX = preserveRange ? Math.max(0, Math.floor(preserveRange.min)) : Math.max(0, totalLen - 1 - defaultSpan);
      const maxX = preserveRange ? Math.min(totalLen - 1, Math.ceil(preserveRange.max)) : totalLen - 1;

      const interactionConfig = isMacroZoomEnabled
        ? {{ mode: "index", intersect: false, events: [] }}
        : {{ mode: "index", intersect: false, events: ["mousemove", "mouseout", "click", "touchstart", "touchmove"] }};

      const ctx = document.getElementById("macroMainChart").getContext("2d");
      macroChart = new Chart(ctx, {{
        type: "line",
        data: {{
          labels: m.points.map(p => p.date),
          datasets: [{{
            label: m.name,
            data: m.points.map(p => p.value),
            borderColor: m.color,
            backgroundColor: m.color + "28",
            fill: true,
            borderWidth: 2.5,
            pointRadius: totalLen > 120 ? 1.5 : 3,
            pointHoverRadius: 5,
            tension: 0.2
          }}]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: interactionConfig,
          plugins: {{
            legend: {{ display: false }},
            tooltip: {{
              enabled: !isMacroZoomEnabled,
              backgroundColor: "rgba(15, 23, 42, 0.94)",
              borderColor: "#475569",
              borderWidth: 1,
              callbacks: {{
                label: (c) => `${{m.shortName}}: ${{Number(c.parsed.y).toLocaleString()}}${{m.unit}}`
              }}
            }},
            zoom: {{
              limits: {{ x: {{ min: 0, max: totalLen - 1, minRange: Math.min(10, Math.max(1, totalLen - 1)) }} }},
              pan: {{ enabled: isMacroZoomEnabled, mode: "x", threshold: 5 }},
              zoom: {{
                wheel: {{ enabled: isMacroZoomEnabled }},
                pinch: {{ enabled: isMacroZoomEnabled }},
                mode: "x"
              }}
            }}
          }},
          scales: {{
            x: {{
              min: minX,
              max: maxX,
              ticks: {{ color: "#94a3b8", maxTicksLimit: 8, maxRotation: 0, autoSkip: true, font: {{ size: 11 }} }},
              grid: {{ color: "#1e293b" }}
            }},
            y: {{
              position: "right",
              ticks: {{
                color: "#cbd5e1",
                font: {{ size: 11 }},
                callback: (val) => Number(val).toLocaleString() + m.unit
              }},
              grid: {{ color: "#1e293b" }}
            }}
          }}
        }}
      }});
    }}

    function renderAllCharts(idx, preserveRange = null) {{
      const {{ item, bt }} = results[idx];
      currentItem = item;

      const buyPoints = item.dates.map(d => {{
        const found = bt.trades.find(t => t.entryDate === d);
        return found ? found.entryPrice : null;
      }});
      const sellPoints = item.dates.map(d => {{
        const found = bt.trades.find(t => t.exitDate.startsWith(d));
        return found ? found.exitPrice : null;
      }});

      Object.values(charts).forEach(c => {{ if (c) c.destroy(); }});

      const totalLen = item.dates.length;
      const defaultMin = preserveRange ? Math.max(0, Math.floor(preserveRange.min)) : Math.max(0, totalLen - 180);
      const defaultMax = preserveRange ? Math.min(totalLen - 1, Math.ceil(preserveRange.max)) : totalLen - 1;

      const zoomOptions = {{
        limits: {{
          x: {{ min: 0, max: totalLen - 1, minRange: Math.min(15, Math.max(1, totalLen - 1)) }}
        }},
        pan: {{
          enabled: isZoomModeEnabled,
          mode: "x",
          threshold: 5,
          onPan: ({{ chart }}) => syncChartsAndAutoScaleY(chart)
        }},
        zoom: {{
          wheel: {{ enabled: isZoomModeEnabled }},
          pinch: {{ enabled: isZoomModeEnabled }},
          mode: "x",
          onZoom: ({{ chart }}) => syncChartsAndAutoScaleY(chart)
        }}
      }};

      const interactionConfig = isZoomModeEnabled
        ? {{ mode: "index", intersect: false, events: [] }}
        : {{ mode: "index", intersect: false, events: ["mousemove", "mouseout", "click", "touchstart", "touchmove"] }};

      charts.price = new Chart(document.getElementById("priceChart").getContext("2d"), {{
        type: "line",
        plugins: [candlestickPlugin],
        data: {{
          labels: item.dates,
          datasets: [
            {{
              label: "일봉(캔들)",
              data: item.closes,
              borderColor: "transparent",
              backgroundColor: "transparent",
              pointRadius: totalLen <= 10 ? 4 : 0,
              pointHoverRadius: 5,
              order: 5
            }},
            {{ label: "20일선", data: item.ma20, borderColor: "#fbbf24", borderWidth: 1.3, pointRadius: 0, borderDash: [4, 4], order: 3 }},
            {{ label: "120일선", data: item.ma120, borderColor: "#a855f7", borderWidth: 1.6, pointRadius: 0, order: 4 }},
            {{ label: "매수(▲)", data: buyPoints, borderColor: "#34d399", backgroundColor: "#10b981", pointStyle: "triangle", pointRadius: 8, showLine: false, order: 1 }},
            {{ label: "매도(▼)", data: sellPoints, borderColor: "#fb7185", backgroundColor: "#f43f5e", pointStyle: "triangle", rotation: 180, pointRadius: 8, showLine: false, order: 2 }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: interactionConfig,
          plugins: {{
            legend: {{
              labels: {{
                color: "#cbd5e1",
                font: {{ size: 11 }},
                boxWidth: 12,
                filter: (legendItem) => legendItem.text !== "일봉(캔들)"
              }}
            }},
            tooltip: {{
              enabled: !isZoomModeEnabled,
              backgroundColor: "rgba(15, 23, 42, 0.94)",
              borderColor: "#475569",
              borderWidth: 1,
              titleColor: "#f8fafc",
              bodyColor: "#e2e8f0",
              callbacks: {{
                label: (ctx) => {{
                  const i = ctx.dataIndex;
                  if (ctx.datasetIndex === 0) {{
                    const o = item.opens ? item.opens[i] : item.closes[i];
                    const h = item.highs ? item.highs[i] : item.closes[i];
                    const l = item.lows ? item.lows[i] : item.closes[i];
                    const c = item.closes[i];
                    return [
                      `시가: ${{fmtMoney(o, item.currency)}}`,
                      `고가: ${{fmtMoney(h, item.currency)}}`,
                      `저가: ${{fmtMoney(l, item.currency)}}`,
                      `종가: ${{fmtMoney(c, item.currency)}}`
                    ];
                  }}
                  if (ctx.parsed.y == null) return null;
                  return `${{ctx.dataset.label}}: ${{fmtMoney(ctx.parsed.y, item.currency)}}`;
                }}
              }}
            }},
            zoom: zoomOptions
          }},
          scales: {{
            x: {{
              min: defaultMin,
              max: defaultMax,
              ticks: {{ color: "#64748b", maxTicksLimit: 8 }},
              grid: {{ color: "#1e293b" }}
            }},
            y: {{ position: "right", ticks: {{ color: "#94a3b8" }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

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
          animation: false,
          interaction: interactionConfig,
          plugins: {{ legend: {{ display: false }}, tooltip: {{ enabled: !isZoomModeEnabled }}, zoom: zoomOptions }},
          scales: {{
            x: {{ min: defaultMin, max: defaultMax, display: false }},
            y: {{ position: "right", ticks: {{ color: "#64748b", font: {{ size: 10 }}, maxTicksLimit: 3 }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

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
          animation: false,
          interaction: interactionConfig,
          plugins: {{ legend: {{ display: false }}, tooltip: {{ enabled: !isZoomModeEnabled }}, zoom: zoomOptions }},
          scales: {{
            x: {{ min: defaultMin, max: defaultMax, display: false }},
            y: {{ position: "right", min: 0, max: 100, ticks: {{ color: "#64748b", font: {{ size: 10 }}, stepSize: 35 }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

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
          animation: false,
          interaction: interactionConfig,
          plugins: {{ legend: {{ display: false }}, tooltip: {{ enabled: !isZoomModeEnabled }}, zoom: zoomOptions }},
          scales: {{
            x: {{ min: defaultMin, max: defaultMax, ticks: {{ color: "#64748b", maxTicksLimit: 8, font: {{ size: 10 }} }}, grid: {{ color: "#1e293b" }} }},
            y: {{ position: "right", min: 0, ticks: {{ color: "#64748b", font: {{ size: 10 }}, maxTicksLimit: 3 }}, grid: {{ color: "#1e293b" }} }}
          }}
        }}
      }});

      syncChartsAndAutoScaleY(charts.price);
    }}

    function selectTicker(idx) {{
      currentIdx = idx;
      const {{ item, bt }} = results[idx];
      currentItem = item;

      document.querySelectorAll(".ticker-card-btn").forEach((btn, i) => {{
        if (i === idx) btn.classList.add("active");
        else btn.classList.remove("active");
      }});

      const pctSign = item.pct >= 0 ? "+" : "";
      document.getElementById("cardPrice").textContent = `${{fmtMoney(item.last, item.currency)}} (${{pctSign}}${{item.pct}}%)`;
      document.getElementById("cardSource").textContent = item.sourceLabel || item.id;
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
      document.getElementById("chartTitle").textContent = `${{item.name}} (${{item.id}}) 일봉 캔들차트 & 매수·매도 타점`;
      document.getElementById("cardComment").textContent = `💡 ${{item.comment}}`;

      const lastIdx = item.dates.length - 1;
      document.getElementById("latestVol").textContent = `현재 ${{item.volRatio[lastIdx]}}x`;
      document.getElementById("latestRsi").textContent = `현재 ${{item.rsi[lastIdx]}}`;
      document.getElementById("latestAdx").textContent = `현재 ${{item.adx[lastIdx]}}`;

      renderAllCharts(idx, null);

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

      renderNews(item);
      renderAssetSpecificEvents(item);
    }}

    function renderTabsAndSummaryTable() {{
      const tabsEl = document.getElementById("tickerTabs");
      const tableEl = document.getElementById("summaryTable");
      tabsEl.innerHTML = "";
      tableEl.innerHTML = "";

      results.forEach(({{ item, bt }}, idx) => {{
        const pctSign = item.pct >= 0 ? "+" : "";
        const pctColor = item.pct >= 0 ? "text-emerald-400" : "text-rose-400";
        const badgeCls = getBadgeStyle(item.signalType);

        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ticker-card-btn";
        btn.onclick = () => selectTicker(idx);
        btn.innerHTML = `
          <div class="flex items-center justify-between gap-1 w-full">
            <span class="font-bold text-sm text-white truncate">${{item.name}}</span>
            <span class="text-xs font-bold ${{pctColor}} shrink-0">${{pctSign}}${{item.pct}}%</span>
          </div>
          <div class="text-xs font-medium text-slate-300 mt-1">${{fmtMoney(item.last, item.currency)}}</div>
          <div class="mt-2 pt-1.5 border-t border-slate-800/80 w-full">
            <span class="inline-block text-[11px] px-2 py-0.5 rounded border ${{badgeCls}} font-semibold truncate max-w-full">${{item.action}}</span>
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
    }}

    renderTabsAndSummaryTable();
    renderCommonMarketEvents();
    renderMacroTabs();
    if ((RAW_DATA.macro || []).length > 0) selectMacroIndicator(0, null);
    if (results.length > 0) selectTicker(0);

    const CUSTOM_TICKER_STORAGE_KEY = "custom_watchlist_items_v1";

    function updateGithubIssueSyncLink() {{
      const linkEl = document.getElementById("githubSyncIssueLink");
      if (!linkEl) return;
      const saved = JSON.parse(localStorage.getItem(CUSTOM_TICKER_STORAGE_KEY) || "[]");
      const baseIds = new Set((RAW_DATA.items || []).map(x => x.id.toUpperCase()));
      const extraOnly = saved.filter(x => !baseIds.has(String(x.id).toUpperCase()));
      if (!extraOnly.length) {{
        linkEl.href = "#";
        linkEl.classList.add("opacity-50", "pointer-events-none");
        return;
      }}
      linkEl.classList.remove("opacity-50", "pointer-events-none");
      const specLine = extraOnly
        .map(x => `${{x.id}}:${{x.name}}:${{x.group}}:false`)
        .join(", ");
      const repoPath = location.hostname.endsWith(".github.io")
        ? `${{location.hostname.split(".")[0]}}/${{location.pathname.split("/").filter(Boolean)[0] || ""}}`
        : "";
      if (repoPath && !repoPath.endsWith("/")) {{
        const title = encodeURIComponent(`[ADD-TICKER] ${{extraOnly.map(x => x.id).join(", ")}}`);
        const body = encodeURIComponent(`${{specLine}}\n\n위 티커를 관심종목에 영구 반영합니다.`);
        linkEl.href = `https://github.com/${{repoPath}}/issues/new?title=${{title}}&body=${{body}}`;
      }}
    }}

    async function fetchYahooHistory3YJs(ticker) {{
      const target = `https://query1.finance.yahoo.com/v8/finance/chart/${{encodeURIComponent(ticker)}}?range=3y&interval=1d&includeAdjustedClose=false`;
      const proxies = [
        `https://api.allorigins.win/raw?url=${{encodeURIComponent(target)}}`,
        `https://corsproxy.io/?${{encodeURIComponent(target)}}`
      ];
      for (const url of proxies) {{
        try {{
          const res = await fetch(url, {{ cache: "no-store" }});
          if (!res.ok) continue;
          const data = await res.json();
          const r = data.chart.result[0];
          const ts = r.timestamp || [];
          const q = r.indicators.quote[0] || {{}};
          const isKrw = ticker.toUpperCase().endsWith(".KS") || ticker.toUpperCase().endsWith(".KQ");

          const dates = [], opens = [], highs = [], lows = [], closes = [], vols = [];
          for (let i = 0; i < ts.length; i++) {{
            if (q.close[i] == null) continue;
            const d = new Date(ts[i] * 1000).toISOString().slice(0, 10);
            dates.push(d);
            opens.push(Number((q.open[i] ?? q.close[i]).toFixed(2)));
            highs.push(Number((q.high[i] ?? q.close[i]).toFixed(2)));
            lows.push(Number((q.low[i] ?? q.close[i]).toFixed(2)));
            closes.push(Number(q.close[i].toFixed(2)));
            vols.push(Number(q.volume[i] ?? 0));
          }}
          if (!closes.length) continue;

          const ma20 = closes.map((_, i) => {{
            const s = closes.slice(Math.max(0, i - 19), i + 1);
            return Number((s.reduce((a, b) => a + b, 0) / s.length).toFixed(2));
          }});
          const ma120 = closes.map((_, i) => {{
            const s = closes.slice(Math.max(0, i - 119), i + 1);
            return Number((s.reduce((a, b) => a + b, 0) / s.length).toFixed(2));
          }});
          const rsi = calcRsiArray(closes, 14);
          const volAvg20 = vols.map((_, i) => {{
            const s = vols.slice(Math.max(0, i - 19), i + 1);
            return s.reduce((a, b) => a + b, 0) / s.length || 1;
          }});
          const volRatio = vols.map((v, i) => Number((v / (volAvg20[i] || 1)).toFixed(2)));
          const adx = new Array(closes.length).fill(24.0);
          const atr = closes.map((c, i) => i === 0 ? 0 : Number(Math.abs(c - closes[i - 1]).toFixed(2)));

          const last = closes[closes.length - 1];
          const prev = closes.length >= 2 ? closes[closes.length - 2] : last;
          const pct = prev > 0 ? Number((((last - prev) / prev) * 100).toFixed(2)) : 0;

          return {{
            id: ticker.toUpperCase(),
            name: "",
            sourceLabel: `Yahoo Finance (${{ticker.toUpperCase()}}, 브라우저 추가)`,
            currency: isKrw ? "KRW" : "USD",
            group: "growth",
            last,
            pct,
            action: "⏸️ 관망 (진입 대기)",
            signalType: "wait",
            comment: "사용자 추가 종목",
            news: [],
            events: [],
            dates, opens, highs, lows, closes, ma120, ma20, rsi, volRatio, adx, atr
          }};
        }} catch (e) {{}}
      }}
      return null;
    }}

    async function addCustomTicker() {{
      const rawTicker = document.getElementById("customTickerInput").value.trim().toUpperCase();
      const customName = document.getElementById("customNameInput").value.trim();
      const group = document.getElementById("customGroupSelect").value;
      const statusEl = document.getElementById("customTickerStatus");

      if (!rawTicker) {{
        statusEl.textContent = "티커를 먼저 입력해 주세요.";
        return;
      }}
      if (results.some(r => r.item.id.toUpperCase() === rawTicker)) {{
        statusEl.textContent = `${{rawTicker}}는 이미 목록에 있습니다.`;
        return;
      }}

      statusEl.textContent = `${{rawTicker}} 데이터 조회 중...`;
      const item = await fetchYahooHistory3YJs(rawTicker);
      if (!item) {{
        statusEl.textContent = `${{rawTicker}} 조회 실패 (티커명을 확인해 주세요).`;
        return;
      }}

      item.name = customName || rawTicker;
      item.group = group;
      evaluateLatestSignal(item);

      results.push({{ item, bt: runBacktest3Y(item) }});

      const saved = JSON.parse(localStorage.getItem(CUSTOM_TICKER_STORAGE_KEY) || "[]");
      saved.push(item);
      localStorage.setItem(CUSTOM_TICKER_STORAGE_KEY, JSON.stringify(saved));

      document.getElementById("customTickerInput").value = "";
      document.getElementById("customNameInput").value = "";
      statusEl.textContent = `${{item.name}}(${{item.id}}) 추가 완료! GitHub 반영 버튼으로 영구 저장 가능`;

      updateGithubIssueSyncLink();
      renderTabsAndSummaryTable();
      selectTicker(results.length - 1);
    }}

    function clearCustomTickers() {{
      localStorage.removeItem(CUSTOM_TICKER_STORAGE_KEY);
      results = RAW_DATA.items.map(item => ({{ item, bt: runBacktest3Y(item) }}));
      updateGithubIssueSyncLink();
      renderTabsAndSummaryTable();
      if (results.length > 0) selectTicker(0);
      document.getElementById("customTickerStatus").textContent = "브라우저 추가 종목이 초기화되었습니다.";
    }}

    (function restoreCustomTickers() {{
      try {{
        const saved = JSON.parse(localStorage.getItem(CUSTOM_TICKER_STORAGE_KEY) || "[]");
        if (Array.isArray(saved) && saved.length > 0) {{
          saved.forEach(item => {{
            if (!results.some(r => r.item.id === item.id)) {{
              results.push({{ item, bt: runBacktest3Y(item) }});
            }}
          }});
          renderTabsAndSummaryTable();
          if (results.length > 0) selectTicker(0);
        }}
      }} catch (e) {{}}
      updateGithubIssueSyncLink();
    }})();
  </script>
</body>
</html>
"""
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[info] docs/index.html 생성 완료 ({len(web_items)}개 종목, 거시지표 {len(macro_items)}종 반영)")


def build_messages_and_web(market: str = "all") -> tuple[list[str], list[dict]]:
    web_items = []
    kr_msgs, us_msgs, btc_msgs = [], [], []

    all_holdings = list(HOLDINGS) + [
        h for h in load_saved_custom_holdings()
        if h[1] not in {t for _, t, _, _, _ in HOLDINGS}
    ]
    for name, ticker, currency, group, is_etf in all_holdings:
        msg, w_item = process_asset(name, ticker, currency, group, is_btc=False, is_etf=is_etf)
        if w_item:
            web_items.append(w_item)
        if currency == "KRW":
            kr_msgs.append(msg)
        else:
            us_msgs.append(msg)

    btc_msg, btc_w_item = process_asset("BTC", "KRW-BTC", "KRW", "lev", is_btc=True, is_etf=False)
    if btc_w_item:
        web_items.append(btc_w_item)
    btc_msgs.append(btc_msg)

    macro_items = fetch_macro_indicators_3y()
    build_web_dashboard(web_items, macro_items)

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
    messages.append(f"📊 3년 캔들차트·한글뉴스·거시지표 웹앱 보기\n{dashboard_url}")
    return messages, web_items


def is_scheduled_briefing_window() -> bool:
    """수동 실행이거나 한국시간(KST) 오전 08:30 / 오후 22:00 정기 브리핑 시각일 때 True"""
    explicit = (os.environ.get("INPUT_SEND_KAKAO") or "").strip().lower()
    if explicit == "false":
        return False
    if explicit == "true" or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True

    kst_now = datetime.now(timezone(timedelta(hours=9)))
    hhmm = (kst_now.hour, kst_now.minute)
    return hhmm in [(8, 30), (22, 0)] or (kst_now.minute <= 10 and kst_now.hour in (8, 9, 22))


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
        "button_title": "📊 3년 캔들차트·뉴스·거시지표 열기",
    }
    r = HTTP.post(
        "https://kapi.kakao.com/v2/api/talk/memo/default/send",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=25,
    )
    r.raise_for_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="3년 주식/BTC 캔들차트·보조지표·뉴스·거시지표 카카오톡 알림 및 웹앱 생성")

    parser.add_argument(
        "--add-tickers",
        type=str,
        default="",
        help="추가할 티커 목록 (예: COIN:코인베이스:growth:false,000270.KS:기아:value:false)",
    )

    parser.add_argument(
        "--market",
        choices=["all", "kr", "us", "btc"],
        default="all",
        help="조회할 시장 선택 (kr: 한국장, us: 미국장, btc: 비트코인, all: 전체)",
    )
    args = parser.parse_args()

    if args.add_tickers:
        added_cnt = append_tickers_to_holdings(args.add_tickers)
        print(f"[info] 커스텀 티커 {added_cnt}개 저장 완료")

    briefing_msgs, web_items = build_messages_and_web(market=args.market)
    dashboard_url = get_dashboard_url()
    urgent_msgs = detect_urgent_alerts(web_items, dashboard_url)

    msgs_to_send = []
    if is_scheduled_briefing_window():
        msgs_to_send.extend(briefing_msgs)
    elif urgent_msgs:
        msgs_to_send.extend(urgent_msgs)

    if not msgs_to_send:
        print("[info] 웹앱 갱신 완료 (정기 브리핑 시간 아니고 긴급 변동성 이벤트 없음)")
        sys.exit(0)

    try:
        token = refresh_access_token()
        for msg in msgs_to_send:
            send_kakao(token, msg, dashboard_url)
        print(f"[{args.market.upper()}] 카카오톡 전송 완료 (총 {len(msgs_to_send)}건, 긴급알림 {len(urgent_msgs)}건)")
    except Exception as e:
        print(f"[warn] 카카오톡 전송 중 네트워크 오류 발생 (웹앱은 정상 생성됨): {e}", file=sys.stderr)
