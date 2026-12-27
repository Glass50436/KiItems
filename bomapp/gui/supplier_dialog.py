"""設定 → 発注先の一覧を編集する画面。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QInputDialog, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
)

from ..core.suppliers import (
    supplier_name, supplier_id_from_name, DEFAULT_SUPPLIER_IDS, REQUIRED_SUPPLIER_IDS,
)
from .theme import set_style


class SupplierListDialog(QDialog):
    """発注先の追加・削除・並べ替え。

    usage: 発注先ID → 登録済みの部品の種類数(削除するときの注意に使う)
    """

    def __init__(self, supplier_ids: list[str], usage: dict[str, int], parent=None):
        super().__init__(parent)
        self.setWindowTitle("発注先の一覧")
        self.resize(380, 420)
        self.usage = usage

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("表の「発注先」のプルダウンに出す発注先です。"))

        row = QHBoxLayout()
        self.list = QListWidget()
        for sid in supplier_ids:
            self._add_item(sid)
        row.addWidget(self.list, 1)

        btns = QVBoxLayout()
        self.btn_add = QPushButton("追加…")
        self.btn_del = QPushButton("削除")
        self.btn_up = QPushButton("上へ")
        self.btn_down = QPushButton("下へ")
        self.btn_reset = QPushButton("初期の一覧に戻す")
        self.btn_add.clicked.connect(self._add)
        self.btn_del.clicked.connect(self._delete)
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down.clicked.connect(lambda: self._move(1))
        self.btn_reset.clicked.connect(self._reset)
        for b in (self.btn_add, self.btn_del, self.btn_up, self.btn_down):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.btn_reset)
        row.addLayout(btns)
        lay.addLayout(row, 1)

        hint = QLabel("削除しても、すでに登録した部品の発注先は消えません。\n"
                      "秋月電子と DigiKey は削除できません。")
        hint.setWordWrap(True)
        set_style(hint, "color: @hint; font-size: 11px;")
        lay.addWidget(hint)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.list.currentRowChanged.connect(lambda _: self._update_buttons())
        if self.list.count():
            self.list.setCurrentRow(0)
        self._update_buttons()

    # ---- 結果 ----
    def supplier_ids(self) -> list[str]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]

    # ---- 操作 ----
    def _add_item(self, sid: str):
        it = QListWidgetItem(supplier_name(sid))
        it.setData(Qt.UserRole, sid)
        self.list.addItem(it)

    def _add(self):
        name, ok = QInputDialog.getText(self, "発注先の追加",
                                        "発注先の名前を入力してください(例: マルツ、Amazon):")
        sid = supplier_id_from_name(name)
        if not ok or not sid:
            return
        if sid in self.supplier_ids():
            QMessageBox.information(self, "発注先の追加", f"「{supplier_name(sid)}」はすでにあります。")
            return
        self._add_item(sid)
        self.list.setCurrentRow(self.list.count() - 1)

    def _delete(self):
        row = self.list.currentRow()
        if row < 0:
            return
        sid = self.list.item(row).data(Qt.UserRole)
        if sid in REQUIRED_SUPPLIER_IDS:
            return
        n = self.usage.get(sid, 0)
        if n:
            ans = QMessageBox.question(
                self, "発注先の削除",
                f"「{supplier_name(sid)}」は {n} 種類の部品に登録されています。\n"
                "一覧から消しても、その部品の発注先はそのまま残ります。削除しますか?")
            if ans != QMessageBox.Yes:
                return
        self.list.takeItem(row)
        self._update_buttons()

    def _move(self, d: int):
        row = self.list.currentRow()
        new = row + d
        if row < 0 or not (0 <= new < self.list.count()):
            return
        it = self.list.takeItem(row)
        self.list.insertItem(new, it)
        self.list.setCurrentRow(new)

    def _reset(self):
        self.list.clear()
        for sid in DEFAULT_SUPPLIER_IDS:
            self._add_item(sid)
        self.list.setCurrentRow(0)

    def _update_buttons(self):
        row = self.list.currentRow()
        sid = self.list.item(row).data(Qt.UserRole) if row >= 0 else ""
        required = sid in REQUIRED_SUPPLIER_IDS
        self.btn_del.setEnabled(row >= 0 and not required)
        self.btn_del.setToolTip(f"{supplier_name(sid)}は削除できません" if required else "")
        self.btn_up.setEnabled(row > 0)
        self.btn_down.setEnabled(0 <= row < self.list.count() - 1)
