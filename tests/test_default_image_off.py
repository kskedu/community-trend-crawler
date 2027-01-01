"""글 사진이 아닌 그림을 대표 그림으로 저장하지 않는다(2027-01-01).

- 클리앙: 목록의 그림은 작성자 닉네임 그림뿐이라 저장하지 않는다.
- 뽐뿌·웃긴대학·네이트판: 「이미지 없음」·사이트 로고는 저장하지 않고, 글 사진은 그대로 저장한다.
- 글 자체(제목·주소)는 모두 그대로 수집한다.

실제 사이트·Supabase 는 호출하지 않는다(fetch 를 고정 HTML 로 바꾼다).
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrapers.clien import ClienScraper
from scrapers.humoruniv import HumorunivScraper
from scrapers.natepann import NatepannScraper
from scrapers.ppomppu import PpomppuScraper

_CLIEN = """
<div class="list_item symph_row"><a class="list_subject" href="/service/board/park/1"><span class="subject_fixed">닉네임이 그림인 글</span></a>
  <div class="list_author"><span class="nickname"><img src="https://edgio.clien.net/F94/1/a.gif" alt="닉네임"></span></div></div>
<div class="list_item symph_row"><a class="list_subject" href="/service/board/park/2"><span class="subject_fixed">닉네임이 글자인 글</span></a></div>
"""
_PPOMPPU = """<table>
<tr class="baseList"><td><a class="baseList-thumb" href="/v?no=1"><img src="//cdn3.ppomppu.co.kr/st/www/img/noimage/noimage_60x50.jpg"></a><a class="baseList-title" href="/v?no=1">사진 없는 글</a></td></tr>
<tr class="baseList"><td><a class="baseList-thumb" href="/v?no=2"><img src="//img.ppomppu.co.kr/zboard/data/_thumb/a/6/small_2.jpg"></a><a class="baseList-title" href="/v?no=2">사진 있는 글</a></td></tr>
</table>"""
_HUMOR = """<table>
<tr><td><img class="thumb" src="https://timg.humoruniv.com/thumb.php?url=https://web.humoruniv.com/images/no_image_pc.png?tmp=2?SIZE=80x60"></td><td><a href="read.html?table=pds&number=1">사진 없는 글입니다</a></td></tr>
<tr><td><img class="thumb" src="//timg.humoruniv.com/thumb.php?url=https://down.humoruniv.com/a.png?SIZE=80x60"></td><td><a href="read.html?table=pds&number=2">사진 있는 글입니다</a></td></tr>
</table>"""
_PANN = """<ol id="talkerChoiceArea0">
<li><a href="/talk/1" title="사진 없는 판 글">사진 없는 판 글</a></li>
<li><a href="/talk/2" title="사진 있는 판 글">사진 있는 판 글</a></li>
</ol>"""


class TestDefaultImageOff(unittest.TestCase):
    def test_clien_nickname_image_is_not_saved(self):
        with patch.object(ClienScraper, "fetch", return_value=_CLIEN):
            posts = ClienScraper().scrape()
        self.assertEqual([(p.title, p.image_url) for p in posts], [("닉네임이 그림인 글", None), ("닉네임이 글자인 글", None)])

    def test_ppomppu_keeps_only_real_image(self):
        with patch.object(PpomppuScraper, "fetch", return_value=_PPOMPPU):
            posts = PpomppuScraper().scrape()
        self.assertEqual([(p.title, p.image_url) for p in posts],
                         [("사진 없는 글", None), ("사진 있는 글", "https://img.ppomppu.co.kr/zboard/data/_thumb/a/6/small_2.jpg")])

    def test_humoruniv_keeps_only_real_image(self):
        with patch.object(HumorunivScraper, "fetch_bytes", return_value=_HUMOR.encode("utf-8")):
            posts = HumorunivScraper().scrape()
        self.assertEqual([(p.title, p.image_url) for p in posts],
                         [("사진 없는 글입니다", None), ("사진 있는 글입니다", "https://timg.humoruniv.com/thumb.php?url=https://down.humoruniv.com/a.png?SIZE=80x60")])

    def test_natepann_keeps_only_real_image(self):
        og = {"https://pann.nate.com/talk/1": "https://img.pann.com/images/og-talk.png",
              "https://pann.nate.com/talk/2": "https://fimg5.pann.com/new/download.jsp?FileID=2"}
        with patch.object(NatepannScraper, "fetch_bytes", return_value=_PANN.encode("utf-8")), \
                patch.object(NatepannScraper, "fetch_og_image", side_effect=og.get):
            posts = NatepannScraper().scrape()
        self.assertEqual([(p.title, p.image_url) for p in posts],
                         [("사진 없는 판 글", None), ("사진 있는 판 글", "https://fimg5.pann.com/new/download.jsp?FileID=2")])


if __name__ == "__main__":
    unittest.main()
