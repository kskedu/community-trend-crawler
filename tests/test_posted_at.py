"""커뮤니티 목록 행의 원본 게시 시각(posted_at) 파싱 시험.

공통 파싱 함수 단위 시험 + 사이트별 최소 fixture(.tmp-lists 원본 2026-12-22 KST 오전에서 2~4행만 잘라 낸 것,
제목은 합성 문자열)로 scrape() 결과의 posted_at 을 검증한다. 네트워크 접속은 없다(fetch mock).
저장·점수 계산은 바뀌지 않는다: created_at 은 그대로 datetime.now().
"""
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from models import Post
from scrapers.posted_at import KST, el_text, first_posted_at, parse_posted_at
from scrapers.bobaedream import BobaedreamScraper
from scrapers.clien import ClienScraper
from scrapers.cook82 import Cook82Scraper
from scrapers.dcinside import DcinsideScraper
from scrapers.etoland import EtolandScraper
from scrapers.humoruniv import HumorunivScraper
from scrapers.instiz import InstizScraper
from scrapers.inven import InvenScraper
from scrapers.mlbpark import MlbparkScraper
from scrapers.natepann import NatepannScraper
from scrapers.ppomppu import PpomppuScraper
from scrapers.ruliweb import RuliwebScraper
from scrapers.slrclub import SlrclubScraper
from scrapers.theqoo import TheqooScraper
from scrapers.ygosu import YgosuScraper

FIX = Path(__file__).parent / "fixtures" / "posted_at"
NOW = datetime(2026, 12, 22, 10, 55, tzinfo=KST)


def kst(*a):
    return datetime(*a, tzinfo=KST)


class ParsePostedAtTest(unittest.TestCase):
    def p(self, text, now=NOW):
        return parse_posted_at(text, now)

    def test_hhmm_today(self):
        self.assertEqual(self.p("06:07"), kst(2026, 12, 22, 6, 7))
        self.assertEqual(self.p("10:37:01"), kst(2026, 12, 22, 10, 37, 1))
        self.assertEqual(self.p("  10:55 "), kst(2026, 12, 22, 10, 55))

    def test_hhmm_future_rolls_back_one_day(self):
        # 기준 00:10 에 목록의 23:50 은 어제 글
        now = kst(2026, 12, 22, 0, 10)
        self.assertEqual(parse_posted_at("23:50", now), kst(2026, 12, 21, 23, 50))
        self.assertEqual(parse_posted_at("00:05", now), kst(2026, 12, 22, 0, 5))
        # 월·연 경계
        self.assertEqual(parse_posted_at("23:59", kst(2027, 1, 1, 0, 1)), kst(2026, 12, 31, 23, 59))

    def test_full_dates(self):
        self.assertEqual(self.p("2026-12-21"), kst(2026, 12, 21))
        self.assertEqual(self.p("2026.12.21"), kst(2026, 12, 21))
        self.assertEqual(self.p("2026-12-21 23:36:51"), kst(2026, 12, 21, 23, 36, 51))
        self.assertEqual(self.p("2026-11-14 23:20"), kst(2026, 11, 14, 23, 20))

    def test_two_digit_year_dates(self):
        self.assertEqual(self.p("26.12.21"), kst(2026, 12, 21))
        self.assertEqual(self.p("26/12/22"), kst(2026, 12, 22))
        self.assertEqual(self.p("22/04/28"), kst(2022, 4, 28))
        self.assertEqual(self.p("23.11.01"), kst(2023, 11, 1))

    def test_month_day_infers_year(self):
        self.assertEqual(self.p("12-21"), kst(2026, 12, 21))
        self.assertEqual(self.p("07.13"), kst(2026, 7, 13))
        # 기준보다 미래면 작년
        self.assertEqual(parse_posted_at("12-31", kst(2027, 1, 2, 9, 0)), kst(2026, 12, 31))

    def test_relative(self):
        self.assertEqual(self.p("6분전"), NOW - timedelta(minutes=6))
        self.assertEqual(self.p("6분 전"), NOW - timedelta(minutes=6))
        self.assertEqual(self.p("10시간전"), NOW - timedelta(hours=10))
        self.assertEqual(self.p("2일 전"), NOW - timedelta(days=2))
        self.assertEqual(self.p("30초 전"), NOW - timedelta(seconds=30))
        self.assertEqual(self.p("방금 전"), NOW)

    def test_result_is_kst_aware(self):
        for t in ("06:07", "2026-12-21", "12-21", "3시간전", "26/12/22"):
            dt = self.p(t)
            self.assertIsNotNone(dt.tzinfo, t)
            self.assertEqual(dt.utcoffset(), timedelta(hours=9), t)

    def test_now_in_other_timezone_is_converted(self):
        # 기준이 UTC 여도 KST 기준 '오늘'로 해석한다(UTC 12-21 16:00 == KST 12-22 01:00)
        now_utc = datetime(2026, 12, 21, 16, 0, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(parse_posted_at("00:30", now_utc), kst(2026, 12, 22, 0, 30))

    def test_naive_now_treated_as_kst(self):
        self.assertEqual(parse_posted_at("06:07", datetime(2026, 12, 22, 10, 55)), kst(2026, 12, 22, 6, 7))

    def test_invalid_values_are_none(self):
        for bad in (None, "", "   ", "-", "AD", "공지", "abc", "25:99", "12:61", "2026-13-40", "2026-02-30",
                    "13-45", "00-00", "2026.12월", "시간전", "분 전", "12:34 추천", "1.2.3.4", "2026-12-21 25:00"):
            self.assertIsNone(parse_posted_at(bad, NOW), repr(bad))

    def test_never_raises_on_odd_input(self):
        for odd in ("9" * 40, "\n\t", "２０２６-12-21", "12--21", "::", "99999999999999999999시간 전"):
            parse_posted_at(odd, NOW)  # 예외 없음

    def test_first_posted_at_and_el_text(self):
        self.assertIsNone(first_posted_at([None, "x", ""], NOW))
        self.assertEqual(first_posted_at([None, "x", "10:00", "09:00"], NOW), kst(2026, 12, 22, 10, 0))
        self.assertIsNone(el_text(None))


class ScraperFixtureBase(unittest.TestCase):
    scraper_cls = None
    fixture = ""
    kind = "fetch"          # fetch -> str / bytes -> fetch_bytes
    encoding = "utf-8"

    def scrape(self, html_bytes=None):
        cls = self.scraper_cls
        raw = html_bytes if html_bytes is not None else (FIX / f"{self.fixture}.html").read_bytes()
        patches = [
            patch.object(cls, "_posted_now", return_value=NOW),
            patch.object(cls, "fetch_og_image", return_value=None),
        ]
        if hasattr(cls, "_fetch_slr_image"):
            patches.append(patch.object(cls, "_fetch_slr_image", return_value=None))
        if self.kind == "bytes":
            patches.append(patch.object(cls, "fetch_bytes", return_value=raw))
        else:
            patches.append(patch.object(cls, "fetch", return_value=raw.decode(self.encoding)))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        before = datetime.now()
        posts = cls().scrape()
        after = datetime.now()
        for p in posts:
            self.assertIsInstance(p, Post)
            # created_at 은 수집 시각 그대로(naive datetime.now) — posted_at 과 섞이지 않는다
            self.assertTrue(before <= p.created_at <= after)
            self.assertIsNone(p.created_at.tzinfo)
        return posts

    def times(self, **kw):
        return [p.posted_at for p in self.scrape(**kw)]


class ClienTest(ScraperFixtureBase):
    scraper_cls, fixture = ClienScraper, "clien"

    def test_timestamp_attribute_full_seconds(self):
        posts = self.scrape()
        self.assertEqual([p.title for p in posts], ["합성 제목1", "합성 제목2", "합성 제목3"])
        self.assertEqual([p.posted_at for p in posts], [
            kst(2026, 12, 22, 6, 7, 49), kst(2026, 12, 21, 23, 36, 51), kst(2026, 12, 22, 5, 9, 44)])


class RuliwebTest(ScraperFixtureBase):
    scraper_cls, fixture = RuliwebScraper, "ruliweb"

    def test_date_and_time_forms(self):
        self.assertEqual(self.times(), [kst(2026, 12, 22, 10, 11), kst(2026, 12, 21), kst(2026, 12, 22, 0, 6)])

    def test_humor_best_rows_dedup_and_counts(self):
        # 상단 순위·목록에 같은 글 → 한 번 · 주소의 ?m= 쿼리 제거 · 「(1,117)」·「20,354」 숫자 · 빈 추천 0
        posts = self.scrape()
        self.assertEqual([p.title for p in posts], ["합성 제목1", "합성 제목2", "합성 제목3"])
        self.assertEqual([p.source_url for p in posts], [
            "https://bbs.ruliweb.com/best/board/300143/read/1001",
            "https://bbs.ruliweb.com/best/board/300143/read/1002",
            "https://bbs.ruliweb.com/best/board/300143/read/1003"])
        self.assertEqual([(p.upvotes, p.comments, p.views) for p in posts], [(137, 1117, 20354), (9, 2, 249), (0, 0, 657)])

    def test_fetches_humor_best_url(self):
        with patch.object(RuliwebScraper, "fetch", return_value="<html></html>") as f, \
                patch.object(RuliwebScraper, "_posted_now", return_value=NOW):
            with self.assertLogs("scrapers.ruliweb", level="WARNING") as cm:
                self.assertEqual(RuliwebScraper().scrape(), [])
        self.assertEqual(f.call_args[0][0], "https://bbs.ruliweb.com/best/humor_only")
        self.assertIn("HTML 구조 변경 가능성", "\n".join(cm.output))


class PpomppuTest(ScraperFixtureBase):
    scraper_cls, fixture, encoding = PpomppuScraper, "ppomppu", "euc-kr"

    def test_time_yymmdd_and_missing(self):
        # HH:MM:SS / YY/MM/DD / 날짜 칸이 빈 스폰서 행(None)
        self.assertEqual(self.times(), [kst(2026, 12, 22, 10, 37, 1), kst(2022, 4, 28), None])

    def test_short_board_date_cells_are_none(self):
        html = ('<table><tr class="baseList"><td class="baseList-title"><a class="baseList-title" href="/a">제목입니다</a></td>'
                '<td class="board_date">10:37:01</td></tr></table>')
        self.assertEqual([p.posted_at for p in self.scrape(html.encode("euc-kr"))], [None])


class MlbparkTest(ScraperFixtureBase):
    scraper_cls, fixture, kind = MlbparkScraper, "mlbpark", "bytes"

    def test_table_rows_date_and_list_item_without_time(self):
        posts = self.scrape()
        self.assertEqual([p.posted_at for p in posts], [kst(2026, 12, 21)] * 3 + [None])

    def test_relative_form_in_row(self):
        html = ('<table><tr><td>1</td><td><a href="https://mlbpark.donga.com/mp/b.php?b=bullpen&id=1&m=view">합성 제목 하나</a></td>'
                '<td><span class="date">3시간전</span></td></tr>'
                '<tr><td>2</td><td><a href="https://mlbpark.donga.com/mp/b.php?b=bullpen&id=2&m=view">합성 제목 둘째</a></td>'
                '<td><span class="date">6분전</span></td></tr></table>')
        self.assertEqual(self.times(html_bytes=html.encode()), [NOW - timedelta(hours=3), NOW - timedelta(minutes=6)])


class BobaedreamTest(ScraperFixtureBase):
    scraper_cls, fixture, kind = BobaedreamScraper, "bobaedream", "bytes"

    def test_hhmm(self):
        self.assertEqual(self.times(), [kst(2026, 12, 22, 10, 25), kst(2026, 12, 22, 9, 59), kst(2026, 12, 22, 9, 58)])


class InvenTest(ScraperFixtureBase):
    scraper_cls, fixture = InvenScraper, "inven"

    def test_mmdd_and_hhmm(self):
        self.assertEqual(self.times(), [kst(2026, 12, 21), kst(2026, 12, 22, 0, 50)])

    def test_link_outside_a_list_row_is_none_and_not_mixed(self):
        # 프로모션 링크(행 아님)는 옆 행의 날짜를 가져오지 않는다
        html = ('<li><a class="promotion-wrap" href="https://www.inven.co.kr/board/maple/5974/7557113"><span>프로모션 제목</span></a></li>'
                '<div class="list-common con"><div class="title"><a href="https://www.inven.co.kr/board/maple/5974/1">'
                '<div class="name"><div class="num">1</div>합성 제목하나</div></a></div><div class="date">12:30</div></div>')
        self.assertEqual(self.times(html_bytes=html.encode()), [None, kst(2026, 12, 21, 12, 30)])  # 기준(10:55)보다 미래 시각이라 어제


class DcinsideTest(ScraperFixtureBase):
    scraper_cls, fixture = DcinsideScraper, "dcinside"

    def test_title_attribute_preferred_over_short_text(self):
        posts = self.scrape()
        # 1·3행: HH:MM 표기지만 title 속성의 전체 시각, 2행: 'YY/MM/DD' 날짜만
        self.assertEqual([p.posted_at for p in posts], [kst(2026, 12, 22, 10, 41, 6), kst(2026, 12, 21), kst(2026, 12, 22, 10, 36, 6)])


class HumorunivTest(ScraperFixtureBase):
    scraper_cls, fixture, kind = HumorunivScraper, "humoruniv", "bytes"

    def test_date_plus_time_cells(self):
        times = self.times()
        self.assertEqual(len(times), 3)
        self.assertEqual(times[0], kst(2026, 11, 14, 23, 20))
        self.assertTrue(all(t is not None and t.tzinfo is not None for t in times))


class EtolandTest(ScraperFixtureBase):
    scraper_cls, fixture = EtolandScraper, "etoland"

    def test_relative_hours_and_minutes(self):
        posts = self.scrape()
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0].posted_at, kst(2026, 12, 22, 0, 55))   # 10시간전
        self.assertEqual(posts[1].posted_at, kst(2026, 12, 22, 10, 52))  # 3분전

    def test_just_now(self):
        html = ('<ul><li><a href="/hit/hotdeal/view/abc-1"><div><span class="truncate">합성 제목하나</span></div>'
                '<div class="caption-m"><span>방금 전</span><span>|</span><span>조회</span></div></a></li></ul>')
        self.assertEqual(self.times(html_bytes=html.encode()), [NOW])


class TheqooTest(ScraperFixtureBase):
    scraper_cls, fixture = TheqooScraper, "theqoo"

    def test_hhmm_and_notice_regdate(self):
        # 일반 행 HH:MM, 공지 행은 data-regdate(YYYYMMDDHHMMSS)
        self.assertEqual(self.times(), [
            kst(2026, 12, 22, 10, 16), kst(2026, 12, 22, 9, 57), kst(2026, 7, 13, 1, 38, 30), kst(2024, 4, 9, 19, 29, 39)])

    def test_notice_without_regdate_falls_back_to_td_time(self):
        html = ('<table><tr class="notice"><td class="title"><a href="/hot/12345">합성 공지</a></td>'
                '<td class="time">23.11.01</td></tr></table>')
        self.assertEqual(self.times(html_bytes=html.encode()), [kst(2023, 11, 1)])


class SlrclubTest(ScraperFixtureBase):
    scraper_cls, fixture, kind = SlrclubScraper, "slrclub", "bytes"

    def test_hhmmss(self):
        posts = self.scrape()
        self.assertEqual(len(posts), 3)
        self.assertTrue(all(p.posted_at.date() == NOW.date() for p in posts))
        self.assertTrue(all(p.posted_at <= NOW for p in posts))
        self.assertEqual(posts[0].posted_at, kst(2026, 12, 22, 10, 26, 9))

    def test_notice_link_outside_table_is_none(self):
        html = ('<p><a href="/bbs/vx2.php?id=notice&no=273">합성 공지 제목</a></p>'
                '<table><tr><td class="sbj"><a href="/bbs/vx2.php?id=hot_article&no=1">합성 글 제목</a></td>'
                '<td class="list_date">09:00:00</td></tr></table>')
        self.assertEqual(self.times(html_bytes=html.encode()), [None, kst(2026, 12, 22, 9, 0)])


class YgosuTest(ScraperFixtureBase):
    scraper_cls, fixture = YgosuScraper, "ygosu"

    def test_posts_only_no_notice_or_ad(self):
        # 2026-12 게시글 링크 /board/{게시판}/{번호}/ — 공지·AD 행 제외(예전 selector 는 AD 1건만 잡았다)
        posts = self.scrape()
        self.assertEqual([p.title for p in posts], ["합성 제목2", "합성 제목3"])
        self.assertEqual([p.source_url for p in posts], ["https://ygosu.com/board/yeobgi/2156238/",
                                                         "https://ygosu.com/board/yeobgi/2156277/"])
        self.assertEqual([p.posted_at for p in posts], [kst(2026, 12, 21), kst(2026, 12, 22, 5, 25)])
        self.assertEqual([(p.views, p.upvotes, p.comments) for p in posts], [(6799, 11, 20), (3530, 5, 2)])

    def test_ad_link_excluded_even_without_num_cell(self):
        # 번호 칸이 바뀌어도 광고(/board/best_article/ad/…) 링크는 게시글로 쓰지 않는다
        html = ('<table><tr><td class="tit"><a href="/board/best_article/ad/1645/?x=1">합성 광고 제목</a></td></tr>'
                '<tr><td class="tit"><a href="/board/yeobgi/1/?x=1">합성 제목하나</a></td></tr></table>')
        self.assertEqual([p.source_url for p in self.scrape(html_bytes=html.encode())], ["https://ygosu.com/board/yeobgi/1/"])


class NoTimeSitesTest(ScraperFixtureBase):
    """목록에 시각이 없는 사이트는 posted_at 이 None 이다(수집은 정상)."""

    def check(self, cls, fixture, kind, n):
        self.scraper_cls, self.fixture, self.kind = cls, fixture, kind
        posts = self.scrape()
        self.assertEqual(len(posts), n)
        self.assertTrue(all(p.posted_at is None for p in posts))

    def test_82cook(self):
        self.check(Cook82Scraper, "82cook", "fetch", 3)

    def test_natepann(self):
        self.check(NatepannScraper, "natepann", "bytes", 3)

    def test_instiz(self):
        self.check(InstizScraper, "instiz", "fetch", 3)


class ModelAndRobustnessTest(unittest.TestCase):
    def test_post_posted_at_defaults_none_and_field_order_kept(self):
        p = Post(title="t", source_url="u", source_site="s")
        self.assertIsNone(p.posted_at)
        names = list(Post.__dataclass_fields__)
        self.assertEqual(names[:11], ["title", "source_url", "source_site", "content", "image_url", "upvotes",
                                      "comments", "views", "created_at", "score", "img_hash"])
        self.assertEqual(names[-1], "posted_at")

    def test_garbage_time_cell_does_not_break_collection(self):
        html = ('<table><tr class="table_body mode_list"><td class="subject"><a class="subject_link" href="/a">'
                '<span class="text_over">합성 제목하나</span></a></td><td class="time">??:??</td></tr>'
                '<tr class="table_body mode_list"><td class="subject"><a class="subject_link" href="/b">'
                '<span class="text_over">합성 제목둘</span></a></td><td class="time">09:00</td></tr></table>')
        with patch.object(RuliwebScraper, "fetch", return_value=html), \
                patch.object(RuliwebScraper, "_posted_now", return_value=NOW):
            posts = RuliwebScraper().scrape()
        self.assertEqual([p.posted_at for p in posts], [None, kst(2026, 12, 22, 9, 0)])


if __name__ == "__main__":
    unittest.main()


class FirstPostedAtNeverRaisesTest(unittest.TestCase):
    def test_unexpected_error_becomes_none(self):
        # 관찰용 필드 — 파싱 중 예상 밖 예외(TypeError 등)도 게시글 수집을 깨지 않는다
        with patch("scrapers.posted_at.parse_posted_at", side_effect=TypeError("x")):
            self.assertIsNone(first_posted_at(["10:00"], datetime(2026, 12, 22, 11, 0, tzinfo=KST)))
