"""크롤러 전용 DB 역할 클라이언트(db/pg_client.py).

1) Unit: 가짜 연결 — 만들어지는 SQL·오류 분류·비밀 비노출·기본 꺼짐.
2) Parity: 로컬 PostgreSQL + PostgREST 가 있을 때만 — 같은 요청을 지금 방식(supabase-py → PostgREST)과 전용 역할로
   각각 보내 응답이 같은지, 전용 역할로 삭제·회원 표 접근이 거부되는지 본다.
3) Driver: 같은 임시 DB 에 psycopg 로 붙어 비밀번호 로그인(SCRAM)·암호화·시간 초과·재연결을 본다.
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import httpx  # noqa: E402
from postgrest import SyncPostgrestClient  # noqa: E402
from postgrest.exceptions import APIError  # noqa: E402
from postgrest.types import CountMethod, ReturnMethod  # noqa: E402

import db.supabase as dbs  # noqa: E402
from db import pg_client  # noqa: E402
from db.pg_client import PgClient  # noqa: E402
from ops.scram_password import scram_verifier  # noqa: E402

MIN = {"returning": ReturnMethod.minimal}
SECRET = "pw-must-not-leak"
REMOTE = f"postgresql://crawler_writer.ref:{SECRET}@pooler.example.invalid:5432/postgres"
LOCAL = "postgresql://crawler_writer@127.0.0.1:1/x"
ROLE_PW = "Synthetic0" * 4      # 임시 DB 전용


class OperationalError(Exception):
    """psycopg 의 같은 이름 예외 대신."""
    sqlstate = None


def _err(state):
    e = Exception(f"원문 {SECRET}")
    e.sqlstate = state
    return e


class _Conn:
    """execute 를 기록하고 정해 둔 결과(값·예외)를 차례로 돌려준다."""

    def __init__(self, results=(), setup=None):
        self.calls, self.results, self.closed, self.rowcount, self.setup = [], list(results), False, 0, setup

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, list(params or [])))
        if "set_config" in sql:
            if self.setup:
                raise self.setup
            return
        r = self.results.pop(0) if self.results else "[]"
        if isinstance(r, Exception):
            raise r
        self.row, self.rowcount = (r,), r if isinstance(r, int) else 1

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


def client(*conns, dsn=LOCAL):
    left = list(conns)
    return PgClient(dsn, connect=lambda d: left.pop(0))


class TestSql(unittest.TestCase):
    def sql(self, build, result="[]"):
        c = _Conn([result])
        build(client(c)).execute()
        return c.calls[-1]

    def test_select_shape(self):
        sql, params = self.sql(lambda c: c.table("keyword_cache").select("source,updated_at").in_("source", ["a", "b"])
                               .gte("updated_at", "2026-01-01").order("updated_at", desc=True).limit(3))
        self.assertIn('FROM (SELECT "source", "updated_at" FROM public."keyword_cache" WHERE "source" IN (%s, %s) '
                      'AND "updated_at" >= %s ORDER BY "updated_at" DESC LIMIT 3) q', sql)
        self.assertEqual(params, ["a", "b", "2026-01-01"])

    def test_values_never_enter_sql(self):
        evil = "x'); DROP TABLE t; --"
        for build in (lambda c: c.table("t").select("a").eq("a", evil),
                      lambda c: c.table("t").select("a").in_("a", [evil]),
                      lambda c: c.table("t").select("a").or_(f'a.eq."{evil}"'),
                      lambda c: c.table("t").upsert({"a": evil}, on_conflict="a", **MIN),
                      lambda c: c.rpc("news_diag_record_run", {"p_run": {"k": evil}, "p_decisions": []})):
            sql, params = self.sql(build)
            self.assertNotIn("DROP", sql)
            self.assertIn("DROP", json.dumps(params))

    def test_bad_names_and_unsupported_calls_are_refused(self):
        c = client(_Conn())
        for f in (lambda: c.table('t"; DROP').select("a"), lambda: c.table("t").select("*"),
                  lambda: c.table("t").select("a").eq("A b", 1), lambda: c.table("t").upsert({"a b": 1}, on_conflict="a", **MIN)):
            self.assertRaises(ValueError, f)
        for f in (lambda: c.rpc("news_diag_purge_v2", {}), lambda: c.rpc("news_diag_record_run", {"p_run": {}}),
                  lambda: c.table("t").upsert({"a": 1}, on_conflict="a"), lambda: c.table("t").upsert({"a": 1}, **MIN),
                  lambda: c.table("t").select("a").or_("a.like.x")):
            self.assertRaises(NotImplementedError, f)
        self.assertFalse(hasattr(c.table("t"), "delete"))

    def test_empty_upsert_sends_nothing_and_count_is_row_count(self):
        conn = _Conn([7])
        c = client(conn)
        self.assertEqual(c.table("t").upsert([], on_conflict="a", count=CountMethod.exact, **MIN).execute().count, 0)
        self.assertEqual(conn.calls, [])
        self.assertEqual(c.table("t").upsert([{"a": 1}], on_conflict="a", count=CountMethod.exact, **MIN).execute().count, 7)


class TestErrors(unittest.TestCase):
    def setUp(self):
        dbs.ledger.reset()

    def kind(self, exc, conn=None):
        conn = conn or _Conn([exc])
        try:
            client(conn).table("t").select("a").execute()
        except Exception as e:  # noqa: BLE001
            self.assertNotIn(SECRET, repr(e) + str(e))
            self.assertIsNone(e.__cause__ or e.__context__)
            return dbs.classify_db_error(e), conn.closed
        self.fail("예외 없음")

    def test_mapping(self):
        self.assertEqual(self.kind(_err("23505")), ("api_error", False))
        self.assertEqual(self.kind(_err("42501")), ("api_error", False))
        self.assertEqual(self.kind(_err("57014")), ("timeout", False))
        for s in ("57P01", "08006", "53300"):
            self.assertEqual(self.kind(_err(s)), ("network", True), s)
        self.assertEqual(self.kind(OperationalError(SECRET)), ("network", True))

    def test_lost_connection_wins_over_the_error_code(self):
        fatal = _err("XX000")
        fatal.diag = SimpleNamespace(severity_nonlocalized="FATAL")
        self.assertEqual(self.kind(fatal), ("network", True))
        dead = _Conn([_err("XX000")])
        dead.close()
        c = client(_Conn())
        c._conn = dead
        with self.assertRaises(httpx.ConnectError):
            c.rpc("news_diag_record_run", {"p_run": {}, "p_decisions": []}).execute()
        self.assertEqual(self.kind(_err("XX000")), ("api_error", False))

    def test_driver_error_text_is_not_passed_on(self):
        e = type("ProgrammingError", (Exception,), {"__module__": "psycopg"})(SECRET)
        self.assertEqual(self.kind(e), ("unknown", False))

    def test_dropped_idle_connection_is_retried_once_for_reads_only(self):
        read = lambda c: c.table("t").select("a").execute().data  # noqa: E731
        gone = lambda: OperationalError(SECRET)  # noqa: E731
        c = client(_Conn(["[]", gone()]), _Conn(['[{"a": 1}]', gone()]), _Conn([gone()]), _Conn())
        read(c)
        self.assertEqual(read(c), [{"a": 1}])
        with self.assertRaises(httpx.ConnectError):            # 새 연결까지 끊기면 거기서 멈춘다
            read(c)
        c = client(_Conn([gone()]), _Conn())
        with self.assertRaises(httpx.ConnectError):            # 방금 연 연결의 실패는 다시 보내지 않는다
            read(c)
        c = client(_Conn(["[]", gone()]), _Conn())
        read(c)
        with self.assertRaises(httpx.ConnectError):            # 함수 호출은 두 번 실행될 수 있어 다시 보내지 않는다
            c.rpc("news_diag_record_run", {"p_run": {}, "p_decisions": []}).execute()

    def test_connection_without_session_setup_is_never_used(self):
        a, b = _Conn(setup=_err("57014")), _Conn(["[]"])
        c = client(a, b)
        with self.assertRaises(httpx.ReadTimeout):
            c.table("t").select("a").execute()
        self.assertTrue(a.closed)
        c.table("t").select("a").execute()
        self.assertIn("set_config", b.calls[0][0])

    def test_assembly_error_passes_through_as_unknown(self):
        with self.assertRaises(ValueError):
            client(_Conn()).table("t").upsert({"a": float("nan")}, on_conflict="a", **MIN).execute()

    def test_guarded_write_retries_once_on_new_connection(self):
        a, b = _Conn([OperationalError(SECRET)]), _Conn([1])
        with patch.object(dbs, "get_client", return_value=client(a, b)), patch.object(dbs.time, "sleep"), \
                self.assertLogs(level="DEBUG") as logs:
            self.assertTrue(dbs.upsert_keywords("daum", [{"keyword": "k", "url": "u"}]))
        self.assertTrue(a.closed)
        self.assertEqual(dbs.ledger.entries, [("keyword_cache", "daum", "ok", None)])
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_rejected_write_is_not_retried(self):
        c = _Conn([_err("42501")])
        with patch.object(dbs, "get_client", return_value=client(c)):
            self.assertFalse(dbs.upsert_keywords("daum", [{"keyword": "k", "url": "u"}]))
        self.assertEqual(dbs.ledger.entries, [("keyword_cache", "daum", "failed", "api_error")])

    def test_hung_connection_is_cut_at_deadline(self):
        left, right = socket.socketpair()
        self.addCleanup(right.close)
        self.addCleanup(left.close)

        class Hung(_Conn):
            def fileno(self):
                return left.fileno()

            def execute(self, sql, params=None):
                if "set_config" not in sql:
                    left.settimeout(20)                       # 끊어 주지 않으면 20초 뒤 다른 오류로 끝난다
                    if left.recv(1) == b"":
                        raise OperationalError("closed")

        t0 = time.monotonic()
        c = PgClient(LOCAL, timeout=-4.7, connect=lambda d: Hung())   # 제한 시간 = timeout + 5초
        with self.assertRaises(httpx.ReadTimeout):
            c.table("t").select("a").execute()
        self.assertLess(time.monotonic() - t0, 10)
        self.assertIsNone(c._conn)


class TestConfig(unittest.TestCase):
    def test_encryption_is_forced_for_remote(self):
        self.assertEqual(pg_client.ssl_kwargs(REMOTE), {"sslmode": "require"})
        self.assertEqual(pg_client.ssl_kwargs(REMOTE + "?sslmode=verify-full"), {})
        self.assertEqual(pg_client.ssl_kwargs(LOCAL), {})
        for bad in (REMOTE + "?sslmode=disable", REMOTE + "?sslmode=prefer", REMOTE + "?host=evil.invalid", "",
                    f"postgresql://u:{SECRET}[@h/x", f"postgresql://u:{SECRET}@h:notaport/x", f"https://u:{SECRET}@h/x",
                    f"postgresql://u:{SECRET}%zz@h/x", f"postgresql://u:{SECRET}\u2100@h/x"):           # 표준 라이브러리는 이 오류 문구에 주소를 통째로 싣는다
            with self.assertRaises(ValueError) as cm:
                PgClient(bad)
            self.assertNotIn(SECRET, str(cm.exception))
        self.assertNotIn(SECRET, repr(PgClient(REMOTE)))

    def test_off_by_default_and_no_silent_fallback(self):
        with patch.object(dbs, "_client", None), patch.object(dbs, "CRAWLER_DATABASE_URL", ""), \
                patch.object(dbs, "create_client", return_value="service") as cc:
            self.assertEqual(dbs.get_client(), "service")
            cc.assert_called_once()
        with patch.object(dbs, "_client", None), patch.object(dbs, "CRAWLER_DATABASE_URL", REMOTE), \
                patch.object(dbs, "create_client") as cc:
            self.assertIsInstance(dbs.get_client(), PgClient)
            cc.assert_not_called()

    def test_workflows_pass_the_secret_only_to_writing_steps(self):
        import yaml
        for name, step in (("crawl.yml", "Run crawler"), ("naver-press-popular.yml", "Run Naver press popular collector")):
            with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as f:
                jobs = yaml.safe_load(f)["jobs"]
            have = [s.get("name") for j in jobs.values() for s in j["steps"] if "CRAWLER_DATABASE_URL" in (s.get("env") or {})]
            self.assertEqual(have, [step])


    def test_driver_is_installed_only_when_the_role_is_on(self):
        import yaml
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as f, \
                open(os.path.join(ROOT, "constraints.txt"), encoding="utf-8") as g:
            self.assertNotIn("psycopg", f.read() + g.read())
        for name in ("crawl.yml", "naver-press-popular.yml"):
            with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as f:
                steps = [s for j in yaml.safe_load(f)["jobs"].values() for s in j["steps"]]
            step, = [s for s in steps if "requirements-pg.txt" in s.get("run", "")]
            self.assertEqual(step["env"], {"DB_ROLE_ON": "${{ secrets.CRAWLER_DATABASE_URL != '' }}"})   # 비밀값은 넘기지 않는다
            for on, want in (("true", "--no-deps --only-binary :all: --require-hashes -r requirements-pg.txt"), ("false", ""), ("", "")):
                r = subprocess.run(["bash", "-e", "-c", 'pip() { echo "$*"; }\n' + step["run"]], env={"PATH": os.environ["PATH"], "DB_ROLE_ON": on},
                                   capture_output=True, text=True, check=True)
                self.assertEqual(r.stdout.strip(), f"install {want}".strip() if want else "", (name, on))

    def test_off_mode_works_without_the_driver(self):
        code = ("import sys; sys.modules['psycopg'] = None; import main, news_naver_press.__main__, db.supabase as d; "
                "d.CRAWLER_DATABASE_URL = ''; d.create_client = lambda *a, **k: 'service'; "
                "assert d.get_client() == 'service' and 'db.pg_client' not in sys.modules")
        env = {k: v for k, v in os.environ.items() if k != "CRAWLER_DATABASE_URL"}
        r = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])


def _tool(name):
    for d in ("/opt/homebrew/opt/postgresql@17/bin", "/usr/lib/postgresql/17/bin"):
        if os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return shutil.which(name)


# 운영과 같게: postgres 는 최고 관리자가 아니고(CREATEROLE), 연결 끊기 권한은 있다(2026-12-24 운영 카탈로그).
BOOTSTRAP = """
CREATE ROLE postgres LOGIN CREATEROLE CREATEDB BYPASSRLS REPLICATION; GRANT pg_signal_backend TO postgres;
ALTER DATABASE postgres OWNER TO postgres;
"""
SCHEMA = """
CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE ROLE service_role NOLOGIN BYPASSRLS;
GRANT service_role TO postgres;
CREATE SCHEMA auth;
CREATE FUNCTION auth.role() RETURNS text LANGUAGE sql STABLE AS $$ SELECT coalesce(current_setting('request.jwt.claims', true)::jsonb ->> 'role','') $$;
CREATE TABLE community_posts(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), title text NOT NULL, content text, image_url text,
  source_url text NOT NULL UNIQUE, source_site text NOT NULL, upvotes int DEFAULT 0, comments int DEFAULT 0, views int DEFAULT 0,
  score double precision DEFAULT 0, img_hash text, created_at timestamptz, collected_at timestamptz DEFAULT now(),
  click_count int DEFAULT 0, fav_count int DEFAULT 0);
CREATE TABLE keyword_cache(source text PRIMARY KEY, keywords jsonb NOT NULL, updated_at timestamptz DEFAULT now());
CREATE TABLE news_issue_cache(source text PRIMARY KEY, issues jsonb NOT NULL, updated_at timestamptz DEFAULT now());
CREATE TABLE trend_block_keywords(id bigserial PRIMARY KEY, type text NOT NULL, value text NOT NULL, description text, enabled boolean NOT NULL DEFAULT true);
CREATE TABLE user_data(user_id uuid PRIMARY KEY, data jsonb);
CREATE TABLE diag(run jsonb, decisions jsonb);
CREATE FUNCTION news_diag_record_run(p_run jsonb, p_decisions jsonb) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = pg_catalog, public AS $$ BEGIN INSERT INTO public.diag VALUES (p_run, p_decisions); RETURN '00000000-0000-0000-0000-000000000001'; END $$;
REVOKE ALL ON FUNCTION news_diag_record_run(jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION news_diag_record_run(jsonb, jsonb) TO service_role;
GRANT ALL ON community_posts, keyword_cache, news_issue_cache, trend_block_keywords, user_data TO service_role;
ALTER TABLE community_posts ENABLE ROW LEVEL SECURITY; ALTER TABLE keyword_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE news_issue_cache ENABLE ROW LEVEL SECURITY; ALTER TABLE trend_block_keywords ENABLE ROW LEVEL SECURITY;
CREATE POLICY "public read" ON community_posts FOR SELECT USING (true);
CREATE POLICY "service write" ON community_posts FOR ALL USING (auth.role() = 'service_role');
CREATE POLICY "public read" ON keyword_cache FOR SELECT USING (true);
CREATE POLICY "public read" ON news_issue_cache FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY "public read" ON trend_block_keywords FOR SELECT TO anon, authenticated USING (true);
INSERT INTO trend_block_keywords(type, value, enabled) VALUES ('keyword','차단어',true),('pattern','a.*b',true),('keyword','꺼짐',false);
"""


@unittest.skipUnless(all(_tool(t) for t in ("initdb", "pg_ctl", "psql")) and shutil.which("postgrest"),
                     "로컬 PostgreSQL·PostgREST 없음")
class TestParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cpg")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        data = os.path.join(cls.tmp, "d")
        env = dict(os.environ, LC_ALL="C")
        subprocess.run([_tool("initdb"), "-D", data, "-U", "supabase_admin", "--auth=trust", "-E", "UTF8", "--no-locale"],
                       check=True, capture_output=True, env=env)
        with open(os.path.join(data, "pg_hba.conf"), "r+") as f:         # 전용 역할만 비밀번호(SCRAM)로 — 운영과 같다
            rest = f.read()
            f.seek(0)
            f.write("host all crawler_writer 127.0.0.1/32 scram-sha-256\n" + rest)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", os.path.join(data, "server.key"), "-out", os.path.join(data, "server.crt")],
                       check=True, capture_output=True)
        os.chmod(os.path.join(data, "server.key"), 0o600)
        cls.cert = os.path.join(data, "server.crt")
        cls.port = cls._free_port()
        subprocess.run([_tool("pg_ctl"), "-D", data, "-w", "-l", os.path.join(cls.tmp, "log"), "-o",
                        f"-h 127.0.0.1 -p {cls.port} -k {cls.tmp} -c timezone=UTC -c fsync=off -c ssl=on", "start"],
                       check=True, capture_output=True, env=env)
        cls.addClassCleanup(subprocess.run, [_tool("pg_ctl"), "-D", data, "-m", "immediate", "stop"], capture_output=True)
        cls.admin(BOOTSTRAP, "supabase_admin")
        cls.admin(SCHEMA)
        with open(os.path.join(ROOT, "docs", "sql", "crawler-writer-role-apply.sql"), encoding="utf-8") as f:
            cls.admin(f.read())
        cls.admin(f"ALTER ROLE crawler_writer LOGIN PASSWORD '{scram_verifier(ROLE_PW)}'; ALTER ROLE crawler_writer SET timezone = 'Asia/Seoul'")  # 세션 시간대는 코드가 UTC 로 맞춘다
        http = cls._free_port()
        conf = os.path.join(cls.tmp, "p.conf")
        with open(conf, "w") as f:
            f.write(f'db-uri = "postgresql://postgres@127.0.0.1:{cls.port}/postgres"\ndb-schemas = "public"\n'
                    f'db-anon-role = "service_role"\nserver-host = "127.0.0.1"\nserver-port = {http}\n')
        p = subprocess.Popen([shutil.which("postgrest"), conf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(p.wait)
        cls.addClassCleanup(p.terminate)
        url = f"http://127.0.0.1:{http}"
        for _ in range(100):
            try:
                urllib.request.urlopen(url + "/keyword_cache", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        cls.rest = SyncPostgrestClient(url)
        cls.addClassCleanup(cls.rest.aclose)
        cls.pg = cls.role_client()
        cls.addClassCleanup(cls.pg.close)

    @classmethod
    def role_client(cls, pw=ROLE_PW, query="", timeout=30):
        return PgClient(f"postgresql://crawler_writer:{pw}@127.0.0.1:{cls.port}/postgres{query}", timeout=timeout)

    @staticmethod
    def _free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @classmethod
    def admin(cls, sql, user="postgres"):
        r = subprocess.run([_tool("psql"), "-X", "-h", "127.0.0.1", "-p", str(cls.port), "-U", user, "-d", "postgres",
                            "-At", "-q", "-v", "ON_ERROR_STOP=1"], input=sql, text=True, capture_output=True)
        if r.returncode:
            raise AssertionError(r.stderr)
        return r.stdout.strip()

    def setUp(self):
        self.admin("TRUNCATE community_posts, keyword_cache, news_issue_cache, diag")

    ROWS = [
        {"title": "한글 '따옴표' \"큰\" %s \\ 끝", "content": None, "image_url": None, "source_url": "https://x/1?a=1,2&b=(3)", "source_site": "clien",
         "upvotes": 3, "comments": 0, "views": 10, "score": 12.345678901234567, "img_hash": None,
         "created_at": "2026-12-24T03:00:00.123456", "collected_at": "2026-12-24T03:00:00.120000+00:00"},
        {"title": "둘 🙂\n줄바꿈", "content": "본문", "image_url": "https://i/2.jpg", "source_url": "https://x/2", "source_site": "82cook",
         "upvotes": 0, "comments": 5, "views": 0, "score": 7.0, "img_hash": "ff",
         "created_at": "2026-12-24T03:00:00", "collected_at": "2026-12-24T12:00:00+09:00"},
    ]

    def both(self, build):
        a, b = build(self.rest).execute(), build(self.pg).execute()
        if a is None or b is None:
            self.assertEqual((a, b), (None, None))
            return None
        self.assertEqual(json.dumps(a.data, sort_keys=True), json.dumps(b.data, sort_keys=True))
        return b.data

    def rows_after(self, c, rows, table="community_posts", key="source_url", **kw):
        res = c.table(table).upsert(rows, on_conflict=key, **MIN, **kw).execute()
        out = self.admin(f"SELECT coalesce(json_agg(to_jsonb(t) - 'id' ORDER BY {key}),'[]') FROM {table} t")
        self.admin(f"TRUNCATE {table}")
        return out, res.count

    def test_upsert_stores_the_same_rows_and_count(self):
        uneven = [dict(self.ROWS[0]), {k: v for k, v in self.ROWS[1].items() if k != "image_url"}]
        for rows in (self.ROWS, uneven, self.ROWS[:1], self.ROWS[0]):
            a = self.rows_after(self.rest, rows, count=CountMethod.exact)
            b = self.rows_after(self.pg, rows, count=CountMethod.exact)
            self.assertEqual(a, b)
            self.assertEqual(b[1], len(rows) if isinstance(rows, list) else 1)

    def test_update_on_conflict_keeps_id_and_untouched_columns(self):
        for c in (self.rest, self.pg):
            self.admin("TRUNCATE community_posts")
            c.table("community_posts").upsert(self.ROWS, on_conflict="source_url", **MIN).execute()
            self.admin("UPDATE community_posts SET click_count = 9, fav_count = 4")
            before = self.admin("SELECT string_agg(id::text, ',' ORDER BY source_url) FROM community_posts")
            c.table("community_posts").upsert([dict(self.ROWS[0], views=99)], on_conflict="source_url", **MIN).execute()
            self.assertEqual(self.admin("SELECT string_agg(id::text, ',' ORDER BY source_url) FROM community_posts"), before)
            self.assertEqual(self.admin("SELECT views, click_count, fav_count FROM community_posts WHERE source_url LIKE '%/1?%'"), "99|9|4")

    def test_reads_are_identical(self):
        self.pg.table("community_posts").upsert(self.ROWS, on_conflict="source_url", **MIN).execute()
        cols = "id,title,source_site,image_url,source_url,upvotes,comments,views,score,created_at,collected_at"
        got = self.both(lambda c: c.table("community_posts").select(cols).in_("source_url", [r["source_url"] for r in self.ROWS]).order("score", desc=True))
        self.assertEqual([len(got), got[0]["collected_at"]], [2, "2026-12-24T03:00:00.12+00:00"])
        self.both(lambda c: c.table("community_posts").select(cols).in_("source_url", ["없음"]))
        self.both(lambda c: c.table("community_posts").select(cols).gte("collected_at", "2026-12-24T03:00:00.1+00:00"))
        ts, pid = got[0]["collected_at"], got[0]["id"]
        page = self.both(lambda c: c.table("community_posts").select(cols).gte("collected_at", "2026-01-01T00:00:00+00:00")
                         .or_(f'collected_at.lt."{ts}",and(collected_at.eq."{ts}",id.lt.{pid})')
                         .order("collected_at", desc=True).order("id", desc=True).limit(5))
        self.assertEqual(len(page), 1)
        blocked = self.both(lambda c: c.table("trend_block_keywords").select("type,value").eq("enabled", True).order("value"))
        self.assertEqual(len(blocked), 2)

    def test_single_row_reads_and_json_columns(self):
        kw = [{"keyword": "가 '나' %", "url": "https://x/?q=1"}, {"n": 1.50, "b": True, "z": None}]
        for c in (self.rest, self.pg):
            c.table("keyword_cache").upsert({"source": "daum", "keywords": kw, "updated_at": "2026-12-24T03:00:00+00:00"},
                                            on_conflict="source", **MIN).execute()
            self.assertEqual(json.loads(self.admin("SELECT keywords FROM keyword_cache")), kw)
        self.both(lambda c: c.table("keyword_cache").select("keywords,updated_at").eq("source", "daum").maybe_single())
        self.assertIsNone(self.both(lambda c: c.table("keyword_cache").select("keywords").eq("source", "none").maybe_single()))
        self.pg.table("keyword_cache").upsert({"source": "nate", "keywords": []}, on_conflict="source", **MIN).execute()
        for c in (self.rest, self.pg):
            self.assertRaises(APIError, c.table("keyword_cache").select("source").maybe_single().execute)

    def test_errors_classify_the_same(self):
        dup = [self.ROWS[0], self.ROWS[0]]
        bad = [dict(self.ROWS[0], title=None)]
        nul = [dict(self.ROWS[0], title="a\x00b")]
        for rows in (dup, bad, nul):
            for c in (self.rest, self.pg):
                with self.assertRaises(APIError) as cm:
                    c.table("community_posts").upsert(rows, on_conflict="source_url", **MIN).execute()
                self.assertEqual(dbs.classify_db_error(cm.exception), "api_error")
                self.assertEqual(self.admin("SELECT count(*) FROM community_posts"), "0")

    def test_whole_module_works_with_the_role(self):
        from tests.test_post_save_failure import _posts
        dbs.ledger.reset()
        with patch.object(dbs, "get_client", return_value=self.pg):
            self.assertEqual(dbs.upsert_posts(_posts(3)), 3)
            self.assertTrue(dbs.upsert_keywords("nate", [{"keyword": "k", "url": "u"}]))
            self.assertIsInstance(dbs.fetch_keyword_updated_at(["nate"])["nate"], str)
            self.assertTrue(dbs.upsert_generic_snapshot("naver_press_popular", {"a": 1}))
            self.assertEqual(dbs.fetch_news_issues("naver_press_popular"), {"a": 1})
            self.assertTrue(dbs.record_news_diagnostics({"run_key": "r"}, [{"k": 1}]))
        self.assertEqual({e[2] for e in dbs.ledger.entries}, {"ok"})
        self.assertEqual(self.admin("SELECT count(*) FROM diag"), "1")

    def test_role_cannot_delete_or_reach_member_data(self):
        run = self.pg._run
        for sql in ("DELETE FROM community_posts", "TRUNCATE keyword_cache", "SELECT data::text FROM user_data",
                    "UPDATE trend_block_keywords SET value = 'x'",
                    "DELETE FROM keyword_cache", "DELETE FROM news_issue_cache", "DELETE FROM trend_block_keywords", "SELECT count(*)::text FROM diag", "SET ROLE service_role",
                    "CREATE TABLE public.x(i int)"):
            with self.assertRaises(APIError, msg=sql) as cm:
                run(sql, [], False)
            self.assertEqual(cm.exception.code, "42501", sql)

    def test_apply_stops_when_anything_else_is_reachable(self):
        with open(os.path.join(ROOT, "docs", "sql", "crawler-writer-role-apply.sql"), encoding="utf-8") as f:
            check = re.search(r"DO \$post\$.*?END \$post\$;", f.read(), re.S).group(0)
        self.admin(check)
        fn = "CREATE FUNCTION public.zz() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1';"
        self.admin(f"BEGIN; {fn} REVOKE ALL ON FUNCTION zz() FROM PUBLIC; {check} ROLLBACK;")
        tables = ("community_posts", "keyword_cache", "news_issue_cache", "trend_block_keywords")
        for widen, name in [(fn, "zz()"), ("GRANT SELECT ON user_data TO PUBLIC;", "user_data"),
                            ("GRANT UPDATE (data) ON user_data TO crawler_writer;", "user_data"),
                            ("GRANT INSERT ON trend_block_keywords TO crawler_writer;", "trend_block_keywords"),
                            ("GRANT CREATE ON SCHEMA public TO crawler_writer;", "CREATE on schema public"),
                            ("GRANT anon TO crawler_writer;", "role anon")] + [
                               (f"GRANT DELETE ON {t} TO crawler_writer;", t) for t in tables]:
            with self.assertRaises(AssertionError, msg=widen) as cm:
                self.admin(f"BEGIN; {widen} {check} ROLLBACK;")
            self.assertRegex(str(cm.exception), "STOP: .*: " + re.escape(name) + "\n")

    def test_revoke_file_blocks_the_role(self):
        with open(os.path.join(ROOT, "docs", "sql", "crawler-writer-role-revoke.sql"), encoding="utf-8") as f:
            sql = f.read()
        live = "SELECT count(*) FROM pg_stat_activity WHERE usename = 'crawler_writer'"
        self.ask(self.pg, "SELECT 1::text")
        self.assertNotEqual(self.admin(live), "0")
        try:
            self.admin(sql)
            for _ in range(50):                                # 끊기 신호는 비동기다
                if self.admin(live) == "0":
                    break
                time.sleep(0.1)
            self.assertEqual(self.admin(live), "0")
            self.assertEqual(self.admin(
                "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' "
                "AND has_table_privilege('crawler_writer', oid, 'SELECT,INSERT,UPDATE,DELETE')"), "0")
            self.assertEqual(self.admin("SELECT has_function_privilege('crawler_writer', 'news_diag_record_run(jsonb,jsonb)', 'EXECUTE')"), "f")
            with self.assertRaises(httpx.ConnectError):
                self.role_client().table("keyword_cache").select("source").execute()
        finally:
            self.pg.close()                                    # 회수 파일이 열린 연결을 끊었다
            self.admin(f"ALTER ROLE crawler_writer LOGIN PASSWORD '{scram_verifier(ROLE_PW)}'; GRANT SELECT, INSERT, UPDATE ON community_posts, keyword_cache, news_issue_cache TO crawler_writer;"
                       "GRANT SELECT ON trend_block_keywords TO crawler_writer; GRANT EXECUTE ON FUNCTION news_diag_record_run(jsonb, jsonb) TO crawler_writer")

    # ── 실제 드라이버(psycopg) ──────────────────────
    def own(self, **kw):
        c = self.role_client(**kw)
        self.addCleanup(c.close)
        return c

    @staticmethod
    def ask(c, sql):
        return c._run(sql, [], True)[0]

    def test_wrong_password_is_a_connection_error_without_the_secret(self):
        bad = "Wrong" * 8
        with self.assertRaises(httpx.ConnectError) as cm:
            self.ask(self.own(pw=bad), "SELECT 1::text")
        self.assertNotIn(bad, repr(cm.exception) + str(cm.exception.__context__) + str(cm.exception.__cause__))

    def test_encrypted_connection_and_certificate_check(self):
        q = "SELECT ssl::text FROM pg_stat_ssl WHERE pid = pg_backend_pid()"
        self.assertEqual(self.ask(self.own(query="?sslmode=require"), q), "true")
        self.assertEqual(self.ask(self.own(query=f"?sslmode=verify-full&sslrootcert={self.cert}"), q), "true")
        other = os.path.join(self.tmp, "other.crt")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=other",
                        "-keyout", os.path.join(self.tmp, "other.key"), "-out", other], check=True, capture_output=True)
        with self.assertRaises(httpx.ConnectError):
            self.ask(self.own(query=f"?sslmode=verify-full&sslrootcert={other}"), q)

    def test_statement_timeout_keeps_the_connection(self):
        c = self.own(timeout=0.3)
        pid = self.ask(c, "SELECT pg_backend_pid()::text")
        t = time.monotonic()
        with self.assertRaises(httpx.ReadTimeout):
            self.ask(c, "SELECT pg_sleep(5)::text")
        self.assertLess(time.monotonic() - t, 2)
        self.assertEqual(self.ask(c, "SELECT pg_backend_pid()::text"), pid)

    def test_frozen_server_is_cut_and_next_request_reconnects(self):
        c = self.own(timeout=0.3)                              # 실제 제한은 0.3 + 5초
        pid = int(self.ask(c, "SELECT pg_backend_pid()::text"))
        os.kill(pid, signal.SIGSTOP)                           # DB 가 답하지 않는 상태(이 시험이 띄운 임시 DB 의 프로세스)
        try:
            t = time.monotonic()
            with self.assertRaises(httpx.ReadTimeout):
                self.ask(c, "SELECT 1::text")
            self.assertLess(time.monotonic() - t, 8)
            self.assertNotEqual(self.ask(c, "SELECT pg_backend_pid()::text"), str(pid))
        finally:
            os.kill(pid, signal.SIGCONT)

    def test_silent_port_gives_up_at_the_connect_limit(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)                                        # 받기만 하고 답하지 않는다
            t = time.monotonic()
            with patch.object(pg_client, "CONNECT_TIMEOUT_SECONDS", 2), self.assertRaises(httpx.ConnectError):
                self.ask(PgClient(f"postgresql://crawler_writer:x@127.0.0.1:{s.getsockname()[1]}/postgres"), "SELECT 1::text")
            self.assertLess(time.monotonic() - t, 5)

    def test_silence_right_after_login_is_cut(self):
        with socket.socket() as s:                             # 로그인까지만 이어 주고 그 뒤 요청은 삼키는 풀러
            s.bind(("127.0.0.1", 0))
            s.listen(1)

            def relay():
                a, _ = s.accept()
                b = socket.create_connection(("127.0.0.1", self.port))

                def back():
                    while d := b.recv(65536):
                        a.sendall(d)
                threading.Thread(target=back, daemon=True).start()
                with a, b:
                    while d := a.recv(65536):
                        if not d.startswith((b"Q", b"P")):     # 요청(Query·Parse)만 삼킨다
                            b.sendall(d)
                    b.shutdown(socket.SHUT_RDWR)
            threading.Thread(target=relay, daemon=True).start()
            c = PgClient(f"postgresql://crawler_writer:{ROLE_PW}@127.0.0.1:{s.getsockname()[1]}/postgres?sslmode=disable&gssencmode=disable")
            t = time.monotonic()
            with patch.object(pg_client, "CONNECT_TIMEOUT_SECONDS", 2), self.assertRaises(httpx.ReadTimeout):
                self.ask(c, "SELECT 1::text")
            self.assertLess(time.monotonic() - t, 5)
            self.assertIsNone(c._conn)

    def test_read_after_an_idle_drop_succeeds(self):
        c = self.own()
        c.table("keyword_cache").upsert({"source": "nate", "keywords": []}, on_conflict="source", **MIN).execute()
        self.admin(f"SELECT pg_terminate_backend({self.ask(c, 'SELECT pg_backend_pid()::text')})")
        self.assertEqual(c.table("keyword_cache").select("source").execute().data, [{"source": "nate"}])

    def test_dropped_connection_recovers_within_one_save(self):
        c = self.own()
        dbs.ledger.reset()
        with patch.object(dbs, "get_client", return_value=c), patch.object(dbs.time, "sleep"):
            self.assertTrue(dbs.upsert_keywords("nate", [{"keyword": "a", "url": "u"}]))
            self.admin(f"SELECT pg_terminate_backend({self.ask(c, 'SELECT pg_backend_pid()::text')})")
            self.assertTrue(dbs.upsert_keywords("nate", [{"keyword": "b", "url": "u"}]))
        self.assertEqual(self.admin("SELECT keywords -> 0 ->> 'keyword' FROM keyword_cache"), "b")

    def test_too_many_connections_is_a_connection_error(self):
        self.pg.close()
        held = [self.own() for _ in range(3)]
        for c in held:
            self.ask(c, "SELECT 1::text")
        with self.assertRaises(httpx.ConnectError):
            self.ask(self.own(), "SELECT 1::text")


if __name__ == "__main__":
    unittest.main()
