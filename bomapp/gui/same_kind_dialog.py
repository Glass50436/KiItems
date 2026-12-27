"""「同じ種類のパーツの一覧を表示」(まとめて表示のとき)の別ウィンドウ。

同じ種類(値とフットプリントが同じ)のパーツを、リファレンスごとに1行で出す。
行をクリックすると、メインウィンドウを「一覧で表示」に切り替えて、その部品の行を選んで見せる。
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..core.grouping import natural_key
from ..core.models import BomLine, PARTNO_SUPPLIER
from ..core.suppliers import supplier_name
from .theme import set_style

COLUMNS = ["リファレンス", "名前", "サイズ", "発注先", "販売コード", "単価", "商品名", "メモ"]


class SameKindWindow(QDialog):
    """line: 同じ種類のパーツ(line.references)。selected: いま選んでいる行のパーツ(太字にする)。
    show_ref: リファレンスを渡すと、一覧で表示のその部品の行を見せる関数。
    """

    def __init__(self, line: BomLine, selected: list[str], show_ref: Callable[[str], None],
                 parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)  # 閉じたら消す(次に開くときは作り直す)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setModal(False)  # 開いたまま、メインウィンドウで作業できる
        self.show_ref = show_ref
        refs = sorted(line.references, key=natural_key)
        self.setWindowTitle(f"同じ種類のパーツ: {line.value}({len(refs)}個)")
        self.resize(860, 380)

        lay = QVBoxLayout(self)
        info = QLabel(f"回路図の値: {line.value}\nフットプリント: {line.footprint or '(なし)'}\n"
                      "リファレンスをクリックすると、「一覧で表示」のその部品の場所を表示します。")
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(info)

        self.list = QTreeWidget()
        self.list.setHeaderLabels(COLUMNS)
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.header().setSectionResizeMode(len(COLUMNS) - 1, QHeaderView.Stretch)
        for c, w in enumerate([100, 170, 70, 90, 90, 60, 160]):
            self.list.setColumnWidth(c, w)
        bold = QFont(self.list.font())
        bold.setBold(True)
        for ref in refs:
            o = line.order_for(ref)
            item = QTreeWidgetItem([
                ref, line.name_for(ref), line.size_for(ref), supplier_name(o.supplier),
                o.part_no if o.supplier == PARTNO_SUPPLIER else "-",
                "" if o.unit_price is None else f"{o.unit_price:g}", o.product_name, o.note])
            item.setData(0, Qt.UserRole, ref)
            item.setTextAlignment(5, Qt.AlignRight | Qt.AlignVCenter)
            item.setToolTip(0, "クリックで「一覧で表示」のこの部品の場所を表示")
            if ref in selected:  # いま選んでいる(まとめた)行のパーツ
                for c in range(len(COLUMNS)):
                    item.setFont(c, bold)
            self.list.addTopLevelItem(item)
        self.list.itemClicked.connect(self._on_clicked)
        lay.addWidget(self.list, 1)

        note = QLabel("太字: メインウィンドウでいま選んでいる行のパーツ")
        set_style(note, "color: @sub;")
        btns = QHBoxLayout()
        btns.addWidget(note)
        btns.addStretch(1)
        close = QPushButton("閉じる")
        close.clicked.connect(self.close)
        btns.addWidget(close)
        lay.addLayout(btns)

    def _on_clicked(self, item: QTreeWidgetItem, _col: int):
        ref = item.data(0, Qt.UserRole)
        if ref:
            self.show_ref(ref)
