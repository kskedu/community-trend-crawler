"""변경 없는 게시글 재기록 생략(DB Disk I/O · 2026-12-17) 계약 시험.

- 신규·비교 값 변경·갱신 주기(POST_REFRESH_SECONDS) 도달 행만 쓴다.
- created_at(스크래퍼 now())·content 차이는 재기록 사유가 아니다.
- 남는 행이 0 이면 점수 1위 1행은 쓴다(healthcheck 수집 신호).
- 기존 행 조회가 실패하면 전부 쓴다(기존 동작).
실제 Supabase 는 호출하지 않는다(fake client).
"""
import os
import sys
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import supabase as db_supabase  # noqa: E402

NOW = datetime(2026, 12, 17, 4, 17, 0, tzinfo=timezone.utc)


def _row(i, views=10, score=30.0, **kw):
    r = {
        "title": f"제목 {i}", "source_url": f"https://example.test/p/{i}", "source_site": "clien",
        "content": "본문", "image_url": None, "upvotes": 1, "comments": 2, "views": views,
        "score": score, "created_at": NOW.isoformat(), "collected_at": NOW.isoformat(),
    }
    r.update(kw)
    return r


def _old(row, minutes_ago, **kw):
    # 운영 행처럼: 비교 값은 같고 created_at·content 는 이전 실행 값(다름)
    o = {k: row[k] for k in ("source_url", "title", "source_site", "image_url", "upvotes", "comments", "views", "score")}
    o["created_at"] = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    o["content"] = "이전 본문"
    o["collected_at"] = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    o.update(kw)
    return o


class _Res:
    def __init__(self, data):
        self.data = data


class _Fake:
    def __init__(self, existing, fail=False):
        self.existing = {r["source_url"]: r for r in existing}
        self.fail = fail
        self.selects = 0
        self._urls = None

    def table(self, name):
        assert name == "community_posts"
        return self

    def select(self, cols):
        return self

    def in_(self, col, urls):
        assert col == "source_url"
        self._urls = list(urls)
        return self

    def execute(self):
        self.selects += 1
        if self.fail:
            raise RuntimeError("lookup down")
        return _Res([self.existing[u] for u in self._urls if u in self.existing])


class SelectRowsToWriteTest(unittest.TestCase):
    def setUp(self):
        db_supabase.ledger.reset()

    def tearDown(self):
        db_supabase.ledger.reset()

    def _urls(self, rows):
        return [r["source_url"] for r in rows]

    def test_new_changed_and_due_rows_only(self):
        same = _row(1)
        changed = _row(2, views=99, score=40.0)
        due = _row(3)
        new = _row(4)
        fake = _Fake([
            _old(same, 50),
            _old(changed, 50, views=10, score=30.0),
            _old(due, db_supabase.POST_REFRESH_SECONDS // 60),
        ])
        got = db_supabase._select_rows_to_write(fake, [same, changed, due, new], NOW)
        self.assertEqual(self._urls(got), self._urls([changed, due, new]))

    def test_created_at_and_content_differences_are_ignored(self):
        r = _row(1, created_at=(NOW + timedelta(minutes=5)).isoformat(), content="바뀐 본문")
        fake = _Fake([_old(r, 30)])
        other = _row(2, score=99.0)
        fake.existing[other["source_url"]] = _old(other, 30)
        got = db_supabase._select_rows_to_write(fake, [r, other], NOW)
        # 둘 다 변경 없음 → 수집 신호용 점수 1위 1행만
        self.assertEqual(self._urls(got), [other["source_url"]])

    def test_no_change_still_writes_one_signal_row(self):
        rows = [_row(i, score=float(i)) for i in range(5)]
        fake = _Fake([_old(r, 10) for r in rows])
        got = db_supabase._select_rows_to_write(fake, rows, NOW)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["source_url"], rows[4]["source_url"])

    def test_numeric_equivalence(self):
        r = _row(1, views=10, score=30.0)
        fake = _Fake([_old(r, 10, views="10", score=30.004)])
        other = _row(2, views=11)
        fake.existing[other["source_url"]] = _old(other, 10, views=10)
        got = db_supabase._select_rows_to_write(fake, [r, other], NOW)
        self.assertEqual(self._urls(got), [other["source_url"]])

    def test_lookup_failure_writes_everything(self):
        rows = [_row(i) for i in range(3)]
        got = db_supabase._select_rows_to_write(_Fake([], fail=True), rows, NOW)
        self.assertEqual(got, rows)

    def test_missing_or_bad_collected_at_is_rewritten(self):
        a, b = _row(1), _row(2)
        fake = _Fake([_old(a, 10, collected_at=None), _old(b, 10, collected_at="garbage")])
        got = db_supabase._select_rows_to_write(fake, [a, b], NOW)
        self.assertEqual(self._urls(got), self._urls([a, b]))

    def test_lookup_is_chunked(self):
        n = db_supabase._POST_LOOKUP_CHUNK * 2 + 1
        rows = [_row(i) for i in range(n)]
        fake = _Fake([])
        got = db_supabase._select_rows_to_write(fake, rows, NOW)
        self.assertEqual(fake.selects, 3)
        self.assertEqual(len(got), n)

    def test_db_unavailable_skips_lookup(self):
        with unittest.mock.patch.object(type(db_supabase.ledger), "db_unavailable",
                                        new_callable=unittest.mock.PropertyMock, return_value=True):
            rows = [_row(1)]
            fake = _Fake([], fail=True)
            self.assertEqual(db_supabase._select_rows_to_write(fake, rows, NOW), rows)
            self.assertEqual(fake.selects, 0)

    def test_refresh_window_keeps_rows_inside_three_hour_range(self):
        # 매시 실행에서 갱신 주기 안이면 건너뛰고, 다음 실행(약 2시간)에 다시 쓴다 → 3시간 창 안.
        self.assertLess(db_supabase.POST_REFRESH_SECONDS, 2 * 3600)
        self.assertGreater(db_supabase.POST_REFRESH_SECONDS, 3600)


if __name__ == "__main__":
    unittest.main()
