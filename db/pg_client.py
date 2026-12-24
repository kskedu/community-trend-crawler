"""크롤러 전용 DB 역할(crawler_writer)로 직접 연결하는 얇은 클라이언트(기본 꺼짐 · CRAWLER_DATABASE_URL 이 있을 때만).

왜: 지금 크롤러는 모든 표를 읽고 지울 수 있는 서비스 키를 쓴다. 이 역할은 표 4개·함수 1개만 쓰고 삭제·회원 정보
접근이 안 된다(권한은 DB 가 강제한다). 설계·검증·회수 절차: docs/crawler-db-role.md

호출 모양은 이 저장소가 실제로 쓰는 supabase-py 부분만 같다(그 밖의 호출은 NotImplementedError — 조용히 다른 뜻이 되지 않게):
  table(t).select(열,…).eq/gte/in_/or_/order/limit/maybe_single().execute()
  table(t).upsert(행, on_conflict=…, returning=minimal, count=exact).execute()
  rpc("news_diag_record_run", {...}).execute()

같은 값을 돌려주기 위해 결과를 PostgREST 처럼 DB 의 JSON 변환으로 받는다(시각 표기·숫자·jsonb 가 그대로 같다 · 세션 UTC).
오류는 기존 분류(db/supabase.py classify_db_error)가 그대로 알아보는 예외로 바꾼다:
  서버가 요청을 거부 → APIError(code=SQLSTATE) · 시간 초과 → httpx.ReadTimeout · 연결 문제 → httpx.ConnectError
원문 메시지에는 값·주소가 실릴 수 있어 옮기지 않는다.
"""
import json
import os
import re
import socket
import threading
from types import SimpleNamespace
from typing import Any, Callable, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

import httpx
from postgrest.exceptions import APIError
from postgrest.types import ReturnMethod

CONNECT_TIMEOUT_SECONDS = 15
_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_OPS = {"eq": "=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
_SAFE_SSL = ("require", "verify-ca", "verify-full")
# 부를 수 있는 함수와 인자 형식(전용 역할에 실행 권한이 있는 것만)
_RPC_ARGS = {"news_diag_record_run": {"p_run": "jsonb", "p_decisions": "jsonb"}}


def _ident(name: str) -> str:
    name = str(name).strip()
    if not _NAME.match(name):
        raise ValueError("허용하지 않는 이름 형식")
    return f'"{name}"'


def _text(v: Any) -> str:
    """비교 값은 글자로 보내고 열 형식에 맞춘 해석은 DB 에 맡긴다(PostgREST 와 같은 방식)."""
    return ("true" if v else "false") if isinstance(v, bool) else str(v)


def _json(v: Any) -> str:
    """요청 본문. httpx 와 같은 규칙 — NaN·Infinity 는 ValueError."""
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _split(s: str) -> List[str]:
    """or_ 식을 맨 바깥 쉼표로 나눈다(따옴표·괄호 안의 쉼표는 그대로)."""
    out, depth, quoted, cur = [], 0, False, ""
    for ch in s:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in "()":
            depth += 1 if ch == "(" else -1
        if ch == "," and depth == 0 and not quoted:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if depth or quoted:
        raise ValueError("or 조건 형식 오류")
    return out + [cur]


def _logic(expr: str, joiner: str) -> Tuple[str, List[str]]:
    parts, params = [], []
    for term in _split(expr):
        m = re.match(r"^(and|or)\((.*)\)$", term, re.S)
        if m:
            sql, ps = _logic(m.group(2), m.group(1).upper())
        else:
            col, op, val = (term.split(".", 2) + ["", ""])[:3]
            if op not in _OPS or "\\" in val:
                raise NotImplementedError("지원하지 않는 or 조건")
            if len(val) >= 2 and val[0] == val[-1] == '"':
                val = val[1:-1]
            sql, ps = f"{_ident(col)} {_OPS[op]} %s", [val]
        parts.append(sql)
        params += ps
    return "(" + f" {joiner} ".join(parts) + ")", params


class _Select:
    def __init__(self, client: "PgClient", table: str, columns: Tuple[str, ...]):
        names = [c for col in columns for c in col.split(",")]
        self._client, self._table = client, _ident(table)
        self._cols = ", ".join(_ident(c) for c in names)       # '*' 는 받지 않는다 — 읽는 열을 늘 밝힌다
        self._where: List[str] = []
        self._params: List[Any] = []
        self._order: List[str] = []
        self._limit: Optional[int] = None
        self._single = False

    def _cmp(self, column: str, op: str, value: Any) -> "_Select":
        self._where.append(f"{_ident(column)} {op} %s")
        self._params.append(_text(value))
        return self

    def eq(self, column: str, value: Any) -> "_Select":
        return self._cmp(column, "=", value)

    def gte(self, column: str, value: Any) -> "_Select":
        return self._cmp(column, ">=", value)

    def in_(self, column: str, values) -> "_Select":
        values = [_text(v) for v in values]
        col = _ident(column)
        self._where.append(f"{col} IN ({', '.join(['%s'] * len(values))})" if values else "false")
        self._params += values
        return self

    def or_(self, filters: str) -> "_Select":
        sql, params = _logic(filters, "OR")
        self._where.append(sql)
        self._params += params
        return self

    def order(self, column: str, desc: bool = False) -> "_Select":
        self._order.append(f"{_ident(column)} {'DESC' if desc else 'ASC'}")
        return self

    def limit(self, size: int) -> "_Select":
        self._limit = int(size)
        return self

    def maybe_single(self) -> "_Select":
        self._single = True
        return self

    def execute(self):
        q = f"SELECT {self._cols} FROM public.{self._table}"
        if self._where:
            q += " WHERE " + " AND ".join(self._where)
        if self._order:
            q += " ORDER BY " + ", ".join(self._order)
        if self._limit is not None:
            q += f" LIMIT {self._limit}"
        text, _ = self._client._run(f"SELECT coalesce(json_agg(q), '[]'::json)::text FROM ({q}) q", self._params, True,
                                    retry=True)
        rows = json.loads(text)
        if not self._single:
            return SimpleNamespace(data=rows, count=None)
        if not rows:
            return None                                       # postgrest 1.0.2 maybe_single: 0행이면 응답 자체가 None
        if len(rows) > 1:
            raise APIError({"message": "여러 행", "code": "PGRST116"})
        return SimpleNamespace(data=rows[0], count=None)


class _Upsert:
    def __init__(self, client: "PgClient", table: str, rows, on_conflict: str, returning, count):
        if returning != ReturnMethod.minimal or not on_conflict:
            raise NotImplementedError("upsert 는 on_conflict 와 returning=minimal 만 지원")
        self._client, self._count = client, count
        self._rows = list(rows) if isinstance(rows, (list, tuple)) else [rows]
        cols = sorted({k for r in self._rows for k in r})     # 행마다 키가 다르면 없는 값은 null(기존과 같음)
        c = ", ".join(_ident(k) for k in cols)
        sets = ", ".join(f"{_ident(k)} = EXCLUDED.{_ident(k)}" for k in cols)
        keys = ", ".join(_ident(k) for k in on_conflict.split(","))
        t = f"public.{_ident(table)}"
        self._sql = (f"INSERT INTO {t} ({c}) SELECT {c} FROM json_populate_recordset(null::{t}, %s::json) "
                     f"ON CONFLICT ({keys}) DO UPDATE SET {sets}")

    def execute(self):
        if not self._rows:
            return SimpleNamespace(data=[], count=0 if self._count else None)
        _, n = self._client._run(self._sql, [_json(self._rows)], False)
        return SimpleNamespace(data=[], count=n if self._count else None)


class _Table:
    def __init__(self, client: "PgClient", name: str):
        self._client, self._name = client, name

    def select(self, *columns: str) -> _Select:
        return _Select(self._client, self._name, columns)

    def upsert(self, rows, on_conflict: str = "", returning=ReturnMethod.representation, count=None) -> _Upsert:
        return _Upsert(self._client, self._name, rows, on_conflict, returning, count)


class _Rpc:
    def __init__(self, client: "PgClient", name: str, params: dict):
        types = _RPC_ARGS.get(name)
        if types is None or set(params) != set(types):
            raise NotImplementedError("허용하지 않는 함수 호출")
        self._client, self._params = client, params
        args = ", ".join(f"{_ident(k)} => %s::{types[k]}" for k in params)
        self._sql = f"SELECT to_json(public.{_ident(name)}({args}))::text"

    def execute(self):
        text, _ = self._client._run(self._sql, [_json(v) for v in self._params.values()], True)
        return SimpleNamespace(data=json.loads(text) if text else None, count=None)


def ssl_kwargs(dsn: str) -> dict:
    """원격 연결은 암호화를 강제한다. 주소에 약한 sslmode 가 적혀 있으면 연결하지 않는다."""
    try:
        u = urlsplit(dsn)
        if re.search(r"%(?![0-9A-Fa-f]{2})", dsn):            # 드라이버는 이 오류 문구에 비밀번호를 싣는다
            raise ValueError
        ok = u.scheme in ("postgresql", "postgres") and bool(u.hostname) and bool(u.username) and u.port != 0
    except ValueError:                                        # 표준 라이브러리 오류 문구에는 주소(비밀번호)가 실릴 수 있다
        ok = False
    if not ok:
        raise ValueError("CRAWLER_DATABASE_URL 형식 오류")
    q = parse_qs(u.query)
    if "host" in q or "hostaddr" in q:
        raise ValueError("CRAWLER_DATABASE_URL 형식 오류")     # 뒤에 붙은 host 가 앞의 주소를 바꾸지 못하게
    mode = q.get("sslmode", [None])[-1]
    if u.hostname in _LOCAL_HOSTS or mode in _SAFE_SSL:
        return {}
    if mode is None:
        return {"sslmode": "require"}
    raise ValueError("CRAWLER_DATABASE_URL 의 sslmode 가 약함")


def _psycopg_connect(dsn: str):
    import psycopg  # 전용 역할을 쓸 때만 필요하다
    conn = psycopg.connect(
        dsn, autocommit=True, prepare_threshold=None, connect_timeout=CONNECT_TIMEOUT_SECONDS,
        application_name="community-trend-crawler", keepalives=1, keepalives_idle=10, keepalives_interval=5,
        keepalives_count=4, **ssl_kwargs(dsn))
    return conn


class _Deadline:
    """응답 없는 연결에 묶이지 않게 한다(2026-11-04 장애 때 1회 실행이 13분 걸린 일의 재발 방지).

    DB 의 statement_timeout 은 요청이 DB 에 닿은 뒤에만 센다. 풀러나 네트워크가 답하지 않는 경우를 위해
    제한 시간이 지나면 소켓을 닫아 드라이버가 연결 끊김으로 돌아오게 한다.
    """

    def __init__(self, conn, seconds: float):
        self.fired = False
        self._conn = conn
        self._t = threading.Timer(seconds, self._cut)
        self._t.daemon = True

    def _cut(self):
        self.fired = True
        try:
            s = socket.socket(fileno=os.dup(self._conn.fileno()))
            try:
                s.shutdown(socket.SHUT_RDWR)
            finally:
                s.close()
        except Exception:  # noqa: BLE001 — 그 사이 이미 닫힌 연결
            pass

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._t.cancel()
        return False


def _close(conn):
    try:
        conn.close()
    except Exception:  # noqa: BLE001 — 이미 끊긴 연결
        pass


class PgClient:
    def __init__(self, dsn: str, timeout: float = 30, connect: Optional[Callable] = None):
        ssl_kwargs(dsn)                                       # 형식·암호화 설정은 만들 때 바로 확인한다
        self._dsn, self._timeout = dsn, timeout
        self._connect = connect or _psycopg_connect
        self._conn = None

    def __repr__(self) -> str:                                # 비밀번호가 든 주소를 로그에 남기지 않는다
        return "PgClient()"

    def table(self, name: str) -> _Table:
        return _Table(self, name)

    def rpc(self, name: str, params: dict) -> _Rpc:
        return _Rpc(self, name, params)

    def close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            _close(conn)

    def _open(self):
        conn = err = None
        try:
            conn = self._connect(self._dsn)
        except Exception as e:  # noqa: BLE001 — 아래에서 종류별로 바꾼다
            err = self._translate(e, False, None)
        if err:
            raise err
        try:                                                  # 로그인 직후 답이 없을 때도 묶이지 않게 여기에도 제한을 둔다
            self._call(conn, "SELECT set_config('TimeZone', 'UTC', false), set_config('statement_timeout', %s, false)",
                       [str(int(self._timeout * 1000))], False, CONNECT_TIMEOUT_SECONDS)
        except BaseException:
            _close(conn)                                      # 설정이 안 된 연결은 다시 쓰지 않는다
            raise
        self._conn = conn

    def _run(self, sql: str, params: List[Any], fetch: bool, retry: bool = False):
        """retry: 읽기 전용. 쉬는 동안 끊긴 연결이면 새 연결로 1회만 다시 보낸다(쓰기는 _guarded_write 가 맡는다)."""
        if self._conn is not None and retry:
            try:
                return self._call(self._conn, sql, params, fetch, self._timeout + 5)
            except httpx.ConnectError:
                pass
        if self._conn is None:
            self._open()
        return self._call(self._conn, sql, params, fetch, self._timeout + 5)

    def _call(self, conn, sql: str, params: List[Any], fetch: bool, limit: float):
        deadline = _Deadline(conn, limit)
        try:
            with deadline, conn.cursor() as cur:
                cur.execute(sql, params)
                row = cur.fetchone() if fetch else None
                return (row[0] if row else None), cur.rowcount
        except Exception as e:  # noqa: BLE001 — 아래에서 종류별로 바꾼다
            err = self._translate(e, deadline.fired, conn)
        raise err

    def _translate(self, e: Exception, timed_out: bool, conn) -> Exception:
        state = getattr(e, "sqlstate", None)
        severity = getattr(getattr(e, "diag", None), "severity_nonlocalized", None)
        if timed_out:
            self.close()
            return httpx.ReadTimeout("db deadline")
        if state == "57014":                                  # statement_timeout
            return httpx.ReadTimeout("db statement timeout")
        # 풀러는 다른 SQLSTATE(XX000 등)로도 연결을 끊는다 — 연결이 죽었으면 거부가 아니라 연결 문제다.
        lost = severity in ("FATAL", "PANIC") or bool(getattr(conn, "closed", False))
        if not lost and isinstance(state, str) and state[:2] not in ("08", "57", "53"):
            return APIError({"message": "db rejected", "code": state})
        # 연결 끊김(08)·서버 종료(57P0x)·연결 수 초과(53) 와 SQLSTATE 없는 드라이버 연결 오류. 다음 요청은 새로 연결한다.
        if lost or state or any(c.__name__ in ("OperationalError", "InterfaceError") for c in type(e).__mro__):
            self.close()
            return httpx.ConnectError("db connection")
        if type(e).__module__.startswith("psycopg"):          # 문구에 주소·값이 실릴 수 있다
            return RuntimeError(f"db driver error: {type(e).__name__}")
        return e                                              # 값 조립 오류 등 — 기존처럼 unknown 으로 분류된다
