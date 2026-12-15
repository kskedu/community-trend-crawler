import re
import logging
from typing import List, Dict
from urllib.parse import quote
from keywords.base import BaseKeywordScraper

logger = logging.getLogger(__name__)
URL = "https://search.danawa.com/dsearch.php?query=best"

# 비활성(2026-12-14): 2026-10 말 화면에서 hot_keyword 섹션이 사라졌고(10-15 저장 성공 → 11-01
# 「섹션 없음」), 이후 search.danawa.com·www.danawa.com·robots.txt 까지 Akamai 「Access Denied」
# 403 으로 막힌다(GitHub runner·일반 회선 모두). 접근 제한·WAF 우회는 하지 않는다.
# 재활성화 조건: 다나와가 허용하는 공개 경로에서 실제 인기검색어를 raw HTML 로 받을 수 있을 때.
# 2026-12-15 재조사(Owner 승인 · 경로별 1회): 원본은 검색 결과 화면 「인기·급상승 키워드」를 계속 제공한다(종료 아님).
#   search/www robots.txt·dsearch.php·m.danawa.com 모두 Akamai 403 · 공식 API·공개 데이터 경로 없음 → 비활성 유지.
# StartHub 화면은 이 source 를 「현재 인기검색어를 불러올 수 없어요」로 표시한다(과거 키워드 미표시).


class DanawaKeywordScraper(BaseKeywordScraper):
    source = "danawa"
    active = False  # 접근 차단 — run() 루프에서 skipped(장애 알림 대상 아님)

    def scrape(self) -> List[Dict[str, str]]:
        html = self.fetch(URL, referer="https://www.danawa.com/")

        parts = html.split("hot_keyword", 1)
        if len(parts) < 2:
            raise RuntimeError("hot_keyword 섹션 없음")
        section = parts[1].split("</dl>", 1)[0]

        keywords = []
        for m in re.finditer(
            r'<a href="/dsearch\.php\?query=[^"]*" target="_self" title="([^"]+)">',
            section,
        ):
            kw = m.group(1)
            keywords.append({
                "keyword": kw,
                "url": f"https://search.danawa.com/dsearch.php?query={quote(kw)}",
            })
            if len(keywords) >= 10:
                break
        return keywords
