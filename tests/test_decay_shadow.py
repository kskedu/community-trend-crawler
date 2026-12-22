"""시간 감쇠 그림자 비교(2026-12-22 · 관찰 전용) 계약 시험.

- posted_at 은 DB 로 보내지 않는다(upsert 행에 키 없음) · 점수·저장 대상 불변.
- 감쇠 적용 상위 겹침·다음 1시간 구간 전환·7일 초과 건수를 센다.
- 집계 예외는 저장을 막지 않는다.
"""
import os
import sys
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import supabase as db_supabase  # noqa: E402
from models import Post  # noqa: E402

NOW = datetime(2026, 12, 22, 2, 17, tzinfo=timezone.utc)


def _p(i, score, hours=None):
    return Post(title=f"제목 {i}", source_url=f"https://example.test/{i}", source_site="clien", score=score,
                created_at=NOW, posted_at=(NOW - timedelta(hours=hours)) if hours is not None else None)


class DecayShadowStatsTest(unittest.TestCase):
    def test_old_high_score_drops_out_of_top(self):
        posts = [_p(1, 1000, hours=24 * 30), _p(2, 500, hours=0.5), _p(3, 400, hours=0.5)]
        s = db_supabase.shadow_decay_stats(posts, NOW, top_n=2)
        self.assertEqual(s["top_overlap"], 1)       # 30일 전 1000점 글이 상위 2에서 빠진다
        self.assertEqual(s["older_7d"], 1)
        self.assertEqual(s["posted_at"], 3)

    def test_missing_posted_at_counts_as_fresh(self):
        posts = [_p(1, 100), _p(2, 90, hours=30)]
        s = db_supabase.shadow_decay_stats(posts, NOW, top_n=1)
        self.assertEqual(s["top_overlap"], 1)
        self.assertEqual(s["posted_at"], 1)

    def test_cross_next_hour(self):
        posts = [_p(1, 10, hours=0.5), _p(2, 10, hours=5.5), _p(3, 10, hours=3)]
        s = db_supabase.shadow_decay_stats(posts, NOW)
        self.assertEqual(s["cross_next_hour"], 2)   # 0.5h→1.5h(1→6 구간) · 5.5h→6.5h(6→12) · 3h 는 그대로


class UpsertUnchangedTest(unittest.TestCase):
    def _run(self, posts):
        sent = {}

        class _Q:
            def upsert(self, rows, **kw):
                sent["rows"] = rows
                return self

            def execute(self):
                return type("R", (), {"data": sent["rows"], "count": len(sent["rows"])})()

        class _C:
            def table(self, name):
                return _Q()

        with unittest.mock.patch.object(db_supabase, "get_client", return_value=_C()), \
                unittest.mock.patch.object(db_supabase, "_select_rows_to_write", side_effect=lambda c, rows, now, *a: rows):
            with self.assertLogs(db_supabase.logger, level="INFO") as cm:
                n = db_supabase.upsert_posts(posts)
        return n, sent["rows"], "\n".join(cm.output)

    def test_posted_at_not_sent_and_logged(self):
        n, rows, log = self._run([_p(1, 10, hours=2), _p(2, 5)])
        self.assertEqual(n, 2)
        self.assertTrue(all("posted_at" not in r for r in rows))
        self.assertEqual([r["score"] for r in rows], [10, 5])
        self.assertIn("시간 감쇠 비교(그림자): total=2 posted_at=1", log)

    def test_shadow_error_does_not_block(self):
        with unittest.mock.patch.object(db_supabase, "shadow_decay_stats", side_effect=RuntimeError("x")):
            n, rows, log = self._run([_p(1, 10, hours=2)])
        self.assertEqual(n, 1)
        self.assertIn("시간 감쇠 비교 생략", log)


if __name__ == "__main__":
    unittest.main()
