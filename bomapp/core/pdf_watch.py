"""部品リストに入れた回路図PDFが、書き換えられたり、なくなったりしていないかを調べる。

PDFは場所だけを覚えていて、部品は取り込んだときの写しなので、KiCad で出し直しても
部品リストは変わらない。気づかずに古いまま発注しないように、画面で知らせるために使う。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .models import Part
from .pdf_extract import extract_parts_from_pdf
from .pdf_paths import is_located


@dataclass
class PdfState:
    """回路図PDF1枚の、いまの状態。"""
    stamp: tuple[int, int] | None = None  # (更新日時, 大きさ)。None ならファイルがない
    parts: list[Part] | None = None       # いまのPDFの部品。None なら読めない(書き出しの途中など)
    folder: bool = True                   # 入っていたフォルダはあるか

    @property
    def missing(self) -> bool:
        return self.stamp is None


def check_pdf(path: str, prev: PdfState | None = None) -> PdfState:
    """いまの状態を調べる。前に調べたとき(prev)から変わっていなければ、PDFは読み直さない。"""
    p = Path(path)
    if not is_located(path):  # ほかの人のパソコンにあるPDF(ファイル名だけ分かる)
        return PdfState(folder=False)
    try:
        st = p.stat()
    except OSError:
        try:
            return PdfState(folder=p.parent.is_dir())
        except OSError:
            return PdfState(folder=False)
    stamp = (st.st_mtime_ns, st.st_size)
    if prev is not None and prev.stamp == stamp:
        return prev
    try:
        return PdfState(stamp, extract_parts_from_pdf(p, exclude_mounting_holes=False))
    except OSError:  # ほかのアプリが書いている途中など: 次にもう一度読む
        return prev if prev is not None and not prev.missing else PdfState((0, 0))
    except Exception:  # 書きかけ・KiCad のPDFではない: 次に書き換わるまで読まない
        return PdfState(stamp)
