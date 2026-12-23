"""알림 원인 구분(2026-12-23 · Owner): 외부 사이트 수집 실패와 DB 저장 장애·코드 오류를 알림에서 구분한다.

- 사이트 수집 실패 원인 분류(scrapers.retry.error_kind) → BaseScraper.last_error_kind → 결과 파일 site_error
- 사이트 알림: 원인 한글 · 이번 실행 DB 저장 정상 여부
- 크롤러 장애 알림 제목: 코드 오류 / DB 저장 장애 / DB 저장 실패 / 실행 오류(DB 장애로 확인된 것 아님 · 예외 타입 이름만)
- 복구 알림: 「크롤러 정상 실행 복구」 — DB 복구라고 말하지 않는다
실제 사이트·GitHub·Telegram·Supabase 호출 없음.
"""
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as main_module
from ops import crawl_alert as ca
from scrapers.base import BaseScraper
from scrapers.retry import ERROR_KINDS, error_kind


def _http_error(code):
    resp = requests.Response()
    resp.status_code = code
    return requests.HTTPError(f"{code}", response=resp)


class ErrorKindTest(unittest.TestCase):
    def test_classification(self):
        cases = [
            (_http_error(403), "http_403"),
            (_http_error(429), "http_429"),
            (_http_error(404), "http_4xx"),
            (_http_error(503), "http_5xx"),
            (requests.ConnectTimeout("x"), "connect_timeout"),
            (requests.ReadTimeout("x"), "read_timeout"),
            (requests.ConnectionError("x"), "connection_error"),
            (ValueError("x"), "other"),
        ]
        for exc, want in cases:
            with self.subTest(exc=type(exc).__name__, want=want):
                self.assertEqual(error_kind(exc), want)
                self.assertIn(want, ERROR_KINDS)

    def test_every_kind_has_korean_label(self):
        for k in ERROR_KINDS:
            self.assertIn(k, ca.SITE_ERROR_LABELS)


class _Fake(BaseScraper):
    site_id = "fake"

    def scrape(self):
        return []


class LastErrorKindTest(unittest.TestCase):
    def test_final_failure_records_kind(self):
        s = _Fake()
        with patch("scrapers.base.time.sleep"), \
                patch.object(s.session, "get", side_effect=requests.ConnectTimeout("x")):
            with self.assertRaises(requests.ConnectTimeout):
                s.fetch("https://example.invalid/")
        self.assertEqual(s.last_error_kind, "connect_timeout")

    def test_403_recorded_without_retry(self):
        s = _Fake()
        get = MagicMock(side_effect=_http_error(403))
        with patch("scrapers.base.time.sleep"), patch.object(s.session, "get", get):
            with self.assertRaises(requests.HTTPError):
                s.fetch_bytes("https://example.invalid/")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(s.last_error_kind, "http_403")

    def test_success_leaves_none(self):
        s = _Fake()
        ok = MagicMock(status_code=200, text="ok")
        ok.raise_for_status.return_value = None
        with patch("scrapers.base.time.sleep"), patch.object(s.session, "get", return_value=ok):
            self.assertEqual(s.fetch("https://example.invalid/"), "ok")
        self.assertIsNone(s.last_error_kind)


def _scraper(site, posts=None, raises=None, swallowed_kind=None):
    sc = MagicMock()
    sc.site_id = site
    sc.last_status = "failed"
    sc.last_error_kind = swallowed_kind
    if raises is not None:
        sc.scrape.side_effect = raises
    else:
        sc.scrape.return_value = posts or []
    return sc


class RunSiteErrorTest(unittest.TestCase):
    def _run(self, scrapers, load_failed=None):
        status, site_error = {}, {}
        with patch.dict(main_module.SCRAPER_LOAD_FAILED, load_failed or {}, clear=True), \
                patch.object(main_module, "SCRAPERS", scrapers), \
                patch.object(main_module, "KEYWORD_SCRAPERS", []), \
                patch.object(main_module, "dedup", side_effect=lambda p: p), \
                patch.object(main_module, "filter_notices", side_effect=lambda p: p), \
                patch.object(main_module, "score_all", side_effect=lambda p: p), \
                patch.object(main_module, "fetch_keyword_updated_at", return_value={}), \
                patch.object(main_module, "upsert_posts", return_value=0), \
                patch.object(main_module, "run_news_briefing"):
            main_module.run(status, site_error)
        return status, site_error

    def test_kinds_per_failure_shape(self):
        status, site_error = self._run([
            _scraper("instiz", swallowed_kind="http_403"),           # 요청 실패를 scraper 가 삼킴
            _scraper("slrclub", raises=requests.ConnectTimeout("x")),  # 예외가 main 까지 · scraper 기록 없음
            _scraper("ruliweb"),                                      # 요청은 됐는데 0건
            _scraper("clien", raises=AttributeError("x")),            # 파싱 코드 예외
        ], load_failed={"ygosu": "SyntaxError"})
        self.assertEqual(site_error, {"instiz": "http_403", "slrclub": "connect_timeout", "ruliweb": "empty",
                                      "clien": "other", "ygosu": "load_failed"})
        self.assertTrue(all(status[s] == "failed" for s in site_error))

    def test_ok_site_has_no_error(self):
        post = MagicMock()
        status, site_error = self._run([_scraper("clien", posts=[post])])
        self.assertEqual(status, {"clien": "ok"})
        self.assertEqual(site_error, {})

    def test_summary_keeps_failed_sites_only(self):
        summary = main_module.summarize_run(
            "full", {"instiz": "failed", "clien": "ok", "todayhumor": "skipped"}, "saved",
            [("community_posts", "posts", "ok", None)], False,
            site_ids=("clien", "instiz", "todayhumor"), site_error={"instiz": "http_403", "clien": "http_5xx"})
        self.assertEqual(summary["site_error"], {"instiz": "http_403"})
        missing = main_module.summarize_run("full", {"instiz": "failed"}, "saved", [], False,
                                            site_ids=("instiz",), site_error=None)
        self.assertEqual(missing["site_error"], {"instiz": "other"})
        self.assertEqual(summary["status"], "PARTIAL", "원인 기록은 판정을 바꾸지 않는다")


class SiteMessageTest(unittest.TestCase):
    def test_cause_and_db_state(self):
        msg = ca.build_site_message([("instiz", "DOWN"), ("slrclub", "DOWN")], "https://run",
                                    {"instiz": "http_403", "slrclub": "connect_timeout"}, True)
        self.assertIn("외부 사이트 문제", msg)
        self.assertIn("인스티즈: 접속 거부(403)", msg)
        self.assertIn("SLR클럽: 연결 시간 초과", msg)
        self.assertIn("DB 저장: 정상(이번 실행 필수 저장 성공) — DB 장애 아님", msg)

    def test_unknown_cause_and_db_problem(self):
        msg = ca.build_site_message([("instiz", "DOWN")], "", None, False)
        self.assertIn("인스티즈: 원인 기록 없음", msg)
        self.assertIn("별도 크롤러 장애 알림 참고", msg)
        self.assertNotIn("DB 장애 아님", msg)

    def test_run_passes_cause_from_outcome(self):
        outcome = {"mode": "full", "status": "PARTIAL", "required_saves_ok": 5, "required_save_failed": [],
                   "fetch_failed": ["instiz"], "keyword_sources": {}, "site_status": {"instiz": "failed"},
                   "site_error": {"instiz": "http_403"}}
        sent = []
        with patch.object(ca, "fetch_runs", return_value=[{"id": 100, "head_branch": "main", "status": "in_progress",
                                                            "created_at": "2026-12-23T08:17:00Z"}]), \
                patch.object(ca, "fetch_prev_streak", return_value={"instiz": 2}), \
                patch.object(ca, "send_telegram", side_effect=lambda t, c, m: sent.append(m) or True), \
                patch.object(ca, "read_outcome", return_value=outcome):
            r = ca.run({"CRAWL_OUTCOME_PATH": "x", "CRAWL_STEP_OUTCOME": "success", "GITHUB_REF_NAME": "main",
                        "GITHUB_RUN_ID": "100", "GITHUB_REPOSITORY": "o/r"})
        self.assertEqual(r["site_alerts"], [("instiz", "DOWN")])
        self.assertEqual(len(sent), 1)
        self.assertIn("인스티즈: 접속 거부(403)", sent[0])
        self.assertIn("DB 장애 아님", sent[0])


class FailureClassTest(unittest.TestCase):
    def test_titles(self):
        self.assertIn("코드 오류", ca.failure_class("FAILED", {"load_failed": {"daangn": "SyntaxError"}}))
        self.assertEqual(ca.failure_class("FAILED", {"db_unavailable": True}), "DB 저장 장애(DB 응답 없음)")
        self.assertEqual(ca.failure_class("FAILED", {"db_unavailable": False}), "DB 저장 실패")
        crash = ca.failure_class("FAILED_UNKNOWN", None, "SyntaxError")
        self.assertIn("SyntaxError", crash)
        self.assertIn("DB 장애로 확인된 것 아님", crash)
        self.assertIn("원인 미상", ca.failure_class("FAILED_UNKNOWN", None))

    def test_down_message_title_and_existing_lines(self):
        msg = ca.build_message("DOWN", "FAILED_UNKNOWN", None, [("failure", "2026-12-22T05:47:03Z")], "HTTP 200",
                               None, crash_type="SyntaxError")
        self.assertIn("🚨 [StartHub] 크롤러 2회 연속 실패 — 크롤러 실행 오류(SyntaxError", msg)
        self.assertIn("DB 외 실패일 수 있음", msg)

    def test_recovery_does_not_claim_db_recovery(self):
        msg = ca.build_message("RECOVERED", "OK", {}, [("failure", "a"), ("failure", "b")], "HTTP 200", None)
        self.assertIn("크롤러 정상 실행 복구", msg)
        self.assertNotIn("DB 저장 복구", msg)
        self.assertIn("DB 장애가 아니었을 수 있음", msg)


class CrashTypeTest(unittest.TestCase):
    def _file(self, text):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_reads_only_type_name(self):
        path = self._file("2026-12-22 06:17:34,000 [INFO] __main__: 시작\nTraceback (most recent call last):\n"
                          '  File "/home/runner/x/main.py", line 30, in <module>\n'
                          "SyntaxError: f-string expression part cannot include a backslash secret=abc\n")
        self.assertEqual(ca.crash_type_from(path), "SyntaxError")

    def test_dotted_and_missing(self):
        self.assertEqual(ca.crash_type_from(self._file("postgrest.exceptions.APIError: {'code': 'x'}\n")), "APIError")
        self.assertIsNone(ca.crash_type_from(self._file("2026 [ERROR] x: SomethingError happened\n")))
        self.assertIsNone(ca.crash_type_from(None))
        self.assertIsNone(ca.crash_type_from("/nonexistent/stderr.txt"))

    def test_run_uses_stderr_only_for_unknown_failure(self):
        path = self._file("Traceback (most recent call last):\nModuleNotFoundError: No module named 'x'\n")
        sent = []
        runs = [{"id": 100, "head_branch": "main", "status": "in_progress", "created_at": "2026-12-23T08:17:00Z"},
                {"id": 99, "head_branch": "main", "status": "completed", "conclusion": "failure",
                 "created_at": "2026-12-23T07:47:00Z", "updated_at": "2026-12-23T07:48:00Z"},
                {"id": 98, "head_branch": "main", "status": "completed", "conclusion": "success",
                 "created_at": "2026-12-23T07:17:00Z", "updated_at": "2026-12-23T07:18:00Z"}]
        with patch.object(ca, "fetch_runs", return_value=runs), \
                patch.object(ca, "auth_health", return_value="HTTP 200"), \
                patch.object(ca, "send_telegram", side_effect=lambda t, c, m: sent.append(m) or True):
            r = ca.run({"CRAWL_STEP_OUTCOME": "failure", "GITHUB_REF_NAME": "main", "GITHUB_RUN_ID": "100",
                        "GITHUB_REPOSITORY": "o/r", "CRAWL_STDERR_PATH": path})
        self.assertEqual((r["state"], r["decision"]), ("FAILED_UNKNOWN", "DOWN"))
        self.assertIn("ModuleNotFoundError", sent[0])
        self.assertNotIn("No module named", sent[0])


if __name__ == "__main__":
    unittest.main()
