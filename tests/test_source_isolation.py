"""사이트 모듈 장애 격리 회귀 테스트 (2026-12-22 #67 장애 후속).

12-22 15:17 KST full 실행은 keywords/daangn.py 한 파일의 문법 오류(운영 Python 3.11)로 main.py
import 단계에서 멈춰 커뮤니티·키워드·뉴스 전체가 수집되지 않았다. 이 테스트는 다음 계약을 고정한다.

- 사이트(스크래퍼·키워드) 모듈의 문법·import·클래스·초기화 오류는 그 소스만 제외한다.
- 제외된 소스는 '수집 실패'(운영 중단 사이트는 skipped)로 남고 나머지는 수집·저장한다.
- 실행은 성공으로 숨기지 않는다: FAILED(종료 1 · 기존 연속 실패 알림 경로) + 결과 파일 load_failed + ::error 주석.
- 키워드 소스의 불러오기 실패는 source 별 장애 알림 대상(_keyword_sources)에 들어간다.

실제 Supabase·외부 사이트는 호출하지 않는다.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as main_module  # noqa: E402
from tests.test_post_save_failure import _posts  # noqa: E402


class _TempModules:
    """임시 디렉터리에 모듈 파일을 만들고 sys.path 에 올린다(테스트 끝에 원복)."""

    def __init__(self, files):
        self.files = files

    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        for name, src in self.files.items():
            with open(os.path.join(self.dir.name, name + ".py"), "w", encoding="utf-8") as f:
                f.write(src)
        sys.path.insert(0, self.dir.name)
        return self

    def __exit__(self, *exc):
        sys.path.remove(self.dir.name)
        for name in self.files:
            sys.modules.pop(name, None)
        self.dir.cleanup()


_GOOD = "class Good:\n    site_id = 'good'\n"


class LoadSourcesTest(unittest.TestCase):
    def test_syntax_error_module_excluded_others_loaded(self):
        with _TempModules({"iso_bad_syntax": "def (:\n", "iso_good": _GOOD}):
            failed = {}
            with self.assertLogs(level="ERROR") as logs:
                loaded = main_module._load_sources(
                    [("bad", "iso_bad_syntax", "X"), ("good", "iso_good", "Good")], failed)
        self.assertEqual([s.site_id for s in loaded], ["good"])
        self.assertEqual(failed, {"bad": "SyntaxError"})
        self.assertIn("[bad] 모듈 불러오기 실패", "\n".join(logs.output))

    def test_import_class_and_init_errors_each_isolated(self):
        files = {
            "iso_bad_import": "import iso_module_that_does_not_exist\n",
            "iso_boom": "class Boom:\n    def __init__(self):\n        raise RuntimeError('init')\n",
            "iso_good": _GOOD,
        }
        with _TempModules(files):
            failed = {}
            with self.assertLogs(level="ERROR"):
                loaded = main_module._load_sources([
                    ("imp", "iso_bad_import", "X"),
                    ("cls", "iso_good", "NoSuchClass"),
                    ("init", "iso_boom", "Boom"),
                    ("good", "iso_good", "Good"),
                ], failed)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(failed, {"imp": "ModuleNotFoundError", "cls": "AttributeError",
                                  "init": "RuntimeError"})

    def test_production_lists_load_cleanly(self):
        # 운영 목록은 지금 모두 불러와진다(불러오기 실패 0).
        self.assertEqual(main_module.SCRAPER_LOAD_FAILED, {})
        self.assertEqual(main_module.KEYWORD_LOAD_FAILED, {})
        self.assertEqual(len(main_module.SCRAPERS), 16)
        self.assertEqual([k.source for k in main_module.KEYWORD_SCRAPERS],
                         ["danawa", "daum", "daangn", "namuwiki", "nate", "msn"])


class RunWithLoadFailureTest(unittest.TestCase):
    def test_full_run_saves_other_sites_and_marks_failed(self):
        ok = MagicMock(); ok.site_id = "clien"; ok.scrape.return_value = _posts(2)
        status = {}
        with patch.dict(main_module.SCRAPER_LOAD_FAILED,
                        {"ygosu": "SyntaxError", "todayhumor": "ImportError"}, clear=True), \
                patch.object(main_module, "SCRAPERS", [ok]), \
                patch.object(main_module, "KEYWORD_SCRAPERS", []), \
                patch.object(main_module, "dedup", side_effect=lambda p: p), \
                patch.object(main_module, "filter_notices", side_effect=lambda p: p), \
                patch.object(main_module, "score_all", side_effect=lambda p: p), \
                patch.object(main_module, "fetch_keyword_updated_at", return_value={}), \
                patch.object(main_module, "upsert_posts", return_value=2) as up, \
                patch.object(main_module, "run_news_briefing") as news:
            self.assertTrue(main_module.run(status))
        up.assert_called_once()
        self.assertEqual(len(up.call_args[0][0]), 2)      # 정상 사이트 글은 저장된다
        news.assert_called_once()                          # 뉴스도 계속 돈다
        self.assertEqual(status, {"ygosu": "failed", "todayhumor": "skipped", "clien": "ok"})


class MainWithKeywordLoadFailureTest(unittest.TestCase):
    def test_failed_not_ok_and_reported(self):
        daum = MagicMock(); daum.source = "daum"; daum.active = True
        daum.scrape.return_value = [{"keyword": "k", "url": "u"}]
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "outcome.json")
            with patch.dict(os.environ, {"CRAWL_OUTCOME_PATH": path}), \
                    patch.dict(main_module.KEYWORD_LOAD_FAILED, {"daangn": "SyntaxError"}, clear=True), \
                    patch.dict(main_module.SCRAPER_LOAD_FAILED, {}, clear=True), \
                    patch.object(main_module, "KEYWORD_SCRAPERS", [daum]), \
                    patch.object(main_module, "fetch_keyword_updated_at",
                                 return_value={"daum": None, "daangn": None}) as prev, \
                    patch.object(main_module, "upsert_keywords", return_value=True), \
                    patch.object(main_module, "run_news_briefing"), \
                    contextlib.redirect_stdout(out), \
                    self.assertLogs(level="INFO") as logs:
                code = main_module._main("news_top_only")
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(code, 1)                           # 코드 결함 — 실행 실패로 드러낸다
        self.assertEqual(data["status"], "FAILED")          # 기존 연속 실패 알림 경로
        self.assertEqual(data["required_save_failed"], [])  # 저장 자체는 실패하지 않았다
        self.assertEqual(data["load_failed"], {"daangn": "SyntaxError"})
        self.assertIn("daangn", data["fetch_failed"])
        self.assertEqual(data["keyword_sources"]["daangn"]["status"], "failed")  # source 별 알림 대상
        self.assertEqual(prev.call_args[0][0], ["daum", "daangn"])
        self.assertIn("::error title=crawler module load failed::daangn:SyntaxError", out.getvalue())
        self.assertIn("모듈 불러오기 실패: daangn:SyntaxError", "\n".join(logs.output))

    def test_down_alert_names_module_failure(self):
        from ops import crawl_alert
        msg = crawl_alert.build_message("DOWN", "FAILED", {"load_failed": {"daangn": "SyntaxError"},
                                        "required_save_failed": [], "failure_kinds": {}},
                                        [("failure", "2026-12-22T06:17:07Z")], "ok", None)
        self.assertIn("이번 실행: 사이트 모듈 불러오기 실패(코드 결함 · 다른 사이트는 수집·저장됨): daangn SyntaxError", msg)
        plain = crawl_alert.build_message("DOWN", "FAILED", {"required_save_failed": ["x"], "failure_kinds": {}},
                                          [], "ok", None)
        self.assertIn("이번 실행: 필수 DB 저장 실패", plain)

    def test_no_load_failure_keeps_ok_and_empty_field(self):
        summary = main_module.summarize_run("full", {"clien": "ok"}, "saved",
                                            [("community_posts", "all", "ok", None)], False)
        self.assertEqual((summary["status"], summary["load_failed"]), ("OK", {}))


if __name__ == "__main__":
    unittest.main()
