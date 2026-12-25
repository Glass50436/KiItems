"""部品データベースの画面。

- RegisterDialog: 「この部品をデータベースに登録する」で、登録する内容を見せて確かめる。
- PickFromDbDialog: 「データベースから部品を登録する」で、登録した部品を選ぶ(内容も見せる)。
"""

from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QStackedWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.grouping import CATEGORY_LABELS
from ..core.partsdb import DbEntry, PartsDB
from ..core.suppliers import supplier_choices, supplier_name

BG_SAME = QBrush(QColor("#E8F5E9"))  # 同じ種類の登録(一覧の上に並べる)
TEXT = QBrush(QColor("#1A1A1A"))
BG_HEAD = QBrush(QColor("#DCE6F2"))  # 種類の見出し(部品の一覧と同じ色)
TEXT_HEAD = QBrush(QColor("#1F3A5F"))
SAME_HEAD = "選んだ部品と同じ部品(値とフットプリントが同じ)"
ALL_KINDS = "すべて"


def _price(e: DbEntry) -> str:
    return "" if e.order.unit_price is None else f"{e.order.unit_price:g} 円"


def _date(e: DbEntry) -> str:
    return e.registered.replace("T", " ")[:16]


class EntryDetail(QWidget):
    """登録1件の中身(値・フットプリント・発注情報など)を並べて見せる。"""
    FIELDS = [("値", lambda e: e.value),
              ("種類", lambda e: e.kind),
              ("フットプリント", lambda e: e.footprint or "(なし・手で追加した部品)"),
              ("サイズ", lambda e: e.display_size),
              ("名前", lambda e: e.display_name),
              ("発注先", lambda e: supplier_name(e.order.supplier)),
              ("販売コード", lambda e: e.order.part_no),
              ("単価", _price),
              ("商品名", lambda e: e.order.product_name),
              ("URL", lambda e: e.order.url),
              ("メモ", lambda e: e.order.note),
              ("メーカー型番", lambda e: e.mpn),
              ("メーカー", lambda e: e.manufacturer),
              ("説明", lambda e: e.description)]

    def __init__(self, parent=None, skip: tuple[str, ...] = ()):
        super().__init__(parent)
        self.fields = [f for f in self.FIELDS if f[0] not in skip]
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.labels: list[QLabel] = []
        for name, _ in self.fields:
            lb = QLabel("-")
            lb.setWordWrap(True)
            lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
            form.addRow(f"{name}:", lb)
            self.labels.append(lb)

    def show_entry(self, e: DbEntry | None):
        for lb, (_, get) in zip(self.labels, self.fields):
            lb.setText((get(e) or "-") if e is not None else "-")


class EntryEditor(QWidget):
    """登録1件の中身を書き換える欄(EntryDetail と同じ並び)。"""
    changed = Signal()
    FIELDS = [("value", "値"), ("category", "種類"), ("footprint", "フットプリント"), ("size", "サイズ"), ("name", "名前"),
              ("supplier", "発注先"), ("part_no", "販売コード"), ("unit_price", "単価"),
              ("product_name", "商品名"), ("url", "URL"), ("note", "メモ"), ("mpn", "メーカー型番"), ("manufacturer", "メーカー"), ("description", "説明")]

    def __init__(self, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(4)
        self.entry: DbEntry | None = None
        self.edits: dict[str, QLineEdit] = {}
        self.cb_supplier = QComboBox()
        self.cb_supplier.currentIndexChanged.connect(lambda _: self.changed.emit())
        self.cb_category = QComboBox()
        self.cb_category.addItems(CATEGORY_LABELS)
        self.cb_category.currentIndexChanged.connect(lambda _: self.changed.emit())
        for key, label in self.FIELDS:
            if key == "category":
                form.addRow(f"{label}:", self.cb_category)
                continue
            if key == "supplier":
                form.addRow(f"{label}:", self.cb_supplier)
                continue
            ed = QLineEdit()
            ed.textChanged.connect(lambda _: self.changed.emit())
            self.edits[key] = ed
            form.addRow(f"{label}:", ed)
        self.edits["unit_price"].setPlaceholderText("円(数字だけ)")

    def set_entry(self, e: DbEntry, suppliers: list[str]):
        self.entry = None  # 入れている間は「変わった」と数えない
        o = e.order
        price = "" if o.unit_price is None else (
            str(int(o.unit_price)) if o.unit_price == int(o.unit_price) else str(o.unit_price))
        for key, text in {"value": e.value, "footprint": e.footprint, "size": e.display_size,
                          "name": e.display_name, "part_no": o.part_no, "unit_price": price, "url": o.url,
                          "product_name": o.product_name, "note": o.note, "mpn": e.mpn, "manufacturer": e.manufacturer,
                          "description": e.description}.items():
            self.edits[key].setText(text)
            self.edits[key].setCursorPosition(0)
        self.cb_category.setCurrentText(e.kind)
        self.cb_supplier.clear()
        for sid, name in supplier_choices(suppliers, [o.supplier]):
            self.cb_supplier.addItem(name, sid)
        self.cb_supplier.setCurrentIndex(self.cb_supplier.findData(o.supplier))
        self.entry = e
        self._first = self._values()
        self.changed.emit()

    def _values(self) -> dict[str, str]:
        return {k: ed.text().strip() for k, ed in self.edits.items()} | {
            "supplier": self.cb_supplier.currentData() or "", "category": self.cb_category.currentText()}

    def is_changed(self) -> bool:
        return self.entry is not None and self._values() != self._first

    def result_entry(self) -> DbEntry:
        """直した内容。入力がおかしければ ValueError(画面に出す文)。"""
        v = self._values()
        if not v["value"]:
            raise ValueError("値を入力してください。")
        text = v["unit_price"].replace(",", "").replace("円", "").strip()
        try:
            price = float(text) if text else None
        except ValueError:
            price = math.nan
        if price is not None and not (math.isfinite(price) and price >= 0):
            raise ValueError("単価には 0 以上の数字を入力してください。")
        return self.entry.edited(**{**v, "unit_price": price})


class RegisterDialog(QDialog):
    """「この部品をデータベースに登録する」: 登録する内容を見せて、確かめてから登録する。
    メモはここで書き換えられる(ユーザーの要望)。結果は note()。部品リストのほうのメモは変えない。"""

    def __init__(self, entry: DbEntry, target: str, same_kind: list[DbEntry], db_path: str,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("この部品をデータベースに登録する")
        self.resize(560, 700 if same_kind else 560)
        lay = QVBoxLayout(self)
        head = QLabel(f"{target} の情報を、部品データベースに登録します。\n"
                      "リファレンス(R1 など)は登録しません。")
        head.setWordWrap(True)
        lay.addWidget(head)

        box = QGroupBox("登録する内容")
        bl = QVBoxLayout(box)
        detail = EntryDetail(skip=("メモ",))  # メモは下の入力欄に出す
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

        row = QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 8)
        row.addWidget(QLabel("メモ:"))
        self.ed_note = QLineEdit(entry.order.note)
        self.ed_note.setPlaceholderText("データベースに残すメモ(空でもかまいません)")
        self.ed_note.setClearButtonEnabled(True)
        row.addWidget(self.ed_note, 1)
        lay.addLayout(row)
        lay.addStretch(1)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("登録する")
        bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def note(self) -> str:
        return self.ed_note.text().strip()


class PickFromDbDialog(QDialog):
    """「データベースから部品を登録する」: 登録した部品を選び、その情報を選んだ部品に入れる。

    同じ部品(値とフットプリントが同じ)の登録を上に、ほかの登録もその下に全部、種類(抵抗・コンデンサー
    など)ごとの見出しを付けて出す(ユーザーの要望)。見出しを押すと折りたためる。
    種類と検索欄で絞り込める。選んだ登録の中身は下に表示する。
    delete: 登録を部品データベースから消す関数(消したら True)。

    manage=True のときは「設定 → 部品データベースを開く」として使う: 登録を確かめて、直すか削除するだけで、
    部品には入れない(「この内容を入れる」「名前・サイズも入れる」は出さない)。
    save: 直した登録を書き込む関数(書けたら True)。「部品情報の編集」で使う(ユーザーの要望)。
    suppliers: 発注先の選択肢(設定の「発注先の一覧」)。
    kind: 選んだ部品の種類。最初はこの種類に絞り込む(ユーザーの要望)。登録がない種類なら「すべて」。
    """

    COLS = ["値", "サイズ", "名前", "発注先", "販売コード", "単価", "登録日"]

    def __init__(self, db: PartsDB, key: str, target: str,
                 delete: Callable[[DbEntry], bool], parent=None, manage: bool = False,
                 save: Callable[[DbEntry], bool] | None = None, suppliers: list[str] | None = None,
                 kind: str = ""):
        super().__init__(parent)
        self.manage = manage
        self.kind = kind
        self.setWindowTitle("部品データベース" if manage else "データベースから部品を登録する")
        self.resize(860, 780 if manage else 740)
        self.db, self.key, self.delete = db, key, delete
        self.save, self.suppliers = save, list(suppliers or [])
        self.editing = False
        self._names_touched = False
        self.collapsed: set[str] = set()  # 折りたたんだ見出し
        # 見出し → その下の登録の行(見出しも登録も同じ段に並べ、折りたたむと行を隠す。
        # 親子にすると、見出しを選べなくしたときに中の登録も選べなくなる)
        self._groups: dict[str, tuple[QTreeWidgetItem, list[QTreeWidgetItem]]] = {}

        lay = QVBoxLayout(self)
        if manage:
            head = QLabel("部品データベースに登録した部品です。選ぶと、下に内容が出ます。\n"
                          "「部品情報の編集」で内容を直せます。不要な登録は「データベースから削除」で消せます。")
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
        row.addWidget(QLabel("種類で絞り込み:"))
        self.cb_kind = QComboBox()
        self.cb_kind.addItem(ALL_KINDS)
        self.cb_kind.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cb_kind.currentIndexChanged.connect(lambda _: self.refresh())
        row.addWidget(self.cb_kind)
        row.addSpacing(12)
        row.addWidget(QLabel("検索:"))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("値・名前・販売コード・発注先・商品名・メモなど")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(lambda _: self.refresh())
        row.addWidget(self.ed_search, 1)
        lay.addLayout(row)

        self.list = QTreeWidget()
        self.list.setHeaderLabels(self.COLS)
        self.list.setRootIsDecorated(False)
        self.list.setIndentation(0)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.header().setSectionResizeMode(2, QHeaderView.Stretch)
        for c, wdt in {0: 160, 1: 70, 3: 90, 4: 110, 5: 70, 6: 120}.items():
            self.list.setColumnWidth(c, wdt)
        self.list.itemSelectionChanged.connect(self._on_select)
        self.list.itemClicked.connect(self._on_click)
        self.list.itemDoubleClicked.connect(lambda it, _: it.data(0, Qt.UserRole) and self._accept_if_selected())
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
        self.editor = EntryEditor()
        self.editor.changed.connect(lambda: self.btn_save.setEnabled(self.editor.is_changed()))
        self.editor.hide()
        bl.addWidget(self.editor)
        self.box = box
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
        self.btn_edit = QPushButton("部品情報の編集")
        self.btn_edit.setToolTip("選んだ登録の内容を書き換えます")
        self.btn_edit.clicked.connect(self._start_edit)
        self.btn_save = QPushButton("保存")
        self.btn_save.setToolTip("書き換えた内容を、部品データベースに保存します")
        self.btn_save.clicked.connect(self._save_edit)
        self.btn_discard = QPushButton("変更内容を破棄")
        self.btn_discard.setToolTip("書き換えた内容を捨てて、元の内容に戻します")
        self.btn_discard.clicked.connect(self._end_edit)
        for b in (self.btn_edit, self.btn_save, self.btn_discard):
            b.hide()
            bottom.addWidget(b)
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
            self.btn_edit.setVisible(save is not None)
            # 検索欄で Enter を押しても、削除や「閉じる」が動かないようにする
            for b in (self.btn_delete, self.btn_edit, self.btn_discard, self.bb.button(QDialogButtonBox.Cancel)):
                b.setAutoDefault(False)
        self._refresh_kinds(self.db.entries)
        if self.cb_kind.findText(kind) >= 0:
            self.cb_kind.setCurrentText(kind)
        self.refresh()

    # ---- 一覧 ----
    def refresh(self, select_id: str = ""):
        if not select_id:
            selected = self.selected_entry()
            select_id = selected.id if selected is not None else ""
        text = self.ed_search.text().strip().lower()
        entries = self.db.sorted_for(self.key)
        kind = self._refresh_kinds(entries)
        self.list.clear()
        same_items, others = [], []
        for e in entries:
            # 同じ部品の登録は、見分けた種類が違っていても(「その他」など)、その部品の種類で出す
            if kind not in (ALL_KINDS, e.kind) and not (kind == self.kind and e.key == self.key):
                continue
            hay = " ".join([e.value, e.footprint, e.display_name, e.display_size,
                            supplier_name(e.order.supplier), e.order.part_no, e.order.product_name, e.order.note,
                            e.mpn, e.description]).lower()
            if text and text not in hay:
                continue
            (same_items if e.key == self.key else others).append(e)
        groups = ([(SAME_HEAD, same_items)] if same_items else []) + self.db.by_kind(others)
        first = None
        self._groups = {}
        for label, group in groups:
            # 検索しているとき・選ぶ登録が中にあるときは、折りたたんでいても開く
            opened = label not in self.collapsed or bool(text) or any(e.id == select_id for e in group)
            head = QTreeWidgetItem()
            head.setFlags(Qt.NoItemFlags)  # 選べない(矢印キーでもとばす)。クリックは _on_click に来る
            head.setData(0, Qt.UserRole + 1, label)
            self.list.addTopLevelItem(head)
            head.setFirstColumnSpanned(True)
            font = head.font(0)
            font.setBold(True)
            head.setFont(0, font)
            head.setBackground(0, BG_HEAD)
            head.setForeground(0, TEXT_HEAD)
            rows: list[QTreeWidgetItem] = []
            self._groups[label] = (head, rows)
            for e in group:
                it = QTreeWidgetItem([e.value, e.display_size, e.display_name, supplier_name(e.order.supplier),
                                      e.order.part_no, _price(e), _date(e)])
                it.setData(0, Qt.UserRole, e.id)
                it.setToolTip(0, e.footprint)
                for c in range(len(self.COLS)):
                    it.setForeground(c, TEXT)
                    if label == SAME_HEAD:
                        it.setBackground(c, BG_SAME)
                self.list.addTopLevelItem(it)
                rows.append(it)
                if e.id == select_id:
                    self.list.setCurrentItem(it)
                if opened and first is None:
                    first = it
            self._set_open(label, opened)
        self.stack.setCurrentWidget(self.lbl_empty if not entries else self.list)
        if self.list.currentItem() is None and first is not None:
            self.list.setCurrentItem(first)
        self._on_select()

    def _refresh_kinds(self, entries: list[DbEntry]) -> str:
        """「種類で絞り込み」の選択肢を、登録のある種類だけにする。戻り値はいまの選択。"""
        found = {e.kind for e in entries} | {self.kind for e in entries if e.key == self.key}
        labels = [ALL_KINDS] + [label for label in CATEGORY_LABELS if label in found]
        now = self.cb_kind.currentText()
        if [self.cb_kind.itemText(i) for i in range(self.cb_kind.count())] != labels:
            self.cb_kind.blockSignals(True)
            self.cb_kind.clear()
            self.cb_kind.addItems(labels)
            self.cb_kind.setCurrentText(now if now in labels else ALL_KINDS)
            self.cb_kind.blockSignals(False)
        return self.cb_kind.currentText()

    def _set_open(self, label: str, opened: bool):
        head, rows = self._groups[label]
        for it in rows:
            it.setHidden(not opened)
        head.setText(0, f"{'▼' if opened else '▶'} {label}({len(rows)}件)")

    def _on_click(self, item: QTreeWidgetItem, _col: int = 0):
        """見出しをクリックしたら、折りたたむ・開く。"""
        label = item.data(0, Qt.UserRole + 1)
        if label not in self._groups:
            return
        rows = self._groups[label][1]
        opened = rows[0].isHidden()
        (self.collapsed.discard if opened else self.collapsed.add)(label)
        if not opened and any(it is self.list.currentItem() for it in rows):
            self.list.setCurrentItem(None)  # 見えない登録を選んだままにしない
        self._set_open(label, opened)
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
        self.btn_edit.setEnabled(e is not None)
        if e is not None and not self._names_touched:
            # 同じ種類なら名前・サイズもそのまま使える。違う種類の名前は入れないのが安全
            self.cb_names.setChecked(e.key == self.key)

    def _accept_if_selected(self):
        if self.selected_entry() is not None and not self.manage:
            self.accept()

    # ---- 部品情報の編集 ----
    def _set_editing(self, on: bool):
        self.editing = on
        before = self.size()
        # 先に隠してから出す(一瞬でも両方が並ぶと、画面が縦に広がったままになる)
        (self.detail if on else self.editor).hide()
        (self.editor if on else self.detail).show()
        self.box.setTitle("登録の内容を編集" if on else "選んだ登録の内容")
        self.btn_edit.setVisible(not on)
        self.btn_save.setVisible(on)
        self.btn_discard.setVisible(on)
        self.btn_save.setDefault(on)
        for w in (self.list, self.ed_search, self.cb_kind):  # 直している間は、ほかの登録に移らない
            w.setEnabled(not on)
        self.btn_delete.setEnabled(not on and self.selected_entry() is not None)
        # 入力欄のほうが背が高いので、小さい画面では広がる。終わったら元の大きさに戻す
        self.box.layout().activate()
        self.layout().activate()
        if on:
            self._sizes = (before, self.size())
        elif before == self._sizes[1]:  # 編集中に手で大きさを変えていたら、そのまま
            self.resize(self._sizes[0])

    def _start_edit(self):
        e = self.selected_entry()
        if e is None or self.save is None:
            return
        self.editor.set_entry(e, self.suppliers)
        self._set_editing(True)
        self.editor.edits["value"].setFocus()

    def _end_edit(self):
        self._set_editing(False)
        self.list.setFocus()

    def _save_edit(self) -> bool:
        try:
            e = self.editor.result_entry()
        except ValueError as ex:
            QMessageBox.warning(self, "部品情報の編集", str(ex))
            return False
        if not self.save(e):  # 書けなければ、入力を残したまま続ける
            return False
        self._end_edit()
        if self.cb_kind.currentText() not in (ALL_KINDS, e.kind):
            self.cb_kind.setCurrentText(ALL_KINDS)  # 種類を変えたら、絞り込みで隠れないようにする
        self.refresh(e.id)
        return True

    def reject(self):
        """閉じる・Esc・×: 直した内容を保存していなければ確かめる。"""
        if self.editing and self.editor.is_changed():
            box = QMessageBox(QMessageBox.Question, "部品情報の編集",
                              "変更内容を保存していません。保存しますか?", QMessageBox.NoButton, self)
            b_save = box.addButton("保存", QMessageBox.AcceptRole)
            b_discard = box.addButton("変更内容を破棄", QMessageBox.DestructiveRole)
            b_back = box.addButton("編集に戻る", QMessageBox.RejectRole)
            box.setDefaultButton(b_save)
            box.setEscapeButton(b_back)
            box.exec()
            clicked = box.clickedButton()
            if clicked is not b_discard and not (clicked is b_save and self._save_edit()):
                return
        super().reject()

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
