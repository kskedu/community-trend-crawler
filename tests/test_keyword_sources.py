"""실시간 키워드 source 복구·최신성 알림 회귀 테스트(2026-12-14 · 실제 네트워크·DB·Telegram 호출 없음).

- 당근: 2026-12-14 실제 검색 화면을 줄인 fixture 에서 「인기 검색어」 10개를 화면 순서대로 읽는다.
  화면 섹션이 없으면 같은 화면 SSR 데이터로, 둘 다 없으면 예외(빈 목록 저장 금지).
- 다나와·나무위키: 접근 차단으로 비활성(의도된 중단 — 수집·알림 대상 아님).
- 당근: 2026-12-31 StartHub 에서 제외돼 비활성(파서 시험은 보존한 구현을 지킨다).
- main: 수집 직전 마지막 저장 시각을 1회 읽어 활성 source 만 결과 파일에 남긴다.
- crawl_alert: 실패 + 마지막 정상 저장 뒤 90~120분에 장애 1회, 저장 성공 + 직전 공백 90분 이상에 복구 1회.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as main_module  # noqa: E402
from keywords import daangn  # noqa: E402
from keywords.danawa import DanawaKeywordScraper  # noqa: E402
from keywords.namuwiki import NamuwikiKeywordScraper  # noqa: E402
from keywords.daangn import DaangnKeywordScraper  # noqa: E402
from ops import crawl_alert as ca  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                       "daangn_search_buy_sell_20261214.html")
NOW = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)
EXPECTED_TOP10 = ["게이밍 노트북", "맥도날드", "데스크탑", "구자욱", "토스 프론트",
                  "아이폰", "원태인", "구자욱 유니폼", "달력", "블랙야크"]


def _read_fixture():
    with open(FIXTURE, encoding="utf-8") as f:
        return f.read()


class TestDaangnParser(unittest.TestCase):
    def test_real_page_top10_in_screen_order(self):
        items = daangn.parse_popular_keywords(_read_fixture())
        self.assertEqual([i["keyword"] for i in items], EXPECTED_TOP10)
        self.assertEqual(items[0]["url"],
                         "https://www.daangn.com/kr/search/buy-sell/?q=%EA%B2%8C%EC%9D%B4%EB%B0%8D%20%EB%85%B8%ED%8A%B8%EB%B6%81")
        for it in items:
            self.assertTrue(it["url"].startswith("https://www.daangn.com/kr/search/buy-sell/?q="))

    def test_ssr_fallback_when_heading_missing(self):
        html = _read_fixture().replace(">인기 검색어</h2>", ">다른 제목</h2>")
        items = daangn.parse_popular_keywords(html)
        self.assertEqual([i["keyword"] for i in items], EXPECTED_TOP10)

    def test_heading_section_is_preferred_over_ssr(self):
        html = _read_fixture().replace('{"keyword":"게이밍 노트북"}', '{"keyword":"SSR전용"}')
        items = daangn.parse_popular_keywords(html)
        self.assertEqual(items[0]["keyword"], "게이밍 노트북")

    def test_no_data_raises_instead_of_empty(self):
        html = _read_fixture().replace(">인기 검색어</h2>", ">다른 제목</h2>").replace(
            '"type":"popular"', '"type":"recent"')
        with self.assertRaises(RuntimeError):
            daangn.parse_popular_keywords(html)
        with self.assertRaises(RuntimeError):
            daangn.parse_popular_keywords("<html><body></body></html>")

    def test_old_header_markup_page_is_not_silently_accepted(self):
        # 301 이전 주소의 옛 구조만 있으면(섹션·SSR 없음) 실패로 드러난다.
        html = '<a data-gtm="gnb_popular_keyword" href="/kr/buy-sell/s/?search=x">x</a>'
        with self.assertRaises(RuntimeError):
            daangn.parse_popular_keywords(html)

    def test_scraper_fetches_new_url(self):
        s = DaangnKeywordScraper()
        with patch.object(s, "fetch", return_value=_read_fixture()) as f:
            items = s.scrape()
        self.assertEqual(f.call_args[0][0], "https://www.daangn.com/kr/search/buy-sell/")
        self.assertEqual(len(items), 10)


class TestDisabledSources(unittest.TestCase):
    def test_dropped_sources_inactive(self):
        self.assertEqual([k.source for k in main_module.KEYWORD_SCRAPERS if k.active], ["daum", "nate", "msn"])
        self.assertFalse(DanawaKeywordScraper.active)
        self.assertFalse(NamuwikiKeywordScraper.active)
        self.assertFalse(DaangnKeywordScraper.active)

    def test_registry_keeps_all_sources(self):
        self.assertEqual([k.source for k in main_module.KEYWORD_SCRAPERS],
                         ["danawa", "daum", "daangn", "namuwiki", "nate", "msn"])


class _KS:
    def __init__(self, source, items=None, active=True, exc=None):
        self.source, self.active, self._items, self._exc = source, active, items, exc

    def scrape(self):
        if self._exc:
            raise self._exc
        return list(self._items or [])


class TestCollectRecordsKeywordSources(unittest.TestCase):
    def _collect(self, scrapers, prev, upsert_ok=True):
        reads = []

        def fake_read(sources):
            reads.append(list(sources))
            return prev

        status = {}
        with patch.object(main_module, "KEYWORD_SCRAPERS", scrapers), \
             patch.object(main_module, "fetch_keyword_updated_at", side_effect=fake_read), \
             patch.object(main_module, "upsert_keywords",
                          side_effect=lambda src, items: bool(items) and upsert_ok), \
             self.assertLogs(main_module.logger, level="INFO"):
            main_module._collect_keyword_caches(status)
        return status, main_module._keyword_sources, reads

    def test_active_only_and_single_read(self):
        scrapers = [_KS("danawa", active=False), _KS("daum", [{"keyword": "a", "url": "u"}]),
                    _KS("daangn", exc=RuntimeError("x")), _KS("namuwiki", active=False),
                    _KS("nate", [])]
        prev = {"daum": "2026-12-14T04:30:00+00:00", "daangn": "2026-09-01T00:00:00+00:00", "nate": None}
        status, ks, reads = self._collect(scrapers, prev)
        self.assertEqual(reads, [["daum", "daangn", "nate"]])
        self.assertEqual(set(ks), {"daum", "daangn", "nate"})
        self.assertEqual(ks["daum"], {"status": "ok", "prev_known": True,
                                      "prev_updated_at": "2026-12-14T04:30:00+00:00"})
        self.assertEqual(ks["daangn"]["status"], "failed")
        self.assertEqual(ks["nate"]["status"], "failed")       # 빈 결과 = 실패(저장 안 함)
        self.assertEqual(status["danawa"], "skipped")

    def test_read_failure_marks_unknown(self):
        status, ks, _ = self._collect([_KS("daum", [{"keyword": "a", "url": "u"}])], None)
        self.assertEqual(ks["daum"]["prev_known"], False)

    def test_summary_carries_keyword_sources(self):
        r = main_module.summarize_run("full", {}, "saved", [], False,
                                      keyword_sources={"daum": {"status": "ok"}})
        self.assertEqual(r["keyword_sources"], {"daum": {"status": "ok"}})
        self.assertEqual(main_module.summarize_run("full", {}, "saved", [], False)["keyword_sources"], {})


def _ks(status, minutes_ago, known=True):
    prev = None if minutes_ago is None else (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return {"status": status, "prev_known": known, "prev_updated_at": prev}


class TestKeywordAlertDecision(unittest.TestCase):
    def test_matrix(self):
        cases = [
            (_ks("failed", 30), []),
            (_ks("failed", 89), []),
            (_ks("failed", 90), ["DOWN"]),
            (_ks("save_failed", 119), ["DOWN"]),
            (_ks("failed", 120), ["DOWN"]),          # 호출이 밀려도 놓치지 않게 구간을 넓혔다
            (_ks("failed", 149), ["DOWN"]),
            (_ks("failed", 150), []),                # 이미 알린 구간 — 반복 금지
            (_ks("failed", 60 * 24 * 90), []),
            (_ks("ok", 30), []),
            (_ks("ok", 89), []),
            (_ks("ok", 90), ["RECOVERED"]),
            (_ks("ok", 60 * 24 * 90), ["RECOVERED"]),
            (_ks("skipped", 100), []),
            (_ks("failed", 100, known=False), []),   # 마지막 저장 시각 판정 불가
            (_ks("ok", None), []),                   # 첫 수집(행 없음)
            (_ks("failed", -10), []),                # 미래 시각
        ]
        for info, expected in cases:
            with self.subTest(info=info):
                got = [d for _, d, _, _ in ca.keyword_alerts({"daangn": info}, NOW)]
                self.assertEqual(got, expected)

    def test_bad_input(self):
        self.assertEqual(ca.keyword_alerts(None, NOW), [])
        self.assertEqual(ca.keyword_alerts({"x": "bad"}, NOW), [])
        self.assertEqual(ca.keyword_alerts({"x": {"status": "ok", "prev_known": True,
                                                  "prev_updated_at": "nope"}}, NOW), [])
        # 시간대 없는 시각은 판정하지 않는다(기기·서버 시계 해석 차이로 오판 금지).
        self.assertEqual(ca.keyword_alerts({"x": {"status": "ok", "prev_known": True,
                                                  "prev_updated_at": "2026-01-01T00:00:00"}}, NOW), [])

    def test_message(self):
        alerts = ca.keyword_alerts({"daangn": _ks("ok", 60 * 24 * 90), "nate": _ks("failed", 95)}, NOW)
        msg = ca.build_keyword_message(alerts, "https://github.com/x/actions/runs/1")
        self.assertIn("실시간 키워드 수집 중단", msg)
        self.assertIn("네이트", msg)
        self.assertIn("95분 경과", msg)
        self.assertIn("실시간 키워드 수집 복구", msg)
        self.assertIn("당근", msg)
        self.assertTrue(msg.endswith("https://github.com/x/actions/runs/1"))


class _Resp(io.BytesIO):
    def __init__(self, body=b"", status=200):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestAlertRunIntegration(unittest.TestCase):
    """실행 결론이 정상(OK)이어도 source 별 장애·복구가 따로 나가는지(run 단위 알림과 독립)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "o.json")
        p = patch.object(ca.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def _go(self, keyword_sources, branch="main"):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"mode": "full", "status": "PARTIAL", "saves_ok": 5, "required_saves_ok": 5,
                       "required_save_failed": [], "failure_kinds": {}, "db_unavailable": False,
                       "fetch_failed": ["daangn"], "news_top": "saved",
                       "keyword_sources": keyword_sources}, f)
        sent = []

        def net(req, timeout=None):
            url = req.full_url
            if "api.github.com" in url:
                runs = [{"id": 100, "status": "in_progress", "conclusion": None, "head_branch": branch,
                         "created_at": "2026-12-14T04:47:00Z", "updated_at": "2026-12-14T04:47:00Z"},
                        {"id": 99, "status": "completed", "conclusion": "success", "head_branch": branch,
                         "created_at": "2026-12-14T04:17:00Z", "updated_at": "2026-12-14T04:20:00Z"}]
                return _Resp(json.dumps({"workflow_runs": runs}).encode())
            if "api.telegram.org" in url:
                sent.append(req.data.decode())
                return _Resp(b"{}")
            raise AssertionError(url)

        env = {"CRAWL_OUTCOME_PATH": self.path, "CRAWL_STEP_OUTCOME": "success", "GITHUB_RUN_ID": "100",
               "GITHUB_REF_NAME": branch, "GITHUB_REPOSITORY": "kskedu/community-trend-crawler",
               "GITHUB_API_URL": "https://api.github.com", "GITHUB_SERVER_URL": "https://github.com",
               "GITHUB_TOKEN": "t", "TELEGRAM_BOT_TOKEN": "123:TG_TEST", "TELEGRAM_CHAT_ID": "42"}
        out = io.StringIO()
        with patch.object(ca.urllib.request, "urlopen", side_effect=net), \
             patch("sys.stdout", out), self.assertLogs("crawl_alert", level="INFO"):
            result = ca.run(env, now=NOW)
        return result, sent, out.getvalue()

    def test_down_sent_once_while_run_is_ok(self):
        result, sent, stdout = self._go({"daangn": _ks("failed", 100), "daum": _ks("ok", 20)})
        self.assertEqual(result["decision"], "NONE")
        self.assertEqual(result["keyword_alerts"], [("daangn", "DOWN")])
        self.assertEqual(len(sent), 1)
        self.assertIn("::warning title=keyword sources failed::daangn", stdout)
        self.assertNotIn("TG_TEST", stdout)

    def test_no_alert_after_window_but_warning_kept(self):
        result, sent, stdout = self._go({"daangn": _ks("failed", 200)})   # 150분 이상
        self.assertEqual(result["keyword_alerts"], [])
        self.assertEqual(sent, [])
        self.assertIn("::warning title=keyword sources failed::daangn", stdout)

    def test_recovery_sent(self):
        result, sent, _ = self._go({"daangn": _ks("ok", 60 * 24 * 90)})
        self.assertEqual(result["keyword_alerts"], [("daangn", "RECOVERED")])
        self.assertEqual(len(sent), 1)

    def test_keyword_recovery_skipped_when_db_recovery_sent(self):
        with patch.object(ca, "decide", return_value=("RECOVERED", "save_succeeded_after_alert")), \
             patch.object(ca, "auth_health", return_value="HTTP 200"):
            result, sent, _ = self._go({"daangn": _ks("ok", 300), "nate": _ks("failed", 100)})
        self.assertEqual(result["keyword_alerts"], [("nate", "DOWN")])
        self.assertEqual(len(sent), 2)   # DB 복구 1 + 키워드 장애 1(키워드 복구는 생략)

    def test_feature_branch_never_alerts(self):
        result, sent, _ = self._go({"daangn": _ks("failed", 100)}, branch="fix/x")
        self.assertEqual(result["keyword_alerts"], [])
        self.assertEqual(sent, [])

    def test_undelivered_is_annotated(self):
        with patch.object(ca, "send_telegram", return_value=False):
            result, _, stdout = self._go({"daangn": _ks("failed", 100)})
        self.assertIs(result["keyword_sent"], False)
        self.assertIn("keyword alert not delivered", stdout)


if __name__ == "__main__":
    unittest.main()


class DaangnFailureDiagTest(__import__("unittest").TestCase):
    def test_failure_message_has_markers_only(self):
        from keywords.daangn import parse_popular_keywords
        html = '<html>"strategyKeywords":{"keywords":[],"type":"recent"} 비밀키워드</html>'
        with self.assertRaises(RuntimeError) as cm:
            parse_popular_keywords(html)
        msg = str(cm.exception)
        self.assertIn("HTML 구조 변경 가능성", msg)
        self.assertIn(f"len={len(html)}", msg)
        self.assertIn("heading=False", msg)
        self.assertIn("ssr=True", msg)
        self.assertIn("type=recent", msg)
        self.assertNotIn("비밀키워드", msg)   # 본문·키워드 원문은 남기지 않는다
