"""部品リストのファイル(.kiitems)。

回路図PDFから読んだ部品・手で追加した部品・非表示にした部品・発注情報を1つのファイルにまとめる。
このファイルがあれば、PDFがなくても同じ部品リストを開ける。中身は人が読めるJSON。

{
  "schema": "kicad-bom-project/9",                    # 部品数を変えた追加部品がなければ /8
  "saved": "2026-11-30T18:30:00",
  "readme": ["これは KiItems ..."],                   # AI 向けの読み方(core/overview.py。読み込まない)
  "overview": {"部品": [{"名前": "1k", ...}]},        # 部品と発注情報をまとめた一覧(同じく読み込まない)
  "sources": [                                        # 回路図PDF(基板)ごとに、読んだ部品
    {"name": "main基板", "pdf": "./main基板回路図PDF.pdf",   # 部品リストから見た位置か、ファイル名だけ(core/pdf_paths.py)
     "sch": "./main.kicad_sch",                       # 元の KiCad の回路図(1.9.0)。見た位置で書けるときだけ
     "parts": [{"reference": "R1", "value": "1k", "footprint": "Resistor_SMD:R_0805_2012Metric",
                "page": 1, "fields": {...},           # "id": KiCad の部品の ID(1.9.0。回路図から読んだときだけ)
                "id": "1f0c…"}]}                      # 取り付け穴も含む。リファレンスは基板名なし
  ],
  "source_pdf": "./main基板回路図PDF.pdf",            # 1枚目の回路図PDF(参考)
  "manual": [{"ref": "追加1", "name": "ピンヘッダ", "size": "2.54mm", "category": "コネクタ",
              "count": 3}],                           # 部品数。1個なら書かない
  "hidden": ["J1"],
  "rows": {                                           # 行(リファレンス)ごとの発注情報
    "R1": {"name": "", "size": "", "supplier": "akizuki", "part_no": "R-25102",
           "unit_price": 1.0, "url": "", "product_name": "", "note": "", "need": 8, "out_of_stock": false,
           "stock": 10, "updated": "..."}
  }
}

発注情報(名前・サイズ・発注先・品番・単価・URL・商品名・メモ)は、行ごとに "rows" に入れる。
名前・サイズの "" は「回路図の値・サイズのまま」。

"rows" にない行(新しく増えた部品など)は、同じ部品(値とフットプリントが同じ)の
発注情報を最初の値として使う。その発注情報は、部品DB(parts_db.json)と、以前の版のファイルの
"orders"(同じ部品で共通)のうち、更新日時("updated")が新しいほう。

/1 → /2: "rows" を追加(名前・サイズだけ)。
/2 → /3: "rows" に発注先・品番・単価・URL・メモも入れる。"orders" は書かない(読むだけ)。
/3 → /4: "rows" に必要数("need"。手で入力する数、null は未入力)を入れる。
/4 → /5: "rows" に在庫なし("out_of_stock"。true なら一覧で赤字)を入れる。
/5 → /6: 回路図PDFを複数持てるようにする("sources")。/5 までの "parts" と "source_pdf" は、
         1枚だけの "sources" として読む。
/6 → /7: "rows" に在庫の数("stock"。手で入力する数、null は未入力)を入れる。
/7 → /8: "rows" に商品名("product_name")を入れる(1.4.0)。1.3.0 までの版は、読むと商品名を落として保存して
         しまうので、番号を上げて開けないようにした(更新の案内が出る)。
/8 → /9: "manual" に部品数("count")を入れる(1.8.0)。1.7.0 までの版は、読むと部品数を落としてしまうので、
         1個でないものがあるときだけ /9 にする。なければ /8 のままで、1.4.0〜1.7.0 でも開ける。
"readme" と "overview"(1.2.0)は、ほかの項目から作った写しで、読み込まない。これを足したときは番号を上げていない。

回路図PDFが2枚以上あるときは、すべての部品のリファレンスを「基板名:R1」の形にする
(別々の基板に同じ R1 があっても区別できるように。1枚だけのときは R1 のまま。ユーザーの要望)。
"rows" と "hidden" のキーもこの形。PDFを足して2枚になったとき・外して1枚になったとき・
基板名を変えたときは、キーを付け替える。手で追加した部品(追加1 など)には基板名を付けない。
"rows" の各項目は、ないものは同じ部品の発注情報を使うので、/1・/2 のファイルもそのまま開ける。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field, fields as dc_fields, replace
from datetime import datetime
from pathlib import Path

import copy

from . import pdf_paths
from .grouping import group_parts, size_from_footprint, BOARD_SEP
from .manual_parts import ManualPart, REF_PREFIX, manual_lines
from .models import BomLine, OrderInfo, Part
from .overview import README, build_overview
from .partsdb import PartsDB
from .pdf_extract import extract_parts_from_pdf, is_bom_target

SCHEMA = "kicad-bom-project/9"
SCHEMA_NO_COUNT = "kicad-bom-project/8"  # 追加した部品の部品数が、どれも1個のとき
READABLE_SCHEMAS = ("kicad-bom-project/1", "kicad-bom-project/2", "kicad-bom-project/3",
                    "kicad-bom-project/4", "kicad-bom-project/5", "kicad-bom-project/6",
                    "kicad-bom-project/7", SCHEMA_NO_COUNT, SCHEMA)
EXTENSION = ".kiitems"  # 1.1.0 で .kbom から変えた(ユーザーの要望。.kbom は開けない)
NEW_LIST_NAME = "新しい部品リスト"  # PDFから作っていない部品リストの名前(題名・保存の既定の名前)
ROW_FIELDS = tuple(f.name for f in dc_fields(OrderInfo))  # 行ごとに持つ項目


class NotProjectFileError(ValueError):
    """部品リストのファイルではない、または壊れている。"""


@dataclass
class PdfDiff:
    """回路図のPDFを更新したときの違い(リファレンスの一覧)。"""
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    # diff_parts が入れる: 同じ値の部品どうしの番号の入れ替わり(前, 今)。ID で分かったもので、発注情報に影響するものだけ
    renumbered: list[tuple[str, str]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # 値かフットプリントが変わった
    # 下の3つは replace_source が入れる(発注情報か非表示の印があった部品だけ)
    moved: list[tuple[str, str]] = field(default_factory=list)  # 番号が変わった: (前, 今)。発注情報を引き継いだ
    cleared: list[str] = field(default_factory=list)  # 同じ番号で別の部品になった: 発注情報を消した
    check: list[str] = field(default_factory=list)  # 発注情報が合っているか、確かめてほしい部品

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.changed or self.moved or self.cleared
                    or self.renumbered)


def _newer(a: OrderInfo | None, b: OrderInfo | None) -> OrderInfo | None:
    """更新日時が新しいほう(同じなら a)。どちらかしかなければ、あるほう。"""
    if a is None or b is None:
        return a or b
    return b if (b.updated or "") > (a.updated or "") else a


def _same_uid(old: dict[str, Part], new: dict[str, Part]) -> dict[str, str]:
    """KiCad の ID が同じ部品の組(前の番号 → 今の番号)。どちらかに ID がなければ入らない。"""
    def by_uid(parts: dict[str, Part]) -> dict[str, str]:
        n = Counter(p.uid for p in parts.values())
        return {p.uid: r for r, p in parts.items() if p.uid and n[p.uid] == 1}
    now = by_uid(new)
    return {r: now[u] for u, r in by_uid(old).items() if u in now}


def default_board_name(pdf_path: str | Path) -> str:
    """回路図PDFの名前から、基板名の最初の値を作る。
    末尾の「回路図」「PDF」などは除く(例: main基板回路図PDF.pdf → main基板)。"""
    stem = Path(pdf_path).stem
    name = re.sub(r"(回路図|[Ss]chematics?|PDF|pdf|[_ ]|-)+$", "", stem).strip()
    return (name or stem or "基板").replace(BOARD_SEP, "_")


@dataclass
class PdfSource:
    """部品リストに入れた回路図PDF(基板)1枚分。parts のリファレンスは基板名なし(PDFのまま)。"""
    name: str
    pdf: str = ""
    parts: list[Part] = field(default_factory=list)
    sch: str = ""  # 元の KiCad の回路図(1.9.0)。ファイルには、部品リストから見た位置で書けるときだけ入れる


class BomDocument:
    def __init__(self, parts: list[Part] | None = None, manual: list[ManualPart] | None = None,
                 hidden: list[str] | None = None, orders: dict[str, OrderInfo] | None = None,
                 rows: dict[str, dict] | None = None, source_pdf: str = "", path: str = "",
                 sources: list[PdfSource] | None = None):
        if sources is None:  # 回路図PDF1枚(以前の版の形)から作る
            sources = ([PdfSource(default_board_name(source_pdf) if source_pdf else "基板",
                                  source_pdf, list(parts or []))]
                       if (parts or source_pdf) else [])
        self.sources: list[PdfSource] = sources
        self.manual: list[ManualPart] = list(manual or [])
        self.hidden: list[str] = list(hidden or [])
        # 以前の版のファイルの、同じ部品で共通の発注情報(キー → 発注情報)。読むだけ
        self.orders: dict[str, OrderInfo] = dict(orders or {})
        # 行(リファレンス)ごとの発注情報。項目がないものは、同じ部品の発注情報を使う
        self.rows: dict[str, dict] = dict(rows or {})
        self.path = path  # 保存先。まだ保存していなければ空
        self.title = ""  # 保存するまでの題名(統合した部品リストなど。空ならPDFの名前)

    # ---- 回路図PDF(基板) ----
    @property
    def multi(self) -> bool:
        """回路図PDFが2枚以上か(そのときはリファレンスに「基板名:」を付ける)。"""
        return len(self.sources) > 1

    def qualify(self, source: PdfSource, ref: str) -> str:
        """その基板の部品の、一覧でのリファレンス(2枚以上なら「基板名:R1」)。"""
        return f"{source.name}{BOARD_SEP}{ref}" if self.multi else ref

    @property
    def parts(self) -> list[Part]:
        """回路図PDFから読んだ部品全部(リファレンスは一覧での形)。"""
        return [Part(self.qualify(s, p.reference), p.value, p.footprint, p.fields, p.page)
                for s in self.sources for p in s.parts]

    @property
    def source_pdf(self) -> str:
        """1枚目の回路図PDF(なければ "")。"""
        return self.sources[0].pdf if self.sources else ""

    @property
    def source_pdfs(self) -> list[str]:
        return [s.pdf for s in self.sources if s.pdf]

    def source_refs(self, index: int) -> list[str]:
        """その基板の部品の、一覧でのリファレンス。"""
        s = self.sources[index]
        return [self.qualify(s, p.reference) for p in s.parts]

    def _rename_keys(self, mapping: dict[str, str]) -> None:
        """"rows" と "hidden" のリファレンスを付け替える。"""
        if not mapping:
            return
        self.rows = {mapping.get(r, r): v for r, v in self.rows.items()}
        self.hidden = [mapping.get(r, r) for r in self.hidden]

    def unique_board_name(self, name: str, skip: int | None = None) -> str:
        name = (name.strip() or "基板").replace(BOARD_SEP, "_")
        used = {s.name for i, s in enumerate(self.sources) if i != skip}
        out, n = name, 2
        while out in used:
            out, n = f"{name}{n}", n + 1
        return out

    def add_source(self, pdf_path: str | Path, parts: list[Part], name: str = "") -> PdfSource:
        """回路図PDFを足す。2枚目になるときは、1枚目の部品のキーにも基板名を付ける。"""
        first = list(self.source_refs(0)) if len(self.sources) == 1 else []
        src = PdfSource(self.unique_board_name(name or default_board_name(pdf_path)),
                        str(pdf_path), list(parts))
        self.sources.append(src)
        if first:  # 1枚 → 2枚: R1 → 「基板名:R1」
            self._rename_keys({r: self.qualify(self.sources[0], r) for r in first})
        return src

    def remove_source(self, index: int) -> None:
        """回路図PDFを外す。その基板の部品の発注情報・非表示も消す(戻すのは呼ぶ側の記録で)。
        残りが1枚になるときは、キーから基板名を外す。"""
        gone = set(self.source_refs(index))
        self.rows = {r: v for r, v in self.rows.items() if r not in gone}
        self.hidden = [r for r in self.hidden if r not in gone]
        self.sources.pop(index)
        if len(self.sources) == 1:  # 2枚 → 1枚: 「基板名:R1」 → R1
            s = self.sources[0]
            self._rename_keys({f"{s.name}{BOARD_SEP}{p.reference}": p.reference for p in s.parts})

    def rename_source(self, index: int, name: str) -> str:
        """基板名を変える(キーも付け替える)。実際に付けた名前を返す。"""
        s = self.sources[index]
        new = self.unique_board_name(name, skip=index)
        if self.multi and new != s.name:
            self._rename_keys({f"{s.name}{BOARD_SEP}{p.reference}": f"{new}{BOARD_SEP}{p.reference}"
                               for p in s.parts})
        s.name = new
        return new

    def replace_source(self, index: int, parts: list[Part], pdf_path: str | Path) -> PdfDiff:
        """回路図のPDFを更新: その基板の部品を入れ替え、発注情報と非表示の印を新しい部品に付け直す。

        KiCad の回路図から読んだときは、部品の ID が同じものを、番号が変わっても同じ部品とみなす(1.9.0、ユーザーの要望。
        値やサイズが変わったときに消す決まりは、下と同じ)。ID がない(PDFから読んだ)ときと、ID が合わない部品は、
        値とフットプリントで見分ける:
          - 番号も種類も同じ: そのまま
          - 番号だけ変わった(R3 → R5、R3 と R5 の入れ替わり): 同じ種類の部品に引き継ぐ。候補が2つ以上あって
            発注情報が違うときは、番号の順に割り当てて check に入れる
          - 同じ番号で値が変わった: 消す(ユーザーの要望。前の部品の URL などで発注しないように)
          - 同じ番号でサイズ(フットプリントから読んだもの。1608 → 2012 など)が変わった: 消す(ユーザーの要望)。
            ただし、値は同じなので、書き換えた名前だけは残す(1.7.0、ユーザーの要望)
          - 同じ番号・値・サイズで、フットプリントだけが変わった: 残して check に入れる
            (QFN のようにピン数まで読めないものや、サイズを読めないものどうしも、ここに入る)
          - なくなった部品: 消す(あとで同じ番号の別の部品ができたときに付かないように)
        """
        s = self.sources[index]
        diff = self.diff_parts(parts, index)
        old = {self.qualify(s, p.reference): p for p in s.parts}
        new = {self.qualify(s, p.reference): p for p in parts}

        def kind(p: Part) -> tuple[str, str]:
            return p.value, p.footprint

        def info(ref: str) -> tuple[dict, bool]:
            p = old[ref]
            return self.row_order(ref, f"{p.value}|{p.footprint}", None).to_dict(), ref in hidden

        def content(ref: str) -> tuple[dict, bool]:
            row, hid = info(ref)
            return {**row, "updated": ""}, hid

        def has_info(ref: str) -> bool:
            row, hid = info(ref)
            return hid or not OrderInfo.from_dict(row).is_empty

        hidden = set(self.hidden)
        same = _same_uid(old, new)  # 前の番号 → 今の番号
        known_new = set(same.values())
        stay = {r for r in old if r in new and kind(old[r]) == kind(new[r])
                and (same.get(r) == r or (r not in same and r not in known_new))}
        olds: dict[tuple[str, str], list[str]] = {}
        news: dict[tuple[str, str], list[str]] = {}
        for refs, src, out in ((old.keys() - same.keys(), old, olds), (new.keys() - known_new, new, news)):
            for r in sorted((r for r in refs if r not in stay), key=_natural):
                out.setdefault(kind(src[r]), []).append(r)
        pairs: dict[str, str] = {}  # 今の番号 → 前の番号
        for k, targets in news.items():
            sources = olds.get(k, [])
            unsure = any(content(r) != content(sources[0]) for r in sources[1:])
            # 部品が減ったときは、発注情報のあるものから割り当てる(番号の順は保つ)
            if len(sources) > len(targets):
                sources = sorted(sorted(sources, key=lambda r: not has_info(r))[:len(targets)], key=_natural)
            for a, b in zip(sources, targets):
                if has_info(a):
                    pairs[b] = a
                    diff.moved.append((a, b))
                    if unsure:
                        diff.check.append(b)
        used = set(pairs.values())
        names: dict[str, dict] = {}  # 名前だけを残す部品
        gone_parts: list[str] = []
        for a, b in same.items():  # ID で同じ部品と分かり、番号が変わったもの
            if a == b or not has_info(a):
                continue
            p, q = old[a], new[b]
            if p.value == q.value and size_from_footprint(p.footprint) == size_from_footprint(q.footprint):
                pairs[b] = a
                if b not in old or kind(old[b]) != kind(q) or content(a) != content(b):  # 影響のない入れ替わりは出さない
                    diff.moved.append((a, b))
                if p.footprint != q.footprint:
                    diff.check.append(b)
                continue
            row, hid = info(a)
            if p.value == q.value and row["name"]:
                names[b] = OrderInfo(name=row["name"], updated=row["updated"]).to_dict()
                if not hid and OrderInfo.from_dict({**row, "name": ""}).is_empty:
                    continue
            diff.cleared.append(b)
        for r in sorted((r for r in old if r in new and r not in stay), key=_natural):
            if r in used or not has_info(r) or same.get(r, r) != r:
                continue
            same_size = size_from_footprint(old[r].footprint) == size_from_footprint(new[r].footprint)
            if r in known_new and r not in same and old[r].uid and new[r].uid:
                gone_parts.append(r)  # 前の R1 はなくなり、別の部品が R1 になった(値が変わったのではない)
                continue
            other = r in pairs or (r in known_new and r not in same)  # この番号は、別の部品のものになった
            if not other and old[r].value == new[r].value and same_size:
                pairs[r] = r
                diff.check.append(r)
            else:
                row, hid = info(r)
                if not other and old[r].value == new[r].value and row["name"]:
                    names[r] = OrderInfo(name=row["name"], updated=row["updated"]).to_dict()
                    if not hid and OrderInfo.from_dict({**row, "name": ""}).is_empty:
                        continue  # 書き換えていたのは名前だけ: 消したものはない
                if r not in diff.cleared:
                    diff.cleared.append(r)

        carried = {b: info(a) for b, a in pairs.items()}  # 入れ替わりがあるので、書き換える前に全部読む
        gone = (set(old) | set(new)) - stay
        self.rows = {r: v for r, v in self.rows.items() if r not in gone}
        self.hidden = [r for r in self.hidden if r not in gone]
        for ref, (row, hid) in carried.items():
            self.rows[ref] = row
            if hid:
                self.hide([ref])
        self.rows.update(names)
        s.parts, s.pdf = list(parts), str(pdf_path)

        diff.renumbered = []  # 下の moved に入っている
        # 引き継いだ部品は「増えた・消えた・変わった」には出さない
        froms, tos = {a for a, _ in diff.moved}, {b for _, b in diff.moved}
        diff.added = [r for r in diff.added if r not in tos]
        diff.removed = sorted([r for r in diff.removed if r not in froms] + gone_parts, key=_natural)
        diff.changed = [r for r in diff.changed if r not in tos and r not in diff.cleared]
        diff.moved.sort(key=lambda m: _natural(m[0]))
        diff.check.sort(key=_natural)
        return diff

    def learn_uids(self, index: int, parts: list[Part]) -> bool:
        """番号が同じ部品に、回路図から読んだ ID を覚える。変わったら True。parts に ID がなければ何もしない。"""
        uids = {p.reference: p.uid for p in parts if p.uid}
        changed = False
        for p in self.sources[index].parts if uids else []:
            uid = uids.get(p.reference, "")
            changed |= p.uid != uid
            p.uid = uid
        return changed

    def snapshot(self) -> tuple:
        """「戻る」のための、回路図PDF・発注情報・非表示の写し。"""
        return copy.deepcopy((self.sources, self.rows, self.hidden))

    def restore(self, snap: tuple) -> None:
        self.sources, self.rows, self.hidden = copy.deepcopy(snap)

    # ---- 作る・開く・保存する ----
    @classmethod
    def from_pdf(cls, pdf_path: str | Path, legacy=None) -> "BomDocument":
        """回路図PDFから新しく作る(まだ保存していない状態)。

        legacy: 以前の版で manual_parts.json に保存した、このPDFの追加部品・非表示を引き継ぐ
                ManualPartsStore(なければ None)。
        """
        pdf_path = Path(pdf_path)
        doc = cls(parts=extract_parts_from_pdf(pdf_path, exclude_mounting_holes=False),
                  source_pdf=str(pdf_path))  # 回路図PDF1枚の部品リスト
        if legacy is not None:
            doc.manual = legacy.parts_for(pdf_path.name)
            doc.hidden = legacy.hidden_for(pdf_path.name)
        return doc

    @classmethod
    def load(cls, path: str | Path) -> "BomDocument":
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as ex:
            raise NotProjectFileError(f"部品リストのファイルとして読めませんでした。\n{ex}") from ex
        doc = cls.from_dict(data, str(path))
        pdf_paths.remember(path, doc.sources, keep=True)  # 以前の版のファイルなら、完全な場所を引き継ぐ
        return doc

    @classmethod
    def from_dict(cls, data: dict, path: str = "") -> "BomDocument":
        """ファイルの中身から作る(テンプレートの中身も同じ形)。path: ファイルの場所(PDFを探すのに使う)。"""
        schema = str(data.get("schema", "")) if isinstance(data, dict) else ""
        if not schema.startswith("kicad-bom-project/"):
            raise NotProjectFileError("このファイルは KiItems の部品リストではありません。")
        if schema not in READABLE_SCHEMAS:
            raise NotProjectFileError(
                f"新しい版のアプリで保存されたファイルです({schema})。アプリを更新してください。")
        def read_parts(items) -> list[Part]:
            return [Part(reference=d.get("reference", ""), value=d.get("value", ""),
                         footprint=d.get("footprint", ""), fields=dict(d.get("fields", {})),
                         page=int(d.get("page", 1) or 1), uid=str(d.get("id") or ""))
                    for d in items or [] if d.get("reference")]

        sources = None
        if isinstance(data.get("sources"), list):  # /6 から: 回路図PDF(基板)ごと
            sources = [PdfSource(name := str(s.get("name") or "基板"),
                                 pdf_paths.from_ref(str(s.get("pdf") or ""), name, path),
                                 read_parts(s.get("parts")), pdf_paths.from_share_ref(s.get("sch"), path))
                       for s in data["sources"] if isinstance(s, dict)]
        parts = read_parts(data.get("parts"))
        manual = [ManualPart.from_dict(d)
                  for d in data.get("manual", []) if d.get("ref") and d.get("name")]
        orders = {k: OrderInfo.from_dict(v) for k, v in data.get("orders", {}).items()}
        rows = {str(ref): {f: v[f] for f in ROW_FIELDS if f in v}
                for ref, v in data.get("rows", {}).items() if isinstance(v, dict)}
        return cls(parts=parts, manual=manual, hidden=[str(r) for r in data.get("hidden", [])],
                   orders=orders, rows={r: v for r, v in rows.items() if v},
                   source_pdf=data.get("source_pdf", ""), path=path, sources=sources)

    def save(self, path: str | Path, db: PartsDB | None, exclude_mounting_holes: bool = True) -> None:
        """ファイルに保存する。中身は to_dict。"""
        data = self.to_dict(db, exclude_mounting_holes, path)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 書き込み途中で落ちてもファイルが壊れないよう、一時ファイル経由で置き換える
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self.path = str(path)
        pdf_paths.remember(path, self.sources)
        # 書いた内容がこのファイルの行ごとの発注情報になる
        self.rows = {r: dict(v) for r, v in data["rows"].items()}

    def to_dict(self, db: PartsDB | None, exclude_mounting_holes: bool = True, path: str | Path = "") -> dict:
        """ファイルに書く中身。すべての行の発注情報を "rows" に入れる。
        exclude_mounting_holes は、AI 向けの一覧("overview")だけに使う(もとのデータには全部入れる)。

        空の行も書く。書いておかないと、次に開いたとき、同じ種類のパーツの発注情報
        (部品DB)が勝手に入ってしまうため。
        path: 書くファイルの場所。回路図PDFは、ここから見た位置かファイル名だけにする(完全な場所は入れない)。
        """
        rows_out: dict[str, dict] = {}
        for line in self.all_lines():
            for ref in line.references:
                rows_out[ref] = self.row_order(ref, line.key, db).to_dict()
        return {
            "schema": SCHEMA if any(m.count != 1 for m in self.manual) else SCHEMA_NO_COUNT,
            "saved": datetime.now().isoformat(timespec="seconds"),
            "readme": README,
            "overview": build_overview(self.build_lines(exclude_mounting_holes, db)[0],
                                       [s.name for s in self.sources]),
            "sources": [{"name": s.name, "pdf": pdf_paths.to_ref(s.pdf, path),
                         **({"sch": ref} if (ref := pdf_paths.share_ref(s.sch, path)) else {}),
                         "parts": [{"reference": p.reference, "value": p.value,
                                    "footprint": p.footprint, "page": p.page,
                                    "fields": pdf_paths.safe_fields(p.fields),
                                    **({"id": p.uid} if p.uid else {})}
                                   for p in s.parts]} for s in self.sources],
            "source_pdf": pdf_paths.to_ref(self.source_pdf, path),
            "manual": [m.to_dict() for m in self.manual],
            "hidden": list(self.hidden),
            "rows": {r: rows_out[r] for r in sorted(rows_out, key=_natural)},
        }

    # ---- 名前 ----
    @property
    def display_name(self) -> str:
        if self.path:
            return Path(self.path).name
        if self.title:
            return self.title
        return Path(self.source_pdf).name if self.source_pdf else NEW_LIST_NAME

    @property
    def stem(self) -> str:
        """書き出しのときの既定のファイル名(拡張子なし)。"""
        if self.path:
            return Path(self.path).stem
        if self.title:
            return self.title
        return Path(self.source_pdf).stem if self.source_pdf else NEW_LIST_NAME

    @property
    def default_save_name(self) -> str:
        """初めて保存するときの既定のファイル名: いつも「新しい部品リスト.kiitems」(ユーザーの要望)。

        以前は「元のPDFの名前 + 部品リスト」、PDFなしなら「部品リスト」だった。
        """
        return f"{NEW_LIST_NAME}{EXTENSION}"

    # ---- 一覧の行を作る ----
    def target_parts(self, exclude_mounting_holes: bool) -> list[Part]:
        """発注対象の部品(取り付け穴の除外は設定に合わせる)。非表示の部品も含む。
        対象かどうかは基板名を付ける前のリファレンスで見る(「#」で始まる電源記号など)。"""
        return [Part(self.qualify(s, p.reference), p.value, p.footprint, p.fields, p.page)
                for s in self.sources for p in s.parts if is_bom_target(p, exclude_mounting_holes)]

    def all_lines(self) -> list[BomLine]:
        """非表示・取り付け穴も含めた、すべての行(発注情報はまだ入れていない)。"""
        return group_parts(self.target_parts(False)) + manual_lines(self.manual)

    def build_lines(self, exclude_mounting_holes: bool, db: PartsDB | None) -> tuple[list[BomLine], int]:
        """画面に出す行と、発注情報が入っている種類数。"""
        hidden = set(self.hidden)
        shown = [p for p in self.target_parts(exclude_mounting_holes) if p.reference not in hidden]
        lines = group_parts(shown) + manual_lines(self.manual)
        hit = 0
        for line in lines:
            self.apply_rows(line, db)
            if any(not line.order_for(r).is_empty for r in line.references):
                hit += 1
        return lines, hit

    def apply_rows(self, line: BomLine, db: PartsDB | None) -> None:
        """行ごとの発注情報を line に入れる。"""
        base = self.resolve_order(line.key, db)
        line.order = base.copy() if base is not None else OrderInfo()
        line.row_orders = {r: self.row_order(r, line.key, db, base) for r in line.references}

    def resolve_order(self, key: str, db: PartsDB | None) -> OrderInfo | None:
        """同じ部品で共通の発注情報: 部品DBと以前の版のファイルのうち、新しいほう(コピー)。"""
        info = _newer(db.get(key) if db is not None else None, self.orders.get(key))
        return info.copy() if info is not None else None

    def row_order(self, ref: str, key: str, db: PartsDB | None,
                  base: OrderInfo | None = None) -> OrderInfo:
        """その行の発注情報。"rows" にない項目は、同じ部品の発注情報を使う。"""
        if base is None:
            base = self.resolve_order(key, db)
        d = base.to_dict() if base is not None else OrderInfo().to_dict()
        d.update(self.rows.get(ref, {}))
        return OrderInfo.from_dict(d)

    def set_row_order(self, ref: str, order: OrderInfo | dict) -> None:
        """その行の発注情報を(すべての項目)設定する。"""
        d = order.to_dict() if isinstance(order, OrderInfo) else dict(order)
        self.rows[ref] = {f: d.get(f) for f in ROW_FIELDS}

    # ---- 回路図のPDFを更新 ----
    def _row_info(self, ref: str, p: Part) -> tuple[dict, bool]:
        """その部品の発注情報(日時を除く)と、非表示か。"""
        row = self.row_order(ref, f"{p.value}|{p.footprint}", None).to_dict()
        return {**row, "updated": ""}, ref in self.hidden

    def diff_parts(self, new_parts: list[Part], index: int = 0, target=None) -> PdfDiff:
        """その基板(index)の部品と、出し直した回路図PDFの部品の違い(一覧でのリファレンスで)。
        target: 比べる部品を選ぶ関数(Part → bool)。なければ、電源記号なども含めて全部。"""
        s = self.sources[index] if self.sources else PdfSource("基板")
        old = {self.qualify(s, p.reference): p for p in s.parts if target is None or target(p)}
        new = {self.qualify(s, p.reference): p for p in new_parts if target is None or target(p)}
        kind = {**{("old", r): (p.value, p.footprint) for r, p in old.items()},
                **{("new", r): (p.value, p.footprint) for r, p in new.items()}}
        renumbered = [(a, b) for a, b in _same_uid(old, new).items()
                      if a != b and b in old and kind["old", b] == kind["new", b]
                      and self._row_info(a, old[a]) != self._row_info(b, old[b])]
        return PdfDiff(
            renumbered=sorted(renumbered, key=lambda m: _natural(m[0])),
            added=sorted(set(new) - set(old), key=_natural),
            removed=sorted(set(old) - set(new), key=_natural),
            changed=sorted((r for r in set(old) & set(new)
                            if (old[r].value, old[r].footprint) != (new[r].value, new[r].footprint)),
                           key=_natural),
        )

    # ---- 手で追加した部品・非表示 ----
    def add_manual(self, name: str, size: str, category: str) -> ManualPart:
        nums = [int(m.group(1)) for p in self.manual
                if (m := re.fullmatch(re.escape(REF_PREFIX) + r"(\d+)", p.ref))]
        part = ManualPart(f"{REF_PREFIX}{max(nums, default=0) + 1}",
                          name.strip(), size.strip(), category)
        self.manual.append(part)
        return part

    def set_manual_count(self, ref: str, count: int) -> None:
        """手で追加した部品の部品数を変える。"""
        self.manual = [replace(p, count=count) if p.ref == ref else p for p in self.manual]

    def manual_count(self, ref: str) -> int | None:
        return next((p.count for p in self.manual if p.ref == ref), None)

    def remove_manual(self, ref: str) -> ManualPart | None:
        for i, p in enumerate(self.manual):
            if p.ref == ref:
                return self.manual.pop(i)
        return None

    def insert_manual(self, part: ManualPart) -> None:
        if not any(p.ref == part.ref for p in self.manual):
            self.manual.append(part)

    def hide(self, refs) -> None:
        self.hidden.extend(r for r in refs if r not in self.hidden)

    def unhide(self, refs) -> None:
        refs = set(refs)
        self.hidden = [r for r in self.hidden if r not in refs]


def _natural(ref: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]
