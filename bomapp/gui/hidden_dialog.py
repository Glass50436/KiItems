"""ツール → 非表示にした部品。確認して、表示に戻せる。"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..core.grouping import natural_key
from .theme import set_style


class HiddenPartsDialog(QDialog):
    """get_rows: [(リファレンス, 値, フットプリント)] を返す関数(開くたび・戻すたびに読み直す)
    unhide: 選んだリファレンスを表示に戻す関数
    """

    def __init__(self, pdf_name: str, get_rows: Callable[[], list[tuple[str, str, str]]],
                 unhide: Callable[[list[str]], None], parent=None):
        super().__init__(parent)
        self.setWindowTitle("非表示にした部品")
        self.resize(560, 420)
        self.get_rows, self.unhide = get_rows, unhide

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"回路図: {pdf_name}"))
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["リファレンス", "値", "フットプリント"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.header().setSectionResizeMode(2, QHeaderView.Stretch)
        self.list.setColumnWidth(0, 110)
        self.list.setColumnWidth(1, 180)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda *_: self._unhide())
        # 1つもないときは、一覧と同じ枠の中央に案内を出す(枠の位置・大きさは変えない)
        self.lbl_empty = QLabel("非表示にした部品はありません。\n\n"
                                "一覧の部品を右クリックして「この部品を非表示にする」を選ぶと、\n"
                                "ここに表示されます。")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        set_style(self.lbl_empty, "QLabel { color: @sub; background: @base; border: 1px solid @border; }")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.lbl_empty)
        lay.addWidget(self.stack, 1)

        row = QHBoxLayout()
        self.btn_unhide = QPushButton("選んだ部品を表示に戻す")
        self.btn_unhide.clicked.connect(self._unhide)
        btn_close = QPushButton("閉じる")
        btn_close.clicked.connect(self.accept)
        row.addWidget(self.btn_unhide)
        row.addStretch(1)
        row.addWidget(btn_close)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        self.list.clear()
        for ref, value, fp in sorted(self.get_rows(), key=lambda r: natural_key(r[0])):
            it = QTreeWidgetItem([ref, value, fp])
            it.setData(0, Qt.UserRole, ref)
            self.list.addTopLevelItem(it)
        empty = self.list.topLevelItemCount() == 0
        self.stack.setCurrentWidget(self.lbl_empty if empty else self.list)
        self.btn_unhide.setVisible(not empty)
        self._update_buttons()

    def _update_buttons(self):
        self.btn_unhide.setEnabled(bool(self.list.selectedItems()))

    def _unhide(self):
        refs = [it.data(0, Qt.UserRole) for it in self.list.selectedItems()]
        if refs:
            self.unhide(refs)
            self.refresh()
