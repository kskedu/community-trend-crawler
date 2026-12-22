"""게시글 저장 사유 그림자 집계(2026-12-22 · 관찰 전용) 계약 시험.

- 기존 행 1건은 주 분류 하나에만 들어간다(중복 합산 없음 · 합계 = total).
- 후보 정책 건수는 신규·meta·refresh 를 항상 포함하고, 조회수 미세 변화는 B/C 에서 빠진다.
- 집계를 넣어도 _select_rows_to_write 의 선택 결과는 바뀌지 않는다(저장 동작 불변).
- 집계 중 예외는 저장을 막지 않는다.
실제 Supabase 는 호출하지 않는다.
"""
import os
import sys
import unittest
import unittest.mock
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import supabase as db_supabase  # noqa: E402
from tests.test_posts_changed_only import NOW, _Fake, _old, _row  # noqa: E402


def _ex(*olds):
    return {o["source_url"]: o for o in olds}


class ShadowClassifyTest(unittest.TestCase):
    def test_each_existing_row_counted_once(self):
        base = _row(1)
        rows = [
            _row(1, title="새 제목"),                 # meta
            _row(2, views=11),                        # views_only
            _row(3, upvotes=5),                       # upvotes_only
            _row(4, comments=9),                      # comments_only
            _row(5, views=50, upvotes=4),             # multi
            _row(6, score=31.0),                      # score_only
            _row(7),                                  # refresh
            _row(8),                                  # skip
            _row(9),                                  # new
        ]
        olds = [_old(base, 10)] + [_old(_row(i), 10) for i in range(2, 7)] + [
            _old(_row(7), db_supabase.POST_REFRESH_SECONDS // 60), _old(_row(8), 10)]
        s = db_supabase.shadow_post_save_stats(rows, _ex(*olds), NOW)
        for k in ("meta", "views_only", "upvotes_only", "comments_only", "multi", "score_only", "refresh", "skip", "new"):
            self.assertEqual(s[k], 1, k)
        self.assertEqual(sum(s[k] for k in db_supabase._SHADOW_CLASSES) + s["new"], s["total"])
        self.assertEqual(s["policy_A"], 8)  # skip 만 빠진다 = 현재 동작

    def test_small_view_change_dropped_by_b_and_c(self):
        rows = [_row(1, views=105)]
        s = db_supabase.shadow_post_save_stats(rows, _ex(_old(_row(1, views=100), 10)), NOW)
        self.assertEqual((s["policy_A"], s["policy_B"], s["policy_C"]), (1, 1, 1))  # 1행뿐 → 수집 신호 1행 보장
        rows2 = rows + [_row(2, title="바뀜")]
        s2 = db_supabase.shadow_post_save_stats(rows2, _ex(_old(_row(1, views=100), 10), _old(_row(2), 10)), NOW)
        self.assertEqual((s2["policy_A"], s2["policy_B"], s2["policy_C"]), (2, 1, 1))

    def test_large_view_change_kept(self):
        rows = [_row(1, views=200), _row(2, title="x")]
        s = db_supabase.shadow_post_save_stats(rows, _ex(_old(_row(1, views=100), 10), _old(_row(2), 10)), NOW)
        self.assertEqual((s["policy_B"], s["policy_C"]), (2, 2))

    def test_policy_f_excludes_refresh(self):
        rows = [_row(1), _row(2, title="x")]
        olds = _ex(_old(_row(1), db_supabase.POST_REFRESH_SECONDS // 60), _old(_row(2), 10))
        s = db_supabase.shadow_post_save_stats(rows, olds, NOW)
        self.assertEqual((s["policy_A"], s["policy_F"]), (2, 1))


class ShadowDoesNotChangeSelectionTest(unittest.TestCase):
    def test_selection_unchanged_and_logged(self):
        same, changed, due, new = _row(1), _row(2, views=99), _row(3), _row(4)
        existing = [_old(same, 10), _old(_row(2), 10), _old(due, db_supabase.POST_REFRESH_SECONDS // 60)]
        with self.assertLogs(db_supabase.logger, level="INFO") as cm:
            got = db_supabase._select_rows_to_write(_Fake(existing), [same, changed, due, new], NOW)
        self.assertEqual([r["source_url"] for r in got], [changed["source_url"], due["source_url"], new["source_url"]])
        joined = "\n".join(cm.output)
        self.assertIn("게시글 저장 사유: total=4 new=1", joined)
        self.assertIn("게시글 저장 정책 비교(그림자): A=3", joined)

    def test_shadow_error_does_not_block_save(self):
        rows = [_row(1, views=99), _row(2)]
        existing = [_old(_row(1), 10), _old(_row(2), 10)]
        with unittest.mock.patch.object(db_supabase, "shadow_post_save_stats", side_effect=RuntimeError("x")):
            got = db_supabase._select_rows_to_write(_Fake(existing), rows, NOW)
        self.assertEqual([r["source_url"] for r in got], [rows[0]["source_url"]])



class SimDumpTest(unittest.TestCase):
    def test_dump_written_hashed_and_selection_unchanged(self):
        import json, tempfile
        same, changed, new = _row(1), _row(2, views=99), _row(4)
        existing = [_old(same, 10), _old(_row(2), 10)]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sim.json")
            with unittest.mock.patch.dict(os.environ, {"CRAWL_SIM_DUMP_PATH": path}):
                got = db_supabase._select_rows_to_write(_Fake(existing), [same, changed, new], NOW,
                                                        {new["source_url"]: "2026-12-22T10:00:00+09:00"})
            doc = json.load(open(path, encoding="utf-8"))
        self.assertEqual([r["source_url"] for r in got], [changed["source_url"], new["source_url"]])
        self.assertEqual(len(doc["rows"]), 3)
        self.assertEqual(len(doc["existing"]), 2)
        self.assertEqual(doc["rows"][1]["vw"], 99)
        self.assertEqual(doc["rows"][2]["posted_at"], "2026-12-22T10:00:00+09:00")
        self.assertIsNone(doc["rows"][0]["posted_at"])
        raw = json.dumps(doc, ensure_ascii=False)
        self.assertNotIn(same["source_url"], raw)   # URL·제목 원문은 남기지 않는다
        self.assertNotIn(same["title"], raw)
        self.assertIn(doc["rows"][0]["u"], doc["existing"])  # 같은 해시로 기존 값과 짝지어진다

    def test_no_env_no_file_and_error_does_not_block(self):
        rows = [_row(1, views=99)]
        existing = [_old(_row(1), 10)]
        with unittest.mock.patch.dict(os.environ, {"CRAWL_SIM_DUMP_PATH": "/nonexistent-dir/x/sim.json"}):
            got = db_supabase._select_rows_to_write(_Fake(existing), rows, NOW)
        self.assertEqual(len(got), 1)

if __name__ == "__main__":
    unittest.main()
