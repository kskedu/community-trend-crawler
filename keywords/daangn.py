import json
import logging
import re
from typing import List, Dict
from urllib.parse import quote
from bs4 import BeautifulSoup
from keywords.base import BaseKeywordScraper

logger = logging.getLogger(__name__)

# 중고거래 검색 화면. 2026-09 무렵 /kr/buy-sell/ 이 이 주소로 301 이동하면서 예전 헤더 앵커
# (data-gtm="gnb_popular_keyword")가 사라졌다. 이 화면의 「인기 검색어」 섹션이 같은 데이터다.
# 지역은 지정하지 않는다(예전과 같다 — 당근이 정한 기본 지역의 인기 검색어).
URL = "https://www.daangn.com/kr/search/buy-sell/"
SEARCH_URL = "https://www.daangn.com/kr/search/buy-sell/?q="
HEADING = "인기 검색어"
MAX_KEYWORDS = 10

# 비활성(2026-12-31 Owner 결정): StartHub 검색엔진에서 당근을 뺐다(화면이 이 source 를 읽지 않는다).
# 마지막 정상 저장은 2026-12-21 11:47(KST)이고, 그 뒤로는 제목·인기 검색어가 없는 2KB 응답만 온다. 접근 제한 우회는 하지 않는다.
# 구현은 보존한다 — 재활성화는 공식 연동 경로가 생기고 StartHub 가 다시 넣기로 할 때만.

# 같은 화면의 SSR 데이터: "strategyKeywords":{"keywords":[{"keyword":"…"},…],"type":"popular"…}
_SSR_POPULAR = re.compile(
    r'"strategyKeywords":\{"keywords":(\[[^\]]*\]),"type":"popular"'
)


def _from_heading(soup) -> List[str]:
    """「인기 검색어」 제목 바로 뒤 링크 묶음에서 키워드를 화면 순서대로 읽는다."""
    for h in soup.find_all(["h1", "h2", "h3", "h4"]):
        if h.get_text(strip=True) != HEADING:
            continue
        box = h.parent.find_next_sibling() if h.parent else None
        if box is None:
            continue
        words = []
        for a in box.find_all("a", href=True):
            if not a["href"].startswith("/kr/search/buy-sell/?q="):
                continue
            words.append(a.get_text(strip=True))
        if words:
            return words
    return []


def _from_ssr(html: str) -> List[str]:
    m = _SSR_POPULAR.search(html)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return []
    return [d.get("keyword", "") for d in data if isinstance(d, dict) and isinstance(d.get("keyword"), str)]


def _diag(html: str) -> str:
    """실패 원인 구분용 표식만(본문·키워드 원문 없음) — 2026-12-21 12시경부터 GitHub 실행에서만 실패, 국내 회선은 정상."""
    m = re.search(r'"strategyKeywords":\{"keywords":\[[^\]]*\],"type":"([a-z_]{1,20})"', html or "")
    text = html or ""
    has_heading = "인기 검색어" in text
    has_ssr = '"strategyKeywords":{' in text   # f-string 안 백슬래시는 Python 3.11 에서 SyntaxError(운영 runner 3.11)
    kind = m.group(1) if m else None
    # 짧은 응답(12-22 len≈2000)이 어떤 화면인지 — 페이지 제목만(앞 60자 · 공백 정리). 차단·안내 화면 구분용.
    t = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    title = " ".join(t.group(1).split())[:60] if t else None
    return f"(len={len(text)} heading={has_heading} ssr={has_ssr} type={kind} title={title!r})"


def parse_popular_keywords(html: str) -> List[Dict[str, str]]:
    """인기 검색어 최대 10개. 화면 섹션이 우선, 없으면 같은 화면의 SSR 데이터.

    둘 다 없으면 예외 — 빈 목록을 정상 결과로 돌려 마지막 정상값을 덮지 않게 한다.
    """
    words = _from_heading(BeautifulSoup(html, "html.parser")) or _from_ssr(html)
    keywords = []
    seen = set()
    for kw in words:
        kw = kw.strip()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        keywords.append({"keyword": kw, "url": SEARCH_URL + quote(kw)})
        if len(keywords) >= MAX_KEYWORDS:
            break
    if not keywords:
        raise RuntimeError("당근 인기검색어 파싱 실패 — HTML 구조 변경 가능성 " + _diag(html))
    return keywords


class DaangnKeywordScraper(BaseKeywordScraper):
    source = "daangn"
    active = False  # StartHub 에서 제외 — run() 루프에서 skipped(장애 알림 대상 아님)

    def scrape(self) -> List[Dict[str, str]]:
        html = self.fetch(URL, referer="https://www.daangn.com/")
        return parse_popular_keywords(html)
