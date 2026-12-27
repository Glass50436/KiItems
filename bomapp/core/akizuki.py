"""秋月電子の商品ページから、商品名・販売コード・金額を読む(ユーザーの要望)。

使うのは、表の「URL」に秋月電子の商品ページのURLを入れたとき(と右クリックで取り直したとき)と、
テンプレートから部品リストを作って単価を確かめるとき(price_check.py。ユーザーの要望)だけ。
単価を確かめるときは、そのリストにある商品だけを、間を空けて1つずつ読む。自動で巡回はしない。
(秋月電子の robots.txt は巡回を禁止していない。利用規約は、個人的・非商業的な目的以外での
サイトの内容の使用・複製を認めていないので、団体内で発注を管理する範囲で使う)

商品ページには schema.org の Product(JSON-LD)が入っているので、まずそれを読む:
  "name"(商品名)、"mpn"(販売コード)、"offers": {"price": 150(税込の円)}
読めなければ、画面の HTML(h1 の商品名・販売コードの欄・「￥150(税込)」)から読む。

PySide6 は使わない(core の方針)。
"""

from __future__ import annotations

import html
import json
import re
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

HOST = "akizukidenshi.com"
TIMEOUT = 10  # 秒
USER_AGENT = "KiItems (parts order list tool)"


class AkizukiError(Exception):
    """商品ページを読めなかった(画面に出す文)。gone: 商品のページがなくなっている(404・410)。"""

    def __init__(self, message: str, gone: bool = False):
        super().__init__(message)
        self.gone = gone


@dataclass
class AkizukiProduct:
    title: str = ""            # 商品名(例: ショットキーバリアダイオード 40V1A 11EQS04)
    code: str = ""             # 販売コード(例: 108998)
    price: float | None = None  # 金額(税込、円)
    pack: str = ""             # 販売単位(例: 1パック10本入)。金額はこの単位の値段
    in_stock: bool | None = None


_PACK_NOTE_RE = re.compile(r"1パック[\d,]+\D{1,3}入")  # 自動で書いたメモの形


def is_multi_pack(pack: str) -> bool:
    """販売単位が複数個か(1パック5個入 → True、1パック1個入・1個 → False)。"""
    return any(float(n.replace(",", "")) > 1 for n in re.findall(r"\d[\d,]*(?:\.\d+)?", pack))


def note_with_pack(note: str, pack: str) -> str:
    """メモに、複数個入りの販売単位(1パック5個入)を書き加える(ユーザーの要望)。
    手で書いたメモは残し、前に読んだ商品の「1パック○個入」だけを入れ替える。販売単位が読めなければそのまま。"""
    if not pack or (is_multi_pack(pack) and pack in note.split(" / ")):
        return note
    parts = [s for s in note.split(" / ") if s and not _PACK_NOTE_RE.fullmatch(s.strip())]
    if len(parts) == len([s for s in note.split(" / ") if s]) and not is_multi_pack(pack):
        return note
    return " / ".join(parts + ([pack] if is_multi_pack(pack) else []))


def is_product_url(url: str) -> bool:
    """秋月電子の商品ページのURLか(例: https://akizukidenshi.com/catalog/g/g108998/)。"""
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return (u.scheme in ("http", "https") and host in (HOST, "www." + HOST)
            and re.match(r"^/catalog/g/g[^/]+/?$", u.path) is not None)


def is_akizuki_url(url: str) -> bool:
    """秋月電子のサイトのURLか(商品ページでなくても)。"""
    return HOST in url.strip().lower()


def _text(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", s)).split())


def _price(s) -> float | None:
    try:
        return float(str(s).replace(",", "").replace("￥", "").replace("¥", "").strip())
    except ValueError:
        return None


def parse_product_page(page: str) -> AkizukiProduct:
    """商品ページの HTML から読む。読めない項目は空(金額は None)。"""
    p = AkizukiProduct()
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        for d in data if isinstance(data, list) else [data]:
            if not isinstance(d, dict) or d.get("@type") != "Product":
                continue
            p.title = str(d.get("name") or "").strip()
            p.code = str(d.get("mpn") or "").strip()
            offers = d.get("offers")
            if isinstance(offers, list) and offers:
                offers = offers[0]
            if isinstance(offers, dict):
                p.price = _price(offers.get("price"))
                avail = str(offers.get("availability") or "")
                if avail:
                    p.in_stock = avail.endswith("InStock")
            break
    # JSON-LD がない・足りないときは、画面の HTML から
    if not p.title:
        m = re.search(r'<h1[^>]*goods-name[^>]*>(.*?)</h1>', page, re.S)
        if m:
            p.title = re.sub(r"^\[[^\]]+\]\s*", "", _text(m.group(1)))  # 先頭の「[108998]」は除く
    if not p.code:
        m = re.search(r'id="spec_goods"[^>]*>(.*?)<', page, re.S)
        if m:
            p.code = _text(m.group(1))
    if p.price is None:
        m = re.search(r'block-goods-price--price[^>]*>\s*([￥¥][\d,]+)', page)
        if m:
            p.price = _price(m.group(1))
    m = re.search(r'id="spec_goods_sales_qty"[^>]*>(.*?)<', page, re.S)
    if m:
        p.pack = _text(m.group(1))
    if p.price is not None and p.price == int(p.price):
        p.price = float(int(p.price))
    return p


def fetch_product(url: str, timeout: float = TIMEOUT) -> AkizukiProduct:
    """商品ページを1回読む。読めなければ AkizukiError。"""
    if not is_product_url(url):
        raise AkizukiError("秋月電子の商品ページのURLではありません。")
    req = urllib.request.Request(url.strip(), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            charset = res.headers.get_content_charset() or "utf-8"
            page = res.read().decode(charset, errors="replace")
    except Exception as ex:  # 通信できない・ページがない など
        raise AkizukiError(f"秋月電子のページを読めませんでした({ex})。", gone=getattr(ex, "code", None) in (404, 410)) from ex
    p = parse_product_page(page)
    if not (p.title or p.code or p.price is not None):
        raise AkizukiError("ページから商品の情報が見つかりませんでした(ページの作りが変わった可能性があります)。")
    return p
