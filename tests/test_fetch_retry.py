"""요청 재시도 기준(scrapers/retry.py) — 4xx(429 제외) 재시도 없음 · 429 는 Retry-After 를 지켜 1번(30초 넘으면 포기) · 연결 timeout 1번만 더 · 그 밖은 RETRY_COUNT 까지.

실제 네트워크 없이 session.get 을 바꿔 시도 횟수를 센다. sleep 은 patch 로 0.
"""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import requests

from config import RETRY_COUNT
from keywords import daangn
from keywords.base import BaseKeywordScraper
from keywords.nate import NateKeywordScraper
from scrapers.base import BaseScraper
from scrapers import retry as R
from scrapers.retry import retry_wait


def _http_error(code, retry_after=None):
    resp = requests.Response()
    resp.status_code = code
    if retry_after is not None:
        resp.headers["Retry-After"] = retry_after
    return requests.HTTPError(f"{code} error", response=resp)


class _Site(BaseScraper):
    site_id = "t"

    def scrape(self):
        return []


class _Kw(BaseKeywordScraper):
    source = "t"

    def scrape(self):
        return []


class _Seq:
    """호출마다 정한 예외를 던지고(또는 성공 응답) 횟수를 센다."""

    def __init__(self, errors, ok_text="ok"):
        self.errors = list(errors)
        self.calls = 0
        self.ok_text = ok_text

    def __call__(self, *a, **k):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        resp = requests.Response()
        resp.status_code = 200
        resp._content = self.ok_text.encode()
        resp.encoding = "utf-8"
        return resp


class RetryWaitTest(unittest.TestCase):
    def test_4xx_not_retried_except_429(self):
        for code in (400, 403, 404, 410):
            self.assertIsNone(retry_wait(_http_error(code), 0), code)

    def test_5xx_and_transient_retried_immediately(self):
        self.assertEqual(retry_wait(_http_error(500), 0), 0)
        self.assertEqual(retry_wait(_http_error(503), 1), 0)
        self.assertEqual(retry_wait(requests.ReadTimeout("r"), 1), 0)
        self.assertEqual(retry_wait(requests.ConnectionError("c"), 1), 0)
        self.assertEqual(retry_wait(requests.HTTPError("no response"), 0), 0)

    def test_connect_timeout_once_more(self):
        self.assertEqual(retry_wait(requests.ConnectTimeout("c"), 0), 0)
        self.assertIsNone(retry_wait(requests.ConnectTimeout("c"), 1))

    def test_429_honours_retry_after_seconds_once(self):
        self.assertEqual(retry_wait(_http_error(429, "7"), 0), 7)
        self.assertIsNone(retry_wait(_http_error(429, "7"), 1), "429 는 1번만 더")

    def test_429_default_when_missing_or_unreadable(self):
        self.assertEqual(retry_wait(_http_error(429), 0), R.RETRY_429_DEFAULT_S)
        self.assertEqual(retry_wait(_http_error(429, "soon"), 0), R.RETRY_429_DEFAULT_S)

    def test_429_too_long_gives_up_for_next_run(self):
        self.assertEqual(retry_wait(_http_error(429, str(R.RETRY_429_MAX_WAIT_S)), 0), R.RETRY_429_MAX_WAIT_S)
        self.assertIsNone(retry_wait(_http_error(429, str(R.RETRY_429_MAX_WAIT_S + 1)), 0))
        self.assertIsNone(retry_wait(_http_error(429, "3600"), 0))

    def test_429_http_date(self):
        now = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(retry_wait(_http_error(429, "Tue, 22 Dec 2026 08:00:10 GMT"), 0, now=now), 10)
        self.assertIsNone(retry_wait(_http_error(429, "Tue, 22 Dec 2026 09:00:00 GMT"), 0, now=now))
        self.assertEqual(retry_wait(_http_error(429, "Tue, 22 Dec 2026 07:00:00 GMT"), 0, now=now), 0, "지난 시각 = 바로")


@patch("time.sleep", lambda *_: None)
class FetchAttemptsTest(unittest.TestCase):
    def _attempts(self, fetcher_owner, call, errors):
        seq = _Seq(errors)
        fetcher_owner.session.get = seq
        try:
            call()
        except Exception:
            pass
        return seq.calls

    def test_scraper_fetch_403_once(self):
        s = _Site()
        self.assertEqual(self._attempts(s, lambda: s.fetch("http://x"), [_http_error(403)] * 5), 1)

    def test_scraper_fetch_bytes_404_once(self):
        s = _Site()
        self.assertEqual(self._attempts(s, lambda: s.fetch_bytes("http://x"), [_http_error(404)] * 5), 1)

    def test_scraper_connect_timeout_twice(self):
        s = _Site()
        self.assertEqual(self._attempts(s, lambda: s.fetch("http://x"), [requests.ConnectTimeout("c")] * 5), 2)

    def test_scraper_read_timeout_keeps_retry_count(self):
        s = _Site()
        self.assertEqual(self._attempts(s, lambda: s.fetch("http://x"), [requests.ReadTimeout("r")] * 5), RETRY_COUNT)

    def test_scraper_429_waits_retry_after_once(self):
        s = _Site()
        with patch("scrapers.base.time.sleep") as sl:
            self.assertEqual(self._attempts(s, lambda: s.fetch("http://x"), [_http_error(429, "4")] * 5), 2)
        self.assertIn(4, [c.args[0] for c in sl.call_args_list], "Retry-After 만큼 기다린다")

    def test_scraper_429_too_long_no_retry(self):
        s = _Site()
        with patch("scrapers.base.time.sleep") as sl:
            self.assertEqual(self._attempts(s, lambda: s.fetch("http://x"), [_http_error(429, "600")] * 5), 1)
        self.assertNotIn(600, [c.args[0] for c in sl.call_args_list])

    def test_keyword_and_nate_429_wait(self):
        k = _Kw()
        with patch("keywords.base.time.sleep") as sl:
            self.assertEqual(self._attempts(k, lambda: k.fetch("http://x"), [_http_error(429, "3")] * 5), 2)
        self.assertIn(3, [c.args[0] for c in sl.call_args_list])
        n = NateKeywordScraper()
        with patch("keywords.nate.time.sleep") as sl:
            self.assertEqual(self._attempts(n, n._fetch_json, [_http_error(429, "2")] * 5), 2)
        self.assertIn(2, [c.args[0] for c in sl.call_args_list])

    def test_scraper_recovers_after_transient(self):
        s = _Site()
        seq = _Seq([_http_error(503)])
        s.session.get = seq
        self.assertEqual(s.fetch("http://x"), "ok")
        self.assertEqual(seq.calls, 2)

    def test_final_error_still_raised(self):
        s = _Site()
        s.session.get = _Seq([_http_error(403)])
        with self.assertRaises(requests.HTTPError):
            s.fetch("http://x")

    def test_keyword_fetch_403_once(self):
        k = _Kw()
        self.assertEqual(self._attempts(k, lambda: k.fetch("http://x"), [_http_error(403)] * 5), 1)

    def test_keyword_connect_timeout_twice(self):
        k = _Kw()
        self.assertEqual(self._attempts(k, lambda: k.fetch("http://x"), [requests.ConnectTimeout("c")] * 5), 2)

    def test_nate_403_once(self):
        n = NateKeywordScraper()
        self.assertEqual(self._attempts(n, n._fetch_json, [_http_error(403)] * 5), 1)


class DaangnDiagTest(unittest.TestCase):
    def test_diag_has_title_trimmed(self):
        html = "<html><head><title>\n  잠시   후 다시 시도해 주세요 \n</title></head><body>x</body></html>"
        d = daangn._diag(html)
        self.assertIn("title='잠시 후 다시 시도해 주세요'", d)
        self.assertIn("heading=False", d)

    def test_diag_title_limited_and_missing(self):
        d = daangn._diag("<title>" + "가" * 200 + "</title>")
        self.assertIn("title='" + "가" * 60 + "'", d)
        self.assertIn("title=None", daangn._diag("<p>no title</p>"))


if __name__ == "__main__":
    unittest.main()
