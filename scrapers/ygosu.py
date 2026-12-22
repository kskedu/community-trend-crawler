import re
import logging
from datetime import datetime
from typing import List
from bs4 import BeautifulSoup
from scrapers.base import BaseScraper
from scrapers.posted_at import first_posted_at, el_text
from models import Post
from config import MAX_POSTS_PER_SITE

logger = logging.getLogger(__name__)
BASE_URL = "https://ygosu.com"


_POST_HREF = re.compile(r"^(?:https?://(?:www\.)?ygosu\.com)?/board/[a-z0-9_]+/\d+/")


def _int(text) -> int:
    digits = re.sub(r"[^0-9]", "", text or "")
    return int(digits) if digits else 0


class YgosuScraper(BaseScraper):
    site_id = "ygosu"

    def scrape(self) -> List[Post]:
        posts = []
        try:
            html = self.fetch(f"{BASE_URL}/board/best_article/?type=daily&type2=group0")
            soup = BeautifulSoup(html, "html.parser")
            now = self._posted_now()

            seen_urls = set()

            for row in soup.select("tr"):
                td = row.select_one("td.tit")
                if not td:
                    continue

                # 2026-12 확인: 베스트 목록의 게시글 링크가 /board/{게시판}/{번호}/ 로 바뀌어 예전 selector
                #   (/board/best_article/)는 광고 행(/board/best_article/ad/…)만 잡았다(12-15 무렵부터 1~2건).
                #   공지·AD 행은 번호 칸으로 거르고, 글 번호가 있는 게시판 링크만 쓴다.
                num = el_text(row.select_one("td.num"))
                if num in ("공지", "AD"):
                    continue
                a = next((x for x in td.select("a[href]") if _POST_HREF.match(x.get("href", ""))), None)
                if not a:
                    continue

                href = a.get("href", "")
                url = re.sub(r'\?.*', '', href if href.startswith("http") else BASE_URL + href)   # 목록 맥락 쿼리 제거
                url_key = url
                if url_key in seen_urls:
                    continue
                seen_urls.add(url_key)

                # 댓글수: 제목 정리(decompose)로 reply_cnt 가 지워지기 전에 읽는다
                cmt_el = row.select_one("span.reply_cnt")
                comments = 0
                if cmt_el:
                    m = re.search(r'\d+', cmt_el.get_text())
                    if m:
                        comments = int(m.group())

                # 제목: 카테고리 span, img, reply_cnt span 제거
                for el in a.select("span.category, img, span.reply_cnt"):
                    el.decompose()
                title = a.get_text(strip=True)

                if not title or len(title) < 3:
                    continue

                posted_at = first_posted_at([el_text(row.select_one("td.day"))], now)
                views = _int(el_text(row.select_one("td.view")))
                upvotes = _int(el_text(row.select_one("td.vote")))

                posts.append(Post(
                    title=title,
                    source_url=url,
                    source_site=self.site_id,
                    image_url=None,
                    upvotes=upvotes,
                    comments=comments,
                    views=views,
                    created_at=datetime.now(),
                    posted_at=posted_at,
                ))

                if len(posts) >= MAX_POSTS_PER_SITE:
                    break

        except Exception as e:
            logger.error(f"[ygosu] 스크래핑 실패: {e}")

        return posts
