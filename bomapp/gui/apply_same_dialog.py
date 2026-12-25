"""「同じ種類のパーツにまとめて反映する」の確認画面。

選んだ行の発注情報(発注先・販売コード・単価・商品名・URL・メモ)を、同じ種類のパーツ
(値とフットプリントが同じもの)に入れる前に、どのパーツに何が入るかを見せる。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..core.models import BomLine, OrderInfo
from ..core.suppliers import supplier_name


def _price(o: OrderInfo) -> str:
    return "" if o.unit_price is None else f"{o.unit_price:g} 円"


class ApplySameDialog(QDialog):
    def __init__(self, line: BomLine, ref: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("同じ種類のパーツにまとめて反映する")
        self.resize(640, 520)
        self.line, self.ref = line, ref
        src = line.order_for(ref)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            f"{ref}({line.name_for(ref)})の内容を、同じ種類のパーツ"
            f"(値「{line.value}」・フットプリントが同じもの)に入れます。"))

        box = QGroupBox(f"入れる内容({ref} の内容)")
        form = QFormLayout(box)
        form.addRow("発注先:", QLabel(supplier_name(src.supplier)))
        form.addRow("販売コード:", QLabel(src.part_no or "(空)"))
        form.addRow("単価:", QLabel(_price(src) or "(空)"))
        product = QLabel(src.product_name or "(空)")
        product.setWordWrap(True)
        form.addRow("商品名:", product)
        url = QLabel(src.url or "(空)")
        url.setWordWrap(True)
        form.addRow("URL:", url)
        form.addRow("メモ:", QLabel(src.note or "(空)"))
        lay.addWidget(box)

        self.cb_names = QCheckBox(
            f"名前・サイズも入れる(名前「{line.name_for(ref)}」、サイズ「{line.size_for(ref) or '空'}」)")
        lay.addWidget(self.cb_names)

        lay.addWidget(QLabel("反映するパーツ(チェックを外したパーツには入れません):"))
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["リファレンス", "名前", "いまの発注先", "いまの販売コード", "いまの単価"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        self.list.header().setSectionResizeMode(1, QHeaderView.Stretch)
        for r in line.references:
            if r == ref:
                continue
            o = line.order_for(r)
            it = QTreeWidgetItem([r, line.name_for(r), supplier_name(o.supplier),
                                  o.part_no, _price(o)])
            it.setData(0, Qt.UserRole, r)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked)
            self.list.addTopLevelItem(it)
        self.list.itemChanged.connect(lambda *_: self._update_ok())
        lay.addWidget(self.list, 1)

        self.lbl_count = QLabel()
        lay.addWidget(self.lbl_count)

        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self._update_ok()

    def targets(self) -> list[str]:
        """反映するパーツのリファレンス。"""
        out = []
        for i in range(self.list.topLevelItemCount()):
            it = self.list.topLevelItem(i)
            if it.checkState(0) == Qt.Checked:
                out.append(it.data(0, Qt.UserRole))
        return out

    def include_names(self) -> bool:
        return self.cb_names.isChecked()

    def _update_ok(self):
        n = len(self.targets())
        self.lbl_count.setText(f"{n} 個のパーツに反映します: {'、'.join(self.targets())}" if n
                               else "反映するパーツが選ばれていません。")
        ok = self.bb.button(QDialogButtonBox.Ok)
        ok.setText(f"{n} 個に反映する")
        ok.setEnabled(n > 0)
