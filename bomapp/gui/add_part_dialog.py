"""「+ 部品を追加」で開く画面。回路図にない部品を手で追加する。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout,
)

from ..core.grouping import CATEGORY_LABELS
from .theme import set_style


class AddPartDialog(QDialog):
    def __init__(self, category: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("部品を追加")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)

        form = QFormLayout()
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例: ピンヘッダ 1×40、10k")
        self.ed_size = QLineEdit()
        self.ed_size.setPlaceholderText("例: 1608、2.54mm(なければ空のまま)")
        self.cb_cat = QComboBox()
        self.cb_cat.addItems(CATEGORY_LABELS)
        if category in CATEGORY_LABELS:
            self.cb_cat.setCurrentText(category)
        form.addRow("名前:", self.ed_name)
        form.addRow("サイズ:", self.ed_size)
        form.addRow("分類:", self.cb_cat)
        lay.addLayout(form)

        hint = QLabel("回路図にない部品(ケーブル、ネジ、予備の部品など)を一覧に加えます。\n"
                      "この回路図を次に開いたときも表示されます。\n"
                      "消すときは、その行を右クリックして「削除」を選びます。")
        hint.setWordWrap(True)
        set_style(hint, "color: @hint; font-size: 11px;")
        lay.addWidget(hint)

        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText("追加")
        self.bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)

        self.ed_name.textChanged.connect(self._update_ok)
        self._update_ok()
        self.ed_name.setFocus()

    def _update_ok(self):
        self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(self.ed_name.text().strip()))

    def values(self) -> tuple[str, str, str]:
        """(名前, サイズ, 分類)"""
        return self.ed_name.text().strip(), self.ed_size.text().strip(), self.cb_cat.currentText()
