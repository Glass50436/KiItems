"""部品リストのテンプレートの画面(1.8.0、ユーザーの要望)。

- TemplateDialog: 登録したテンプレートを選んで、新しい部品リストを作る(削除もここ)。
- PriceDialog: URL を読み直した結果。変わった単価を入れるかを聞き、なくなった商品を知らせる。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..core.grouping import compact_refs
from ..core.templates import Template
from .theme import set_style


def _list(headers: list[str], widths: dict[int, int], stretch: int) -> QTreeWidget:
    lst = QTreeWidget()
    lst.setHeaderLabels(headers)
    lst.setRootIsDecorated(False)
    for c, w in widths.items():
        lst.setColumnWidth(c, w)
    lst.header().setStretchLastSection(False)
    lst.header().setSectionResizeMode(stretch, QHeaderView.Stretch)
    return lst


class TemplateDialog(QDialog):
    """テンプレートを選ぶ。結果は template() と check_prices()。delete: 消す関数(消したら True)。"""

    def __init__(self, templates: list[Template], delete: Callable[[Template], bool], parent=None):
        super().__init__(parent)
        self.templates, self._delete_file = list(templates), delete
        self.setWindowTitle("テンプレートから部品リストを作成")
        self.resize(720, 420)
        lay = QVBoxLayout(self)
        head = QLabel("選んだテンプレートから、新しい部品リストを作ります。テンプレートは変わりません。\n"
                      "在庫と必要数は空になります。")
        head.setWordWrap(True)
        lay.addWidget(head)
        self.list = _list(["テンプレートの名前", "部品", "場所", "登録した人", "登録日"],
                          {1: 70, 2: 110, 3: 110, 4: 140}, 0)
        for t in self.templates:
            it = QTreeWidgetItem([t.name, f"{t.part_count} 個", "チーム" if t.shared else "このパソコン",
                                  t.user, t.saved.replace("T", " ")[:16]])
            it.setToolTip(0, t.name)
            self.list.addTopLevelItem(it)
        self.list.itemSelectionChanged.connect(self._update)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.list, 1)
        self.lbl_empty = QLabel("まだテンプレートがありません。\n部品リストを開いて「ファイル → テンプレートとして登録」を"
                                "押すと、ここに入ります。")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.lbl_empty)
        self.cb_check = QCheckBox("作ったあとに、商品ページで単価を確かめる")
        self.cb_check.setChecked(True)
        self.cb_check.setToolTip("秋月電子と、DigiKey(API を設定しているとき)の商品だけを確かめます。\n"
                                 "単価を変える前に、変えるかどうかを聞きます")
        lay.addWidget(self.cb_check)
        row = QHBoxLayout()
        self.btn_delete = QPushButton("テンプレートを削除")
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.clicked.connect(self._delete)
        cancel = QPushButton("キャンセル")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("部品リストを作成")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        row.addWidget(self.btn_delete)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.btn_ok)
        lay.addLayout(row)
        self.list.setCurrentItem(self.list.topLevelItem(0))
        self._update()

    def template(self) -> Template | None:
        items = self.list.selectedItems()
        return self.templates[self.list.indexOfTopLevelItem(items[0])] if items else None

    def check_prices(self) -> bool:
        return self.cb_check.isChecked()

    def _update(self):
        self.list.setVisible(bool(self.templates))
        self.lbl_empty.setVisible(not self.templates)
        for b in (self.btn_ok, self.btn_delete):
            b.setEnabled(self.template() is not None)

    def _delete(self):
        t = self.template()
        if t is not None and self._delete_file(t):
            self.list.takeTopLevelItem(self.templates.index(t))
            self.templates.remove(t)
            self._update()

    def accept(self):
        if self.template() is not None:
            super().accept()


@dataclass
class PriceRow:
    """単価の確認の1行(同じ URL で、テンプレートの単価も同じ部品)。"""
    refs: list[str]
    name: str
    url: str
    old: float | None
    new: float | None = None  # None ならページがなくなっている
    pack: str = ""


def price_text(price: float | None) -> str:
    return "(なし)" if price is None else f"{price:,.10g} 円"


class PriceDialog(QDialog):
    """変わった単価を、入れるものを選んで変える。なくなった商品も知らせる。結果は chosen()。"""

    def __init__(self, changed: list[PriceRow], gone: list[PriceRow], failed: int, parent=None):
        super().__init__(parent)
        self.changed = list(changed)
        self.setWindowTitle("商品ページで単価を確かめました")
        self.resize(780, 200 + 170 * (bool(changed) + bool(gone)))
        lay = QVBoxLayout(self)
        if changed:
            lb = QLabel(f"単価が変わっている商品が {len(changed)} 件あります。変更しますか?")
            lb.setStyleSheet("font-weight: bold;")
            lay.addWidget(lb)
            self.list = _list(["リファレンス", "商品名", "テンプレートの単価", "今の単価"],
                              {0: 150, 2: 130, 3: 210}, 1)
            for r in changed:
                new = price_text(r.new) + (f"({r.pack})" if r.pack else "")
                it = QTreeWidgetItem([compact_refs(r.refs), r.name, price_text(r.old), new])
                it.setCheckState(0, Qt.Checked)
                it.setToolTip(0, compact_refs(r.refs))
                it.setToolTip(1, f"{r.name}\n{r.url}")
                self.list.addTopLevelItem(it)
            self.list.setSelectionMode(QAbstractItemView.NoSelection)
            self.list.itemChanged.connect(lambda *_: self._update())
            lay.addWidget(self.list, 1)
        if gone:
            lb = QLabel(f"商品ページがなくなっている商品が {len(gone)} 件あります。別の商品を探してください。")
            set_style(lb, "font-weight: bold; color: @danger;")
            lb.setWordWrap(True)
            lay.addWidget(lb)
            lst = self.gone_list = _list(["リファレンス", "商品名", "URL"], {0: 150, 2: 320}, 1)
            for r in gone:
                it = QTreeWidgetItem([compact_refs(r.refs), r.name, r.url])
                for c in range(3):
                    it.setToolTip(c, it.text(c))
                lst.addTopLevelItem(it)
            lst.setSelectionMode(QAbstractItemView.NoSelection)
            lay.addWidget(lst, 1)
        if failed:
            lb = QLabel(f"通信できないなどで、確かめられなかった商品が {failed} 件あります。単価は変えていません。")
            lb.setWordWrap(True)
            lay.addWidget(lb)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("変更しない" if changed else "閉じる")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        self.btn_ok = QPushButton("チェックした単価に変更する")
        self.btn_ok.setVisible(bool(changed))
        self.btn_ok.clicked.connect(self.accept)
        if changed:
            close.setAutoDefault(False)
            self.btn_ok.setDefault(True)
        row.addWidget(self.btn_ok)
        lay.addLayout(row)

    def chosen(self) -> list[PriceRow]:
        return [r for i, r in enumerate(self.changed)
                if self.list.topLevelItem(i).checkState(0) == Qt.Checked]

    def _update(self):
        self.btn_ok.setEnabled(bool(self.chosen()))
