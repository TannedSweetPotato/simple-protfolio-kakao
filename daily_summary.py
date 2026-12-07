"""보유 주식 + 비트코인 3년 백테스트, 캔들스틱 차트, 영문뉴스 한글번역+3줄요약, 종목별/공통 일정, 3년 거시지표 인터랙티브 웹앱 생성."""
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
    """Yahoo Finance(JPYKRW=X)에서 100엔당 원화 환율 최근 3년 월별 추이 수집"""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/JPYKRW=X"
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
            out.append({"date": d_str, "value": round(float(c) * 100.0, 2)})
    return out[-36:]


def fetch_macro_indicators_3y() -> list[dict]:
    """주가에 영향도가 큰 핵심 거시경제 지표 및 엔화 환율 최근 3년 Trend 수집"""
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
            "id": "JPYKRW",
            "shortName": "엔화 환율 (100엔)",
            "name": "일본 엔화 환율 (JPY/KRW · 100엔당 원화)",
            "unit": "원",
            "yoy": False,
            "color": "#ec4899",
            "desc": "일본 여행·소비 및 글로벌 캐리 트레이드(엔화 조달·청산) 유동성 흐름을 가늠하는 환율 지표 (100엔 기준)",
        },
    ]

    results = []
    for sp in specs:
        try:
            if sp["id"] == "DGS10":
                pts = fetch_treasury_10y_3y()
            elif sp["id"] == "JPYKRW":
                pts = fetch_jpy_krw_3y()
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
