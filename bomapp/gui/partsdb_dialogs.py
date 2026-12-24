"""部品データベースの画面。

- RegisterDialog: 「この部品をデータベースに登録する」で、登録する内容を見せて確かめる。
- PickFromDbDialog: 「データベースから部品を登録する」で、登録した部品を選ぶ(内容も見せる)。
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QStackedWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.partsdb import DbEntry, PartsDB
from ..core.suppliers import supplier_name

BG_SAME = QBrush(QColor("#E8F5E9"))  # 同じ種類の登録(一覧の上に並べる)
TEXT = QBrush(QColor("#1A1A1A"))


def _price(e: DbEntry) -> str:
    return "" if e.order.unit_price is None else f"{e.order.unit_price:g} 円"


def _date(e: DbEntry) -> str:
    return e.registered.replace("T", " ")[:16]


class EntryDetail(QWidget):
    """登録1件の中身(値・フットプリント・発注情報など)を並べて見せる。"""
    FIELDS = [("値", lambda e: e.value),
              ("フットプリント", lambda e: e.footprint or "(なし・手で追加した部品)"),
              ("サイズ", lambda e: e.display_size),
              ("名前", lambda e: e.display_name),
              ("発注先", lambda e: supplier_name(e.order.supplier)),
              ("販売コード", lambda e: e.order.part_no),
              ("単価", _price),
              ("URL", lambda e: e.order.url),
              ("メモ", lambda e: e.order.note),
              ("メーカー型番", lambda e: e.mpn),
              ("メーカー", lambda e: e.manufacturer),
              ("説明", lambda e: e.description)]

    def __init__(self, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.labels: list[QLabel] = []
        for name, _ in self.FIELDS:
            lb = QLabel("-")
            lb.setWordWrap(True)
            lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
            form.addRow(f"{name}:", lb)
            self.labels.append(lb)

    def show_entry(self, e: DbEntry | None):
        for lb, (_, get) in zip(self.labels, self.FIELDS):
            lb.setText((get(e) or "-") if e is not None else "-")


class RegisterDialog(QDialog):
    """「この部品をデータベースに登録する」: 登録する内容を見せて、確かめてから登録する。"""

    def __init__(self, entry: DbEntry, target: str, same_kind: list[DbEntry], db_path: str,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("この部品をデータベースに登録する")
        self.resize(560, 560)
        lay = QVBoxLayout(self)
        head = QLabel(f"{target} の情報を、部品データベースに登録します。\n"
                      "リファレンス(R1 など)は登録しません。")
        head.setWordWrap(True)
        lay.addWidget(head)

        box = QGroupBox("登録する内容")
        bl = QVBoxLayout(box)
        detail = EntryDetail()
        detail.show_entry(entry)
        bl.addWidget(detail)
        lay.addWidget(box)

        if same_kind:
            note = QLabel(f"同じ種類(値とフットプリントが同じ)の部品が、すでに {len(same_kind)} 件"
                          "登録されています。今回の登録は、別の登録として残ります。")
            note.setWordWrap(True)
            note.setStyleSheet("color: #8A5A00;")
            lay.addWidget(note)
            lst = QTreeWidget()
            lst.setHeaderLabels(["名前", "発注先", "販売コード", "単価", "登録日"])
            lst.setRootIsDecorated(False)
            lst.setSelectionMode(QAbstractItemView.NoSelection)
            lst.setMaximumHeight(120)
            for e in same_kind:
                lst.addTopLevelItem(QTreeWidgetItem(
                    [e.display_name, supplier_name(e.order.supplier), e.order.part_no,
                     _price(e), _date(e)]))
            lst.header().setSectionResizeMode(0, QHeaderView.Stretch)
            lay.addWidget(lst)

        where = QLabel(f"部品データベース: {db_path}")
        where.setWordWrap(True)
        where.setStyleSheet("color: #666; font-size: 11px;")
        lay.addWidget(where)
        lay.addStretch(1)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("登録する")
        bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class PickFromDbDialog(QDialog):
    """「データベースから部品を登録する」: 登録した部品を選び、その情報を選んだ部品に入れる。

    同じ種類(値とフットプリントが同じ)の登録を上に、ほかの登録もその下に全部出す。
    検索欄で絞り込める。選んだ登録の中身は下に表示する。
    delete: 登録を部品データベースから消す関数(消したら True)。

    manage=True のときは「設定 → 部品データベースを編集」として使う: 登録を確かめて削除するだけで、
    部品には入れない(「この内容を入れる」「名前・サイズも入れる」は出さない)。
    """

    COLS = ["", "値", "サイズ", "名前", "発注先", "販売コード", "単価", "登録日"]

    def __init__(self, db: PartsDB, key: str, target: str,
                 delete: Callable[[DbEntry], bool], parent=None, manage: bool = False):
        super().__init__(parent)
        self.manage = manage
        self.setWindowTitle("部品データベースを編集" if manage else "データベースから部品を登録する")
        self.resize(860, 640)
        self.db, self.key, self.delete = db, key, delete
        self._names_touched = False

        lay = QVBoxLayout(self)
        if manage:
            head = QLabel("部品データベースに登録した部品です。選ぶと、下に内容が出ます。\n"
                          "不要な登録は「データベースから削除」で消せます(削除する前に確認します)。")
        else:
            head = QLabel(f"部品データベースから登録を選ぶと、その情報を {target} に入れます。")
        head.setWordWrap(True)
        lay.addWidget(head)
        if manage:
            where = QLabel(f"部品データベース: {db.path}")
            where.setWordWrap(True)
            where.setStyleSheet("color: #666; font-size: 11px;")
            lay.addWidget(where)

        row = QHBoxLayout()
        row.addWidget(QLabel("検索:"))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("値・名前・販売コード・発注先・メモなど")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(lambda _: self.refresh())
        row.addWidget(self.ed_search, 1)
        lay.addLayout(row)

        self.list = QTreeWidget()
        self.list.setHeaderLabels(self.COLS)
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.header().setSectionResizeMode(3, QHeaderView.Stretch)
        for c, wdt in {0: 80, 1: 120, 2: 70, 4: 90, 5: 110, 6: 70, 7: 120}.items():
            self.list.setColumnWidth(c, wdt)
        self.list.itemSelectionChanged.connect(self._on_select)
        self.list.itemDoubleClicked.connect(lambda *_: self._accept_if_selected())
        self.lbl_empty = QLabel("まだ登録された部品がありません。\n\n"
                                "部品を選んで「この部品をデータベースに登録する」を押すと、ここに入ります。")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        self.lbl_empty.setStyleSheet(
            "QLabel { color: #6B7280; background: #FFFFFF; border: 1px solid #C7CBD1; }")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.lbl_empty)
        lay.addWidget(self.stack, 1)

        box = QGroupBox("選んだ登録の内容")
        bl = QVBoxLayout(box)
        self.detail = EntryDetail()
        bl.addWidget(self.detail)
        lay.addWidget(box)

        self.cb_names = QCheckBox("名前・サイズも入れる")
        self.cb_names.setToolTip("同じ種類の登録を選んだときは、最初からチェックが入ります")
        self.cb_names.clicked.connect(lambda: setattr(self, "_names_touched", True))
        lay.addWidget(self.cb_names)

        bottom = QHBoxLayout()
        self.btn_delete = QPushButton("データベースから削除")
        self.btn_delete.setToolTip("選んだ登録を、部品データベースから消します")
        self.btn_delete.clicked.connect(self._delete)
        bottom.addWidget(self.btn_delete)
        bottom.addStretch(1)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText("この内容を入れる")
        self.bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        self.bb.accepted.connect(self._accept_if_selected)
        self.bb.rejected.connect(self.reject)
        bottom.addWidget(self.bb)
        lay.addLayout(bottom)
        if manage:  # 確かめて削除するだけ
            self.cb_names.hide()
            self.bb.button(QDialogButtonBox.Ok).hide()
            self.bb.button(QDialogButtonBox.Cancel).setText("閉じる")
            self.list.setColumnHidden(0, True)  # 「同じ種類」の印は使わない
        self.refresh()

    # ---- 一覧 ----
    def refresh(self):
        selected = self.selected_entry()
        text = self.ed_search.text().strip().lower()
        self.list.clear()
        entries = self.db.sorted_for(self.key)
        for e in entries:
            same = e.key == self.key
            hay = " ".join([e.value, e.footprint, e.display_name, e.display_size,
                            supplier_name(e.order.supplier), e.order.part_no, e.order.note,
                            e.mpn, e.description]).lower()
            if text and text not in hay:
                continue
            it = QTreeWidgetItem(["同じ種類" if same else "", e.value, e.display_size,
                                  e.display_name, supplier_name(e.order.supplier),
                                  e.order.part_no, _price(e), _date(e)])
            it.setData(0, Qt.UserRole, e.id)
            it.setToolTip(1, e.footprint)
            for c in range(len(self.COLS)):
                it.setForeground(c, TEXT)
                if same:
                    it.setBackground(c, BG_SAME)
            self.list.addTopLevelItem(it)
            if selected is not None and e.id == selected.id:
                self.list.setCurrentItem(it)
        self.stack.setCurrentWidget(self.lbl_empty if not entries else self.list)
        if self.list.currentItem() is None and self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(0))
        self._on_select()

    def selected_entry(self) -> DbEntry | None:
        it = self.list.currentItem() if hasattr(self, "list") else None
        if it is None:
            return None
        eid = it.data(0, Qt.UserRole)
        return next((e for e in self.db.entries if e.id == eid), None)

    def include_names(self) -> bool:
        return self.cb_names.isChecked()

    def _on_select(self):
        e = self.selected_entry()
        self.detail.show_entry(e)
        self.bb.button(QDialogButtonBox.Ok).setEnabled(e is not None)
        self.btn_delete.setEnabled(e is not None)
        if e is not None and not self._names_touched:
            # 同じ種類なら名前・サイズもそのまま使える。違う種類の名前は入れないのが安全
            self.cb_names.setChecked(e.key == self.key)

    def _accept_if_selected(self):
        if self.selected_entry() is not None and not self.manage:
            self.accept()

    def _delete(self):
        e = self.selected_entry()
        if e is None:
            return
        sup = supplier_name(e.order.supplier) if e.order.supplier else "発注先なし"
        ans = QMessageBox.question(
            self, "データベースから削除",
            f"次の登録を、部品データベースから削除しますか?\n\n"
            f"  値: {e.value}   サイズ: {e.display_size or '-'}\n"
            f"  名前: {e.display_name}\n"
            f"  発注先: {sup}   販売コード: {e.order.part_no or '-'}\n"
            f"  登録日: {_date(e)}\n\n"
            "削除すると元に戻せません。\n"
            "(部品の一覧にすでに入れた内容は消えません)",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes and self.delete(e):
            self.refresh()
