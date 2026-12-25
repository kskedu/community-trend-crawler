"""커뮤니티 공개 결과 캐시 게시(S3 1단계) — 기본 꺼짐(`PUBLIC_CACHE_ENABLED=1` 일 때만).

목적: 웹·앱이 회원·게스트마다 `community_posts` 를 직접 조회하던 목록을, 크롤러가 실행마다 한 번 만든
정적 JSON 으로 대신 제공해 DB 읽기를 줄인다. DB 저장 정책은 바꾸지 않는다(예전 앱 호환 · 1단계).

계약
- **DB 읽기 최소화(r2 · Owner 12-23)**: 웹 목록과 같은 11개 열만 읽는다. 평소에는 **변경분만** 읽는다
  (`collected_at >= 직전 읽기 시각 - 10분` · 이번 실행이 저장한 행 정도). 최근 7일 전체는 하루 1회
  (또는 상태가 없거나 깨졌거나 6시간 넘게 비었거나 차단 규칙 지문이 바뀌었을 때)만 읽는다. 둘 다 (collected_at, id) 키셋 페이지 1000행씩
  읽어 PostgREST 최대 행 수(기본 1000)에 잘리지 않는다. 직전 결과는 상태 파일(`<prefix>/state/state.json`)로 이어 간다.
- 창(window) 4개 = 웹 `_fetchPage` 기간: w3h(realtime·short) · w12h(halfday) · w24h(daily) · w7d(weekly).
  정렬 3종 = 웹 `_sortOrder`: score(3시간 창만 null 은 뒤 · 그 밖은 null 이 앞 = PostgREST `desc` 기본) ·
  comments · views(동률은 score → collected_at → id 내림차순).
- 파일 1개 = (창, 사이트). 사이트는 all + 그 창에 글이 있는 사이트. 정렬마다 상위 TOP_N 의 순서를 담는다.
  TOP_N 을 넘는 페이지는 클라이언트가 DB 로 이어서 조회한다(노출 범위 변경 없음).
- **공개 필드만**: 웹 목록 select 와 같은 11개. click_count·fav_count·본문·회원·인증·관리자 정보는 넣지 않는다.
- **차단 글**: 게시 파일과 상태 파일에 지금 차단 규칙(`is_noise`)에 걸리는 글을 넣지 않는다. 차단 글 id 목록과
  차단 키워드는 공개하지 않는다(r1 의 deny_ids 철회 — 공개 id 로 어떤 글이 차단됐는지 드러나기 때문).
  포인터에는 규칙 지문 `rules_rev`(sha256 앞 16자리)만 둔다. 클라이언트는 latest 파일이 깨졌을 때 **규칙 지문이 같은**
  prev 만 쓰고, 다르면 DB 경로(지금 동작)로 간다 → 차단 직후 이전 결과로 다시 보이지 않는다.
  차단이 풀린 글은 규칙이 바뀐 뒤 첫 실행에서 돌아온다(상태 파일에 규칙 지문을 남겨 다르면 7일 전체를 다시 읽는다).
- **저장 정책에 기댄다(중요)**: 변경분 읽기는 「공개 필드(제목·사이트·이미지·추천·댓글·조회·점수)가 바뀐 글은 DB 에
  다시 쓰여 collected_at 이 갱신되고, 안 바뀐 글도 110분마다 다시 쓰인다」는 지금 저장 정책(`db/supabase.py`
  `needs_rewrite`)이 전제다. `tests/test_public_cache.py` `SaveContract` 가 이 결속을 지킨다(저장 비교 필드를 줄이면 실패).
- **저장 최소화 M(`COMMUNITY_SAVE_MINIMAL=1` · 기본 꺼짐)**: 수치·점수만 바뀐 글은 DB 에 바로 쓰지 않으므로, 이번에 본 글
  (`overlay`)을 상태/DB 행 위에 겹쳐 쓴다. 이때 `needs_rewrite` 를 상태 행에 그대로 적용해 「지금 정책이었다면 DB 에
  있을 행」 을 상태 파일에 이어 간다 → 게시 결과(수치·순서·collected_at)가 M 을 켜기 전과 같다. 상태 형식은 그대로이고
  `m`(마지막 M 실행 시각)만 더한다. 상태가 DB 보다 새로울 수 있으므로 M 실행과 그 뒤 7일은 전체 읽기도 상태와 합친다.
  게시·상태 저장이 온전하지 않으면 'published' 가 아닌 값을 돌려주고, 호출자가 미룬 행을 DB 에 저장한다.
- **오래된 결과 금지**: 포인터 `max_age_s`(2시간)보다 오래된 결과는 클라이언트가 쓰지 않고 DB 경로로 간다.
  크롤러가 길게 멈춰도 오래된 목록을 「최신」처럼 보이지 않는다(지금 DB 직접 조회와 같은 의미).
- 게시: 버전 경로에 파일을 모두 올리고 다시 내려받아 해시를 확인한 뒤, 직전 포인터를 prev.json 으로 복사하고
  **마지막에** latest.json 을 바꾼다. 어느 단계든 실패하면 latest 를 바꾸지 않는다(마지막 정상 결과 유지).
- 이 모듈의 어떤 실패도 크롤러 실행 결과(종료 코드·필수 저장)에 영향을 주지 않는다(`run_publish` 가 격리).
- 지난 버전 파일 정리는 코드로 하지 않는다: 버킷 수명 규칙(`<prefix>/v/` 7일 뒤 삭제). 결과는 2시간이 지나면 어차피
  쓰지 않으므로, 크롤러가 7일 넘게 멈춰 파일이 지워져도 클라이언트 동작은 같다(DB 경로).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
FIELDS = ("id", "title", "source_url", "source_site", "image_url", "upvotes", "comments", "views",
          "score", "created_at", "collected_at")
WINDOWS = (("w3h", 3), ("w12h", 12), ("w24h", 24), ("w7d", 24 * 7))
SORTS = ("score", "comments", "views")
TOP_N = 200
PAGE_ROWS = 1000                # PostgREST 기본 최대 행 수 이하 · 빈 페이지가 나올 때까지 읽는다
MAX_PAGES = 60                  # 6만 행 넘게 이어지면 이상으로 보고 중단(실패 = latest 불변)
DELTA_MARGIN = _dt.timedelta(minutes=10)
FULL_EVERY = _dt.timedelta(hours=24)
STATE_GAP_MAX = _dt.timedelta(hours=6)
READER_MAX_AGE_S = 2 * 3600
STATE_VERSION = 1
M_DB_LAG = _dt.timedelta(hours=2)  # M 에서 DB collected_at 이 뒤처지는 최대(갱신 주기 110분)보다 크게
DEFAULT_PREFIX = "community/v1"
SITE_ID_OK = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9:.]+(Z|[+-][0-9]{2}:?[0-9]{2})?$")
REV_RE = re.compile(r"^[0-9a-f]{16}$")


# ---------------------------------------------------------------- 생성
def _ts(v) -> Optional[_dt.datetime]:
    if not v:
        return None
    try:
        d = _dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


def _num(v):
    return None if v is None else v


def _sort_key(sort: str, window: str):
    """웹 `_sortOrder` 와 같은 순서를 만드는 정렬 키(파이썬 sorted 오름차순 기준 → 큰 값이 앞)."""
    nulls_last_score = window == "w3h"

    def nk(v, nulls_last: bool):
        # (그룹, -값): 그룹 0 이 앞. desc 기본 = null 이 앞(PostgreSQL DESC NULLS FIRST)
        if v is None:
            return (1, 0) if nulls_last else (0, 0)
        return (0 if nulls_last else 1, -float(v))

    def key(r):
        coll = _ts(r.get("collected_at"))
        coll_k = -(coll.timestamp()) if coll else 0.0
        if sort == "comments":
            return (nk(r.get("comments"), False), nk(r.get("score"), False), coll_k)
        if sort == "views":
            return (nk(r.get("views"), False), nk(r.get("score"), False), coll_k)
        return (nk(r.get("score"), nulls_last_score), coll_k)
    return key


def _ordered(items: List[dict], sort: str, window: str) -> List[dict]:
    # 마지막 동률은 id 내림차순으로 고정(DB 는 동률 순서가 정해지지 않음 → 결정적 순서만 보장). sorted 는 안정 정렬.
    return sorted(sorted(items, key=lambda r: r["id"], reverse=True), key=_sort_key(sort, window))


def _valid(r) -> bool:
    site = r.get("source_site")
    return (isinstance(r.get("id"), str) and bool(UUID_RE.match(r["id"])) and _ts(r.get("collected_at")) is not None
            and isinstance(site, str) and bool(site) and not (set(site) - SITE_ID_OK))


def build(rows: Iterable[dict], is_blocked: Callable[[str], bool], now: _dt.datetime,
          top_n: int = TOP_N) -> Dict[str, dict]:
    """rows(최근 7일) → {"w7d/all": 파일 내용, ...}. 형식이 이상한 행·차단 글은 넣지 않는다."""
    clean = [{k: r.get(k) for k in FIELDS} for r in rows if _valid(r) and not is_blocked(r.get("title") or "")]
    files: Dict[str, dict] = {}
    for wname, hours in WINDOWS:
        since = now - _dt.timedelta(hours=hours)
        in_w = [r for r in clean if _ts(r["collected_at"]) >= since]
        by_site: Dict[str, List[dict]] = {"all": in_w}
        for r in in_w:
            by_site.setdefault(r["source_site"], []).append(r)
        for site, items in by_site.items():
            orders, chosen = {}, {}
            for s in SORTS:
                top = _ordered(items, s, wname)[:top_n]
                orders[s] = [r["id"] for r in top]
                for r in top:
                    chosen[r["id"]] = r
            ids = sorted(chosen, reverse=True)
            index = {pid: i for i, pid in enumerate(ids)}
            files[f"{wname}/{site}"] = {
                "v": SCHEMA_VERSION, "window": wname, "site": site, "total": len(items),
                "posts": [chosen[pid] for pid in ids],
                "order": {s: [index[pid] for pid in orders[s]] for s in SORTS},
            }
    return files


# ---------------------------------------------------------------- 저장소
class LocalStore:
    """시험·로컬 확인용. 객체 저장소의 원자적 PUT 을 임시 파일 + rename 으로 흉내 낸다."""

    def __init__(self, root: str):
        self.root = root

    def put(self, key: str, data: bytes, cache_control: str) -> None:
        path = os.path.join(self.root, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    def get(self, key: str) -> Optional[bytes]:
        try:
            with open(os.path.join(self.root, key), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def delete(self, key: str) -> None:
        try:
            os.remove(os.path.join(self.root, key))
        except FileNotFoundError:
            pass


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sigv4_headers(method: str, url: str, region: str, service: str, access_key: str, secret_key: str,
                  payload: bytes, amz_date: str, extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """AWS Signature Version 4(헤더 방식). R2 = S3 호환(region 'auto'). 표준 라이브러리만 쓴다."""
    u = urllib.parse.urlsplit(url)
    payload_hash = hashlib.sha256(payload).hexdigest()
    headers = {"host": u.netloc, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    for k, v in (extra_headers or {}).items():
        headers[k.lower()] = v.strip()
    signed = sorted(headers)
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in signed)
    signed_headers = ";".join(signed)
    q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    canonical_query = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in sorted(q))
    canonical_uri = urllib.parse.quote(u.path or "/", safe="/-_.~")
    canonical_request = "\n".join([method, canonical_uri, canonical_query, canonical_headers, signed_headers, payload_hash])
    date = amz_date[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + secret_key).encode(), date), region), service), "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    out = {k2: v for k2, v in headers.items() if k2 != "host"}
    out["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed_headers}, Signature={sig}"
    return out


class R2Store:
    """Cloudflare R2(S3 호환) 쓰기. 키는 환경변수에서만 받고 로그·예외 메시지에 넣지 않는다."""

    def __init__(self, account_id: str, bucket: str, access_key: str, secret_key: str, timeout: int = 15):
        for name, v in (("account_id", account_id), ("bucket", bucket)):
            if not v or set(v.lower()) - SITE_ID_OK:
                raise ValueError(f"R2 {name} 형식 오류")
        self.base = f"https://{account_id}.r2.cloudflarestorage.com/{bucket}/"
        self._ak, self._sk, self.timeout = access_key, secret_key, timeout

    def _req(self, method: str, key: str, data: bytes = b"", headers: Optional[Dict[str, str]] = None):
        url = self.base + urllib.parse.quote(key, safe="/-_.~")
        amz = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        h = sigv4_headers(method, url, "auto", "s3", self._ak, self._sk, data, amz, headers)
        req = urllib.request.Request(url, data=data if method == "PUT" else None, method=method, headers=h)
        return urllib.request.urlopen(req, timeout=self.timeout)  # noqa: S310 — https 고정 URL

    def put(self, key: str, data: bytes, cache_control: str) -> None:
        with self._req("PUT", key, data, {"content-type": "application/json; charset=utf-8", "cache-control": cache_control}) as r:
            if r.status != 200:
                raise IOError(f"R2 PUT {r.status}")

    def get(self, key: str) -> Optional[bytes]:
        try:
            with self._req("GET", key) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise IOError(f"R2 GET {e.code}") from None

    def delete(self, key: str) -> None:
        try:
            with self._req("DELETE", key):
                pass
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise IOError(f"R2 DELETE {e.code}") from None


# ---------------------------------------------------------------- 게시
def _dumps(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def publish(store, run_id: str, files: Dict[str, dict], now: _dt.datetime, rules: str,
            prefix: str = DEFAULT_PREFIX) -> dict:
    """버전 파일 업로드 → 재확인 → prev 보관 → latest 교체(마지막). 실패하면 예외(포인터 불변)."""
    if not run_id or set(run_id) - SITE_ID_OK:
        raise ValueError("run_id 형식 오류")
    if not isinstance(rules, str) or not REV_RE.match(rules):
        raise ValueError("rules_rev 형식 오류")
    manifest = {}
    for name, body in sorted(files.items()):
        data = _dumps(body)
        key = f"{prefix}/v/{run_id}/{name}.json"
        store.put(key, data, "public, max-age=31536000, immutable")
        manifest[name] = {"key": key, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    for name, m in manifest.items():
        got = store.get(m["key"])
        if got is None or hashlib.sha256(got).hexdigest() != m["sha256"]:
            raise IOError(f"게시 확인 실패: {name}")
    pointer = {"v": SCHEMA_VERSION, "run_id": run_id, "generated_at": now.isoformat(), "files": manifest,
               "rules_rev": rules, "max_age_s": READER_MAX_AGE_S}
    prev = store.get(f"{prefix}/latest.json")
    if prev is not None:
        store.put(f"{prefix}/prev.json", prev, "public, max-age=60")
    store.put(f"{prefix}/latest.json", _dumps(pointer), "public, max-age=60")
    return pointer


# ---------------------------------------------------------------- 실행 연결
def enabled(env=os.environ) -> bool:
    return env.get("PUBLIC_CACHE_ENABLED") == "1"


def store_from_env(env=os.environ):
    spec = env.get("PUBLIC_CACHE_STORE", "")
    if spec.startswith("local:"):
        return LocalStore(spec[len("local:"):])
    if spec == "r2":
        return R2Store(env.get("R2_ACCOUNT_ID", ""), env.get("R2_BUCKET", ""),
                       env.get("R2_ACCESS_KEY_ID", ""), env.get("R2_SECRET_ACCESS_KEY", ""))
    raise ValueError("PUBLIC_CACHE_STORE 는 r2 또는 local:<폴더>")


def fetch_since(client, since: _dt.datetime, page: int = PAGE_ROWS, max_pages: int = MAX_PAGES) -> List[dict]:
    """collected_at >= since 인 행을 11개 열만, (collected_at, id) 내림차순 키셋 페이지로 끝까지 읽는다(빈 페이지 = 끝)."""
    out: List[dict] = []
    cursor: Optional[Tuple[str, str]] = None
    for _ in range(max_pages):
        q = client.table("community_posts").select(",".join(FIELDS)).gte("collected_at", since.isoformat())
        if cursor:
            ts, pid = cursor
            q = q.or_(f'collected_at.lt."{ts}",and(collected_at.eq."{ts}",id.lt.{pid})')
        rows = list(q.order("collected_at", desc=True).order("id", desc=True).limit(page).execute().data or [])
        if not rows:
            return out
        out.extend(rows)
        last = rows[-1]
        ts, pid = str(last.get("collected_at") or ""), str(last.get("id") or "")
        if not TS_RE.match(ts) or not UUID_RE.match(pid):
            raise ValueError("페이지 경계 값 형식 오류")
        cursor = (ts, pid)
    raise RuntimeError("페이지 상한 초과")


def _state_key(prefix: str) -> str:
    return f"{prefix}/state/state.json"


def load_state(store, prefix: str) -> Optional[dict]:
    """직전 상태(차단 안 된 최근 7일 행 · 공개 필드만). 없거나 형식이 다르면 None(= 전체 읽기)."""
    try:
        raw = store.get(_state_key(prefix))
        if raw is None:
            return None
        st = json.loads(raw.decode("utf-8"))
        if (st.get("v") != STATE_VERSION or _ts(st.get("as_of")) is None or _ts(st.get("full_at")) is None
                or not isinstance(st.get("rows"), list)):
            return None
        return st
    except Exception:  # noqa: BLE001 — 깨진 상태는 전체 읽기로 대신한다
        return None


def save_minimal_requested(env=os.environ) -> bool:
    return env.get("COMMUNITY_SAVE_MINIMAL") == "1"


def save_minimal_blocker(env=os.environ, now: Optional[_dt.datetime] = None) -> Optional[str]:
    """M 을 이번 실행에 쓸 수 없는 이유(로그용). 쓸 수 있으면 None. 저장 전에 부른다.

    게시기가 켜져 있고, 저장소가 응답하고, 이어 갈 상태가 있고 최근(6시간 안)이어야 한다. 상태가 없으면 이번 실행은
    지금 정책으로 저장·게시해 상태를 만들고 다음 실행부터 M 이 된다. 예외를 밖으로 내보내지 않는다.
    """
    if not enabled(env):
        return "공개 캐시 게시기 꺼짐"
    now = now or _dt.datetime.now(_dt.timezone.utc)
    try:
        st = load_state(store_from_env(env), env.get("PUBLIC_CACHE_PREFIX", DEFAULT_PREFIX))
    except Exception as e:  # noqa: BLE001
        return f"공개 캐시 저장소 설정 오류({type(e).__name__})"
    if st is None:
        return "이어 갈 게시 상태 없음(첫 실행·저장소 오류·깨진 상태)"
    if now - _ts(st["as_of"]) >= STATE_GAP_MAX:
        return "마지막 게시 상태가 오래됨"
    return None


def _pg_ts(v) -> Optional[str]:
    """PostgREST 가 timestamptz 를 돌려주는 표기(UTC · 소수점 끝 0 없음). tz 없는 값은 DB 세션처럼 UTC 로 본다."""
    d = _ts(v)
    if d is None:
        return None
    s = d.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0").rstrip(".")
    return s + "+00:00"


def _merge_db_rows(state_rows: Iterable[dict], read: Iterable[dict], full: bool) -> Dict[str, dict]:
    """상태가 DB 보다 새로울 수 있을 때(M)의 합치기. DB 행은 지금 정책이 그 시각에 썼을 행만 상태 행을 대신한다."""
    from db.supabase import needs_rewrite
    state = {r["id"]: r for r in state_rows if isinstance(r, dict) and _valid(r)}
    pool = {} if full else dict(state)          # 전체 읽기에서는 DB 에서 지워진 글이 함께 빠진다
    for r in read:
        if not _valid(r):
            continue
        old, at = state.get(r["id"]), _ts(r["collected_at"])
        if old is not None and (at < _ts(old["collected_at"]) or not needs_rewrite(r, old, at)):
            pool[r["id"]] = old
        else:
            pool[r["id"]] = {k: r.get(k) for k in FIELDS}
    return pool


def _apply_overlay(pool: Dict[str, dict], overlay: List[dict], known: frozenset) -> int:
    """이번에 본 글을 pool 에 겹쳐 쓴다(지금 정책이 썼을 행만 바꾼다). 반환: pool 에 없어 게시하지 못한 글 수.

    known: DB 를 읽기 전 상태에 있던 id. 지금 정책은 쓸 행이 하나도 없으면 점수 1위 1행을 쓰므로(수집 신호) 그것도 따른다.
    """
    from db.supabase import needs_rewrite
    by_url = {r["source_url"]: pid for pid, r in pool.items()}
    missing, wrote, seen = 0, False, []

    def put(pid, r):
        score = float(r.get("score") or 0)
        row = {k: r.get(k) for k in FIELDS}
        row.update(id=pid, created_at=_pg_ts(r.get("created_at")), collected_at=_pg_ts(r["collected_at"]),
                   score=int(score) if score.is_integer() else score)
        pool[pid] = row

    for r in overlay:
        site = r.get("source_site")
        if not isinstance(site, str) or not site or set(site) - SITE_ID_OK:
            continue                            # 게시 대상이 아닌 형식(_valid 와 같은 기준)
        pid = by_url.get(r["source_url"])
        if pid is None:
            missing += 1
            wrote = True                        # 지금 정책이면 이 글을 썼을 것 → 수집 신호 행은 필요 없다
            continue
        seen.append((pid, r))
        if pid not in known:
            wrote = True
        if needs_rewrite(r, pool[pid], _ts(r["collected_at"])):
            put(pid, r)
            wrote = True
    if seen and not wrote:
        put(*max(seen, key=lambda x: float(x[1].get("score") or 0)))
    return missing


def run_publish(get_client: Callable, is_blocked: Callable[[str], bool], now: Optional[_dt.datetime] = None,
                env=os.environ, run_id: Optional[str] = None, rules_rev: Optional[Callable[[], str]] = None,
                overlay: Optional[List[dict]] = None) -> str:
    """크롤러 실행 끝에 부른다. 반환: 'disabled' | 'published' | 'failed'. 예외를 밖으로 내보내지 않는다.

    overlay(M 전용): 이번에 본 글 전부의 저장 형식 행. 이때만 'published_partial'(게시는 됐지만 상태를 못 남겼거나
    일부 글을 겹쳐 쓰지 못함 → 호출자가 미룬 행을 저장해야 한다)을 돌려줄 수 있다.
    """
    if not enabled(env):
        return "disabled"
    now = now or _dt.datetime.now(_dt.timezone.utc)
    try:
        store = store_from_env(env)
        prefix = env.get("PUBLIC_CACHE_PREFIX", DEFAULT_PREFIX)
        rules = rules_rev() if rules_rev else ""
        if not REV_RE.match(rules):
            raise ValueError("rules_rev 없음")
        client = get_client()                       # DB 연결이 안 되면 저장소(상태)도 건드리지 않는다
        st = load_state(store, prefix)
        # 차단 규칙이 바뀌면(rules_rev 다름) 7일 전체를 다시 읽는다 → 차단이 풀린 글이 다음 실행에 바로 돌아온다
        full = (st is None or st.get("rules") != rules
                or now - _ts(st["full_at"]) >= FULL_EVERY or now - _ts(st["as_of"]) >= STATE_GAP_MAX)
        week = now - _dt.timedelta(days=7)
        # M 실행과 그 뒤 7일은 상태 행이 DB 행보다 새로울 수 있다
        m_at = now if overlay is not None else _ts((st or {}).get("m"))
        merge = m_at is not None and now - m_at < _dt.timedelta(days=7)
        since = week if full else _ts(st["as_of"]) - DELTA_MARGIN
        if merge and full:
            since -= M_DB_LAG                   # DB collected_at 이 늦어 7일 밖으로 보이는 글까지 읽는다
        pool: Dict[str, dict] = {} if full else {r["id"]: r for r in st["rows"] if isinstance(r, dict) and _valid(r)}
        read = fetch_since(client, since)
        missing = 0
        if merge:
            known = frozenset(r["id"] for r in (st["rows"] if st else []) if isinstance(r, dict) and _valid(r))
            pool = _merge_db_rows(st["rows"] if st else [], read, full)
            if overlay is not None:
                missing = _apply_overlay(pool, overlay, known)
        for r in read if not merge else ():
            if not _valid(r):
                continue
            if is_blocked(r.get("title") or ""):
                pool.pop(r["id"], None)
            else:
                pool[r["id"]] = {k: r.get(k) for k in FIELDS}
        # 이번에 다시 보는 차단 규칙으로 상태도 거른다(새로 차단된 글은 상태·게시 모두에서 빠진다) · 7일 지난 행 정리
        rows = [r for r in pool.values() if _ts(r["collected_at"]) >= week and not is_blocked(r.get("title") or "")]
        files = build(rows, is_blocked, now)
        rid = run_id or now.strftime("%Y%m%d%H%M%S")
        ptr = publish(store, rid, files, now, rules, prefix)
        state = {"v": STATE_VERSION, "as_of": now.isoformat(), "full_at": now.isoformat() if full else st["full_at"],
                 "rules": rules, "rows": sorted(rows, key=lambda r: r["id"])}
        if merge:
            state["m"] = m_at.isoformat()
        partial = missing > 0
        try:
            store.put(_state_key(prefix), _dumps(state), "private, no-store")
        except Exception as e:  # noqa: BLE001 — 다음 실행은 남아 있는 직전 상태 시각부터 다시 읽는다(없으면 전체)
            logger.warning(f"[public_cache] 상태 저장 실패(다음 실행은 직전 상태부터 다시 읽기): {type(e).__name__}")
            partial = True
        total = sum(m["bytes"] for m in ptr["files"].values())
        logger.info(f"[public_cache] 게시 run={rid} read={'full' if full else 'delta'} rows_read={len(read)} "
                    f"rows={len(rows)} files={len(files)} bytes={total}")
        return "published_partial" if overlay is not None and partial else "published"
    except Exception as e:  # noqa: BLE001 — 크롤러 본 작업과 격리
        logger.warning(f"[public_cache] 게시 실패(마지막 정상 결과 유지): {type(e).__name__}")
        return "failed"
