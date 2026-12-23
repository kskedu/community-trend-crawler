"""커뮤니티 공개 결과 캐시(S3 1단계 · 기본 꺼짐) 계약 시험.

- 생성: 창(3h·12h·24h·7d)·사이트·정렬 3종 순서가 웹 DB 조회(`community.js` `_sortOrder`)와 같다. 공개 필드만. 차단 글 제외 + deny_ids.
- 게시: 버전 파일 → 재확인 → prev 보관 → latest 마지막. 업로드·확인 실패면 latest 불변.
- 클라이언트 계약(참조 구현 `reference_read`): latest 파일이 깨지면 prev 를 쓰되 **latest 의 deny_ids 로 거른다** ·
  latest 포인터가 깨지면 prev 로 가지 않고 DB 로 간다(기기에 저장한 마지막 deny_ids 로 거른다) → 차단 글 재노출 없음.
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
        self.files, self.deny = pc.build(rows, _blocked, NOW, top_n=12)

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

    def test_blocked_excluded_everywhere_and_listed(self):
        self.assertEqual(self.deny, sorted([_id(900), _id(901)]))
        for f in self.files.values():
            ids = {p["id"] for p in f["posts"]}
            self.assertFalse(ids & set(self.deny))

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


def reference_read(store, prefix, db_fallback, saved_deny, now, max_age=3 * 3600):
    """클라이언트 계약(참조 구현) — StartHub 쪽 읽기 코드는 이 규칙을 그대로 따른다.
    1) latest 포인터를 읽는다. 깨졌으면(없음·JSON 오류·형식) prev 로 가지 않고 DB 경로(기기 저장 deny 로 거름).
    2) 포인터가 정상이면 그 deny_ids 를 기기에 저장(saved_deny 갱신)하고, 파일을 해시 확인해 쓴다.
    3) 파일이 깨졌으면 prev 포인터의 파일을 쓰되 **latest 의 deny_ids** 로 거른다. 그것도 깨지면 DB(같은 deny).
    """
    def load(ptr_name):
        raw = store.get(f"{prefix}/{ptr_name}")
        p = json.loads(raw)
        if p.get("v") != 1 or not isinstance(p.get("files"), dict) or not isinstance(p.get("deny_ids"), list):
            raise ValueError("pointer")
        return p

    def files_of(p):
        out = {}
        for name, m in p["files"].items():
            data = store.get(m["key"])
            if data is None or hashlib.sha256(data).hexdigest() != m["sha256"]:
                raise ValueError("file")
            out[name] = json.loads(data)
        return out

    def strip(feeds, deny):
        d = set(deny)
        return {k: [p for p in f["posts"] if p["id"] not in d] for k, f in feeds.items()}

    try:
        latest = load("latest.json")
    except (TypeError, ValueError, KeyError):
        return {"source": "db", "feeds": strip(db_fallback(), saved_deny)}
    saved_deny[:] = latest["deny_ids"]
    stale = (now - pc._ts(latest["generated_at"])).total_seconds() > max_age
    for p in (latest,):
        try:
            return {"source": "latest", "stale": stale, "feeds": strip(files_of(p), latest["deny_ids"])}
        except (ValueError, KeyError):
            pass
    try:
        return {"source": "prev", "stale": True, "feeds": strip(files_of(load("prev.json")), latest["deny_ids"])}
    except (TypeError, ValueError, KeyError):
        return {"source": "db", "feeds": strip(db_fallback(), latest["deny_ids"])}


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
        files, deny = self._files([_row(1, 1), _row(2, 2, "ruliweb")])
        ptr = pc.publish(st, "20261223051700", files, deny, NOW, self.P)
        self.assertEqual(st.puts[-1][0], f"{self.P}/latest.json")
        for key, cc in st.puts[:-1]:
            self.assertIn("/v/20261223051700/", key)
            self.assertIn("immutable", cc)
        self.assertEqual(st.puts[-1][1], "public, max-age=60")
        self.assertEqual(set(ptr["files"]), set(files))
        got = json.loads(st.get(f"{self.P}/latest.json"))
        self.assertEqual(got["run_id"], "20261223051700")

    def test_second_publish_keeps_prev(self):
        st = MemStore(self.root)
        f1, d1 = self._files([_row(1, 1)])
        pc.publish(st, "1", f1, d1, NOW, self.P)
        f2, d2 = self._files([_row(1, 1), _row(2, 1)])
        pc.publish(st, "2", f2, d2, NOW, self.P)
        self.assertEqual(json.loads(st.get(f"{self.P}/prev.json"))["run_id"], "1")
        self.assertEqual(json.loads(st.get(f"{self.P}/latest.json"))["run_id"], "2")

    def test_upload_interrupted_keeps_latest(self):
        st = MemStore(self.root)
        f1, d1 = self._files([_row(1, 1)])
        pc.publish(st, "1", f1, d1, NOW, self.P)
        bad = MemStore(self.root, fail_put_after=2)
        f2, d2 = self._files([_row(1, 1), _row(2, 1, "ruliweb"), _row(3, 1, "theqoo")])
        with self.assertRaises(IOError):
            pc.publish(bad, "2", f2, d2, NOW, self.P)
        self.assertEqual(json.loads(st.get(f"{self.P}/latest.json"))["run_id"], "1")

    def test_verify_failure_keeps_latest(self):
        st = MemStore(self.root)
        f1, d1 = self._files([_row(1, 1)])
        pc.publish(st, "1", f1, d1, NOW, self.P)
        bad = MemStore(self.root, corrupt_get="/v/2/")
        with self.assertRaises(IOError):
            pc.publish(bad, "2", f1, d1, NOW, self.P)
        self.assertEqual(json.loads(st.get(f"{self.P}/latest.json"))["run_id"], "1")

    def test_bad_run_id_rejected(self):
        with self.assertRaises(ValueError):
            pc.publish(MemStore(self.root), "../x", {}, [], NOW, self.P)


class ClientContract(unittest.TestCase):
    """차단 글이 prev·DB 대체 경로로 다시 보이지 않는다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.st = pc.LocalStore(self.tmp.name)
        self.P = "community/v1"
        self.target = _row(50, 1, title="나중에 차단될 글 제목")
        rows = [self.target, _row(51, 1)]
        f1, d1 = pc.build(rows, _blocked, NOW)                       # 실행 1: 아직 차단 전 → prev 에 들어간다
        pc.publish(self.st, "1", f1, d1, NOW, self.P)
        later = lambda t: _blocked(t) or "나중에 차단될" in t        # 관리자가 차단 추가
        f2, d2 = pc.build(rows, later, NOW)                          # 실행 2: latest 에서는 빠지고 deny_ids 에 들어간다
        pc.publish(self.st, "2", f2, d2, NOW, self.P)
        self.db_rows = {"w3h/all": {"posts": [{k: r[k] for k in pc.FIELDS} for r in rows]}}   # DB 는 아직 글을 갖고 있다

    def tearDown(self):
        self.tmp.cleanup()

    def _ids(self, res):
        return {p["id"] for posts in res["feeds"].values() for p in posts}

    def test_latest_ok(self):
        saved = []
        res = reference_read(self.st, self.P, lambda: self.db_rows, saved, NOW)
        self.assertEqual(res["source"], "latest")
        self.assertNotIn(self.target["id"], self._ids(res))
        self.assertEqual(saved, [self.target["id"]])

    def test_latest_file_broken_prev_filtered_by_latest_deny(self):
        p = json.loads(self.st.get(f"{self.P}/latest.json"))
        key = p["files"]["w3h/all"]["key"]
        self.st.put(key, b"{}", "x")                                # 변조(해시 불일치)
        res = reference_read(self.st, self.P, lambda: self.db_rows, [], NOW)
        self.assertEqual(res["source"], "prev")
        self.assertNotIn(self.target["id"], self._ids(res))       # prev 에는 있었지만 latest deny 로 걸러짐

    def test_latest_pointer_broken_goes_db_with_saved_deny(self):
        saved = []
        reference_read(self.st, self.P, lambda: self.db_rows, saved, NOW)   # 정상 때 deny 저장
        self.st.put(f"{self.P}/latest.json", b"not json", "x")
        res = reference_read(self.st, self.P, lambda: self.db_rows, saved, NOW)
        self.assertEqual(res["source"], "db")                      # prev(차단 전 결과)로 가지 않는다
        self.assertNotIn(self.target["id"], self._ids(res))

    def test_stale_flag(self):
        res = reference_read(self.st, self.P, lambda: self.db_rows, [], NOW + dt.timedelta(hours=4))
        self.assertTrue(res["stale"])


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
            client = unittest.mock.MagicMock()
            client.table.return_value.select.return_value.gte.return_value.order.return_value.limit.return_value.execute.return_value.data = [_row(1, 1)]
            env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": f"local:{d}"}
            self.assertEqual(pc.run_publish(lambda: client, _blocked, NOW, env=env), "published")
            sel = client.table.return_value.select.call_args[0][0]
            self.assertEqual(sel, ",".join(pc.FIELDS))
            self.assertTrue(os.path.exists(os.path.join(d, "community/v1/latest.json")))

    def test_failure_isolated_and_secret_not_logged(self):
        env = {"PUBLIC_CACHE_ENABLED": "1", "PUBLIC_CACHE_STORE": "r2", "R2_ACCOUNT_ID": "acct", "R2_BUCKET": "bkt",
               "R2_ACCESS_KEY_ID": "AKSECRETID", "R2_SECRET_ACCESS_KEY": "TOPSECRETVALUE"}

        def boom():
            raise RuntimeError("db down TOPSECRETVALUE")
        with self.assertLogs("publisher.public_cache", level="WARNING") as cm:
            self.assertEqual(pc.run_publish(boom, _blocked, NOW, env=env), "failed")
        self.assertNotIn("TOPSECRETVALUE", "\n".join(cm.output))
        self.assertNotIn("AKSECRETID", "\n".join(cm.output))

    def test_bad_store_spec_fails_closed(self):
        self.assertEqual(pc.run_publish(lambda: None, _blocked, NOW, env={"PUBLIC_CACHE_ENABLED": "1"}), "failed")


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
        self.assertEqual(self._run(0).call_count, 1)

    def test_not_called_when_save_failed(self):
        self.assertEqual(self._run(None).call_count, 0)


if __name__ == "__main__":
    unittest.main()
