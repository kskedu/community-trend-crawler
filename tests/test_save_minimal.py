"""저장 최소화 M(COMMUNITY_SAVE_MINIMAL · 기본 꺼짐) 계약 시험.

방법: 같은 수집 결과·같은 시각으로 두 세계를 나란히 돌린다 — A(지금 정책)와 M(최소 저장). 둘 다 실제 `main.run` →
`upsert_posts` → `run_publish` 를 거치고 DB(PostgREST 대역)와 저장소(임시 폴더)만 각자 가진다.
- 게시 결과: M 세계의 공개 파일이 A 세계와 바이트까지 같다(수치·순서·collected_at).
- 저장: 신규·제목·이미지·사이트·URL 변경과 110분 갱신은 쓰고, 수치만 바뀐 글은 미룬다. DB collected_at 은 3시간 창 안에 남는다.
- 되돌아가기: 게시기 꺼짐·상태 없음이면 지금 정책 + 경고 1줄, 게시·상태 저장 실패면 그 실행 안에서 미룬 행을 저장한다.
- 꺼짐: DB 요청·저장 행·로그가 M 코드가 없는 것과 같다.
실제 Supabase·R2 는 호출하지 않는다.
"""
import contextlib
import copy
import datetime as dt
import json
import logging
import os
import random
import re
import sys
import tempfile
import types
import unittest
import unittest.mock as um
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
from db import supabase as dbs  # noqa: E402
from models import Post  # noqa: E402
from publisher import public_cache as pc  # noqa: E402

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 23, 5, 17, 0, 123400, tzinfo=UTC)
HOUR = dt.timedelta(hours=1)
REV1, REV2 = "1" * 16, "2" * 16
SITES = ("clien", "ruliweb", "theqoo")
STATE = "community/v1/state/state.json"


class DB:
    """PostgREST 대역: in_ 조회 · gte 키셋 조회 · upsert(보낸 열만 덮어씀 · id 는 DB 가 만든다)."""

    def __init__(self):
        self.rows, self.log = {}, []
        self.fail_upsert_at = None              # 이 번호(1부터)의 upsert 를 실패시킨다
        self.fail_lookup = False
        self.upserts = 0

    def table(self, name):
        assert name == "community_posts"
        return _Q(self)


class _Q:
    def __init__(self, db):
        self.db, self.cols, self.urls, self.since, self.cur, self.lim, self.up = db, None, None, None, None, None, None

    def select(self, cols):
        self.cols = cols.split(","); return self

    def in_(self, col, urls):
        assert col == "source_url"
        self.urls = list(urls); return self

    def gte(self, col, v):
        assert col == "collected_at"
        self.since = pc._ts(v); return self

    def or_(self, expr):
        m = re.match(r'^collected_at\.lt\."([^"]+)",and\(collected_at\.eq\."\1",id\.lt\.([0-9a-f-]+)\)$', expr)
        self.cur = (pc._ts(m[1]), m[2]); return self

    def order(self, *a, **k):
        return self

    def limit(self, n):
        self.lim = n; return self

    def upsert(self, rows, on_conflict, count, returning):
        assert on_conflict == "source_url"
        self.up = copy.deepcopy(rows); return self

    def execute(self):
        db = self.db
        if self.up is not None:
            db.upserts += 1
            db.log.append(("upsert", self.up))
            if db.upserts == db.fail_upsert_at:
                raise RuntimeError("db write down")
            for r in self.up:
                old = db.rows.setdefault(r["source_url"], {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, r["source_url"]))})
                old.update(r, created_at=pc._pg_ts(r["created_at"]), collected_at=pc._pg_ts(r["collected_at"]))
                old["score"] = int(r["score"]) if float(r["score"]).is_integer() else r["score"]
            return types.SimpleNamespace(count=len(self.up), data=None)
        if self.urls is not None:
            db.log.append(("lookup", self.cols, self.urls))
            if db.fail_lookup:
                raise RuntimeError("lookup down")
            rows = [db.rows[u] for u in self.urls if u in db.rows]
        else:
            db.log.append(("read", self.since, self.cur))
            key = lambda r: (pc._ts(r["collected_at"]), r["id"])                # noqa: E731
            rows = sorted((r for r in db.rows.values() if key(r)[0] >= self.since and (not self.cur or key(r) < self.cur)),
                          key=key, reverse=True)[:self.lim]
        return types.SimpleNamespace(data=[{k: r.get(k) for k in self.cols} for r in rows])


class Clock(dt.datetime):
    current = T0

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


class World:
    def __init__(self, minimal, publisher=True):
        self.db = DB()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {}
        if publisher:
            self.env.update(PUBLIC_CACHE_ENABLED="1", PUBLIC_CACHE_STORE=f"local:{self.tmp.name}")
        if minimal:
            self.env["COMMUNITY_SAVE_MINIMAL"] = "1"
        self.logs = []
        self.store = pc.LocalStore(self.tmp.name)

    def run(self, posts, now, blocked=lambda t: False, rules=REV1, fail=None):
        """실행 1회. fail: None | 'publish'(업로드 실패) | 'state'(상태 저장만 실패). 반환 = main.run 의 성공 여부."""
        real_put = pc.LocalStore.put

        def put(store, key, data, cc):
            if (fail == "state" and key == STATE) or (fail == "publish" and "/v/" in key):
                raise IOError("put failed")
            return real_put(store, key, data, cc)

        class S:
            site_id = "all"
            def scrape(self):                                                   # noqa: E301
                return copy.deepcopy(posts)
        Clock.current = now
        dbs.ledger.reset()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PUBLIC_CACHE", "R2_", "COMMUNITY_SAVE", "CRAWL_"))}
        h = _Capture(self.logs)
        root = logging.getLogger()
        handlers, root.handlers = root.handlers, [h]
        try:
            with contextlib.ExitStack() as cx:
                for p in (
                    um.patch.dict(os.environ, {**env, **self.env}, clear=True),
                    um.patch.object(main, "SCRAPERS", [S()]), um.patch.object(main, "SCRAPER_LOAD_FAILED", {}),
                    um.patch.object(main, "PAUSED_SCRAPERS", {}),
                    um.patch.object(main, "score_all", lambda ps: sorted(ps, key=lambda p: p.score, reverse=True)),
                    um.patch.object(main, "filter_notices", lambda ps: [p for p in ps if not blocked(p.title)]),
                    um.patch.object(main, "is_noise", blocked), um.patch.object(main, "rules_rev", lambda: rules),
                    um.patch.object(main, "get_client", lambda: self.db), um.patch.object(dbs, "get_client", lambda: self.db),
                    um.patch.object(main, "_collect_keyword_caches"), um.patch.object(main, "run_news_briefing"),
                    um.patch.object(dbs, "datetime", Clock),
                    um.patch.object(pc, "_dt", types.SimpleNamespace(datetime=Clock, timedelta=dt.timedelta, timezone=dt.timezone)),
                    um.patch.object(pc.LocalStore, "put", put),
                ):
                    cx.enter_context(p)
                return main.run({})
        finally:
            root.handlers = handlers
            dbs.ledger.reset()

    def files(self):
        p = json.loads(self.store.get("community/v1/latest.json"))
        return {n: self.store.get(m["key"]) for n, m in p["files"].items()}

    def state(self):
        return json.loads(self.store.get(STATE))

    def written(self):
        return [r["source_url"] for op in self.db.log if op[0] == "upsert" for r in op[1]]


class _Capture(logging.Handler):
    def __init__(self, out):
        super().__init__(level=logging.INFO)
        self.out = out

    def emit(self, r):
        self.out.append((r.levelname, r.getMessage()))


def post(i, now, site="clien", up=1, cm=2, vw=10, sc=30.0, title=None, url=None, img=None):
    return Post(title=title or f"충분히 긴 제목 {i}", source_url=url or f"https://example.test/p/{i}", source_site=site,
                content="본문", image_url=img, upvotes=up, comments=cm, views=vw, score=sc,
                created_at=now.astimezone(UTC).replace(tzinfo=None))


class Feed:
    """시간에 따라 바뀌는 인기 목록: 새 글이 들어오고, 수치가 늘거나 그대로이고, 목록에서 빠졌다가 가끔 돌아온다."""

    def __init__(self, seed):
        self.r, self.items, self.n = random.Random(seed), {}, 0

    def step(self, now, down=()):
        r = self.r
        for _ in range(r.randint(1, 4)):
            self.n += 1
            self.items[self.n] = dict(site=SITES[self.n % 3], up=r.randint(0, 5), cm=r.randint(0, 5), vw=r.randint(0, 90), title=None, img=None)
        out = []
        for i, x in list(self.items.items()):
            age = self.n - i
            if r.random() < (0.05 if age < 40 else 0.85):
                continue
            k = r.random()
            if k < 0.6:
                x["vw"] += r.randint(1, 40)
                x["cm"] += r.randint(0, 2)
            elif k < 0.63:
                x["title"] = f"바뀐 충분히 긴 제목 {i} {r.randint(1, 999)}"
            elif k < 0.66:
                x["img"] = f"https://img.example.test/{i}-{r.randint(1, 9)}.jpg"
            if x["site"] in down:
                continue
            out.append(post(i, now, **{**x, "sc": round(x["up"] * 3 + x["cm"] * 2 + x["vw"] * 0.1, 2)}))
        return out


class Base(unittest.TestCase):
    def setUp(self):
        self.a, self.m = World(False), World(True)
        self.addCleanup(self.a.tmp.cleanup)
        self.addCleanup(self.m.tmp.cleanup)

    def both(self, posts, now, **kw):
        self.assertTrue(self.a.run(posts, now, **kw))
        self.assertTrue(self.m.run(posts, now, **kw))

    def same(self, msg=""):
        fa, fm = self.a.files(), self.m.files()
        self.assertEqual(set(fa), set(fm), msg)
        for n in fa:
            if fa[n] != fm[n]:
                self.assertEqual(json.loads(fm[n]), json.loads(fa[n]), f"{msg} {n}")
                self.assertEqual(fm[n], fa[n], f"{msg} {n} 바이트")

    def minutes_behind(self, now):
        """M 세계 DB 의 collected_at 이 A 세계보다 늦은 최대 분."""
        return max((pc._ts(r["collected_at"]) - pc._ts(self.m.db.rows[u]["collected_at"])).total_seconds() / 60
                   for u, r in self.a.db.rows.items())


class SameResult(Base):
    def test_eight_days_hourly_identical_and_fewer_writes(self):
        feed, clock = Feed(1), T0
        for k in range(24 * 8):                                              # 하루 1회 전체 읽기 · 7일 경과까지 지난다
            down = ("clien",) if k % 11 in (3, 4, 5, 6) else ()               # 일부 사이트 실패(4시간 연속 포함)
            posts = feed.step(clock, down)
            self.both(posts, clock)
            self.same(f"{k}회")
            self.assertLess(self.minutes_behind(clock), 110)
            clock += HOUR + dt.timedelta(seconds=feed.r.randint(-70, 70))
        a, m = len(self.a.written()), len(self.m.written())
        self.assertLess(m, a * 0.9)
        self.assertFalse([x for x in self.m.logs if "미룬" in x[1]])           # 정상 게시에서는 미룬 행을 쓰지 않는다

    def test_numbers_only_change_not_written_but_published(self):
        p = [post(1, T0, vw=10, sc=30.0), post(2, T0, vw=20, sc=20.0)]
        self.both(p, T0)
        t = T0 + HOUR
        self.m.db.log.clear()
        self.both([post(1, t, vw=10, sc=30.0), post(2, t, vw=900, cm=50, sc=99.5), post(3, t)], t)
        self.assertEqual(self.m.written(), ["https://example.test/p/3"])
        f = json.loads(self.m.files()["w3h/all"])
        top = f["posts"][f["order"]["score"][0]]
        self.assertEqual((top["source_url"], top["views"], top["comments"], top["score"]), ("https://example.test/p/2", 900, 50, 99.5))
        self.same()

    def test_vanished_post_keeps_last_seen_numbers_after_daily_full_read(self):
        """목록에서 빠진 글: 마지막에 본 수치가 DB 에 없어도 하루 1회 전체 읽기 뒤까지 이어진다."""
        self.both([post(1, T0), post(2, T0, sc=99.0)], T0)
        t = T0 + HOUR
        self.both([post(1, t, vw=777, sc=77.7), post(2, t, sc=99.0)], t)
        self.assertEqual(self.m.db.rows["https://example.test/p/1"]["views"], 10)
        for k in range(2, 27):
            t = T0 + HOUR * k
            self.both([post(2, t, vw=k, sc=99.0)], t)
            self.same(f"{k}")
        self.assertIn(777, [p["views"] for p in json.loads(self.m.files()["w7d/all"])["posts"]])
        self.assertGreater(pc._ts(self.m.state()["full_at"]), T0)             # 전체 읽기를 실제로 지났다

    def test_seven_day_edge_with_lagging_db_time(self):
        """DB collected_at 이 늦어 7일 밖으로 보이는 글도 마지막에 본 시각이 7일 안이면 전체 읽기에서 남는다."""
        self.both([post(1, T0), post(2, T0, sc=99.0)], T0)
        t1 = T0 + HOUR
        self.both([post(1, t1, vw=50, sc=40.0), post(2, t1, sc=99.0)], t1)
        self.assertEqual(pc._ts(self.m.db.rows["https://example.test/p/1"]["collected_at"]), T0)
        last = t1
        for d in range(1, 8):
            last = T0 + dt.timedelta(days=d, minutes=30)
            self.both([post(2, last, vw=d * 100, sc=99.0)], last)
            self.same(f"{d}일")
        self.assertIn("https://example.test/p/1", json.dumps([p["source_url"] for p in json.loads(self.m.files()["w7d/all"])["posts"]]))

    def test_deleted_in_db_disappears_at_full_read(self):
        self.both([post(1, T0), post(2, T0)], T0)
        for w in (self.a, self.m):
            del w.db.rows["https://example.test/p/1"]
        t = T0 + dt.timedelta(hours=5)
        for k in range(1, 7):
            t = T0 + HOUR * 5 * k
            self.both([post(2, t, vw=k)], t)
        self.same()
        self.assertNotIn("https://example.test/p/1", self.m.files()["w7d/all"].decode())

    def test_unchanged_list_writes_one_signal_row_like_now(self):
        self.both([post(1, T0, sc=5.0), post(2, T0, sc=9.0)], T0)
        for k in (1, 2, 3):
            t = T0 + dt.timedelta(minutes=20 * k)
            self.m.db.log.clear()
            self.both([post(1, t, sc=5.0), post(2, t, sc=9.0)], t)
            self.assertEqual(self.m.written(), ["https://example.test/p/2"])
            self.same(str(k))

    def test_quick_rerun_does_not_bring_back_older_db_row(self):
        """10분 안 재실행: 변경분 여유 구간에서 읽힌 옛 DB 행이 더 새로운 상태를 덮지 않는다."""
        self.both([post(1, T0), post(2, T0)], T0)
        for k in range(1, 4):
            t = T0 + dt.timedelta(minutes=3 * k)
            self.both([post(1, t, vw=10 + k, sc=30.0 + k)] if k == 1 else [post(2, t, vw=k)], t)
            self.same(str(k))


class WhatIsWritten(Base):
    def _second(self, p2, **kw):
        self.both([post(1, T0, **kw), post(9, T0, sc=99.0)], T0)   # 9번 = 1위(수집 신호가 1번 저장을 가리지 않게)
        self.m.db.log.clear()
        t = T0 + HOUR
        self.both([p2(t), post(9, t, vw=11, sc=99.0)], t)
        self.same()
        return self.m.written()

    def test_meta_changes_are_written(self):
        u = "https://example.test/p/1"
        cases = {"제목": dict(title="새로 바뀐 충분히 긴 제목"), "이미지": dict(img="https://img.example.test/n.jpg"), "사이트": dict(site="ruliweb"),
                 "원본 URL": dict(url="https://example.test/moved/1")}
        for name, kw in cases.items():
            with self.subTest(name):
                self.setUp()
                self.assertEqual(self._second(lambda t: post(1, t, **kw)), [kw.get("url", u)])
                row = self.m.db.rows[kw.get("url", u)]
                for f, k in (("title", "title"), ("image_url", "img"), ("source_site", "site")):
                    if k in kw:
                        self.assertEqual(row[f], kw[k])

    def test_listed_post_stays_in_three_hour_db_window_and_health_signal(self):
        """구버전 앱·DB 대체 경로(3시간 창)·healthcheck(최신 시각 120분)·15일 보존 기준이 지켜진다."""
        for k in range(12):
            t = T0 + HOUR * k
            self.both([post(1, t, vw=k * 10, sc=30.0 + k), post(2, t, vw=5, sc=99.0)], t)
            seen = [pc._ts(r["collected_at"]) for r in self.m.db.rows.values()]
            self.assertGreaterEqual(min(seen), t - dt.timedelta(minutes=110))
            self.assertEqual(max(seen), t)                                    # 실행마다 최소 1행은 지금 시각
        self.assertEqual(self.m.db.rows["https://example.test/p/1"]["views"], 100)   # DB 수치는 최대 1회 실행만큼 늦다


class Fallback(Base):
    def _warnings(self, w):
        return [m for lv, m in w.logs if lv == "WARNING" and "최소화(M)" in m]

    def test_publisher_off_uses_current_policy_with_one_warning(self):
        a, m = World(False, publisher=False), World(True, publisher=False)
        self.addCleanup(a.tmp.cleanup)
        self.addCleanup(m.tmp.cleanup)
        feed = Feed(3)
        for k in range(4):
            t = T0 + HOUR * k
            posts = feed.step(t)
            m.logs.clear()
            a.run(posts, t)
            m.run(posts, t)
            self.assertEqual(len(self._warnings(m)), 1)
            self.assertIn("게시기 꺼짐", self._warnings(m)[0])
        self.assertEqual(a.db.log, m.db.log)                                  # DB 요청·저장 행이 모두 같다

    def test_blockers(self):
        now = T0
        env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": f"local:{self.m.tmp.name}"}
        self.assertIn("꺼짐", pc.save_minimal_blocker({**env, "PUBLIC_CACHE_ENABLED": "0"}, now))
        self.assertIn("설정 오류", pc.save_minimal_blocker({"PUBLIC_CACHE_ENABLED": "1"}, now))
        self.assertIn("상태 없음", pc.save_minimal_blocker(env, now))
        self.m.run([post(1, T0)], T0)
        self.assertIsNone(pc.save_minimal_blocker(env, now + HOUR))
        self.assertIn("오래됨", pc.save_minimal_blocker(env, now + dt.timedelta(hours=6)))
        self.m.store.put(STATE, b"{broken", "x")
        self.assertIn("상태 없음", pc.save_minimal_blocker(env, now + HOUR))
        self.assertFalse(pc.save_minimal_requested({}))
        self.assertFalse(pc.save_minimal_requested({"COMMUNITY_SAVE_MINIMAL": "0"}))

    def test_first_run_and_broken_state_write_like_now(self):
        self.both([post(1, T0)], T0)
        self.assertEqual(len(self._warnings(self.m)), 1)
        self.m.store.put(STATE, b"{broken", "x")
        t = T0 + HOUR
        self.both([post(1, t, vw=88, sc=31.0)], t)
        self.assertEqual(self.m.db.rows, self.a.db.rows)
        self.same()

    def test_publish_failure_saves_deferred_rows_and_catches_up(self):
        feed = Feed(5)
        for k in range(16):
            t = T0 + HOUR * k
            posts = feed.step(t)
            fail = "publish" if k in (4, 8, 9, 10) else None
            before = self.m.store.get("community/v1/latest.json")
            self.both(posts, t, fail=fail)
            if fail:
                self.assertEqual(self.m.store.get("community/v1/latest.json"), before)
                for p in posts:                                               # 이번에 본 글은 모두 지금 정책의 DB 와 같은 수치
                    for f in ("title", "views", "comments", "score"):
                        self.assertEqual(self.m.db.rows[p.source_url][f], self.a.db.rows[p.source_url][f])
            else:
                self.same(f"{k}회")
        self.assertEqual(sum("지금 정책으로 되돌림" in x[1] for x in self.m.logs), 4)

    def test_state_save_failure_saves_deferred_rows_and_catches_up(self):
        self.both([post(1, T0), post(2, T0, sc=99.0)], T0)
        t1, t2 = T0 + HOUR, T0 + HOUR * 2
        self.both([post(1, t1, vw=500, sc=80.0), post(2, t1, sc=99.0)], t1, fail="state")
        self.same("게시는 됨")
        self.assertEqual(self.m.db.rows["https://example.test/p/1"]["views"], 500)
        self.both([post(2, t2, vw=11, sc=99.0)], t2)                                   # 1번 글은 목록에서 빠졌다
        self.same("다음 실행")
        self.assertIn(500, [p["views"] for p in json.loads(self.m.files()["w3h/all"])["posts"]])

    def test_deferred_save_failure_fails_the_run(self):
        self.both([post(1, T0), post(2, T0)], T0)
        t = T0 + HOUR
        self.m.db.fail_upsert_at = self.m.db.upserts + 2                      # 최소 저장은 되고 미룬 행 저장이 실패
        self.assertFalse(self.m.run([post(1, t, vw=500, sc=80.0), post(2, t), post(3, t)], t, fail="publish"))

    def test_minimal_save_failure_does_not_publish(self):
        self.both([post(1, T0)], T0)
        t, before = T0 + HOUR, self.m.store.get("community/v1/latest.json")
        self.m.db.fail_upsert_at = self.m.db.upserts + 1
        self.assertFalse(self.m.run([post(1, t, vw=500), post(3, t)], t))
        self.assertEqual(self.m.store.get("community/v1/latest.json"), before)

    def test_seen_post_missing_from_cache_reports_partial(self):
        """이번에 본 글을 상태·DB 읽기 어디서도 찾지 못하면 게시는 하되 미룬 행을 저장한다(다음 실행이 이어 읽는다)."""
        self.both([post(1, T0), post(2, T0, sc=99.0)], T0)
        s = self.m.state()
        s["rows"] = [r for r in s["rows"] if not r["source_url"].endswith("/1")]
        s["as_of"] = (T0 + dt.timedelta(minutes=30)).isoformat()              # 1번 글의 DB 행은 변경분 구간 밖
        self.m.store.put(STATE, json.dumps(s).encode(), "x")
        t = T0 + HOUR
        self.both([post(1, t, vw=500, sc=80.0), post(2, t, sc=99.0)], t)
        self.assertEqual(self.m.db.rows["https://example.test/p/1"]["views"], 500)
        t += HOUR
        self.both([post(1, t, vw=501, sc=80.1), post(2, t, sc=99.0)], t)
        self.same()

    def test_lookup_failure_writes_all(self):
        self.both([post(1, T0), post(2, T0)], T0)
        t = T0 + HOUR
        self.a.db.fail_lookup = self.m.db.fail_lookup = True
        self.both([post(1, t, vw=500, sc=80.0), post(2, t)], t)
        self.assertEqual(self.m.db.rows, self.a.db.rows)


class Transitions(Base):
    def test_paused_three_and_eight_hours_then_resumed(self):
        for gap in (3, 8):                                                    # 6시간 안(변경분) · 밖(전체 읽기 + 지금 정책 1회)
            with self.subTest(gap):
                self.setUp()
                feed, t = Feed(7), T0
                for k in range(6):
                    self.both(feed.step(t), t)
                    t += HOUR
                t += HOUR * gap                                               # 크롤러가 멈춤
                self.m.logs.clear()
                for k in range(5):
                    self.both(feed.step(t), t)
                    self.same(f"재개 {k}")
                    t += HOUR
                self.assertEqual(sum("사용 안 함" in x[1] for x in self.m.logs), int(gap == 8))

    def test_publisher_paused_while_crawler_runs(self):
        feed, t = Feed(8), T0
        for k in range(14):
            for w in (self.a, self.m):
                w.env["PUBLIC_CACHE_ENABLED"] = "0" if 5 <= k < 9 else "1"
            posts = feed.step(t)
            self.both(posts, t)
            if not 5 <= k < 9:
                seen = {p.source_url for p in posts}
                fa, fm = self.a.state()["rows"], self.m.state()["rows"]
                strip = lambda rows: {r["source_url"]: (r["title"], r["views"], r["comments"], r["score"]) for r in rows}   # noqa: E731
                self.assertEqual(strip(fa), strip(fm), f"{k}회 수치")
                self.assertTrue(seen <= set(strip(fm)))
            t += HOUR

    def test_turning_m_off_keeps_results_same_through_full_read(self):
        feed, t = Feed(9), T0
        for k in range(40):
            if k == 10:
                del self.m.env["COMMUNITY_SAVE_MINIMAL"]                      # 되돌리기
            self.both(feed.step(t), t)
            if k < 10:
                self.same(f"{k}회")
            else:                                                             # 끈 뒤: 수치·제목은 같고 안 바뀐 글의 시각만 110분 안에서 늦을 수 있다
                a, m = ({r["source_url"]: r for r in w.state()["rows"]} for w in (self.a, self.m))
                self.assertEqual(set(a), set(m))
                for u in a:
                    for f in ("title", "image_url", "views", "comments", "upvotes", "score"):
                        self.assertEqual(m[u][f], a[u][f], f"{k}회 {u} {f}")
                    self.assertLess(pc._ts(a[u]["collected_at"]) - pc._ts(m[u]["collected_at"]), dt.timedelta(minutes=121))
            t += HOUR
        self.assertIn("m", self.m.state())
        self.assertGreater(pc._ts(self.m.state()["full_at"]), T0 + HOUR * 10)   # 끈 뒤 전체 읽기를 지났다

    def test_m_mark_expires_after_week(self):
        self.both([post(1, T0)], T0)
        t = T0 + HOUR
        self.both([post(1, t, vw=11)], t)
        del self.m.env["COMMUNITY_SAVE_MINIMAL"]
        for d in range(1, 9):
            t = T0 + dt.timedelta(days=d)
            self.both([post(1, t, vw=d)], t)
        self.assertNotIn("m", self.m.state())
        self.assertEqual(self.m.state(), self.a.state())

    def test_block_and_unblock(self):
        rule = lambda t: "특수어" in t                                        # noqa: E731
        sp = "특수어 들어간 충분히 긴 제목"
        self.both([post(1, T0, title=sp), post(2, T0)], T0)
        t = T0 + HOUR
        self.both([post(1, t, title=sp, vw=70, sc=36.0), post(2, t, vw=12, sc=31.0)], t)   # 1번 수치는 M 의 DB 에 없다
        t += HOUR
        self.both([post(1, t, title=sp, vw=90), post(2, t, vw=13, sc=32.0)], t, blocked=rule, rules=REV2)
        self.same("차단")
        self.assertNotIn("특수어", json.dumps(self.m.state(), ensure_ascii=False))
        for f in self.m.files().values():
            self.assertNotIn("특수어", f.decode())
        # 해제 직후 아직 다시 안 보인 글: 돌아오되 수치는 DB 마지막 저장값(최대 110분 이전) — 문서화한 한계
        t += HOUR
        self.both([post(2, t, vw=14, sc=33.0)], t, rules=REV1)
        back = [p for p in json.loads(self.m.files()["w12h/all"])["posts"] if p["title"] == sp]
        real = self.a.db.rows["https://example.test/p/1"]
        self.assertEqual(len(back), 1)
        self.assertLess(pc._ts(real["collected_at"]) - pc._ts(back[0]["collected_at"]), dt.timedelta(minutes=110))
        t += HOUR                                                             # 다시 보이면 완전히 같아진다
        self.both([post(1, t, title=sp, vw=95, sc=39.0), post(2, t, vw=15, sc=34.0)], t, rules=REV1)
        self.same("다시 보임")

    def test_rule_change_full_read_keeps_unsaved_numbers(self):
        self.both([post(1, T0), post(2, T0, sc=99.0)], T0)
        t = T0 + HOUR
        self.both([post(1, t, vw=777, sc=77.7), post(2, t, sc=99.0)], t)
        t += HOUR
        self.both([post(2, t, vw=3, sc=99.0)], t, rules=REV2)
        self.same()


class Off(Base):
    """꺼짐: M 코드가 있어도 DB 요청·저장 행·상태·로그·호출 형태가 그대로다."""

    def test_off_is_unchanged(self):
        self.a.run([post(1, T0), post(2, T0)], T0)
        self.a.db.log.clear()
        self.a.logs.clear()
        t = T0 + HOUR
        with um.patch.object(pc, "load_state", wraps=pc.load_state) as ls, \
                um.patch.object(pc, "_merge_db_rows", side_effect=AssertionError), \
                um.patch.object(pc, "_apply_overlay", side_effect=AssertionError), \
                um.patch.object(main, "MinimalSave", side_effect=AssertionError), \
                um.patch.object(main, "flush_deferred", side_effect=AssertionError):
            self.a.run([post(1, t, vw=11), post(2, t)], t)
        self.assertEqual(ls.call_count, 1)                                    # 저장소를 더 읽지 않는다
        self.assertEqual([op[0] for op in self.a.db.log], ["lookup", "upsert", "read", "read"])   # 마지막 read = 빈 페이지(끝 확인)
        self.assertEqual(self.a.written(), ["https://example.test/p/1"])
        self.assertNotIn("m", self.a.state())
        text = "\n".join(m for _, m in self.a.logs)
        self.assertNotIn("최소화", text)
        self.assertIn("게시글 저장 대상: 1/2건 (변경·신규·갱신 주기 도달분)", text)
        self.assertIn("게시글 저장 사유: total=2 new=0", text)

    def test_off_calls_have_original_shape(self):
        with um.patch.object(main, "upsert_posts", return_value=0) as up, \
                um.patch.object(pc, "run_publish", return_value="failed") as rp:
            self.assertTrue(self.a.run([post(1, T0)], T0))
        self.assertEqual(up.call_args.kwargs, {})
        self.assertEqual(set(rp.call_args.kwargs), {"rules_rev"})


if __name__ == "__main__":
    unittest.main()
