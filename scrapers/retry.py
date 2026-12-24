"""요청 재시도 기준(2026-12-22 · 불필요한 반복 요청 줄이기).

예전에는 모든 예외를 RETRY_COUNT(3)번 다시 보냈다 — 403·404 처럼 같은 요청이면 같은 답인 오류도 3번,
연결 timeout(서버가 이 runner 의 연결을 받지 않음)도 10초 × 3번을 기다렸다.

retry_wait(exc, attempt) → 다음 시도 전 기다릴 초(0 = 바로) · None = 다시 보내지 않는다.
- 4xx(429 제외): 다시 보내지 않는다 — 접근 거부·없는 주소는 재시도로 바뀌지 않는다(우회 시도도 하지 않는다).
- 429(요청이 많음): 사이트의 Retry-After 를 지켜 **1번만** 더 보낸다. 안내가 없거나 읽을 수 없으면 RETRY_429_DEFAULT_S.
  안내가 RETRY_429_MAX_WAIT_S 보다 길면 이번 수집은 그 사이트를 포기하고 다음 정기 실행(1시간 뒤)에 맡긴다 —
  한 사이트의 대기가 전체 실행(job 한도 20분)을 오래 붙잡지 않게.
- 연결 timeout(ConnectTimeout): 1번만 더 보낸다(첫 시도 + 1).
- 그 밖(읽기 timeout·연결 끊김·5xx 등 일시 오류): 기존처럼 RETRY_COUNT 까지.
"""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

import requests

RETRY_429_DEFAULT_S = 5
RETRY_429_MAX_WAIT_S = 30


def _retry_after_seconds(resp, now=None) -> Optional[float]:
    """Retry-After(초 또는 HTTP 날짜) → 초. 없거나 읽을 수 없으면 None."""
    raw = (getattr(resp, "headers", None) or {}).get("Retry-After")
    if raw is None:
        return None
    raw = str(raw).strip()
    if raw.isdigit():
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def retry_wait(exc: BaseException, attempt: int, now=None) -> Optional[float]:
    """방금 실패한 시도(0부터)가 attempt 일 때 다음 시도 전 기다릴 초. None = 다시 보내지 않는다."""
    if isinstance(exc, requests.HTTPError):
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", None)
        if code == 429:
            if attempt >= 1:
                return None
            wait = _retry_after_seconds(resp, now)
            if wait is None:
                return float(RETRY_429_DEFAULT_S)
            return wait if wait <= RETRY_429_MAX_WAIT_S else None
        if isinstance(code, int) and 400 <= code < 500:
            return None
    if isinstance(exc, requests.ConnectTimeout) and attempt >= 1:
        return None
    return 0.0


# 사이트 수집 실패 원인 분류(2026-12-23 · 알림에 한글로 표시) — 결과 파일 site_error 의 값.
#   외부 접근 제한(403·429)과 연결 문제·사이트 서버 오류·코드 결함을 구분한다. 우회 시도는 하지 않는다.
ERROR_KINDS = ("http_403", "http_429", "http_4xx", "http_5xx", "connect_timeout", "read_timeout",
               "connection_error", "empty", "load_failed", "other")


def error_kind(exc: BaseException) -> str:
    """예외 → 원인 분류(ERROR_KINDS 중 하나 · 빈 결과·모듈 오류는 호출자가 정한다)."""
    if isinstance(exc, requests.HTTPError):
        code = getattr(getattr(exc, "response", None), "status_code", None)
        if code == 403:
            return "http_403"
        if code == 429:
            return "http_429"
        if isinstance(code, int) and 400 <= code < 500:
            return "http_4xx"
        if isinstance(code, int) and code >= 500:
            return "http_5xx"
        return "other"
    # ConnectTimeout 은 ConnectionError·Timeout 둘 다의 하위 — 먼저 본다.
    if isinstance(exc, requests.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, requests.Timeout):
        return "read_timeout"
    if isinstance(exc, requests.ConnectionError):
        return "connection_error"
    return "other"
