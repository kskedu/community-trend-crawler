import re
import logging
from datetime import datetime
from typing import List
from bs4 import BeautifulSoup
from scrapers.base import BaseScraper, post_image
from scrapers.posted_at import first_posted_at, el_text
from models import Post
from config import MAX_POSTS_PER_SITE

logger = logging.getLogger(__name__)
BASE_URL = "https://web.humoruniv.com"


class HumorunivScraper(BaseScraper):
    site_id = "humoruniv"

    def scrape(self) -> List[Post]:
        posts = []
        try:
            content = self.fetch_bytes(f"{BASE_URL}/board/humor/board_best.html")
            soup = BeautifulSoup(content, "html.parser")
            now = self._posted_now()

            for a in soup.select('a[href*="read.html"]')[:MAX_POSTS_PER_SITE]:
                # 댓글수/추천수 브래킷 제거
                raw = a.get_text(strip=True)
                title = re.sub(r'\[\d+\]', '', raw).strip()
                title = re.sub(r'답글추천\s*\+\d+', '', title).strip()
                if not title or len(title) < 4:
                    continue

                href = a.get("href", "")
                url = href if href.startswith("http") else f"{BASE_URL}/board/humor/{href}"

                # 썸네일 이미지
                row = a.find_parent("tr") or a.find_parent("li")
                img_el = row.select_one("img.thumb") if row else None
                image_url = None
                if img_el:
                    src = img_el.get("src", "")
                    image_url = post_image(("https:" + src) if src.startswith("//") else src)

                d_el = row.select_one(".w_date") if row else None
                t_el = row.select_one(".w_time") if row else None
                posted_at = first_posted_at([f"{el_text(d_el) or ''} {el_text(t_el) or ''}".strip()], now)

                # 추천수 파싱
                upvotes_match = re.search(r'추천\s*\+(\d+)', a.get_text())
                upvotes = int(upvotes_match.group(1)) if upvotes_match else 0

                comments_match = re.search(r'\[(\d+)\]', raw)
                comments = int(comments_match.group(1)) if comments_match else 0

                posts.append(Post(
                    title=title,
                    source_url=url,
                    source_site=self.site_id,
                    image_url=image_url,
                    upvotes=upvotes,
                    comments=comments,
                    views=0,
                    created_at=datetime.now(),
                    posted_at=posted_at,
                ))

        except Exception as e:
            logger.error(f"[humoruniv] 스크래핑 실패: {e}")

        return posts
