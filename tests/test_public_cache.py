"""커뮤니티 공개 결과 캐시(S3 1단계 · 기본 꺼짐) 계약 시험.

- 생성: 창(3h·12h·24h·7d)·사이트·정렬 3종 순서가 웹 DB 조회(`community.js` `_sortOrder`)와 같다. 공개 필드만. 차단 글 제외
  (차단 글 id 목록·키워드는 어디에도 공개하지 않는다).
- 게시: 버전 파일 → 재확인 → prev 보관 → latest 마지막. 업로드·확인 실패면 latest 불변.
- DB 읽기(r2): 평소 변경분만(직전 읽기 - 10분 이후) · 하루 1회·상태 없음·깨짐·6시간 공백이면 7일 전체 · 키셋 페이지로 잘림 없이.
  변경분으로 이어 만든 결과 = 같은 시점 전체 읽기 결과(새 글·수치 갱신·7일 경과·새 차단).
- 클라이언트 계약(참조 구현 `reference_read`): 2시간 넘은 결과·깨진 포인터는 DB 경로 · latest 파일이 깨지면
  **규칙 지문(rules_rev)이 같은** prev 만 쓴다 → 차단 직후 이전 결과로 재노출 없음.
- SigV4: AWS 공식 예제(S3 GET·PUT) 서명값과 일치.
- 실행 연결: 꺼져 있으면 DB 를 읽지 않는다 · 저장 실패 실행은 게시하지 않는다 · 실패가 밖으로 새지 않고 키를 로그에 남기지 않는다.
실제 Supabase·R2 는 호출하지 않는다.
"""
import datetime as dt
import functools
import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
import unittest.mock
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from publisher import public_cache as pc  # noqa: E402

NOW = dt.datetime(2026, 12, 23, 5, 17, 0, tzinfo=dt.timezone.utc)
SITES = ("clien", "ruliweb", "theqoo")


def _id(i):
    return str(uuid.UUID(int=i))


def _row(i, hours_ago, site="clien", score=10.0, comments=1, views=100, title=None, **kw):
    r = {"id": _id(i), "title": title or f"충분히 긴 제목 {i}", "source_url": f"https://example.test/p/{i}",
         "source_site": site, "image_url": None, "upvotes": 1, "comments": comments, "views": views, "score": score,
         "created_at": NOW.isoformat(), "collected_at": (NOW - dt.timedelta(hours=hours_ago)).isoformat(),
         "click_count": 99, "fav_count": 7, "content": "본문(공개 금지)", "img_hash": "abc"}
    r.update(kw)
    return r


def _blocked(title):
    return "차단어" in title or len(title.strip()) <= 5


def _sql_order(rows, sort, window):
    """PostgreSQL ORDER BY 를 비교 함수로 직접 옮긴 독립 기준(DESC = NULLS FIRST, 3시간 score 만 NULLS LAST)."""
    def desc(a, b, nulls_last):
        if a is None and b is None:
            return 0
        if a is None:
            return 1 if nulls_last else -1
        if b is None:
            return -1 if nulls_last else 1
        return (a < b) - (a > b)

    def cmp(x, y):
        if sort == "comments":
            keys = [("comments", False), ("score", False)]
        elif sort == "views":
            keys = [("views", False), ("score", False)]
        else:
            keys = [("score", window == "w3h")]
        for k, nl in keys:
            c = desc(x.get(k), y.get(k), nl)
            if c:
                return c
        c = desc(pc._ts(x["collected_at"]), pc._ts(y["collected_at"]), False)
        if c:
            return c
        return (x["id"] < y["id"]) - (x["id"] > y["id"])
    return sorted(rows, key=functools.cmp_to_key(cmp))


class Build(unittest.TestCase):
    def setUp(self):
        rows = []
        n = 0
        for h in (0.5, 2, 2.9, 4, 11, 13, 23, 30, 100, 160):
            for site in SITES:
                for k in range(3):
                    n += 1
                    rows.append(_row(n, h, site, score=None if n % 11 == 0 else float((n * 7) % 13),
                                     comments=None if n % 17 == 0 else (n * 3) % 5, views=(n * 5) % 9))
        rows.append(_row(900, 1, "clien", score=99.0, title="차단어 들어간 제목입니다"))
        rows.append(_row(901, 1, "clien", score=98.0, title="짧음"))
        rows.append(_row(902, 200, "clien", score=97.0))                 # 7일 밖
        rows.append({**_row(903, 1, "clien"), "id": 903})                  # uuid 아님
        rows.append(_row(904, 1, "Bad Site!"))                             # 사이트 형식 오류
        self.rows = rows
        self.files = pc.build(rows, _blocked, NOW, top_n=12)

    def test_windows_sites_and_orders_match_sql(self):
        hours = dict(pc.WINDOWS)
        valid = [r for r in self.rows if isinstance(r["id"], str) and r["source_site"] in SITES and not _blocked(r["title"])]
        for w, h in hours.items():
            in_w = [r for r in valid if pc._ts(r["collected_at"]) >= NOW - dt.timedelta(hours=h)]
            for site in ("all",) + SITES:
                items = in_w if site == "all" else [r for r in in_w if r["source_site"] == site]
                f = self.files.get(f"{w}/{site}")
                if not items:
                    self.assertIsNone(f, f"{w}/{site} 빈 사이트 파일")
                    continue
                self.assertEqual(f["total"], len(items))
                for s in pc.SORTS:
                    expect = [r["id"] for r in _sql_order(items, s, w)][:12]
                    got = [f["posts"][i]["id"] for i in f["order"][s]]
                    self.assertEqual(got, expect, f"{w}/{site}/{s}")

    def test_public_fields_only(self):
        for f in self.files.values():
            for p in f["posts"]:
                self.assertEqual(tuple(sorted(p)), tuple(sorted(pc.FIELDS)))
                self.assertNotIn("click_count", p)
                self.assertNotIn("fav_count", p)
                self.assertNotIn("content", p)

    def test_blocked_excluded_everywhere_and_not_listed(self):
        blocked = {_id(900), _id(901)}
        blob = json.dumps(self.files, ensure_ascii=False)
        for f in self.files.values():
            self.assertFalse({p["id"] for p in f["posts"]} & blocked)
        for b in blocked:
            self.assertNotIn(b, blob)                                   # id 목록으로도 공개하지 않는다
        self.assertNotIn("차단어", blob)

    def test_invalid_rows_and_old_rows_skipped(self):
        all_ids = {p["id"] for f in self.files.values() for p in f["posts"]}
        self.assertNotIn(_id(902), all_ids)
        self.assertNotIn(903, all_ids)
        self.assertNotIn(_id(904), all_ids)

    def test_null_score_position(self):
        # 3시간 창은 score null 이 뒤, 그 밖은 앞(PostgREST desc 기본)
        f3 = self.files["w3h/all"]
        f24 = self.files["w24h/all"]
        s3 = [f3["posts"][i]["score"] for i in f3["order"]["score"]]
        s24 = [f24["posts"][i]["score"] for i in f24["order"]["score"]]
        self.assertIsNotNone(s3[0])
        self.assertIsNone(s24[0])


class MemStore(pc.LocalStore):
    def __init__(self, root, fail_put_after=None, corrupt_get=None):
        super().__init__(root)
        self.puts, self.fail_put_after, self.corrupt_get = [], fail_put_after, corrupt_get

    def put(self, key, data, cache_control):
        if self.fail_put_after is not None and len(self.puts) >= self.fail_put_after:
            raise IOError("upload interrupted")
        self.puts.append((key, cache_control))
        super().put(key, data, cache_control)

    def get(self, key):
        data = super().get(key)
        if data is not None and self.corrupt_get and self.corrupt_get in key:
            return data + b" "
        return data


def reference_read(store, prefix, db_fallback, now):
    """클라이언트 계약(참조 구현) — StartHub 쪽 읽기 코드는 이 규칙을 그대로 따른다.
    1) latest 포인터를 읽는다. 깨졌거나(없음·JSON 오류·형식) `max_age_s` 보다 오래됐으면 DB 경로(지금 동작).
    2) 파일을 해시 확인해 쓴다. 깨졌으면 prev 포인터가 정상이고 **rules_rev 가 latest 와 같고** 오래되지 않았을 때만 prev.
    3) 그 밖에는 DB 경로. (prev 는 차단 규칙이 바뀐 뒤에는 쓰지 않는다 → 새로 차단된 글이 prev 로 다시 보이지 않는다.)
    """
    def load(ptr_name):
        raw = store.get(f"{prefix}/{ptr_name}")
        p = json.loads(raw)
        if (p.get("v") != 1 or not isinstance(p.get("files"), dict) or not isinstance(p.get("rules_rev"), str)
                or not isinstance(p.get("max_age_s"), int) or pc._ts(p.get("generated_at")) is None):
            raise ValueError("pointer")
        if (now - pc._ts(p["generated_at"])).total_seconds() > p["max_age_s"]:
            raise ValueError("too old")
        return p

    def files_of(p):
        out = {}
        for name, m in p["files"].items():
            data = store.get(m["key"])
            if data is None or hashlib.sha256(data).hexdigest() != m["sha256"]:
                raise ValueError("file")
            out[name] = json.loads(data)
        return out

    def posts(feeds):
        return {k: list(f["posts"]) for k, f in feeds.items()}

    try:
        latest = load("latest.json")
    except (TypeError, ValueError, KeyError):
        return {"source": "db", "feeds": posts(db_fallback())}
    try:
        return {"source": "latest", "feeds": posts(files_of(latest))}
    except (ValueError, KeyError):
        pass
    try:
        prev = load("prev.json")
        if prev["rules_rev"] == latest["rules_rev"]:
            return {"source": "prev", "feeds": posts(files_of(prev))}
    except (TypeError, ValueError, KeyError):
        pass
    return {"source": "db", "feeds": posts(db_fallback())}


REV1, REV2 = "1" * 16, "2" * 16


class Publish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.P = "community/v1"

    def tearDown(self):
        self.tmp.cleanup()

    def _files(self, rows, now=NOW):
        return pc.build(rows, _blocked, now)

    def test_normal_publish_pointer_last_and_cache_headers(self):
        st = MemStore(self.root)
        files = self._files([_row(1, 1), _row(2, 2, "ruliweb")])
        ptr = pc.publish(st, "20261223051700", files, NOW, REV1, self.P)
        self.assertEqual(st.puts[-1][0], f"{self.P}/latest.json")
        for key, cc in st.puts[:-1]:
            self.assertIn("/v/20261223051700/", key)
            self.assertIn("immutable", cc)
        self.assertEqual(st.puts[-1][1], "public, max-age=60")
        self.assertEqual(set(ptr["files"]), set(files))
        got = json.loads(st.get(f"{self.P}/latest.json"))
        self.assertEqual(got["run_id"], "20261223051700")
        self.assertEqual((got["rules_rev"], got["max_age_s"]), (REV1, 2 * 3600))
        self.assertNotIn("deny_ids", got)

    def test_second_publish_keeps_prev(self):
        st = MemStore(self.root)
        pc.publish(st, "1", self._files([_row(1, 1)]), NOW, REV1, self.P)
        pc.publish(st, "2", self._files([_row(1, 1), _row(2, 1)]), NOW, REV1, self.P)
        self.assertEqual(json.loads(st.get(f"{self.P}/prev.json"))["run_id"], "1")
        self.assertEqual(json.loads(st.get(f"{self.P}/latest.json"))["run_id"], "2")

    def test_upload_interrupted_keeps_latest(self):
        st = MemStore(self.root)
        pc.publish(st, "1", self._files([_row(1, 1)]), NOW, REV1, self.P)
        bad = MemStore(self.root, fail_put_after=2)
        f2 = self._files([_row(1, 1), _row(2, 1, "ruliweb"), _row(3, 1, "theqoo")])
        with self.assertRaises(IOError):
            pc.publish(bad, "2", f2, NOW, REV1, self.P)
        self.assertEqual(json.loads(st.get(f"{self.P}/latest.json"))["run_id"], "1")

    def test_verify_failure_keeps_latest(self):
        st = MemStore(self.root)
        f1 = self._files([_row(1, 1)])
        pc.publish(st, "1", f1, NOW, REV1, self.P)
        bad = MemStore(self.root, corrupt_get="/v/2/")
        with self.assertRaises(IOError):
            pc.publish(bad, "2", f1, NOW, REV1, self.P)
        self.assertEqual(json.loads(st.get(f"{self.P}/latest.json"))["run_id"], "1")

    def test_bad_run_id_rejected(self):
        with self.assertRaises(ValueError):
            pc.publish(MemStore(self.root), "../x", {}, NOW, REV1, self.P)
        with self.assertRaises(ValueError):
            pc.publish(MemStore(self.root), "1", {}, NOW, "", self.P)          # 규칙 지문 없으면 게시하지 않는다


class ClientContract(unittest.TestCase):
    """차단 직후 prev·브라우저 캐시·DB 대체 경로로 차단 글이 다시 보이는가."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.st = pc.LocalStore(self.tmp.name)
        self.P = "community/v1"
        self.target = _row(50, 1, title="나중에 차단될 글 제목")
        self.rows = [self.target, _row(51, 1)]
        self.later = lambda t: _blocked(t) or "나중에 차단될" in t     # 관리자가 차단 추가
        pc.publish(self.st, "1", pc.build(self.rows, _blocked, NOW), NOW, REV1, self.P)   # 실행 1: 차단 전 → prev 가 된다
        self.db_rows = {"w3h/all": {"posts": [{k: r[k] for k in pc.FIELDS} for r in self.rows]}}   # DB 는 글을 계속 갖고 있다

    def tearDown(self):
        self.tmp.cleanup()

    def _publish2(self, rev):
        pc.publish(self.st, "2", pc.build(self.rows, self.later, NOW), NOW, rev, self.P)   # 실행 2: 차단 반영

    def _ids(self, res):
        return {p["id"] for posts in res["feeds"].values() for p in posts}

    def _break_latest_file(self):
        p = json.loads(self.st.get(f"{self.P}/latest.json"))
        self.st.put(p["files"]["w3h/all"]["key"], b"{}", "x")               # 변조(해시 불일치)

    def test_latest_ok_blocked_gone(self):
        self._publish2(REV2)
        res = reference_read(self.st, self.P, lambda: self.db_rows, NOW)
        self.assertEqual(res["source"], "latest")
        self.assertNotIn(self.target["id"], self._ids(res))

    def test_latest_file_broken_rules_changed_skips_prev(self):
        self._publish2(REV2)                                                  # 규칙이 바뀐 게시
        self._break_latest_file()
        res = reference_read(self.st, self.P, lambda: self.db_rows, NOW)
        self.assertEqual(res["source"], "db")                                 # 차단 전 결과(prev)로 가지 않는다

    def test_latest_file_broken_same_rules_uses_prev(self):
        pc.publish(self.st, "2", pc.build(self.rows, _blocked, NOW), NOW, REV1, self.P)   # 규칙 그대로(글만 갱신)
        self._break_latest_file()
        res = reference_read(self.st, self.P, lambda: self.db_rows, NOW)
        self.assertEqual(res["source"], "prev")

    def test_latest_pointer_broken_goes_db(self):
        self._publish2(REV2)
        self.st.put(f"{self.P}/latest.json", b"not json", "x")
        self.assertEqual(reference_read(self.st, self.P, lambda: self.db_rows, NOW)["source"], "db")

    def test_too_old_goes_db(self):
        self._publish2(REV2)
        res = reference_read(self.st, self.P, lambda: self.db_rows, NOW + dt.timedelta(hours=2, minutes=1))
        self.assertEqual(res["source"], "db")                                 # 크롤러가 멈추면 지난 결과를 최신처럼 쓰지 않는다
        self.assertEqual(reference_read(self.st, self.P, lambda: self.db_rows, NOW + dt.timedelta(hours=1, minutes=59))["source"], "latest")

    def test_old_prev_not_used(self):
        pc.publish(self.st, "2", pc.build(self.rows, _blocked, NOW + dt.timedelta(hours=3)), NOW + dt.timedelta(hours=3), REV1, self.P)
        self._break_latest_file()
        res = reference_read(self.st, self.P, lambda: self.db_rows, NOW + dt.timedelta(hours=3))
        self.assertEqual(res["source"], "db")                                 # prev(3시간 전)는 오래돼 쓰지 않는다

    def test_cache_headers_bound_browser_reuse(self):
        st = MemStore(self.tmp.name)
        pc.publish(st, "3", pc.build(self.rows, self.later, NOW), NOW, REV2, self.P)
        cc = dict(st.puts)
        self.assertEqual(cc[f"{self.P}/latest.json"], "public, max-age=60")    # 포인터는 브라우저·CDN 에 최대 60초
        self.assertTrue(all("immutable" in v for k, v in cc.items() if "/v/3/" in k))   # 버전 파일은 주소가 실행마다 새로 생긴다


class FakeClient:
    """PostgREST 대역 — select·gte·or_(키셋 경계)·order(collected_at,id desc)·limit 만. 읽은 행 수를 센다."""
    OR_RE = __import__("re").compile(r'^collected_at\.lt\."(?P<ts>[^"]+)",and\(collected_at\.eq\."(?P=ts)",id\.(?P<op>lt|gt)\.(?P<id>[0-9a-f-]+)\)$')

    def __init__(self, rows, max_rows=1000):
        self.rows, self.max_rows, self.requests, self.rows_read = rows, max_rows, 0, 0

    def table(self, name):
        assert name == "community_posts"
        return _FakeQuery(self)


class _FakeQuery:
    def __init__(self, c):
        self.c, self.cols, self.flt, self.lim, self.orders = c, None, [], None, []

    def select(self, cols):
        self.cols = cols.split(","); return self

    def gte(self, col, v):
        assert col == "collected_at"
        self.flt.append(lambda r, v=pc._ts(v): pc._ts(r["collected_at"]) >= v); return self

    def or_(self, expr):
        m = FakeClient.OR_RE.match(expr)
        assert m, expr
        ts, pid, lt = pc._ts(m["ts"]), m["id"], m["op"] == "lt"
        self.flt.append(lambda r: pc._ts(r["collected_at"]) < ts or (pc._ts(r["collected_at"]) == ts and ((r["id"] < pid) if lt else (r["id"] > pid)))); return self

    def order(self, col, desc=False):
        self.orders.append((col, desc)); return self

    def limit(self, n):
        self.lim = n; return self

    def execute(self):
        assert self.orders == [("collected_at", True), ("id", True)]
        rows = [r for r in self.c.rows if all(f(r) for f in self.flt)]
        rows.sort(key=lambda r: (pc._ts(r["collected_at"]), r["id"]), reverse=True)
        rows = rows[:min(self.lim, self.c.max_rows)]
        self.c.requests += 1
        self.c.rows_read += len(rows)
        return types.SimpleNamespace(data=[{k: r.get(k) for k in self.cols} for r in rows])


class FetchSince(unittest.TestCase):
    def test_keyset_reads_each_row_once_with_ties_and_server_cap(self):
        rows = [_row(i, 1 + (i // 4) * 0.5) for i in range(1, 23)]            # 같은 collected_at 4개씩
        c = FakeClient(rows, max_rows=3)                                      # 서버 최대 행 수가 페이지보다 작아도
        got = pc.fetch_since(c, NOW - dt.timedelta(days=7), page=5)
        self.assertEqual(sorted(r["id"] for r in got), sorted(r["id"] for r in rows))
        self.assertEqual(len(got), len(rows))

    def test_only_public_fields_requested(self):
        c = FakeClient([_row(1, 1)])
        got = pc.fetch_since(c, NOW - dt.timedelta(days=7))
        self.assertEqual(set(got[0]), set(pc.FIELDS))

    def test_page_cap_raises(self):
        c = FakeClient([_row(i, 1) for i in range(1, 30)])
        with self.assertRaises(RuntimeError):
            pc.fetch_since(c, NOW - dt.timedelta(days=7), page=2, max_pages=3)

    def test_bad_cursor_value_rejected(self):
        c = FakeClient([{**_row(1, 1), "id": 'x),id.gt.0'}])                 # 다음 페이지 필터에 들어갈 값이 형식 밖
        with self.assertRaises(ValueError):
            pc.fetch_since(c, NOW - dt.timedelta(days=7))
        self.assertEqual(c.requests, 1)


class _DeltaBase(unittest.TestCase):
    """변경분 시험 공용(시험 메서드 없음)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": f"local:{self.tmp.name}"}
        self.db = [_row(i, (i % 160) + 0.2, SITES[i % 3], score=float(i % 37), comments=i % 7, views=i % 50) for i in range(1, 2001)]
        self.edge = _row(5000, 24 * 7 - 0.5, "clien", score=36.0)            # 다음 실행 때 7일을 넘는다
        self.db.append(self.edge)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, now, blocked=_blocked, rules=REV1, expect="published"):
        c = FakeClient(self.db)
        r = pc.run_publish(lambda: c, blocked, now, env=self.env, rules_rev=lambda: rules)
        self.assertEqual(r, expect)
        return c

    def _latest_files(self):
        st = pc.LocalStore(self.tmp.name)
        p = json.loads(st.get("community/v1/latest.json"))
        return {n: json.loads(st.get(m["key"])) for n, m in p["files"].items()}

    def _state(self):
        return json.loads(pc.LocalStore(self.tmp.name).get("community/v1/state/state.json"))


class DeltaState(_DeltaBase):
    """변경분 읽기로 이어 만든 결과 = 같은 시점 7일 전체 읽기 결과 · 평소 읽는 행 수가 작다."""

    def test_delta_equals_full_and_reads_little(self):
        c1 = self._run(NOW)
        self.assertEqual(c1.rows_read, len(self.db))                          # 첫 실행 = 7일 전체(상태 없음)
        self.db.append(_row(4000, 0, "theqoo", score=36.5,                     # 동시 실행이 직전 읽기 뒤에 늦게 커밋한 행
                            collected_at=(NOW - dt.timedelta(minutes=3)).isoformat()))
        t2 = NOW + dt.timedelta(hours=1)
        # 1시간 사이: 새 글 30 · 기존 글 20 수치·수집 시각 갱신 · 기존 글 1개가 새 차단 규칙에 걸림
        for i in range(3001, 3031):
            self.db.append(_row(i, 0.1, SITES[i % 3], score=50.0 + i % 5, collected_at=(t2 - dt.timedelta(minutes=5)).isoformat()))
        for r in self.db[:20]:
            r.update(score=r["score"] + 40, comments=r["comments"] + 9, collected_at=(t2 - dt.timedelta(minutes=4)).isoformat())
        newly = self.db[100]["title"]                                         # 관리자가 이 제목에 걸리는 키워드를 새로 차단
        later = lambda t: _blocked(t) or t == newly                           # (글은 다시 수집되지 않아 변경분에 안 들어온다)
        c2 = self._run(t2, later)
        self.assertLess(c2.rows_read, 120)                                    # 변경분(50) + 여유 10분 안 행만
        delta_files = self._latest_files()
        full_files = pc.build(self.db, later, t2)
        self.assertEqual(delta_files, full_files)                             # 새 글·갱신·7일 경과·새 차단 모두 같다
        blob = json.dumps(delta_files, ensure_ascii=False)
        self.assertNotIn(self.edge["id"], blob)
        st = pc.LocalStore(self.tmp.name).get("community/v1/state/state.json").decode()
        gone = self.db[100]["id"]
        self.assertNotIn(gone, st)                                            # 상태 파일에도 새로 차단된 글이 없다
        self.assertNotIn(gone, blob)
        self.assertNotIn(self.edge["id"], st)                                 # 7일 지난 행은 상태에서도 정리된다
        self.assertIn(_id(4000), blob)
        self.assertNotIn("click_count", st)

    def test_full_triggers(self):
        self._run(NOW)
        st = pc.LocalStore(self.tmp.name)
        key = "community/v1/state/state.json"
        s = json.loads(st.get(key))
        cases = {
            "깨진 상태": b"{not json",
            "24시간 지난 전체 읽기": json.dumps({**s, "full_at": (NOW - dt.timedelta(hours=23, minutes=30)).isoformat()}).encode(),
            "6시간 공백": json.dumps({**s, "as_of": (NOW - dt.timedelta(hours=5, minutes=30)).isoformat()}).encode(),
            "다른 버전": json.dumps({**s, "v": 99}).encode(),
            "규칙 지문 없음(r2 첫 형식 상태)": json.dumps({k: v for k, v in s.items() if k != "rules"}).encode(),
            "규칙 지문 다름": json.dumps({**s, "rules": REV2}).encode(),
        }
        for name, raw in cases.items():
            with self.subTest(name):
                st.put(key, raw, "x")
                c = self._run(NOW + dt.timedelta(minutes=31))
                self.assertGreaterEqual(c.rows_read, len(self.db) - 1, name)    # 7일 전체 다시 읽기

    def test_rules_change_rereads_week_and_unblocked_returns_next_run(self):
        self.db[200]["title"] = "특수어 들어간 글 제목"
        rule_a = lambda t: _blocked(t) or "특수어" in t                       # 관리자가 「특수어」 차단
        self._run(NOW, rule_a, REV1)
        self.assertNotIn(self.db[200]["id"], json.dumps(self._latest_files()))
        self.assertNotIn(self.db[200]["id"], json.dumps(self._state()))
        self.assertEqual(self._state()["rules"], REV1)
        t2 = NOW + dt.timedelta(hours=1)
        c2 = self._run(t2, _blocked, REV2)                                    # 차단 해제(규칙 지문이 바뀜)
        self.assertGreaterEqual(c2.rows_read, len(self.db) - 1)               # 7일 전체 다시 읽기
        self.assertIn(self.db[200]["id"], json.dumps(self._latest_files()))   # 다음 실행에 바로 돌아온다
        self.assertEqual(self._latest_files(), pc.build(self.db, _blocked, t2))
        c3 = self._run(t2 + dt.timedelta(hours=1), _blocked, REV2)
        self.assertLess(c3.rows_read, 120)                                    # 규칙이 그대로면 다시 변경분만


class Consistency(_DeltaBase):
    """수집 일부 실패·게시 실패·상태 저장 실패·중단 뒤 재개에서도 결과 = 같은 시점 DB 7일 전체로 만든 결과."""

    def _touch(self, t, sites, n_new=10, base=7000):
        """t 직전에 sites 의 글 일부가 다시 저장(수치·collected_at 갱신)되고 새 글이 들어온 상황."""
        stamp = (t - dt.timedelta(minutes=4)).isoformat()
        for r in [r for r in self.db if r["source_site"] in sites][:15]:
            r.update(comments=r["comments"] + 3, views=r["views"] + 40, score=r["score"] + 2.5, collected_at=stamp)
        for k in range(n_new):
            site = sites[k % len(sites)]
            self.db.append(_row(base + k, 0, site, score=60.0 + k, collected_at=stamp))

    def test_partial_site_failure_keeps_failed_site_rows_like_db(self):
        aging = _row(6000, 2.5, "clien", score=99.0)                          # 3시간 창 안 → 1시간 뒤 3.5시간
        self.db.append(aging)
        self._run(NOW)
        self.assertIn(aging["id"], json.dumps(self._latest_files()["w3h/all"]))
        t2 = NOW + dt.timedelta(hours=1)
        self._touch(t2, ("ruliweb", "theqoo"))                                # clien 수집 실패 → clien 글은 다시 저장 안 됨
        self._run(t2)
        files = self._latest_files()
        self.assertEqual(files, pc.build(self.db, _blocked, t2))
        self.assertNotIn(aging["id"], json.dumps(files["w3h/all"]))           # DB 기준처럼 3시간 창에서 나이 들어 빠지고
        self.assertIn(aging["id"], json.dumps(files["w12h/all"]))             # 없어지지는 않는다(실패 = 삭제 아님)

    def test_publish_failure_next_run_catches_up(self):
        self._run(NOW)
        before = pc.LocalStore(self.tmp.name).get("community/v1/latest.json")
        t2 = NOW + dt.timedelta(hours=1)
        self._touch(t2, SITES, base=7100)
        with unittest.mock.patch.object(pc, "publish", side_effect=IOError("upload interrupted")):
            self._run(t2, expect="failed")
        self.assertEqual(pc.LocalStore(self.tmp.name).get("community/v1/latest.json"), before)  # 마지막 정상 결과 유지
        t3 = NOW + dt.timedelta(hours=2)
        self._touch(t3, ("clien",), base=7200)
        c3 = self._run(t3)
        self.assertLess(c3.rows_read, 200)                                    # 실패한 실행 몫까지 변경분으로
        self.assertEqual(self._latest_files(), pc.build(self.db, _blocked, t3))
        self.assertIn(_id(7100), json.dumps(self._latest_files()))

    def test_state_save_failure_next_run_still_matches(self):
        self._run(NOW)
        t2 = NOW + dt.timedelta(hours=1)
        self._touch(t2, SITES, base=7300)
        real_put = pc.LocalStore.put

        def put(store, key, data, cc):
            if key.endswith("state/state.json"):
                raise IOError("state put failed")
            return real_put(store, key, data, cc)
        with unittest.mock.patch.object(pc.LocalStore, "put", put):
            self._run(t2)                                                     # 게시는 성공 · 상태만 못 씀
        self.assertEqual(self._state()["as_of"], NOW.isoformat())             # 직전 상태가 남는다
        t3 = NOW + dt.timedelta(hours=2)
        self._touch(t3, ("theqoo",), base=7400)
        self._run(t3)
        self.assertEqual(self._latest_files(), pc.build(self.db, _blocked, t3))

    def test_paused_then_resumed_within_gap_reads_delta_from_last_state(self):
        self._run(NOW)                                                        # 이후 4시간 게시 중단(롤백·끄기)
        for h in (1, 2, 3):
            self._touch(NOW + dt.timedelta(hours=h), SITES, base=7500 + h * 20)
        t4 = NOW + dt.timedelta(hours=4)
        c = self._run(t4)
        self.assertLess(c.rows_read, 300)
        self.assertEqual(self._latest_files(), pc.build(self.db, _blocked, t4))


class SaveContract(unittest.TestCase):
    """변경분 읽기의 전제 = 지금 저장 정책. 저장 축소(M)로 비교 필드를 줄이거나 갱신 주기를 늘리면 여기서 실패한다
    (M 은 크롤러 메모리 결과를 겹쳐 쓰는 게시기 변경과 함께 해야 한다 · evidence PUBLISHER-3)."""

    CRAWLER_FIELDS = set(pc.FIELDS) - {"id", "source_url", "created_at", "collected_at"}

    def test_compare_fields_cover_public_fields_and_refresh_within_3h(self):
        from db import supabase as dbs
        self.assertLessEqual(self.CRAWLER_FIELDS, set(dbs._POST_COMPARE_FIELDS))
        self.assertLess(dbs.POST_REFRESH_SECONDS, 3 * 3600)

    def test_changed_public_value_is_rewritten(self):
        from db import supabase as dbs
        now = dt.datetime(2026, 12, 23, 6, 0, tzinfo=dt.timezone.utc)
        base = {"title": "충분히 긴 제목 기준", "source_site": "clien", "image_url": None,
                "upvotes": 1, "comments": 2, "views": 30, "score": 5.0}
        changed = {"title": "충분히 긴 제목 바뀜", "source_site": "ruliweb", "image_url": "https://img.example.test/a.jpg",
                   "upvotes": 2, "comments": 3, "views": 31, "score": 6.0}
        self.assertEqual(set(changed), self.CRAWLER_FIELDS)
        old_seen = (now - dt.timedelta(minutes=10)).isoformat()
        for f in sorted(self.CRAWLER_FIELDS):
            with self.subTest(f):
                same = dict(base, source_url="https://example.test/same")
                diff = dict(base, source_url="https://example.test/diff", **{f: changed[f]})
                existing = {u: dict(base, collected_at=old_seen) for u in (same["source_url"], diff["source_url"])}
                with unittest.mock.patch.object(dbs, "_fetch_existing_posts", return_value=existing), \
                        unittest.mock.patch.object(dbs, "_log_shadow"), unittest.mock.patch.object(dbs, "_dump_sim_input"), \
                        unittest.mock.patch.object(dbs, "ledger", types.SimpleNamespace(db_unavailable=False)):
                    got = dbs._select_rows_to_write(object(), [same, diff], now)
                self.assertEqual([r["source_url"] for r in got], [diff["source_url"]])


class SigV4(unittest.TestCase):
    AK, SK = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"

    def test_aws_example_get_object(self):
        h = pc.sigv4_headers("GET", "https://examplebucket.s3.amazonaws.com/test.txt", "us-east-1", "s3",
                             self.AK, self.SK, b"", "20130524T000000Z", {"range": "bytes=0-9"})
        self.assertTrue(h["authorization"].endswith(
            "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
            "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"))

    def test_aws_example_put_object(self):
        h = pc.sigv4_headers("PUT", "https://examplebucket.s3.amazonaws.com/test$file.text", "us-east-1", "s3",
                             self.AK, self.SK, b"Welcome to Amazon S3.", "20130524T000000Z",
                             {"date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"})
        self.assertTrue(h["authorization"].endswith(
            "Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"))

    def test_secret_not_in_headers(self):
        h = pc.sigv4_headers("PUT", "https://a.r2.cloudflarestorage.com/b/k.json", "auto", "s3", "AK", "SECRETVALUE", b"x",
                             "20261223T000000Z")
        self.assertNotIn("SECRETVALUE", json.dumps(h))


class RunPublish(unittest.TestCase):
    def test_disabled_does_not_touch_db(self):
        called = []
        self.assertEqual(pc.run_publish(lambda: called.append(1), _blocked, NOW, env={}), "disabled")
        self.assertEqual(called, [])

    def test_enabled_local_store(self):
        with tempfile.TemporaryDirectory() as d:
            client = FakeClient([_row(1, 1)])
            env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": f"local:{d}"}
            self.assertEqual(pc.run_publish(lambda: client, _blocked, NOW, env=env, rules_rev=lambda: REV1), "published")
            self.assertTrue(os.path.exists(os.path.join(d, "community/v1/latest.json")))
            self.assertTrue(os.path.exists(os.path.join(d, "community/v1/state/state.json")))

    def test_without_rules_rev_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": f"local:{d}"}
            self.assertEqual(pc.run_publish(lambda: FakeClient([_row(1, 1)]), _blocked, NOW, env=env), "failed")
            self.assertFalse(os.path.exists(os.path.join(d, "community/v1/latest.json")))

    def test_failure_isolated_and_secret_not_logged(self):
        env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": "r2", "R2_ACCOUNT_ID": "acct", "R2_BUCKET": "bkt",
               "R2_ACCESS_KEY_ID": "AKSECRETID", "R2_SECRET_ACCESS_KEY": "TOPSECRETVALUE"}

        def boom():
            raise RuntimeError("db down TOPSECRETVALUE")
        with self.assertLogs("publisher.public_cache", level="WARNING") as cm:
            self.assertEqual(pc.run_publish(boom, _blocked, NOW, env=env, rules_rev=lambda: REV1), "failed")
        self.assertNotIn("TOPSECRETVALUE", "\n".join(cm.output))
        self.assertNotIn("AKSECRETID", "\n".join(cm.output))

    def test_bad_store_spec_fails_closed(self):
        self.assertEqual(pc.run_publish(lambda: None, _blocked, NOW, env={"PUBLIC_CACHE_ENABLED": "1"}), "failed")


class RulesRev(unittest.TestCase):
    """규칙 지문: 규칙이 바뀌면 달라지고, 규칙 원문은 담지 않는다."""

    def test_changes_with_rules_and_hides_values(self):
        from processor import filter as flt
        with unittest.mock.patch.object(flt, "_loaded", True), \
             unittest.mock.patch.object(flt, "_block_keywords", ["비밀키워드"]), \
             unittest.mock.patch.object(flt, "_compiled_patterns", []):
            a = flt.rules_rev()
            flt._block_keywords.append("추가차단")
            b = flt.rules_rev()
            flt._block_keywords.reverse()
            c = flt.rules_rev()                                                # 순서만 다르면 같다
        self.assertRegex(a, r"^[0-9a-f]{16}$")
        self.assertNotEqual(a, b)
        self.assertEqual(b, c)
        self.assertNotIn("비밀", a + b)


class MainHook(unittest.TestCase):
    """main.run: 저장 성공 실행만 게시를 부른다(꺼져 있어도 호출 자체는 하되 내부에서 즉시 disabled)."""

    def _run(self, saved):
        import main
        with unittest.mock.patch.object(main, "SCRAPERS", []), \
             unittest.mock.patch.object(main, "SCRAPER_LOAD_FAILED", []), \
             unittest.mock.patch.object(main, "upsert_posts", return_value=saved), \
             unittest.mock.patch.object(main, "_collect_keyword_caches"), \
             unittest.mock.patch.object(main, "run_news_briefing"), \
             unittest.mock.patch.object(main.public_cache, "run_publish", return_value="disabled") as rp:
            main.run({})
            return rp

    def test_called_when_saved(self):
        rp = self._run(0)
        self.assertEqual(rp.call_count, 1)
        from processor import filter as flt
        self.assertIs(rp.call_args.kwargs.get("rules_rev"), flt.rules_rev)      # 규칙 지문을 함께 넘긴다

    def test_not_called_when_save_failed(self):
        self.assertEqual(self._run(None).call_count, 0)


if __name__ == "__main__":
    unittest.main()
