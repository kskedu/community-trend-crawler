import re
import time
import logging
from abc import ABC, abstractmethod
from typing import List, Optional
import requests
from models import Post
from scrapers.posted_at import now_kst
from config import HEADERS, REQUEST_DELAY, REQUEST_TIMEOUT, RETRY_COUNT
from scrapers.retry import error_kind, retry_wait

logger = logging.getLogger(__name__)

# 글 사진이 아닌 사이트 기본 그림 — 뽐뿌 「이미지 없음」 · 웃긴대학 「이미지 없음」 · 네이트판 로고(2027-01-01 운영 7일분에서 확인)
DEFAULT_IMAGES = ("/noimage/", "no_image", "og-talk.png")


def post_image(src: Optional[str]) -> Optional[str]:
    """글 사진 주소만 돌려준다. 사이트 기본 그림이면 None — StartHub 카드는 그 자리에 사이트 첫 글자를 보여 준다."""
    return None if not src or any(k in src for k in DEFAULT_IMAGES) else src


class BaseScraper(ABC):
    site_id: str = ""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        # scrape() 내부에서 예외를 삼키고 빈 리스트를 반환하는 경우, 이 값으로
        # main.py가 failed/skipped를 구분한다. 기본 "failed" — skipped는 scraper가 직접 설정.
        self.last_status = "failed"
        # 마지막으로 포기한 요청의 원인 분류(scrapers.retry.error_kind) — 수집 실패 때 결과 파일 site_error 로 간다.
        self.last_error_kind = None

    def _posted_now(self):
        """게시 시각 해석의 기준 시각(KST). 시험에서 patch 한다."""
        return now_kst()

    def fetch(self, url: str) -> str:
        for attempt in range(RETRY_COUNT):
            try:
                time.sleep(REQUEST_DELAY)
                resp = self.session.get(url, timeout=REQUEST_TIMEOUT)
                resp.raise_for_status()
                return resp.text
            except Exception as e:
                logger.warning(f"[{self.site_id}] fetch 실패 ({attempt+1}/{RETRY_COUNT}): {e}")
                wait = retry_wait(e, attempt)
                if attempt == RETRY_COUNT - 1 or wait is None:
                    self.last_error_kind = error_kind(e)
                    raise
                if wait:
                    time.sleep(wait)
        return ""

    def fetch_bytes(self, url: str, referer: str = None) -> bytes:
        """인코딩 자동 감지가 필요한 사이트용 (EUC-KR 등)"""
        headers = {"Referer": referer} if referer else {}
        for attempt in range(RETRY_COUNT):
            try:
                time.sleep(REQUEST_DELAY)
                resp = self.session.get(url, timeout=REQUEST_TIMEOUT, headers=headers)
                resp.raise_for_status()
                return resp.content
            except Exception as e:
                logger.warning(f"[{self.site_id}] fetch 실패 ({attempt+1}/{RETRY_COUNT}): {e}")
                wait = retry_wait(e, attempt)
                if attempt == RETRY_COUNT - 1 or wait is None:
                    self.last_error_kind = error_kind(e)
                    raise
                if wait:
                    time.sleep(wait)
        return b""

    def fetch_og_image(self, url: str) -> Optional[str]:
        """포스트 페이지에서 og:image 추출 (실패해도 무시)"""
        try:
            time.sleep(0.5)
            resp = self.session.get(url, timeout=5)
            resp.raise_for_status()
            m = re.search(
                r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']'
                r'|<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                resp.text, re.IGNORECASE
            )
            if m:
                return m.group(1) or m.group(2)
        except Exception:
            pass
        return None

    @abstractmethod
    def scrape(self) -> List[Post]:
        """인기글 목록 반환"""
        pass
