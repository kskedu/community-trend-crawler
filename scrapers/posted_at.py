"""커뮤니티 목록 행의 게시 시각 표기를 timezone-aware datetime(Asia/Seoul)으로 바꾸는 순수 함수.

저장·점수 계산에는 쓰지 않는다(관찰·비교용). 파싱 실패는 예외 대신 None 이다.
기준 시각(now)은 인자로 받아 시험 가능하게 한다.
"""
import re
from datetime import datetime, timedelta
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

_TIME = r"(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?"
_RE_HMS = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_RE_YMD = re.compile(r"(\d{2}|\d{4})[-./](\d{1,2})[-./](\d{1,2})\.?" + _TIME)
_RE_MD = re.compile(r"(\d{1,2})[-./](\d{1,2})\.?" + _TIME)
_RE_REL = re.compile(r"(\d+)\s*(초|분|시간|일)\s*전")
_REL_UNIT = {"초": "seconds", "분": "minutes", "시간": "hours", "일": "days"}


def now_kst() -> datetime:
    return datetime.now(KST)


def _norm_now(now: Optional[datetime]) -> datetime:
    if now is None:
        return now_kst()
    if now.tzinfo is None:
        return now.replace(tzinfo=KST)
    return now.astimezone(KST)


def parse_posted_at(text: Optional[str], now: Optional[datetime] = None) -> Optional[datetime]:
    """목록 표기 문자열 -> KST aware datetime. 해석 불가면 None.

    - 'HH:MM[:SS]'            : 오늘(KST). 기준보다 미래면 하루 전.
    - 'YYYY-MM-DD[ HH:MM[:SS]]', 'YY.MM.DD', 'YY/MM/DD' : 날짜(시각 없으면 00:00).
    - 'MM-DD', 'MM.DD'        : 올해. 기준보다 미래면 작년.
    - '방금 전'               : now.
    - 'N분 전', 'N시간 전', 'N일 전', 'N초 전' : now 에서 뺀다(공백·'전' 붙임 모두 허용).
    """
    try:
        if not text:
            return None
        s = " ".join(text.split())
        if not s:
            return None
        base = _norm_now(now)

        if s in ("방금", "방금 전", "방금전"):
            return base

        m = _RE_REL.fullmatch(s)
        if m:
            return base - timedelta(**{_REL_UNIT[m.group(2)]: int(m.group(1))})

        m = _RE_HMS.fullmatch(s)
        if m:
            h, mi, sec = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
            dt = base.replace(hour=h, minute=mi, second=sec, microsecond=0)
            if dt > base:
                dt -= timedelta(days=1)
            return dt

        m = _RE_YMD.fullmatch(s)
        if m:
            y = int(m.group(1))
            if len(m.group(1)) == 2:
                y += 2000
            h, mi, sec = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
            return datetime(y, int(m.group(2)), int(m.group(3)), h, mi, sec, tzinfo=KST)

        m = _RE_MD.fullmatch(s)
        if m:
            h, mi, sec = int(m.group(3) or 0), int(m.group(4) or 0), int(m.group(5) or 0)
            mo, d = int(m.group(1)), int(m.group(2))
            dt = datetime(base.year, mo, d, h, mi, sec, tzinfo=KST)
            if dt > base:
                dt = datetime(base.year - 1, mo, d, h, mi, sec, tzinfo=KST)
            return dt
    except (ValueError, OverflowError):
        return None
    return None


def first_posted_at(texts: Iterable[Optional[str]], now: Optional[datetime] = None) -> Optional[datetime]:
    """후보 문자열 중 처음으로 해석되는 값. 어떤 예외도 수집을 깨지 않게 None 으로 바꾼다(관찰용 필드)."""
    try:
        for t in texts:
            dt = parse_posted_at(t, now)
            if dt is not None:
                return dt
    except Exception:  # noqa: BLE001 — 게시 시각은 관찰용이라 실패해도 게시글 수집은 계속한다
        return None
    return None


def el_text(el) -> Optional[str]:
    return el.get_text(" ", strip=True) if el is not None else None
