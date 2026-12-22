import logging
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
            html = self.fetch(f"{BASE_URL}/best/board/300143")
            soup = BeautifulSoup(html, "html.parser")
            now = self._posted_now()

            for item in soup.select("tr.table_body.best")[:MAX_POSTS_PER_SITE]:
                title_el = item.select_one("a.deco")
                if not title_el:
                    continue

                title = title_el.get_text(strip=True)
                href = title_el.get("href", "")
                url = href if href.startswith("http") else BASE_URL + href

                img_el = item.select_one("img")
                image_url = img_el.get("src") if img_el else None

                upvotes = self._int(item.select_one(".recomd"))
                comments = self._int(item.select_one(".num_reply .num"))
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
            return int(el.get_text(strip=True).replace(",", ""))
        except ValueError:
            return 0
