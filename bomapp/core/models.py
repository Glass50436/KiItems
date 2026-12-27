"""データの形(モデル)の定義。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional
import re

from .suppliers import normalize_supplier

# 例: 100k, 4.7k, 2k2, 120Ω, 0.1μF, 47nF, 10uH, 1M
_GENERIC_VALUE_RE = re.compile(
    r"^\d+(\.\d+)?\s*[pnuμµmkKMG]?\d*\s*(F|Ω|ohm|H|R)?$", re.IGNORECASE)
# 抵抗(R, RN)・コンデンサー(C)のリファレンス
_RC_REF_RE = re.compile(r"^(R|RN|C)\d", re.IGNORECASE)
# 分類の見出し(grouping.CATEGORIES でも使う)
CAT_RESISTOR = "抵抗"
CAT_CAPACITOR = "コンデンサー"
SIZE_THT = "スルーホール"  # スルーホールの抵抗・コンデンサーのサイズ(ユーザーの要望)


PARTNO_SUPPLIER = "akizuki"  # 販売コードを入力する発注先(秋月電子)
ORDER_FIELDS = ("supplier", "part_no", "unit_price", "url", "product_name", "note")  # 発注に使う項目
NAME_FIELDS = ("name", "size")                                       # 表示の項目


def split_by_order(lines: list["BomLine"], by_name: bool = False) -> list["BomLine"]:
    """発注情報が同じ行どうしをまとめ直す(書き出し・合計・「まとめて表示」で使う)。

    行ごとに発注先などを変えられるので、同じ部品(値とフットプリントが同じ)でも
    発注先・品番・単価・URL・商品名・メモが違う行は別の行にする。返す行は、order にその発注情報を持つ。

    by_name=False(書き出し・合計): 名前・サイズの違いでは分けない(まとめた行では「A / B」と
    つないで表示する)。by_name=True(画面の「まとめて表示」): 名前・サイズが違う行も分ける。
    by_name=True では、在庫なし・在庫の数が違う行も分ける(画面・書き出しで行ごとに出すため)。
    """
    out: list[BomLine] = []
    for line in lines:
        groups: dict[tuple, list[str]] = {}
        for ref in line.references:
            o = line.order_for(ref)
            # 必要数も分ける(小計は単価×必要数なので、違う必要数をまとめると合計が狂う)
            key = tuple(getattr(o, f) for f in ORDER_FIELDS) + (o.need,)
            if by_name:  # 表示している名前・サイズ(編集していなければ回路図の値・サイズ)
                key += (line.name_for(ref), line.size_for(ref), o.out_of_stock, o.stock)
            groups.setdefault(key, []).append(ref)
        for refs in groups.values():
            first = line.order_for(refs[0])
            out.append(BomLine(
                value=line.value, footprint=line.footprint, references=refs, size=line.size,
                mpn=line.mpn, manufacturer=line.manufacturer, description=line.description,
                order=first.copy(), category=line.category, manual=line.manual,
                row_orders={r: line.order_for(r) for r in refs},
                counts={r: line.counts[r] for r in refs if r in line.counts}))
    return out


def _join_unique(values) -> str:
    """空でない値を、重ならないよう出てきた順に「 / 」でつなぐ。"""
    out: list[str] = []
    for v in values:
        if v and v not in out:
            out.append(v)
    return " / ".join(out)


@dataclass
class Part:
    """回路図上の部品1個(例: R10)。"""
    reference: str
    value: str
    footprint: str = ""
    fields: dict[str, str] = field(default_factory=dict)  # PDFに埋め込まれた全プロパティ
    page: int = 1
    uid: str = ""  # KiCad の部品の ID(1.9.0)。番号が変わっても変わらない。PDFからは分からないので、そのときは ""

    @property
    def mpn(self) -> str:
        """メーカー型番(回路図に入力されていれば)。"""
        for key in ("MPN", "Manufacturer_Part_Number", "MP", "PartNumber",
                    "メーカー品番", "型番"):
            v = self.fields.get(key, "").strip()
            if v:
                return v
        return ""

    @property
    def manufacturer(self) -> str:
        for key in ("Manufacturer", "MANUFACTURER", "Manufacturer_Name", "MF", "メーカー"):
            v = self.fields.get(key, "").strip()
            if v:
                return v
        return ""


def part_no_left_behind(before: str, after: str) -> bool:
    """発注先を before から after に変えたとき、秋月電子の販売コードが残ってしまうか(残るなら消す。
    ユーザーの要望)。いったん「未設定」にしてから、ほかのお店にしたときも同じ。"""
    return before in (PARTNO_SUPPLIER, "") and after not in (PARTNO_SUPPLIER, "")


@dataclass
class OrderInfo:
    """発注情報(部品DBに保存される内容)。"""
    name: str = ""            # 表示名(空なら回路図の値をそのまま使う)
    size: str = ""            # サイズ(空ならフットプリントから読み取ったサイズを使う)
    supplier: str = ""        # 例: "akizuki" / "sengoku" / "digikey"
    part_no: str = ""         # 発注先での品番(通販コード)
    url: str = ""
    unit_price: Optional[float] = None  # 円
    product_name: str = ""    # お店の商品名(URL から読んだタイトル・説明、または手で入力)
    note: str = ""
    need: Optional[int] = None  # 必要数(手で入力する。None は未入力)
    out_of_stock: bool = False  # 「在庫なし」として登録したか(一覧で赤字にする)
    stock: Optional[int] = None  # 在庫の数(手で入力する。None は未入力。部品数より少なければ赤)
    updated: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "OrderInfo":
        known = {k: d.get(k) for k in cls.__dataclass_fields__ if k in d}
        info = cls(**known)
        if info.unit_price is not None:
            try:
                info.unit_price = float(info.unit_price)
            except (TypeError, ValueError):
                info.unit_price = None
        if info.need is not None:
            try:
                info.need = int(info.need)
            except (TypeError, ValueError):
                info.need = None
        if info.stock is not None:
            try:
                info.stock = int(info.stock)
            except (TypeError, ValueError):
                info.stock = None
        info.out_of_stock = bool(info.out_of_stock)
        info.supplier = normalize_supplier(str(info.supplier or ""))  # 「マルツ」→ marutsu など
        return info

    @property
    def is_set(self) -> bool:
        return bool(self.supplier)

    def missing_fields(self) -> list[str]:
        """発注に必要なのに、まだ入力されていない項目(画面の名前)。一覧では、1つでもあれば黄色にする。

        必要数・発注先・URL。販売コードは発注先が秋月電子のときだけ。単価は入れない(どれもユーザーの要望)。
        """
        out = []
        if self.need is None:
            out.append("必要数")
        if not self.supplier:
            out.append("発注先")
        if self.supplier == PARTNO_SUPPLIER and not self.part_no.strip():
            out.append("販売コード")
        if not self.url.strip():
            out.append("URL")
        return out

    @property
    def is_empty(self) -> bool:
        """何も入力されていないか(保存する必要がないか)。"""
        return not (self.supplier or self.part_no or self.url or self.product_name or self.note or self.name
                    or self.size or self.unit_price is not None
                    or self.need is not None or self.stock is not None or self.out_of_stock)

    def copy(self) -> "OrderInfo":
        return OrderInfo.from_dict(self.to_dict())


@dataclass
class BomLine:
    """同じ部品をまとめた1行(例: 100k・1206 × 6個)。"""
    value: str
    footprint: str
    references: list[str]
    size: str = ""
    mpn: str = ""
    manufacturer: str = ""
    description: str = ""
    order: OrderInfo = field(default_factory=OrderInfo)
    category: str = ""     # 分類の見出し。空ならリファレンスから決める
    manual: bool = False   # 「+ 部品を追加」で手で追加した部品か
    # 行(リファレンス)ごとの発注情報(名前・サイズ・発注先・品番・単価・URL・商品名・メモ)。
    # リファレンスがない場合は order(同じ部品で共通の、以前の版の発注情報)を使う。
    row_orders: dict[str, OrderInfo] = field(default_factory=dict)
    # 手で追加した部品の部品数(1個でないものだけ。リファレンス → 個数)。回路図の部品は、いつも1つで1個
    counts: dict[str, int] = field(default_factory=dict)

    # ---- 行ごとの発注情報 ----
    def order_for(self, ref: str | None = None) -> OrderInfo:
        """その行の発注情報。"""
        if ref is not None and ref in self.row_orders:
            return self.row_orders[ref]
        return self.order

    def custom_name(self, ref: str | None = None) -> str:
        """編集した名前(編集していなければ "")。"""
        name = self.order_for(ref).name
        return "" if name == self.value else name

    def name_for(self, ref: str | None = None) -> str:
        """その行の「名前」。編集されていればそれ、なければ回路図の値。"""
        return self.custom_name(ref) or self.value

    def size_for(self, ref: str | None = None) -> str:
        """その行の「サイズ」。編集されていればそれ、なければフットプリントから読んだもの。"""
        return self.order_for(ref).size or self.size

    @property
    def display_name(self) -> str:
        """まとめた行の「名前」。行ごとに違う名前なら「A / B」とつなぐ。"""
        return _join_unique(self.name_for(r) for r in self.references) or self.name_for()

    @property
    def display_size(self) -> str:
        """まとめた行の「サイズ」。行ごとに違うサイズなら「A / B」とつなぐ。"""
        return _join_unique(self.size_for(r) for r in self.references) or self.size_for()

    @property
    def key(self) -> str:
        """部品DBで使うキー。値とフットプリントの組み合わせ。

        手で追加した部品にはフットプリントがないので、代わりにサイズを使う。
        """
        if self.manual:
            return f"{self.value}|手動:{self.size}"
        return f"{self.value}|{self.footprint}"

    @property
    def quantity(self) -> int:
        """部品数。リファレンスの数とは違うことがある(手で追加した部品)。"""
        return self.count_of(self.references)

    def count_of(self, refs) -> int:
        """この中のいくつかの部品(refs)の部品数。"""
        return sum(self.counts.get(r, 1) for r in refs)

    @property
    def references_text(self) -> str:
        return ", ".join(self.references)

    @property
    def order_quantity(self) -> int:
        """買う数 = 必要数。未入力なら 0 として扱う(ユーザーの要望)。"""
        return self.order.need if self.order.need is not None else 0

    @property
    def subtotal(self) -> Optional[float]:
        """小計 = 単価 × 必要数(必要数が未入力なら 0 個として 0 円)。ユーザーの要望。"""
        if self.order.unit_price is None:
            return None
        return self.order.unit_price * self.order_quantity

    @property
    def search_keyword(self) -> str:
        return self.keyword_for_row()

    def keyword_for_row(self, ref: str | None = None) -> str:
        """通販サイトで検索するときの語。編集した名前 → 型番 → 値+サイズ の順。"""
        name = self.custom_name(ref)
        if name:
            return name
        if self.mpn:
            return self.mpn
        size = self.size_for(ref)
        if self.is_generic and size and size != SIZE_THT:  # 「スルーホール」では検索しない
            return f"{self.value} {size}"
        return self.value

    def search_keyword_for(self, supplier_id: str, ref: str | None = None) -> str:
        """発注先ごとの検索語。いまはどの発注先も同じ(例「10k 1608」)。

        以前は、秋月電子では抵抗・コンデンサーを値だけ(例「10k」)で検索していたが、
        ユーザーの要望でやめて、サイズも含めるようにした(2026-12-02)。
        発注先によって検索語を変えたくなったときのために、関数は残している。
        """
        return self.keyword_for_row(ref)

    @property
    def is_resistor_or_capacitor(self) -> bool:
        if self.category:
            return self.category in (CAT_RESISTOR, CAT_CAPACITOR)
        return bool(self.references) and bool(
            _RC_REF_RE.match(self.references[0].strip().rsplit(":", 1)[-1]))  # 「基板名:」は除く

    @property
    def is_generic(self) -> bool:
        """「100k」「0.1μF」のような値だけの汎用部品か(型番ではないか)。"""
        return bool(_GENERIC_VALUE_RE.match(self.value.strip()))

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "references": self.references,
            "quantity": self.quantity,
            "need": self.order.need,  # 必要数(手で入力した数。未入力なら null)
            "stock": self.order.stock,  # 在庫の数(手で入力した数。未入力なら null)
            "out_of_stock": self.order.out_of_stock,  # 在庫なしとして登録したか
            "name": self.display_name,
            "value": self.value,
            "footprint": self.footprint,
            "size": self.display_size,
            "mpn": self.mpn,
            "manufacturer": self.manufacturer,
            "description": self.description,
            "order": self.order.to_dict(),
            "subtotal": self.subtotal,
        }
