"""이토랜드 썸네일 미저장 회귀 테스트(2026-12-07 · Play 가족 정책).

이토랜드 인기글 썸네일 표본에서 속옷 화보·노출 강조 이미지가 나왔다. 제목 차단 규칙
(trend_block_keywords)은 이미지를 거르지 못하므로 이토랜드는 썸네일을 저장하지 않는다.
이 테스트는 다음 계약을 고정한다.

- 리스트 안에 썸네일 img 가 있어도 image_url 은 None 이다.
- 썸네일이 없는 글에 og:image 를 추가로 요청하지 않는다(fetch_og_image 호출 0).
- 글 자체(제목·URL·댓글·조회·추천)는 그대로 수집한다 — 이토랜드 전체 차단이 아니다.

실제 이토랜드·Supabase 는 호출하지 않는다(fetch 를 고정 HTML 로 바꾼다).
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrapers.etoland import EtolandScraper

_HTML = """
<html><body>
<a href="/hit/etohumor07/view/post-one-1001">
  <img src="https://btcdn.etoland.co.kr/static/media/etohumor07/2026/1207/a.webp" loading="lazy">
  <span class="truncate">첫 번째 인기글 제목</span>
  <span class="comment-s">(12)</span>
  <div class="caption-m">조회 1,234 추천 56</div>
</a>
<a href="/hit/star02/view/post-two-1002">
  <img data-src="https://btcdn.etoland.co.kr/static/media/star02/2026/1207/b.jpg">
  <span class="truncate">두 번째 인기글 제목</span>
  <div class="caption-m">조회 99 추천 3</div>
</a>
<a href="/hit/etohumor07/view/post-three-1003">
  <span class="truncate">썸네일 없는 세 번째 글</span>
  <div class="caption-m">조회 10 추천 1</div>
</a>
</body></html>
"""


class TestEtolandThumbnailOff(unittest.TestCase):
    def _scrape(self):
        scraper = EtolandScraper()
        with patch.object(EtolandScraper, "fetch", return_value=_HTML) as fetch, \
                patch.object(EtolandScraper, "fetch_og_image",
                             return_value="https://btcdn.etoland.co.kr/og.jpg") as og:
            posts = scraper.scrape()
        return posts, fetch, og

    def test_no_thumbnail_even_when_list_has_img(self):
        posts, _, _ = self._scrape()
        self.assertEqual(len(posts), 3)
        self.assertEqual([p.image_url for p in posts], [None, None, None])

    def test_no_og_image_request(self):
        _, fetch, og = self._scrape()
        og.assert_not_called()
        # 목록 페이지 1회 외 추가 요청 없음
        self.assertEqual(fetch.call_count, 1)

    def test_posts_still_collected(self):
        posts, _, _ = self._scrape()
        first = posts[0]
        self.assertEqual(first.title, "첫 번째 인기글 제목")
        self.assertEqual(first.source_url, "https://etoland.co.kr/hit/etohumor07/view/post-one-1001")
        self.assertEqual(first.source_site, "etoland")
        self.assertEqual((first.comments, first.views, first.upvotes), (12, 1234, 56))
        self.assertEqual([p.title for p in posts[1:]], ["두 번째 인기글 제목", "썸네일 없는 세 번째 글"])


if __name__ == "__main__":
    unittest.main()
