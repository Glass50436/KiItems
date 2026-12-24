"""発注先(通販サイト)の定義。

検索URLは各サイトの仕様変更で変わることがあるため、
settings.json の "search_urls" で上書きできるようにしている。
{q} の部分に検索語が入る。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import quote_plus, urlsplit


@dataclass(frozen=True)
class Supplier:
    id: str
    name: str
    search_url: str  # {q} が検索語に置き換わる


SUPPLIERS: dict[str, Supplier] = {
    "akizuki": Supplier(
        "akizuki", "秋月電子",
        "https://akizukidenshi.com/catalog/goods/search.aspx?search=x&keyword={q}",
    ),
    "sengoku": Supplier(
        "sengoku", "千石電商",
        # 千石電商はサイト内検索URLが不確かなため、Googleのサイト内検索を既定にしている
        "https://www.google.com/search?q=site%3Asengoku.co.jp+{q}",
    ),
    "digikey": Supplier(
        "digikey", "DigiKey",
        "https://www.digikey.jp/ja/products/result?keywords={q}",
    ),
    # Amazon・AliExpress・マルツは初期の一覧に入れる(ユーザーの要望)。
    # 検索ボタンは出さない(SEARCH_SUPPLIERS)ので、検索URLは参考(動作は未確認)
    "amazon": Supplier(
        "amazon", "Amazon",
        "https://www.amazon.co.jp/s?k={q}",
    ),
    "aliexpress": Supplier(
        "aliexpress", "AliExpress",
        "https://ja.aliexpress.com/w/wholesale.html?SearchText={q}",
    ),
    "marutsu": Supplier(
        "marutsu", "マルツ",
        "https://www.google.com/search?q=site%3Amarutsu.co.jp+{q}",
    ),
}

# 表示順。空文字は「未設定」
SUPPLIER_CHOICES: list[tuple[str, str]] = [("", "未設定")] + [
    (s.id, s.name) for s in SUPPLIERS.values()
]

# 右の詳細パネルに「○○で検索」ボタンを出す発注先
SEARCH_SUPPLIERS: tuple[str, ...] = ("akizuki", "digikey")

# 「その他」を選んで自分で名前をつけた発注先は、その名前をそのままIDとして保存する。
# 例: supplier = "マルツ"。v0.2 で保存された "other" は「その他」と表示する。
_LEGACY_NAMES = {"other": "その他"}


def is_custom_supplier(supplier_id: str) -> bool:
    """自分で名前をつけた発注先か(SUPPLIERS にあるもの・未設定以外)。"""
    return bool(supplier_id) and supplier_id not in SUPPLIERS


def supplier_name(supplier_id: str) -> str:
    for sid, name in SUPPLIER_CHOICES:
        if sid == supplier_id:
            return name
    return _LEGACY_NAMES.get(supplier_id, supplier_id) or "未設定"


def supplier_id_from_name(name: str) -> str:
    """入力された名前を発注先IDにする。「秋月電子」などと入力されたら既存のIDに直す
    (大文字・小文字は区別しない。「amazon」「Marutsu」も既存のIDにする)。"""
    name = name.strip()
    for sid, n in SUPPLIER_CHOICES:
        if sid and (n.casefold() == name.casefold() or sid == name.casefold()):
            return sid
    return name


def normalize_supplier(supplier_id: str) -> str:
    """保存されている発注先を、いまのIDに直す。以前は「その他」で名前を入力していた
    「マルツ」「Amazon」なども、決まった発注先になったので amazon などのIDにする。"""
    if not supplier_id or supplier_id in SUPPLIERS:
        return supplier_id
    return supplier_id_from_name(supplier_id)


def custom_supplier_ids(supplier_ids) -> list[str]:
    """自分で名前をつけた発注先を、重複なしで名前順に返す。"""
    return sorted({s for s in supplier_ids if is_custom_supplier(s)}, key=supplier_name)


# 設定の「発注先の一覧」の初期値(秋月・千石・DigiKey・Amazon・AliExpress・マルツ)
DEFAULT_SUPPLIER_IDS: list[str] = list(SUPPLIERS)
# 一覧から削除できない発注先
REQUIRED_SUPPLIER_IDS: tuple[str, ...] = ("akizuki", "digikey")


def with_required_suppliers(supplier_ids) -> list[str]:
    """削除できない発注先が一覧になければ、足して返す。"""
    ids = list(supplier_ids)
    for sid in REQUIRED_SUPPLIER_IDS:
        if sid not in ids:
            ids.append(sid)
    return ids


def supplier_choices(supplier_ids, extra=()) -> list[tuple[str, str]]:
    """プルダウンに出す (ID, 表示名) の一覧。先頭は「未設定」。

    supplier_ids: 設定の「発注先の一覧」
    extra: 一覧から消したが、部品に登録されたまま残っている発注先(末尾に足す)
    """
    ids: list[str] = []
    for s in list(supplier_ids) + list(extra):
        if s and s not in ids:
            ids.append(s)
    return [("", "未設定")] + [(s, supplier_name(s)) for s in ids]


# URL のドメイン → 発注先(URL を入れたら発注先を自動で決める。ページは読まない。ユーザーの要望)
_URL_SUPPLIERS: list[tuple[str, str]] = [
    (r"(^|\.)akizukidenshi\.com$", "akizuki"),
    (r"(^|\.)sengoku\.co\.jp$", "sengoku"),
    (r"(^|\.)digikey\.[a-z.]+$", "digikey"),
    (r"(^|\.)amazon\.(co\.jp|com|[a-z.]+)$|(^|\.)amzn\.(to|asia)$", "amazon"),  # amzn.to などは短縮URL
    (r"(^|\.)aliexpress\.[a-z.]+$", "aliexpress"),
    (r"(^|\.)marutsu\.co\.jp$", "marutsu"),
]


def supplier_from_url(url: str) -> str:
    """URL のお店の発注先ID(秋月電子・千石電商・DigiKey・Amazon・AliExpress・マルツ)。分からなければ ""。"""
    try:
        host = (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return ""
    for pattern, sid in _URL_SUPPLIERS:
        if re.search(pattern, host):
            return sid
    return ""


def search_url(supplier_id: str, keyword: str,
               overrides: dict[str, str] | None = None) -> str:
    template = (overrides or {}).get(supplier_id)
    if not template:
        s = SUPPLIERS.get(supplier_id)
        if s is None:
            return ""
        template = s.search_url
    return template.replace("{q}", quote_plus(keyword))
