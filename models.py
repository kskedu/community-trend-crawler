from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class Post:
    title: str
    source_url: str
    source_site: str
    content: Optional[str] = None
    image_url: Optional[str] = None
    upvotes: int = 0
    comments: int = 0
    views: int = 0
    created_at: Optional[datetime] = None
    score: float = 0.0
    img_hash: Optional[str] = None
    # 목록에서 읽은 원본 게시 시각(KST aware). 관찰·비교용 — DB 저장·점수 계산에 쓰지 않는다.
    posted_at: Optional[datetime] = None
