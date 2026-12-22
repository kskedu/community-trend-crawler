"""커뮤니티 사이트별 장시간 장애 알림(ops/crawl_alert.py site_alerts·fetch_prev_streak·run) · main.summarize_run site_status.

실제 GitHub·Telegram 호출 없음 — _gh_get·urlopen·send_telegram 을 바꾼다.
"""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from email.message import Message
from unittest.mock import patch

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as main_module
from ops import crawl_alert as ca

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GH_TOKEN = "ghs_SITE_ALERT_TEST_ONLY"
TG_TOKEN = "123:TG_SITE_ALERT_TEST_ONLY"


def ss(**kw):
    return dict(kw)


class SiteAlertsPureTest(unittest.TestCase):
    def test_down_once_when_streak_reaches_three(self):
        streak = {}
        sent = []
        for _ in range(6):
            alerts, streak = ca.site_alerts({"a": "failed"}, streak)
            sent += alerts
        self.assertEqual(sent, [("a", "DOWN")], "3회째에 1번만")
        self.assertEqual(streak["a"], 6)

    def test_recovered_once_after_streak_three_or_more(self):
        alerts, st = ca.site_alerts({"a": "ok"}, {"a": 5})
        self.assertEqual((alerts, st), ([("a", "RECOVERED")], {"a": 0}))
        alerts, st = ca.site_alerts({"a": "ok"}, {"a": 2})
        self.assertEqual((alerts, st), ([], {"a": 0}), "2회 실패 뒤 성공은 알리지 않는다")
        alerts, _ = ca.site_alerts({"a": "ok"}, st)
        self.assertEqual(alerts, [])

    def test_skipped_and_absent_keep_streak(self):
        alerts, st = ca.site_alerts({"a": "skipped"}, {"a": 2})
        self.assertEqual((alerts, st), ([], {"a": 2}), "의도된 중단은 실패도 성공도 아니다")
        alerts, st = ca.site_alerts({"b": "ok"}, {"a": 2})
        self.assertEqual(st, {"a": 2, "b": 0}, "이번에 없는 사이트(news_top_only 등)는 그대로")
        alerts, st = ca.site_alerts({"a": "failed"}, {"a": 2})
        self.assertEqual(alerts, [("a", "DOWN")], "skipped 를 사이에 두고도 이어서 센다")

    def test_restart_when_previous_unknown_never_loses_alert(self):
        # 직전 기록을 계속 못 읽어도(None) 1부터 다시 세어 3번째 실행에서 장애 알림이 간다
        st = None
        alerts, st = ca.site_alerts({"a": "failed"}, st)
        self.assertEqual(st, {"a": 1})
        alerts, st = ca.site_alerts({"a": "failed"}, st)
        alerts, st = ca.site_alerts({"a": "failed"}, st)
        self.assertEqual(alerts, [("a", "DOWN")])
        # 기록 유실 뒤 다시 세기 → 최대 1회 중복(누락보다 중복)
        alerts, _ = ca.site_alerts({"a": "failed"}, None)
        self.assertEqual(alerts, [])
        # 근거 없는 복구는 보내지 않는다
        self.assertEqual(ca.site_alerts({"a": "ok"}, None)[0], [])

    def test_bad_previous_values_are_zero(self):
        alerts, st = ca.site_alerts({"a": "failed"}, {"a": "x", "b": -3})
        self.assertEqual(st, {"a": 1, "b": 0})
        self.assertEqual(ca.site_alerts(None, {"a": 1}), ([], {"a": 1}))

    def test_message_labels_and_no_auto_hide(self):
        msg = ca.build_site_message([("82cook", "DOWN"), ("instiz", "RECOVERED")], "https://run")
        self.assertIn("82쿡", msg)
        self.assertIn("인스티즈", msg)
        self.assertIn("3회 연속 실패", msg)
        self.assertIn("메뉴 자동 숨김 없음", msg)
        self.assertTrue(msg.endswith("https://run"))


def _zip(doc):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("site-streak.json", json.dumps(doc))
    return buf.getvalue()


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _art(i, run_id, branch="main", created=None, expired=False):
    return {"id": i, "expired": expired, "created_at": created or f"2026-12-22T0{i}:17:00Z",
            "archive_download_url": f"https://api.github.com/a/{i}/zip",
            "workflow_run": {"id": run_id, "head_branch": branch}}


class FetchPrevStreakTest(unittest.TestCase):
    def _go(self, arts, docs, current=100):
        calls = []

        def gh_get(url, token, follow=True):
            calls.append((url, follow))
            self.assertEqual(token, GH_TOKEN)
            if "/actions/artifacts?" in url:
                return _Resp(json.dumps({"artifacts": arts}).encode())
            i = int(url.split("/a/")[1].split("/")[0])
            self.assertFalse(follow, "zip 은 302 를 따라가지 않는다(인증 헤더가 저장소 주소로 가지 않게)")
            h = Message()
            h["Location"] = f"https://blob.invalid/{i}"
            raise urllib.error.HTTPError(url, 302, "Found", h, None)

        def urlopen(url, timeout=None):
            self.assertIsInstance(url, str, "저장소 주소는 인증 헤더 없이(문자열 URL) 받는다")
            return _Resp(_zip(docs[int(url.rsplit("/", 1)[1])]))

        with patch.object(ca, "_gh_get", side_effect=gh_get), \
             patch.object(ca.urllib.request, "urlopen", side_effect=urlopen):
            return ca.fetch_prev_streak("https://api.github.com", "o/r", GH_TOKEN, current, "main"), calls

    def test_latest_main_excluding_current_expired_other_branch(self):
        arts = [_art(1, 91), _art(4, 94), _art(2, 92), _art(5, 100), _art(6, 95, branch="feat"),
                _art(7, 96, expired=True)]
        docs = {i: {"streak": {"a": i}} for i in range(1, 8)}
        out, calls = self._go(arts, docs)
        self.assertEqual(out, {"a": 4}, "main · 현재 실행 아님 · 만료 아님 중 최신 1개")
        self.assertIn("name=crawl-site-streak", calls[0][0])
        self.assertEqual(len(calls), 2, "목록 1회 + zip 1개")

    def test_no_previous_or_bad_doc_raise(self):
        with self.assertRaises(ca.HistoryError):
            self._go([_art(5, 100)], {})
        with self.assertRaises(ca.HistoryError):
            self._go([_art(1, 91)], {1: {"nope": 1}})

    def test_errors_raise_history_error(self):
        def boom(*a, **k):
            raise urllib.error.URLError("down")
        with patch.object(ca, "_gh_get", side_effect=boom):
            with self.assertRaises(ca.HistoryError):
                ca.fetch_prev_streak("https://api.github.com", "o/r", GH_TOKEN, 100, "main")
        with patch.object(ca, "_gh_get", return_value=_Resp(b'{"x":1}')):
            with self.assertRaises(ca.HistoryError):
                ca.fetch_prev_streak("https://api.github.com", "o/r", GH_TOKEN, 100, "main")

    def test_bad_zip_raises(self):
        def gh_get(url, token, follow=True):
            if "/actions/artifacts?" in url:
                return _Resp(json.dumps({"artifacts": [_art(1, 91)]}).encode())
            return _Resp(b"not a zip")
        with patch.object(ca, "_gh_get", side_effect=gh_get):
            with self.assertRaises(ca.HistoryError):
                ca.fetch_prev_streak("https://api.github.com", "o/r", GH_TOKEN, 100, "main")


class RunSiteAlertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "o.json")
        self.streak_path = os.path.join(self.tmp.name, "site-streak.json")

    def _run(self, outcome, prev, branch="main", hist_exc=None, tg=True):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(outcome, f)
        env = {"CRAWL_OUTCOME_PATH": self.path, "CRAWL_STEP_OUTCOME": "success", "GITHUB_RUN_ID": "100",
               "GITHUB_REF_NAME": branch, "GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": GH_TOKEN,
               "TELEGRAM_BOT_TOKEN": TG_TOKEN, "TELEGRAM_CHAT_ID": "1", "CRAWL_SITE_STREAK_PATH": self.streak_path}
        sent, hist_calls = [], []

        def fps(*a):
            hist_calls.append(a)
            if hist_exc:
                raise hist_exc
            return prev

        with patch.object(ca, "fetch_runs", return_value=[{"id": 100, "status": "in_progress", "head_branch": branch,
                                                           "created_at": "2026-12-22T08:17:00Z"}]), \
             patch.object(ca, "fetch_prev_streak", side_effect=fps), \
             patch.object(ca, "send_telegram", side_effect=lambda t, c, m: sent.append(m) or tg), \
             patch("builtins.print") as pr:
            r = ca.run(env)
        printed = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
        saved = None
        if os.path.exists(self.streak_path):
            with open(self.streak_path, encoding="utf-8") as f:
                saved = json.load(f)
        return r, sent, hist_calls, printed, saved

    def _mk_outcome(self, site_status, mode="full"):
        return {"mode": mode, "status": "PARTIAL", "required_saves_ok": 5, "required_save_failed": [],
                "fetch_failed": [], "keyword_sources": {}, "site_status": site_status}

    def test_down_sent_once_streak_saved_and_warning(self):
        r, sent, hc, printed, saved = self._run(self._mk_outcome({"82cook": "failed", "clien": "ok"}),
                                                {"82cook": 2, "clien": 0})
        self.assertEqual(r["site_alerts"], [("82cook", "DOWN")])
        self.assertEqual(len(sent), 1)
        self.assertIn("82쿡", sent[0])
        self.assertEqual(saved["streak"], {"82cook": 3, "clien": 0})
        self.assertIn("::warning title=community sites failed::82cook", printed)
        self.assertEqual(hc[0][3], 100)

    def test_history_failure_restarts_and_warns(self):
        r, sent, _, printed, saved = self._run(self._mk_outcome({"82cook": "failed"}), None,
                                               hist_exc=ca.HistoryError("x"))
        self.assertEqual(sent, [])
        self.assertTrue(r["site_reason"].startswith("streak_restart"))
        self.assertEqual(saved["streak"], {"82cook": 1}, "다시 센 값을 남겨 다음 실행이 이어 간다")
        self.assertIn("site streak restarted", printed)

    def test_not_main_or_no_sites_skips(self):
        _, sent, hc, _, saved = self._run(self._mk_outcome({"a": "failed"}), {"a": 2}, branch="feat")
        self.assertEqual((sent, hc, saved), ([], [], None))
        _, sent, hc, _, saved = self._run(self._mk_outcome({}, mode="news_top_only"), {"a": 2})
        self.assertEqual((sent, hc, saved), ([], [], None), "사이트를 수집하지 않은 실행은 횟수를 건드리지 않는다")

    def test_undelivered_warns(self):
        _, _, _, printed, _ = self._run(self._mk_outcome({"a": "ok"}), {"a": 4}, tg=False)
        self.assertIn("site alert not delivered", printed)


class SummarizeSiteStatusTest(unittest.TestCase):
    def test_site_status_only_listed_sites(self):
        s = main_module.summarize_run("full", {"clien": "ok", "82cook": "failed", "daum": "ok", "todayhumor": "skipped"},
                                      "saved", [], False, site_ids=("clien", "82cook", "todayhumor", "instiz"))
        self.assertEqual(s["site_status"], {"82cook": "failed", "clien": "ok", "todayhumor": "skipped"})
        self.assertEqual(s["status"], "PARTIAL", "판정은 그대로")
        self.assertEqual(main_module.summarize_run("full", {}, "saved", [], False)["site_status"], {})

    def test_community_ids_cover_scrapers(self):
        self.assertEqual(len(main_module.COMMUNITY_SITE_IDS), 16)
        self.assertIn("82cook", main_module.COMMUNITY_SITE_IDS)
        self.assertNotIn("daum", main_module.COMMUNITY_SITE_IDS)
        self.assertEqual(set(main_module.COMMUNITY_SITE_IDS) - set(ca.SITE_LABELS), set(), "알림 문구 이름 누락")

    def test_main_passes_site_ids_only_for_full(self):
        seen = []
        real = main_module.summarize_run

        def spy(*a, **k):
            seen.append(k.get("site_ids"))
            return real(*a, **k)

        with patch.object(main_module, "summarize_run", side_effect=spy), \
             patch.object(main_module, "run", return_value=True), \
             patch.object(main_module, "_collect_keyword_caches"), \
             patch.object(main_module, "run_news_briefing"), \
             patch.object(main_module, "_emit_run_summary"):
            for mode in ("full", "news_top_only"):
                try:
                    main_module._main(mode)
                except SystemExit:
                    pass
        self.assertEqual(seen[0], main_module.COMMUNITY_SITE_IDS)
        self.assertEqual(seen[1], ())


class WorkflowUploadTest(unittest.TestCase):
    def test_streak_uploaded_after_alert_same_path(self):
        with open(os.path.join(ROOT, ".github/workflows/crawl.yml"), encoding="utf-8") as f:
            steps = yaml.safe_load(f)["jobs"]["crawl"]["steps"]
        names = [s.get("name") for s in steps]
        alert = steps[names.index("Alert on repeated DB save failure")]
        up = steps[names.index("Upload site failure streak")]
        self.assertGreater(names.index("Upload site failure streak"), names.index("Alert on repeated DB save failure"))
        self.assertEqual(up["with"]["name"], ca.SITE_ARTIFACT)
        self.assertEqual(up["with"]["path"], alert["env"]["CRAWL_SITE_STREAK_PATH"])
        self.assertIn("RUN_MODE == 'full'", up["if"])
        self.assertIn("always()", up["if"])
        self.assertTrue(up["continue-on-error"])
        self.assertEqual(up["with"]["retention-days"], 2)


if __name__ == "__main__":
    unittest.main()
