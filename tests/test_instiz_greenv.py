"""인스티즈 인기글 파싱 — 2026-12 개편(tr#detour → tr#greenv) 회귀 시험.

fixture 는 2026-12-14 실제 /pt 페이지에서 인기글 12행과 일반글 3행만 남긴 축약본이다.
"""
import logging
from pathlib import Path
from unittest.mock import patch

from scrapers.instiz import InstizScraper

FIXTURE = Path(__file__).parent / "fixtures" / "instiz_pt_20261214.html"


def _scrape(html):
    s = InstizScraper()
    with patch.object(InstizScraper, "fetch", return_value=html):
        return s.scrape()


def test_greenv_rows_parsed_from_real_page():
    posts = _scrape(FIXTURE.read_text(encoding="utf-8"))
    assert len(posts) == 12  # 인기글만 — 일반글(tr#list...) 3행은 제외
    first = posts[0]
    assert first.title == "5년 사귀고 동거했는데 사라졌어"
    assert first.comments == 142  # 제목 span 안의 cmt3 를 지우기 전에 읽는다
    assert first.source_url == "https://www.instiz.net/pt/7935898?green=1"
    assert all(p.source_site == "instiz" for p in posts)
    assert all("/pt/" in p.source_url for p in posts)
    assert sum(1 for p in posts if p.comments > 0) >= 10  # 댓글 수가 0으로 사라지지 않는다


def test_regular_list_rows_not_collected():
    posts = _scrape(FIXTURE.read_text(encoding="utf-8"))
    titles = {p.title for p in posts}
    assert "저만 몰랐던 사실을 퇴사 당일에 알게 됐어요" not in titles


def test_legacy_detour_row_still_parsed():
    html = (
        '<table><tr id="detour"><td class="listsubject">'
        '<a href="/pt/123"><span class="texthead_notice">예전 구조 제목<span class="cmt3" title="유효 댓글 수 7">7</span></span></a>'
        '</td><td class="listno" width="45">1,234</td><td class="listno" width="25">56</td></tr></table>'
    )
    posts = _scrape(html)
    assert len(posts) == 1
    p = posts[0]
    assert (p.title, p.comments, p.views, p.upvotes) == ("예전 구조 제목", 7, 1234, 56)
    assert p.source_url == "https://www.instiz.net/pt/123"


def test_no_popular_rows_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="scrapers.instiz"):
        posts = _scrape("<html><body><table></table></body></html>")
    assert posts == []
    assert "HTML 구조 변경 가능성" in caplog.text
