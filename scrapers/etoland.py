import re
import logging
from datetime import datetime
from typing import List
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from scrapers.base import BaseScraper
from scrapers.posted_at import first_posted_at, el_text
from models import Post
from config import MAX_POSTS_PER_SITE

logger = logging.getLogger(__name__)
BASE_URL = "https://etoland.co.kr"
HIT_URL = f"{BASE_URL}/hit/list"


class EtolandScraper(BaseScraper):
    site_id = "etoland"

    def scrape(self) -> List[Post]:
        posts = []
        try:
            html = self.fetch(HIT_URL)
            soup = BeautifulSoup(html, "html.parser")
            now = self._posted_now()

            # 새 etoland 구조: /hit/{board}/view/{slug}-{id}
            candidates = soup.select('a[href*="/hit/"][href*="/view/"]')
            logger.info(f"[etoland] /hit/list 응답 길이={len(html)}B, 후보 링크 {len(candidates)}개")

            seen_urls = set()

            for a in candidates[:MAX_POSTS_PER_SITE * 2]:
                href = a.get("href", "")
                url = urljoin(BASE_URL, href)
                if url in seen_urls:
                    continue
                seen_urls.add(url)

                # 제목: 링크 내부의 truncate span (첫 번째)
                title_el = a.select_one("span.truncate")
                title = title_el.get_text(strip=True) if title_el else a.get_text(strip=True)
                if not title or len(title) < 3:
                    continue

                # 댓글 수: span.comment-s 내부 "(N)"
                comments = 0
                cmt_el = a.select_one("span.comment-s")
                if cmt_el:
                    m = re.search(r"\((\d+)\)", cmt_el.get_text(" ", strip=True))
                    if m:
                        comments = int(m.group(1))

                # 조회 / 추천: 캡션 행 텍스트에서 추출
                caption_text = ""
                caption = a.select_one("div.caption-m")
                if caption:
                    caption_text = caption.get_text(" ", strip=True)
                views = 0
                upvotes = 0
                m_view = re.search(r"조회\s*([\d,]+)", caption_text)
                if m_view:
                    views = int(m_view.group(1).replace(",", ""))
                m_up = re.search(r"추천\s*([\d,]+)", caption_text)
                if m_up:
                    upvotes = int(m_up.group(1).replace(",", ""))

                # 썸네일은 저장하지 않는다(2026-12-07 · Play 가족 정책 · 13~15세 포함 타겟층).
                #   이토랜드 인기글 썸네일 표본에서 속옷 화보·노출 강조 이미지가 나왔고, 제목 차단 규칙은
                #   이미지를 거르지 못한다. 글·제목은 그대로 수집하고(제목은 trend_block_keywords 로 거른다)
                #   앱은 사이트 기본 그림을 보여 준다. 리스트 img·og:image 추가 요청 모두 하지 않는다.
                # 캡션 행의 직계 span 중 시각 표기('N시간전'·날짜)로 읽히는 첫 값
                posted_at = None
                if caption:
                    posted_at = first_posted_at(
                        [el_text(sp) for sp in caption.find_all("span", recursive=False)], now)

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
            logger.error(f"[etoland] 스크래핑 실패: {e}")

        return posts
