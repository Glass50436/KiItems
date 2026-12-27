"""複数の部品リスト(.kiitems)を1つに統合する(1.1.0。ユーザーの要望)。

  docs = [load_for_merge(p) for p in paths]
  groups = find_same_boards(docs)          … 2つ以上のリストに入っている同じ基板
  doc = merge_documents(docs, skip={...})  … 新しい部品リスト(未保存)。もとの docs は変えない

- 回路図PDF(基板)は、選んだ部品リストの順に全部入れる。名前が重なれば「main2」のようにする。
- 同じ基板は、画面で「どのリストの内容を使うか」「別の基板として両方入れるか」を選び、
  使わないほうを skip に入れる(ユーザーの選択)。
- 手で追加した部品は「追加1」から番号を付け直す(リストどうしで番号が重なるため)。
- 発注情報・非表示は、新しいリファレンスに付け替えて引き継ぐ。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, replace
from pathlib import Path

from .pdf_paths import is_located
from .appdirs import is_cloud_path
from .manual_parts import REF_PREFIX
from .project import BomDocument, PdfSource
from .sync import SyncSession

MERGED_TITLE = "統合した部品リスト"  # 保存するまでの題名


@dataclass(frozen=True)
class BoardRef:
    """何番目の部品リストの、何番目の基板か。"""
    doc: int
    source: int


def load_for_merge(path: str | Path) -> BomDocument:
    """部品リストを読む(書き込みはしない)。Google ドライブの中のものは、共有モードの
    全員の編集の記録も重ねて、今の状態にする。"""
    doc = BomDocument.load(path)
    if is_cloud_path(path):
        SyncSession(path, "", "").overlay(doc)
    return doc


def board_name(doc: BomDocument, index: int) -> str:
    """統合するときの基板名。名前もPDFも分からない基板は、部品リストの名前にする。"""
    s = doc.sources[index]
    if s.name == "基板" and not s.pdf and doc.path:
        return Path(doc.path).stem
    return s.name


def board_updated(doc: BomDocument, index: int) -> str:
    """その基板の発注情報を最後に変えた日時(なければ "")。"""
    refs = set(doc.source_refs(index))
    return max((o.updated or "" for r, o in _orders(doc).items() if r in refs), default="")


def _orders(doc: BomDocument) -> dict:
    """すべての行の発注情報(以前の版の、同じ部品で共通の発注情報も行ごとに直す)。"""
    return {ref: doc.row_order(ref, line.key, None)
            for line in doc.all_lines() for ref in line.references}


def _path_key(pdf: str) -> str:
    """回路図PDFの場所を比べる形。ドライブの文字はパソコンごとに違う(G: と H: など)ので除く。"""
    return re.sub(r"^[a-z]:", "", pdf.strip().replace("/", "\\").lower())


def _is_same_board(a: PdfSource, b: PdfSource) -> bool:
    """同じ基板か: 回路図PDFの場所が同じ、または部品が全部同じ。"""
    if is_located(a.pdf) and is_located(b.pdf) and _path_key(a.pdf) == _path_key(b.pdf):
        return True

    def parts(s):
        return sorted((p.reference, p.value, p.footprint) for p in s.parts)
    return bool(a.parts) and parts(a) == parts(b)


def find_same_boards(docs: list[BomDocument]) -> list[list[BoardRef]]:
    """2つ以上の部品リストに入っている同じ基板の組。同じリストの中の基板どうしは組にしない
    (わざと2枚入れたものなので)。"""
    groups: list[list[BoardRef]] = []
    for d, doc in enumerate(docs):
        for i, s in enumerate(doc.sources):
            for g in groups:
                if (all(b.doc != d for b in g)
                        and any(_is_same_board(docs[b.doc].sources[b.source], s) for b in g)):
                    g.append(BoardRef(d, i))
                    break
            else:
                groups.append([BoardRef(d, i)])
    return [g for g in groups if len(g) > 1]


def merge_documents(docs: list[BomDocument], skip: set[BoardRef] | None = None,
                    skip_manual: set[int] | None = None) -> BomDocument:
    """部品リストを合わせた、新しい部品リスト(未保存)を作る。

    skip: 入れない基板。skip_manual: 手で追加した部品を入れない部品リストの番号。
    """
    skip, skip_manual = skip or set(), skip_manual or set()
    out = BomDocument()
    out.title = MERGED_TITLE
    # 先に基板を全部入れる(2枚以上かどうかで、リファレンスの形が変わるため)
    boards: list[tuple[BoardRef, PdfSource]] = []
    for d, doc in enumerate(docs):
        for i, s in enumerate(doc.sources):
            if BoardRef(d, i) in skip:
                continue
            new = PdfSource(out.unique_board_name(board_name(doc, i)), s.pdf,
                            copy.deepcopy(s.parts), s.sch)
            out.sources.append(new)
            boards.append((BoardRef(d, i), new))
    number = 0
    for d, doc in enumerate(docs):
        refs: dict[str, str] = {}  # もとのリファレンス → 統合後のリファレンス
        for b, new in boards:
            if b.doc == d:
                old = doc.sources[b.source]
                refs.update({doc.qualify(old, p.reference): out.qualify(new, p.reference)
                             for p in old.parts})
        if d not in skip_manual:
            for m in doc.manual:
                number += 1
                refs[m.ref] = f"{REF_PREFIX}{number}"
                out.manual.append(replace(m, ref=refs[m.ref]))
        for ref, order in _orders(doc).items():
            if ref in refs:
                out.set_row_order(refs[ref], order)
        out.hide(refs[r] for r in doc.hidden if r in refs)
    return out
