import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Callable, List, Dict, Optional
from supabase import create_client, Client
from supabase.lib.client_options import SyncClientOptions
import httpx
from postgrest.exceptions import APIError
from postgrest.types import CountMethod, ReturnMethod
from models import Post
from news import publish
from config import SUPABASE_URL, SUPABASE_KEY, CRAWLER_DATABASE_URL

logger = logging.getLogger(__name__)
_client: Client = None

# DB 요청 1건의 상한(초). 라이브러리 기본 120초는 2026-11-04 장애 때 키워드 저장마다
# 응답 없이 묶여 news_top_only 1회가 13분 걸렸다. 정상 upsert 는 1초 안팎이다.
DB_REQUEST_TIMEOUT_SECONDS = 30
# 멱등 upsert 의 일시 장애 재시도: 1회만, 짧게 쉰 뒤. 무제한 재시도는 하지 않는다.
TRANSIENT_RETRY_DELAY_SECONDS = 3
# 한 실행 안에서 일시 장애로 끝난 DB 호출이 '연속으로' 이 횟수에 이르면 DB 를 '사용 불가'로
# 보고 이후 저장은 호출 없이 실패 처리한다(장애 중 실행이 길게 묶이는 것 방지). 중간에 저장이
# 한 번이라도 성공하면 0 으로 돌아간다(일시 흔들림으로 정상 DB 의 저장을 막지 않는다). 실행마다 초기화.
DB_UNAVAILABLE_AFTER = 2

# 저장 응답에 저장한 행을 돌려받지 않는다(PRELAUNCH_SUPABASE_EFFICIENCY_V1 · B5). supabase-py 기본은 representation —
#   커뮤니티 300행·news_top 원문 약 194KB 를 매 실행 그대로 다시 받았다(Egress). 성공·실패 판정은 그대로 '예외 = 실패'다.
#   게시글 저장 건수는 서버가 Content-Range 로 주는 count=exact 를 쓴다(행 본문 없이 서버 확인 값).
_WRITE_OPTS = {"returning": ReturnMethod.minimal}

# 일시 장애로 보는 HTTP 상태: Cloudflare 520~524(오리진 무응답·연결 실패·timeout),
# 게이트웨이 502~504. 4xx·PostgREST JSON 오류(PGRST·SQLSTATE)는 재시도해도 같으므로 제외.
_TRANSIENT_HTTP = {502, 503, 504, 520, 521, 522, 523, 524}


def classify_db_error(exc: BaseException) -> str:
    """DB 예외를 로그·집계용 짧은 분류명으로 바꾼다. 예외 메시지·응답 본문은 보지 않는다.

    반환: http_<상태>(예: http_522) · timeout · network · api_error(PostgREST JSON 오류) · unknown.
    postgrest 는 JSON 이 아닌 오류 응답(Cloudflare HTML 등)을 code=<HTTP 상태 int>,
    details=<응답 원문> 인 APIError 로 던진다 — 원문은 로그에 남기지 않는다.
    """
    if isinstance(exc, APIError):
        code = getattr(exc, "code", None)
        if isinstance(code, int) or (isinstance(code, str) and code.isdigit() and len(code) == 3):
            return f"http_{int(code)}"
        return "api_error"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "network"
    return "unknown"


def is_transient(kind: str) -> bool:
    if kind in ("timeout", "network"):
        return True
    if kind.startswith("http_"):
        try:
            return int(kind[5:]) in _TRANSIENT_HTTP
        except ValueError:
            return False
    return False


class SaveLedger:
    """한 실행의 DB 저장 결과 장부. 실행 요약·종료 코드 판정의 근거다.

    entries: (target, source, status, kind) — status 는 ok | failed | skipped_db_unavailable.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.entries = []
        self.transient_failures = 0

    @property
    def db_unavailable(self) -> bool:
        return self.transient_failures >= DB_UNAVAILABLE_AFTER

    def record(self, target, source, status, kind=None):
        self.entries.append((target, source, status, kind))


ledger = SaveLedger()


def _guarded_write(target: str, source: str, thunk: Callable, retry: bool = True):
    """DB 쓰기 1건을 실행하고 장부에 남긴다. (ok, result) 반환.

    - DB 가 이미 사용 불가로 판정됐으면 호출하지 않는다(skipped_db_unavailable).
    - 일시 장애(522·timeout 등)면 retry=True 일 때 1회만 재시도한다. thunk 는 같은 행을
      다시 보내는 멱등 upsert 여야 한다(행 값은 호출 전에 확정해 둔다).
    - 로그에는 대상·source·분류명만 남긴다(예외 원문·응답 HTML·payload·키 금지).
    """
    if ledger.db_unavailable:
        logger.error("[%s] %s 저장 생략 kind=db_unavailable (이번 실행에서 DB 응답 없음 판정)",
                     source, target)
        ledger.record(target, source, "skipped_db_unavailable", "db_unavailable")
        return False, None
    attempts = 2 if retry else 1
    kind = None
    for attempt in range(1, attempts + 1):
        try:
            result = thunk()
            ledger.transient_failures = 0
            ledger.record(target, source, "ok")
            return True, result
        except (APIError, httpx.HTTPError) as e:
            kind = classify_db_error(e)
            if attempt < attempts and is_transient(kind):
                logger.warning("[%s] %s 일시 오류 kind=%s → %d초 후 1회 재시도",
                               source, target, kind, TRANSIENT_RETRY_DELAY_SECONDS)
                time.sleep(TRANSIENT_RETRY_DELAY_SECONDS)
                continue
            break
        except Exception as e:  # noqa: BLE001 — 요청 조립 단계 예외(UnicodeEncodeError·NaN 등)
            # 기존 upsert_* 는 except Exception 으로 모든 호출 예외를 저장 실패로 바꿨다. 여기서
            # 놓치면 run() 전체가 중단돼 키워드·뉴스 갱신과 실행 요약이 사라진다. 재시도해도 같은
            # 결과라 1회로 끝내고, DB 응답 여부와 무관하므로 차단기 집계에도 넣지 않는다.
            kind = "unknown"
            logger.error("[%s] %s 저장 실패 kind=unknown(%s)", source, target, type(e).__name__)
            ledger.record(target, source, "failed", kind)
            return False, None
    if is_transient(kind):
        ledger.transient_failures += 1
    logger.error("[%s] %s 저장 실패 kind=%s", source, target, kind)
    ledger.record(target, source, "failed", kind)
    return False, None


def get_client() -> Client:
    global _client
    if _client is None and CRAWLER_DATABASE_URL:
        # 전용 DB 역할(표 4개·함수 1개 · 삭제 불가)로 연결한다. 연결이 안 돼도 서비스 키로 몰래 되돌아가지 않는다
        #   — 저장 실패로 드러나 기존 알림을 탄다. 되돌리기는 이 비밀을 지우는 것(docs/crawler-db-role.md).
        from db.pg_client import PgClient
        _client = PgClient(CRAWLER_DATABASE_URL, timeout=DB_REQUEST_TIMEOUT_SECONDS)
    if _client is None:
        _client = create_client(
            SUPABASE_URL, SUPABASE_KEY,
            options=SyncClientOptions(postgrest_client_timeout=DB_REQUEST_TIMEOUT_SECONDS),
        )
    return _client


# 변경 없는 게시글 재기록 생략(DB Disk I/O · 2026-12-17). 매 실행 전 행을 다시 쓰면 collected_at·score 가
#   인덱스 컬럼이라 HOT 갱신이 안 돼 인덱스 5개를 모두 다시 쓴다(운영 실측: community_posts upsert = WAL 51.5%).
# collected_at 은 프론트 range(실시간·단기 3시간)와 보존(15일) 기준이라 「크롤러가 마지막으로 본 시각」 의미를 지켜야 한다 →
#   내용이 같아도 이 주기가 지나면 다시 쓴다. 매시 실행 기준 2회에 1번 갱신 → 가장 오래된 행도 약 2시간(< 3시간 창)이다.
POST_REFRESH_SECONDS = 110 * 60
# 비교 대상: 화면·순위에 쓰는 값. created_at 은 스크래퍼가 매번 now() 로 채워 비교에서 뺀다.
#   content 는 조회 egress 를 줄이려 비교하지 않는다(본문만 바뀐 글은 위 갱신 주기에 반영).
_POST_COMPARE_FIELDS = ("title", "source_site", "image_url", "upvotes", "comments", "views", "score")
# 저장 최소화 M(기본 꺼짐)에서 바로 쓰는 변경: 글의 정체성·메타. 수치·점수만 바뀐 행은 갱신 주기까지 미룬다.
_POST_META_FIELDS = ("title", "source_site", "image_url")
# in.() 필터에 URL 을 넣으므로 요청 길이를 고려해 나눠 읽는다.
_POST_LOOKUP_CHUNK = 50


def _parse_ts(value) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _same_value(field: str, new, old) -> bool:
    if field == "score":
        try:
            return round(float(new or 0), 2) == round(float(old or 0), 2)
        except (TypeError, ValueError):
            return False
    if field in ("upvotes", "comments", "views"):
        try:
            return int(new or 0) == int(old or 0)
        except (TypeError, ValueError):
            return False
    return (new or None) == (old or None)


def _fetch_existing_posts(client, urls: List[str]) -> Optional[Dict[str, dict]]:
    """source_url 별 기존 비교 값·collected_at 을 읽는다(read-only). 실패하면 None(= 전부 쓰기, 기존 동작)."""
    out: Dict[str, dict] = {}
    approx_bytes = 0  # 조회 응답 크기 근사(egress 관찰용 로그)
    cols = ",".join(("source_url", "collected_at") + _POST_COMPARE_FIELDS)
    try:
        for i in range(0, len(urls), _POST_LOOKUP_CHUNK):
            res = (
                client.table("community_posts")
                .select(cols)
                .in_("source_url", urls[i:i + _POST_LOOKUP_CHUNK])
                .execute()
            )
            data = getattr(res, "data", None)
            if not isinstance(data, list):
                return None
            for row in data:
                if isinstance(row, dict) and row.get("source_url"):
                    out[row["source_url"]] = row
                    approx_bytes += len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
    except Exception as e:  # 읽기 실패는 어떤 종류든 기존 동작(전부 저장)으로 — 저장 자체를 막지 않는다
        kind = classify_db_error(e) if isinstance(e, (APIError, httpx.HTTPError)) else type(e).__name__
        logger.warning("기존 게시글 조회 실패 kind=%s → 이번 실행은 전부 저장", kind)
        return None
    logger.info("기존 게시글 조회: %d행 · 응답 약 %.1fKB", len(out), approx_bytes / 1024)
    return out


# ── 저장 사유 그림자 집계(2026-12-22 · 관찰 전용) ────────────────────────────────────────
# 저장 동작은 바꾸지 않는다. 실행마다 「왜 썼는가」 와 「후보 정책이었다면 몇 건 썼을까」 를 로그 한 줄씩 남겨
#   저장 정책 개선(크롤러 쓰기 = WAL 약 57%)을 운영 실측으로 비교한다. 추가 DB 호출 없음 — 이미 읽은 기존 행만 쓴다.
# 기존 행 1건은 아래 주 분류 중 정확히 하나에 들어간다(중복 합산 없음). 우선순위: meta > 수치 > score > refresh > skip.
_SHADOW_META_FIELDS = ("title", "source_site", "image_url")
_SHADOW_COUNT_FIELDS = ("upvotes", "comments", "views")
_SHADOW_TOP_N = 60  # E: 점수 상위(화면 첫 노출 규모) 는 수치가 조금만 바뀌어도 쓴다


def _int0(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _float0(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _views_material(new_v: int, old_v: int, abs_min: int, rel_min: float) -> bool:
    d = abs(new_v - old_v)
    return d >= abs_min and d >= rel_min * max(old_v, 1)


def _classify_existing(r: dict, old: dict, now: datetime) -> str:
    """기존 행 1건의 주 분류(관찰용). 반환값은 _SHADOW_CLASSES 중 하나."""
    if any(not _same_value(f, r.get(f), old.get(f)) for f in _SHADOW_META_FIELDS):
        return "meta"
    changed = [f for f in _SHADOW_COUNT_FIELDS if not _same_value(f, r.get(f), old.get(f))]
    if len(changed) >= 2:
        return "multi"
    if len(changed) == 1:
        return changed[0] + "_only"
    if not _same_value("score", r.get("score"), old.get("score")):
        return "score_only"
    seen = _parse_ts(old.get("collected_at"))
    if seen is None or (now - seen).total_seconds() >= POST_REFRESH_SECONDS:
        return "refresh"
    return "skip"


_SHADOW_CLASSES = ("meta", "multi", "upvotes_only", "comments_only", "views_only", "score_only", "refresh", "skip")


def shadow_post_save_stats(rows: List[dict], existing: Dict[str, dict], now: datetime) -> Dict[str, int]:
    """그림자 집계: 주 분류 건수 + 후보 정책별 예상 저장 건수(신규·healthcheck 1행 보장 포함).

    정책(모두 신규·meta 변경·110분 refresh 는 지금처럼 쓴다):
      A 현재(#62) · B 조회수는 Δ≥max(20, 10%) 일 때만(추천·댓글은 1 이상) · C 조회수 Δ≥max(50, 20%),
      추천·댓글 Δ≥max(2, 10%) · E 점수 상위 _SHADOW_TOP_N 은 A, 나머지는 C ·
      F A 에서 refresh 를 뺀 값(「본 시각」 을 행 밖에 둔다면 — 참고치, 지금 구조로는 불가).
    """
    stats = {k: 0 for k in _SHADOW_CLASSES}
    stats.update(new=0, total=len(rows))
    pol = {"A": 0, "B": 0, "C": 0, "E": 0, "F": 0}
    top = {r["source_url"] for r in sorted(rows, key=lambda r: _float0(r.get("score")), reverse=True)[:_SHADOW_TOP_N]}
    for r in rows:
        old = existing.get(r["source_url"])
        if old is None:
            stats["new"] += 1
            for k in pol:
                pol[k] += 1
            continue
        cls = _classify_existing(r, old, now)
        stats[cls] += 1
        if cls == "skip":
            continue
        if cls in ("meta", "refresh"):
            for k in ("A", "B", "C", "E"):
                pol[k] += 1
            if cls == "meta":
                pol["F"] += 1
            continue
        pol["A"] += 1
        pol["F"] += 1
        nv, ov = _int0(r.get("views")), _int0(old.get("views"))
        nu, ou = _int0(r.get("upvotes")), _int0(old.get("upvotes"))
        nc, oc = _int0(r.get("comments")), _int0(old.get("comments"))
        b = (nu != ou) or (nc != oc) or _views_material(nv, ov, 20, 0.10)
        c = (_views_material(nu, ou, 2, 0.10) or _views_material(nc, oc, 2, 0.10)
             or _views_material(nv, ov, 50, 0.20))
        pol["B"] += int(b)
        pol["C"] += int(c)
        pol["E"] += int(True if r["source_url"] in top else c)
    for k in pol:  # healthcheck 수집 신호 1행 보장(현재 동작과 같게)
        if pol[k] == 0 and rows:
            pol[k] = 1
    stats.update({f"policy_{k}": v for k, v in pol.items()})
    return stats


def _log_shadow(rows: List[dict], existing: Dict[str, dict], now: datetime) -> None:
    try:
        s = shadow_post_save_stats(rows, existing, now)
    except Exception as e:  # 관찰 실패는 저장에 영향을 주지 않는다
        logger.warning("게시글 저장 사유 집계 생략: %s", type(e).__name__)
        return
    logger.info("게시글 저장 사유: " + " ".join(f"{k}={s[k]}" for k in ("total", "new") + _SHADOW_CLASSES))
    logger.info("게시글 저장 정책 비교(그림자): " + " ".join(f"{k}={s['policy_' + k]}" for k in ("A", "B", "C", "E", "F")))


# ── 시간 감쇠 그림자 비교(2026-12-22 · 관찰 전용) ─────────────────────────────────────────
# 지금 scorer 는 created_at=수집 시각(now) 이라 감쇠가 항상 1.0 이다. 목록에서 읽은 원본 게시 시각(posted_at)으로
#   감쇠를 적용했다면 상위 순위가 얼마나 바뀌는지·다음 1시간에 감쇠 구간이 바뀌어 점수가 달라질 글이 몇 개인지만 로그로 남긴다.
#   저장·점수·노출은 바꾸지 않는다(서비스 노출 정책은 Owner 결정 뒤).
_DECAY_STEPS = ((1, 1.0), (6, 0.7), (12, 0.4), (24, 0.2), (72, 0.08), (168, 0.03))


def _decay_at(hours: float) -> float:
    for lim, d in _DECAY_STEPS:
        if hours <= lim:
            return d
    return 0.02


def shadow_decay_stats(posts: List[Post], now: datetime, top_n: int = 20) -> Dict[str, int]:
    have = [p for p in posts if getattr(p, "posted_at", None) is not None]
    def age(p):
        return max(0.0, (now - p.posted_at).total_seconds() / 3600)
    base = sorted(posts, key=lambda p: float(p.score or 0), reverse=True)[:top_n]
    dec = sorted(posts, key=lambda p: float(p.score or 0) * (_decay_at(age(p)) if getattr(p, "posted_at", None) else 1.0),
                 reverse=True)[:top_n]
    overlap = len({p.source_url for p in base} & {p.source_url for p in dec})
    cross = sum(1 for p in have if _decay_at(age(p)) != _decay_at(age(p) + 1))
    old7d = sum(1 for p in have if age(p) > 168)
    return {"total": len(posts), "posted_at": len(have), "top_overlap": overlap, "top_n": min(top_n, len(posts)),
            "cross_next_hour": cross, "older_7d": old7d}


def _log_decay_shadow(posts: List[Post], now: datetime) -> None:
    try:
        s = shadow_decay_stats(posts, now)
    except Exception as e:  # 관찰 실패는 저장에 영향 없음
        logger.warning("시간 감쇠 비교 생략: %s", type(e).__name__)
        return
    logger.info("시간 감쇠 비교(그림자): " + " ".join(f"{k}={v}" for k, v in s.items()))


# ── 연속 실행 시뮬레이션용 입력 덤프(2026-12-22 · 관찰 전용) ─────────────────────────────────
# 실행마다 「이번 수집 값 + 그 시점 DB 기존 값」을 GitHub Actions artifact 로만 남긴다(DB 호출·저장 동작 불변).
#   후보 정책별 가상 저장 상태를 24시간 이어 가며 누적 저장량·노출 차이를 오프라인으로 계산하는 입력이다.
#   URL·제목은 해시만 남긴다(공개 글이지만 변경 감지에 원문이 필요 없다). CRAWL_SIM_DUMP_PATH 가 없으면 아무것도 안 한다.
def _h(v) -> str:
    return hashlib.sha1(str(v if v is not None else "").encode("utf-8")).hexdigest()[:16]


def _dump_sim_input(rows: List[dict], existing: Dict[str, dict], now: datetime, posted: Optional[Dict[str, str]]) -> None:
    path = os.environ.get("CRAWL_SIM_DUMP_PATH")
    if not path:
        return
    try:
        posted = posted or {}

        def vals(r):
            return {"meta": _h("|".join(str(r.get(f) or "") for f in _SHADOW_META_FIELDS)), "site": r.get("source_site"),
                    "up": _int0(r.get("upvotes")), "cm": _int0(r.get("comments")), "vw": _int0(r.get("views")),
                    "sc": _float0(r.get("score"))}
        doc = {"v": 1, "now": now.isoformat(),
               "rows": [dict(vals(r), u=_h(r["source_url"]), posted_at=posted.get(r["source_url"])) for r in rows],
               "existing": {_h(u): dict(vals(o), collected_at=o.get("collected_at")) for u, o in existing.items()}}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
    except Exception as e:  # 관찰 실패는 저장에 영향 없음
        logger.warning("시뮬레이션 입력 기록 생략: %s", type(e).__name__)


def needs_rewrite(new: dict, old: dict, now: datetime, fields=_POST_COMPARE_FIELDS) -> bool:
    """기존 행을 다시 쓰는가(지금 저장 정책): 비교 값이 바뀌었거나 마지막 저장 뒤 갱신 주기가 지났다.

    공개 캐시 게시기도 이 함수를 쓴다 — 저장 최소화 M 에서 「지금 정책이었다면 DB 에 있을 행」 을 같은 규칙으로 만든다.
    """
    if any(not _same_value(f, new.get(f), old.get(f)) for f in fields):
        return True
    seen = _parse_ts(old.get("collected_at"))
    return seen is None or (now - seen).total_seconds() >= POST_REFRESH_SECONDS


class MinimalSave:
    """저장 최소화 M(기본 꺼짐)의 한 실행 기록. main.run 이 스위치가 유효할 때만 만들어 upsert_posts 에 넘긴다.

    rows: 이번에 본 글 전부의 저장 형식 행(게시기가 공개 결과에 최신 수치로 겹쳐 쓴다).
    deferred: 지금 정책이면 썼을 행 중 M 이 미룬 행(수치·점수만 바뀐 글). 게시가 온전히 끝나지 않으면
      flush_deferred 로 그 실행 안에서 저장해 DB 가 뒤처지지 않게 한다.
    """

    def __init__(self):
        self.rows: List[dict] = []
        self.deferred: List[dict] = []


def _select_rows_to_write(client, rows: List[dict], now: datetime, posted: Optional[Dict[str, str]] = None,
                          minimal: Optional[MinimalSave] = None) -> List[dict]:
    """신규·내용 변경·갱신 주기 도달 행만 남긴다. 조회 실패면 전부(기존 동작 — 저장 누락보다 재기록이 안전).

    남는 행이 0 이면 점수 1위 1행은 반드시 쓴다 — healthcheck 가 최신 collected_at 으로 수집 정지를 판정하므로
    (수집 신호) 「수집은 됐는데 바뀐 글이 없는」 실행이 정지로 보이지 않게 한다.
    minimal(M)이 있으면 수치·점수만 바뀐 행은 쓰지 않고 minimal.deferred 에 남긴다. 신규·제목·이미지·사이트 변경과
    갱신 주기(110분) 도달 행·수집 신호 1행은 그대로 쓴다.
    """
    if not rows or ledger.db_unavailable:
        return rows
    existing = _fetch_existing_posts(client, [r["source_url"] for r in rows])
    if existing is None:
        return rows
    _log_shadow(rows, existing, now)
    _dump_sim_input(rows, existing, now, posted)
    selected = []
    for r in rows:
        old = existing.get(r["source_url"])
        if old is None:
            selected.append(r)
            continue
        if not needs_rewrite(r, old, now):
            continue
        if minimal is not None and not needs_rewrite(r, old, now, _POST_META_FIELDS):
            minimal.deferred.append(r)
            continue
        selected.append(r)
    if not selected:
        selected = [max(rows, key=lambda r: float(r.get("score") or 0))]
    return selected


def _write_posts(client, rows: List[dict], source: str):
    return _guarded_write(
        "community_posts", source,
        lambda: client.table("community_posts").upsert(
            rows, on_conflict="source_url", count=CountMethod.exact, **_WRITE_OPTS).execute(),
    )


def flush_deferred(minimal: MinimalSave) -> bool:
    """M 이 미룬 행을 저장한다(게시가 온전히 끝나지 않은 실행 = 지금 정책으로 되돌아가기). 실패하면 False(필수 저장 실패)."""
    if not minimal.deferred:
        return True
    ok, _ = _write_posts(get_client(), minimal.deferred, "posts_deferred")
    if ok:
        logger.info(f"게시글 저장 최소화(M): 미룬 {len(minimal.deferred)}건 저장(지금 정책으로 되돌림)")
    return ok


def upsert_posts(posts: List[Post], minimal: Optional[MinimalSave] = None) -> Optional[int]:
    """posts 테이블에 upsert. 성공 건수 반환, 저장 실패면 None.

    0 과 None 은 다른 상태다. 빈 입력·정상 응답의 빈 data 는 0(정상), API 호출이
    예외로 끝나면 None(저장 실패)이다. postgrest 는 2xx 가 아니면 APIError 를, 통신
    오류는 httpx 예외를 던지므로 "예외 = 실패" 로 판정한다. 호출 밖(행 변환 등)의
    개발 오류는 잡지 않고 그대로 올린다.
    """
    if not posts:
        return 0

    client = get_client()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    rows = []
    for p in posts:
        rows.append({
            "title": p.title,
            "source_url": p.source_url,
            "source_site": p.source_site,
            "content": p.content,
            "image_url": p.image_url,
            "upvotes": p.upvotes,
            "comments": p.comments,
            "views": p.views,
            "score": p.score,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "collected_at": now_iso,
        })

    _log_decay_shadow(posts, now)
    total = len(rows)
    posted = {p.source_url: p.posted_at.isoformat() for p in posts if getattr(p, "posted_at", None)}
    if minimal is not None:
        minimal.rows = rows
    rows = _select_rows_to_write(client, rows, now, posted, minimal)
    if minimal is not None:
        logger.info(f"게시글 저장 최소화(M): 저장 {len(rows)}건 · 미룸 {len(minimal.deferred)}건(게시가 끝나지 않으면 저장)")
    logger.info(f"게시글 저장 대상: {len(rows)}/{total}건 (변경·신규·갱신 주기 도달분)")

    ok, res = _write_posts(client, rows, "posts")
    if not ok:
        return None
    # 서버 count(Content-Range) 우선 — 없으면 응답 행 수(구 응답 형식 호환), 둘 다 없으면 0(정상 응답·실패 아님).
    server_count = getattr(res, "count", None)
    count = server_count if isinstance(server_count, int) else (len(res.data) if res.data else 0)
    logger.info(f"upsert 완료: {count}건")
    return count


def upsert_keywords(source: str, keywords: List[Dict[str, str]]) -> bool:
    """keyword_cache 테이블에 upsert. 빈 입력은 저장하지 않는다(last-good 보존)."""
    if not keywords:
        return False
    client = get_client()
    row = {
        "source": source,
        "keywords": keywords,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    ok, _ = _guarded_write(
        "keyword_cache", source,
        lambda: client.table("keyword_cache").upsert(row, on_conflict="source", **_WRITE_OPTS).execute(),
    )
    return ok


def fetch_keyword_updated_at(sources: List[str]) -> Optional[Dict[str, Optional[str]]]:
    """keyword_cache 의 source 별 마지막 저장 시각을 1회 조회한다(read-only · 키워드 본문 제외).

    반환: {source: updated_at 문자열 또는 None(행 없음)}. 조회 실패 → None(판정 불가).
    키워드별 장애·복구 알림(ops/crawl_alert.py)이 '마지막 정상 저장 뒤 경과 시간'으로 쓴다.
    """
    if not sources:
        return {}
    if ledger.db_unavailable:
        # 이미 DB 무응답으로 판정된 실행 — 읽기로 시간을 더 쓰지 않는다(판정 불가로 둔다).
        return None
    try:
        client = get_client()
        res = (
            client.table("keyword_cache")
            .select("source,updated_at")
            .in_("source", list(sources))
            .execute()
        )
        data = getattr(res, "data", None)
        if not isinstance(data, list):
            return None
        out = {s: None for s in sources}
        for row in data:
            if isinstance(row, dict) and row.get("source") in out:
                ts = row.get("updated_at")
                out[row["source"]] = ts if isinstance(ts, str) else None
        return out
    except Exception as e:
        logger.warning("[keyword_cache] 마지막 저장 시각 조회 실패(키워드 알림 판정 생략) kind=%s",
                       classify_db_error(e))
        return None


def fetch_news_issues(source: str = "news_top") -> Optional[Dict]:
    """news_issue_cache 의 기존 issues 를 read-only 로 조회(movement 비교용).

    최신 1건(order updated_at desc limit 1)만 가져온다(단일 row 보장이라도 방어적).
    row 없음/이상/조회 실패 → None (상위에서 '기존 없음'으로 처리).
    """
    try:
        client = get_client()
        res = (
            client.table("news_issue_cache")
            .select("issues,updated_at")
            .eq("source", source)
            .order("updated_at", desc=True)
            .limit(1)
            .execute()
        )
        data = getattr(res, "data", None)
        if not data:
            return None
        row = data[0] if isinstance(data, list) else data
        return row.get("issues") if isinstance(row, dict) else None
    except Exception as e:
        logger.warning("[%s] news issues read 실패(movement 비교 생략) kind=%s",
                       source, classify_db_error(e))
        return None


def upsert_news_issues(issues: Dict, source: str = "news_top") -> bool:
    """news_issue_cache 테이블에 upsert (실시간 이슈 브리핑).

    on_conflict='source'(PK)로 단일 행 운영. source='news_top' 은 목록·상세 행과 함께 한 문장으로 게시한다
    (B4 — upsert_news_top_bundle). 반환은 지금처럼 'news_top 이 저장됐는가' 하나다.
    """
    if not issues or not issues.get("keywords"):
        return False
    if source == "news_top":
        return upsert_news_top_bundle(issues) is not None
    return _upsert_issue_row(issues, source)


def _upsert_issue_row(issues: Dict, source: str) -> bool:
    """news_issue_cache 한 행 저장(번들 이전의 news_top 저장 방식 그대로)."""
    client = get_client()
    row = {
        "source": source,
        "issues": issues,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    ok, _ = _guarded_write(
        "news_issue_cache", source,
        lambda: client.table("news_issue_cache").upsert(row, on_conflict="source", **_WRITE_OPTS).execute(),
    )
    return ok


def upsert_news_top_bundle(issues: Dict) -> Optional[str]:
    """news_top(저장용) · news_top_list · news_top_detail_<rank> 를 **한 upsert 문장**으로 함께 저장한다(B4).

    한 INSERT ... ON CONFLICT 문장이라 원자적이다 — 목록·상세가 일부만 게시되지 않는다.
    반환: "bundle"(세 종류 저장) · "single"(번들이 일시 장애가 아닌 오류로 거부돼 news_top 만 기존 방식으로 저장) · None(실패).
    번들 거부 대비(운영 표 제약을 저장소에서 확인할 수 없다): news_top 갱신이 멈추지 않게 기존 단일 행 저장으로 대신한다.
    """
    if not issues or not issues.get("keywords"):
        return None
    try:
        stored = publish.storage_issues(issues)
        list_payload = publish.build_list_payload(issues)
        details = publish.build_detail_payloads(issues)
    except Exception as e:  # noqa: BLE001 — 게시 형식 오류(개발 오류)가 news_top 갱신을 막지 않게
        logger.warning("[news_top] 목록·상세 payload 생성 실패(%s) → news_top 단일 저장", type(e).__name__)
        return "single" if _upsert_issue_row(issues, "news_top") else None
    client = get_client()
    now_iso = datetime.now(timezone.utc).isoformat()
    rows = [{"source": "news_top", "issues": stored, "updated_at": now_iso},
            {"source": "news_top_list", "issues": list_payload, "updated_at": now_iso}]
    rows += [{"source": src, "issues": payload, "updated_at": now_iso} for src, payload in details]
    ok, _ = _guarded_write(
        "news_issue_cache", "news_top_bundle",
        lambda: client.table("news_issue_cache").upsert(rows, on_conflict="source", **_WRITE_OPTS).execute(),
    )
    if ok:
        return "bundle"
    # 장부의 번들 실패 항목은 선택 저장(main.OPTIONAL_SAVE_SOURCES 의 news_top_bundle)이다 — 대신 저장이 성공하면 PARTIAL,
    #   대신 저장도 실패하면 그 news_top 항목이 필수 실패로 남아 FAILED.
    #   대신 저장은 서버가 요청을 거부한 경우(PostgREST 오류·4xx — 예: 표 제약)만이다. 일시 장애·DB 사용 불가·요청 조립 오류
    #   (같은 데이터라 다시 보내도 같다)는 대신 저장하지 않고, 장부 항목을 news_top 실패 1건으로 바꿔 둔다(기존 장부 계약 그대로).
    last = ledger.entries[-1] if ledger.entries else None
    kind = last[3] if last else None
    rejected = bool(kind) and (kind == "api_error" or (kind.startswith("http_4")))
    if not rejected:
        if last and last[1] == "news_top_bundle":
            ledger.entries[-1] = (last[0], "news_top", last[2], last[3])
        return None
    logger.warning("[news_top] 번들 저장 거부 kind=%s → news_top 단일 행으로 대신 저장(목록·상세 갱신 없음)", kind)
    return "single" if _upsert_issue_row(issues, "news_top") else None


def upsert_generic_snapshot(source: str, payload: Dict) -> bool:
    """news_issue_cache 테이블에 임의 payload를 upsert하는 범용 snapshot 저장.

    upsert_news_issues와 달리 "keywords" 필드를 강제하지 않는다 — news_top 브리핑
    계약과 무관한 다른 source(예: naver_press_popular)가 같은 테이블을 재사용할 때 쓴다.
    on_conflict='source'(PK)로 단일 행 운영. payload는 issues 컬럼(jsonb)에 그대로 저장.
    """
    if not source or not isinstance(payload, dict) or not payload:
        return False
    client = get_client()
    row = {
        "source": source,
        "issues": payload,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    ok, _ = _guarded_write(
        "news_issue_cache", source,
        lambda: client.table("news_issue_cache").upsert(row, on_conflict="source", **_WRITE_OPTS).execute(),
    )
    return ok


def record_news_diagnostics(run: Dict, decisions: list) -> bool:
    """뉴스 키워드 진단 이력을 RPC 1회로 원자 적재한다.

    - 테이블 직접 write 금지 — service_role은 이 RPC EXECUTE 권한만 갖는다.
    - 멱등: 동일 run_key면 기존 run_id를 반환하고 decisions를 추가하지 않는다(RPC 계약).
    - 실패해도 news_top 결과를 되돌리거나 실패시키지 않는다 → bool만 반환한다.
      관찰용이라 저장 장부(ledger)·종료 코드에는 넣지 않고, 재시도도 하지 않는다.
      이번 실행에서 DB 가 이미 응답 없음으로 판정됐으면 호출하지 않는다.
    - 로그에 예외 메시지를 남기지 않는다: postgrest/httpx 예외 메시지에는 요청 payload와
      Authorization 헤더가 실릴 수 있다(사용자 확정 §10-1). 분류명만 남긴다.
    """
    if not run:
        return False
    if ledger.db_unavailable:
        logger.warning("[news-diag] 진단 적재 생략 kind=db_unavailable(랭킹 영향 없음)")
        return False
    client = get_client()
    try:
        client.rpc("news_diag_record_run", {
            "p_run": run,
            "p_decisions": decisions,
        }).execute()
        return True
    except Exception as e:
        logger.warning("[news-diag] 진단 적재 실패(랭킹 영향 없음): %s kind=%s",
                       type(e).__name__, classify_db_error(e))
        return False
