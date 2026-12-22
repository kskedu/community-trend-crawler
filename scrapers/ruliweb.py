import logging
import re
from datetime import datetime
from typing import List
from bs4 import BeautifulSoup
from scrapers.base import BaseScraper
from scrapers.posted_at import first_posted_at, el_text
from models import Post
from config import MAX_POSTS_PER_SITE

logger = logging.getLogger(__name__)
BASE_URL = "https://bbs.ruliweb.com"


class RuliwebScraper(BaseScraper):
    site_id = "ruliweb"

    def scrape(self) -> List[Post]:
        posts = []
        try:
            # 2026-12 확인: 예전 주소 /best/board/300143 은 이제 일반 「유게 잡담」 목록으로 열려 베스트 행이
            #   끼워 넣은 3건(tr.best)뿐이었다(약 한 달 이상 0~3건). 유머 베스트는 /best/humor_only 이고
            #   행은 상단 순위 tr.best_top_row + 목록 tr.mode_list. 두 줄에 같은 글이 있으면 한 번만 쓴다.
            html = self.fetch(f"{BASE_URL}/best/humor_only")
            soup = BeautifulSoup(html, "html.parser")
            now = self._posted_now()

            seen = set()
            rows = soup.select("tr.table_body.best_top_row, tr.table_body.mode_list")
            if not rows:
                logger.warning("[ruliweb] 베스트 행 0 — HTML 구조 변경 가능성")
            for item in rows:
                if len(posts) >= MAX_POSTS_PER_SITE:
                    break
                link = item.select_one("a.subject_link")
                title_el = link.select_one(".text_over") if link else None
                if not title_el:
                    continue

                title = title_el.get_text(strip=True)
                href = (link.get("href", "") or "").split("?")[0].split("#")[0]
                if not title or not href:
                    continue
                url = href if href.startswith("http") else BASE_URL + href
                if url in seen:
                    continue
                seen.add(url)

                img_el = item.select_one("img")
                image_url = img_el.get("src") if img_el else None

                upvotes = self._int(item.select_one(".recomd"))
                comments = self._int(item.select_one(".num_reply"))
                views = self._int(item.select_one(".hit"))

                posted_at = first_posted_at([el_text(item.select_one("td.time"))], now)

                posts.append(Post(
                    title=title,
                    source_url=url,
                    source_site=self.site_id,
                    image_url=image_url,
                    upvotes=upvotes,
                    comments=comments,
                    views=views,
                    created_at=datetime.now(),
                    posted_at=posted_at,
                ))

        except Exception as e:
            logger.error(f"[ruliweb] 스크래핑 실패: {e}")

        return posts

    def _int(self, el) -> int:
        if not el:
            return 0
        try:
            return int(re.sub(r"[^0-9]", "", el.get_text(strip=True)) or 0)
        except ValueError:
            return 0
