"""部品ライブラリの画面。

- RegisterDialog: 「この部品をライブラリに登録する」で、登録する内容を見せて確かめる。
- PickFromDbDialog: 「ライブラリから部品情報を入力」で、登録した部品を選ぶ(内容も見せる)。
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Callable

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton,
    QStackedWidget, QTableWidget, QTableWidgetItem,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.grouping import CATEGORY_LABELS
from ..core.models import part_no_left_behind
from ..core.partsdb import DbEntry, PartsDB
from ..core.suppliers import supplier_choices, supplier_name
from .theme import brush, set_style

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
        self.cb_supplier.currentIndexChanged.connect(self._on_supplier)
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

    def _on_supplier(self, _index: int):
        """秋月電子からほかのお店にしたら、販売コードを消す(書き直した販売コードは残す)。部品の一覧と同じ。"""
        ed = self.edits.get("part_no")
        if self.entry is not None and ed is not None and ed.text().strip() == self.entry.order.part_no \
                and part_no_left_behind(self.entry.order.supplier, self.cb_supplier.currentData() or ""):
            ed.clear()
        self.changed.emit()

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


def _show_product(it: QTreeWidgetItem, col: int, e: DbEntry):
    """一覧の「商品名」のマス(ユーザーの要望)。空なら、書き換えた名前を薄い色で出す
    (1.3.0 までは、お店の商品のタイトルが名前に入っていたため)。長い分は、マウスを合わせると出す。"""
    product = e.order.product_name
    name = e.order.name if e.order.name != e.value else ""
    it.setText(col, product or name)
    it.setForeground(col, brush("text" if product else "name_only"))
    it.setToolTip(col, product or (f"商品名は未入力です。名前: {name}" if name else ""))


def entry_changes(old: DbEntry, new: DbEntry) -> list[tuple[str, str, str]]:
    """上書きで変わる項目(項目の名前・今の内容・上書き後の内容)。空なら ""。"""
    rows = [(name, get(old) or "", get(new) or "") for name, get in EntryDetail.FIELDS]
    return [r for r in rows if r[1] != r[2]]


class OverwriteDialog(QDialog):
    """ライブラリの登録に上書きする前の確認。変わる項目だけを、今の内容と並べて見せる(ユーザーの要望)。"""

    def __init__(self, old: DbEntry, new: DbEntry, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ライブラリの登録に上書き")
        self.changes = entry_changes(old, new)
        self.resize(720, 200 + 40 * len(self.changes))
        lay = QVBoxLayout(self)
        name = old.order.product_name or old.display_name
        head = QLabel(f"{_date(old)} に登録した「{name}」に上書きします。\n"
                      + (f"次の {len(self.changes)} 項目が変わります。" if self.changes
                         else "内容は同じです。登録日だけが今日に変わります。"))
        head.setTextFormat(Qt.PlainText)
        head.setWordWrap(True)
        lay.addWidget(head)
        self.table = QTableWidget(len(self.changes), 3)
        self.table.setHorizontalHeaderLabels(["項目", "今の内容", "上書き後"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setColumnWidth(0, 110)
        for c in (1, 2):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.Stretch)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)  # 長い内容は折り返す
        for r, (label, before, after) in enumerate(self.changes):
            lost = bool(before) and after in ("", supplier_name(""))  # 発注先は、空だと「未設定」
            for c, text in enumerate((label, before or "(空)", after or "(空になります)")):
                it = QTableWidgetItem(text)
                it.setToolTip(text)
                it.setForeground(brush("danger" if c == 2 and lost else "text"))
                self.table.setItem(r, c, it)
        self.table.setVisible(bool(self.changes))
        lay.addWidget(self.table, 1)
        lay.addWidget(QLabel("上書きすると、元の内容には戻せません。"))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("上書きする")
        bb.button(QDialogButtonBox.Cancel).setText("戻る")
        bb.button(QDialogButtonBox.Ok).setAutoDefault(False)
        bb.button(QDialogButtonBox.Cancel).setDefault(True)  # Enter で誤って上書きしない
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class RegisterDialog(QDialog):
    """「この部品をライブラリに登録する」: 登録する内容を見せて、確かめてから登録する。
    メモはここで書き換えられる(ユーザーの要望)。結果は note()。部品リストのほうのメモは変えない。
    同じ種類の登録がすでにあれば、新しく足すか、選んだ1つに上書きするかを選べる(1.8.0、ユーザーの要望)。
    上書きする登録は overwrite()。"""

    def __init__(self, entry: DbEntry, target: str, same_kind: list[DbEntry], db_path: str,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("この部品をライブラリに登録する")
        self.entry = entry
        self.same_kind = list(same_kind)
        self.resize(740 if same_kind else 560, 760 if same_kind else 560)
        lay = QVBoxLayout(self)
        head = QLabel(f"{target} の情報を、部品ライブラリに登録します。\n"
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
                          "登録されています。")
            note.setWordWrap(True)
            set_style(note, "color: @warn;")
            lay.addWidget(note)
            self.rb_new = QRadioButton("新しい登録として追加する")
            self.rb_over = QRadioButton("すでにある登録に上書きする(下の一覧から1つ選びます)")
            self.rb_new.setChecked(True)
            lay.addWidget(self.rb_new)
            lay.addWidget(self.rb_over)
            lst = self.lst_same = QTreeWidget()
            lst.setHeaderLabels(["商品名", "発注先", "販売コード", "単価", "メモ", "登録日"])
            lst.setRootIsDecorated(False)
            lst.setSelectionMode(QAbstractItemView.NoSelection)
            lst.setMaximumHeight(120)
            for e in same_kind:
                it = QTreeWidgetItem(["", supplier_name(e.order.supplier), e.order.part_no,
                                      _price(e), e.order.note, _date(e)])
                _show_product(it, 0, e)
                it.setToolTip(4, e.order.note)
                lst.addTopLevelItem(it)
            for c, wdt in {1: 80, 2: 90, 3: 60, 4: 120, 5: 135}.items():
                lst.setColumnWidth(c, wdt)
            lst.header().setStretchLastSection(False)
            lst.header().setSectionResizeMode(0, QHeaderView.Stretch)
            lst.itemSelectionChanged.connect(self._update_ok)
            self.rb_over.toggled.connect(self._on_mode)
            lay.addWidget(lst)

        where = QLabel(f"部品ライブラリ: {db_path}")
        where.setWordWrap(True)
        set_style(where, "color: @hint; font-size: 11px;")
        lay.addWidget(where)

        row = QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 8)
        row.addWidget(QLabel("メモ:"))
        self.ed_note = QLineEdit(entry.order.note)
        self.ed_note.setPlaceholderText("ライブラリに残すメモ(空でもかまいません)")
        self.ed_note.setClearButtonEnabled(True)
        row.addWidget(self.ed_note, 1)
        lay.addLayout(row)
        lay.addStretch(1)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.btn_ok = bb.button(QDialogButtonBox.Ok)
        self.btn_ok.setText("登録する")
        bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def note(self) -> str:
        return self.ed_note.text().strip()

    def overwrite(self) -> DbEntry | None:
        """上書きする登録。新しい登録として足すとき・まだ選んでいないときは None。"""
        if not self.same_kind or not self.rb_over.isChecked():
            return None
        items = self.lst_same.selectedItems()
        return self.same_kind[self.lst_same.indexOfTopLevelItem(items[0])] if items else None

    def _on_mode(self, over: bool):
        """「上書きする」のときだけ、一覧の登録を選べる。1件しかなければ、それを選んでおく。"""
        self.lst_same.setSelectionMode(
            QAbstractItemView.SingleSelection if over else QAbstractItemView.NoSelection)
        self.lst_same.clearSelection()
        if over and len(self.same_kind) == 1:
            self.lst_same.topLevelItem(0).setSelected(True)
        self._update_ok()

    def _update_ok(self):
        over = self.rb_over.isChecked()
        self.btn_ok.setText("変更点を確認…" if over else "登録する")
        self.btn_ok.setEnabled(not over or self.overwrite() is not None)

    def accept(self):
        if self.same_kind and self.rb_over.isChecked():
            e = self.overwrite()
            if e is None:
                return
            new = replace(self.entry, order=replace(self.entry.order, note=self.note()))
            if not OverwriteDialog(e, new, self).exec():
                return
        super().accept()


class ChooseEntryDialog(QDialog):
    """「部品リストを部品ライブラリから一括で反映する」で、候補が2件以上ある部品に、どれを入れるかを聞く
    (部品の種類ごとに1回。ユーザーの要望)。

    閉じ方は exec() の戻り値: Accepted=選んだ登録(entry())を入れる、SKIP=この部品には入れない、
    Rejected=一括の反映をやめる(何も変えない)。
    """
    SKIP = 2

    def __init__(self, target: str, what: str, entries: list[DbEntry], number: int, total: int,
                 parent=None):
        super().__init__(parent)
        self.entries = list(entries)
        self.setWindowTitle(f"部品ライブラリから一括で反映({number} / {total})")
        self.resize(820, 680)
        lay = QVBoxLayout(self)
        head = QLabel(f"{what}\n{target}")
        head.setTextFormat(Qt.PlainText)
        head.setWordWrap(True)
        head.setStyleSheet("font-weight: bold;")
        lay.addWidget(head)
        lay.addWidget(QLabel(f"この部品の登録が {len(entries)} 件あります。入れる登録を選んでください。"))

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["商品名", "発注先", "販売コード", "単価", "メモ", "登録日"])
        self.list.setRootIsDecorated(False)
        for e in entries:
            it = QTreeWidgetItem(["", supplier_name(e.order.supplier), e.order.part_no,
                                  _price(e), e.order.note, _date(e)])
            _show_product(it, 0, e)
            it.setToolTip(4, e.order.note)
            self.list.addTopLevelItem(it)
        for c, wdt in {1: 90, 2: 100, 3: 70, 4: 150, 5: 135}.items():
            self.list.setColumnWidth(c, wdt)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.setMinimumHeight(190)  # 下の内容が長くても、数件は見えるように(ユーザーの要望)
        lay.addWidget(self.list, 1)

        box = QGroupBox("選んだ登録の内容")
        bl = QVBoxLayout(box)
        self.detail = EntryDetail()
        bl.addWidget(self.detail)
        lay.addWidget(box)

        row = QHBoxLayout()
        cancel = QPushButton("一括の反映をやめる")
        cancel.setToolTip("ここまでに選んだものも入れずに、部品リストを変えないで閉じます")
        cancel.clicked.connect(self.reject)
        skip = QPushButton("この部品には入れない")
        skip.clicked.connect(lambda: self.done(self.SKIP))
        ok = QPushButton("この内容を入れる")
        ok.clicked.connect(self.accept)
        for b in (cancel, skip):
            b.setAutoDefault(False)
        ok.setDefault(True)
        row.addWidget(cancel)
        row.addStretch(1)
        row.addWidget(skip)
        row.addWidget(ok)
        lay.addLayout(row)

        self.list.currentItemChanged.connect(lambda *_: self.detail.show_entry(self.entry()))
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        self.list.setCurrentItem(self.list.topLevelItem(0))  # 最初は、いちばん新しい登録

    def entry(self) -> DbEntry:
        return self.entries[max(0, self.list.indexOfTopLevelItem(self.list.currentItem()))]


class _EntryList(QTreeWidget):
    """登録の一覧。見出しをすばやく続けて押しても、押すたびに開閉する(部品の一覧の BomTree と同じ)。"""

    def mouseDoubleClickEvent(self, e):
        item = self.itemAt(e.position().toPoint())
        if item is not None and not item.data(0, Qt.UserRole):  # 見出し(登録の ID がない)
            self.mousePressEvent(e)  # ダブルクリックにすると itemClicked が出ない
            return
        super().mouseDoubleClickEvent(e)


class PickFromDbDialog(QDialog):
    """「ライブラリから部品情報を入力」: 登録した部品を選び、その情報を選んだ部品に入れる。

    同じ部品(値とフットプリントが同じ)の登録を上に、ほかの登録もその下に全部、種類(抵抗・コンデンサー
    など)ごとの見出しを付けて出す(ユーザーの要望)。見出しを押すと折りたためる。
    種類と検索欄で絞り込める。選んだ登録の中身は下に表示する。
    delete: 登録を部品ライブラリから消す関数(消したら True)。

    manage=True のときは「ツール → 部品ライブラリを開く」として使う: 登録を確かめて、直すか削除するだけで、
    部品には入れない(「この内容を入れる」「名前・サイズも入れる」は出さない)。
    save: 直した登録を書き込む関数(書けたら True)。「部品情報の編集」で使う(ユーザーの要望)。
    suppliers: 発注先の選択肢(設定の「発注先の一覧」)。
    open_folder: 右上の「フォルダを開く」。渡すと、右上に「場所を設定」と並べて出す(ユーザーの指定)。
    「場所を設定」を押すと CHANGE_PLACE で閉じるので、呼んだほうで場所を決めて開き直す。
    kind: 選んだ部品の種類。最初はこの種類に絞り込む(ユーザーの要望)。登録がない種類なら「すべて」。
    """

    CHANGE_PLACE = 2  # exec() の戻り値: 部品ライブラリの場所を変える
    COLS = ["値", "サイズ", "商品名", "発注先", "販売コード", "単価", "メモ", "登録日"]

    def __init__(self, db: PartsDB, key: str, target: str,
                 delete: Callable[[DbEntry], bool], parent=None, manage: bool = False,
                 save: Callable[[DbEntry], bool] | None = None, suppliers: list[str] | None = None,
                 kind: str = "", open_folder: Callable[[], None] | None = None):
        super().__init__(parent)
        self.manage = manage
        self.kind = kind
        self.setWindowTitle("部品ライブラリ" if manage else "ライブラリから部品情報を入力")
        self.resize(1000, 780 if manage else 740)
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
            head = QLabel("部品ライブラリに登録した部品です。選ぶと、下に内容が出ます。\n"
                          "「部品情報の編集」で内容を直せます。不要な登録は「ライブラリから削除」で消せます。")
        else:
            head = QLabel(f"部品ライブラリから登録を選ぶと、その情報を {target} に入れます。")
        head.setWordWrap(True)
        top, texts, self.place_buttons = QHBoxLayout(), QVBoxLayout(), []
        texts.addWidget(head)
        if manage:
            where = QLabel(f"部品ライブラリ: {db.path}")
            where.setWordWrap(True)
            set_style(where, "color: @hint; font-size: 11px;")
            texts.addWidget(where)
        top.addLayout(texts, 1)
        if open_folder is not None:
            b_place = QPushButton("場所を設定…")
            b_place.setToolTip("部品ライブラリの場所を変えます(Google ドライブの部品ライブラリに参加する・"
                               "このパソコンだけで使う など)")
            b_place.clicked.connect(lambda: self.done(self.CHANGE_PLACE))
            b_folder = QPushButton("フォルダを開く")
            b_folder.setToolTip("部品ライブラリのファイルがあるフォルダを、エクスプローラーで開きます")
            b_folder.clicked.connect(lambda: open_folder())
            self.place_buttons = [b_place, b_folder]
            side = QVBoxLayout()
            for b in self.place_buttons:
                b.setAutoDefault(False)
                side.addWidget(b)
            top.addSpacing(12)
            top.addLayout(side)
        lay.addLayout(top)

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

        self.list = _EntryList()
        self.list.setHeaderLabels(self.COLS)
        self.list.setRootIsDecorated(False)
        self.list.setIndentation(0)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.header().setStretchLastSection(False)  # 余った幅は商品名に
        self.list.header().setSectionResizeMode(2, QHeaderView.Stretch)
        for c, wdt in {0: 140, 1: 70, 3: 90, 4: 110, 5: 70, 6: 150, 7: 135}.items():
            self.list.setColumnWidth(c, wdt)
        self.list.itemSelectionChanged.connect(self._on_select)
        self.list.itemClicked.connect(self._on_click)
        self.list.itemDoubleClicked.connect(lambda it, _: it.data(0, Qt.UserRole) and self._accept_if_selected())
        self.lbl_empty = QLabel("まだ登録された部品がありません。\n\n"
                                "部品を選んで「この部品をライブラリに登録する」を押すと、ここに入ります。")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        set_style(self.lbl_empty, "QLabel { color: @sub; background: @base; border: 1px solid @border; }")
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
        self.btn_delete = QPushButton("ライブラリから削除")
        self.btn_delete.setToolTip("選んだ登録を、部品ライブラリから消します")
        self.btn_delete.clicked.connect(self._delete)
        bottom.addWidget(self.btn_delete)
        self.btn_edit = QPushButton("部品情報の編集")
        self.btn_edit.setToolTip("選んだ登録の内容を書き換えます")
        self.btn_edit.clicked.connect(self._start_edit)
        self.btn_url = QPushButton("URLを開く")  # 部品情報の編集の右隣(ユーザーの指定)
        self.btn_url.setToolTip("選んだ登録のURLを、ブラウザで開きます")
        self.btn_url.clicked.connect(self._open_url)
        self.btn_save = QPushButton("保存")
        self.btn_save.setToolTip("書き換えた内容を、部品ライブラリに保存します")
        self.btn_save.clicked.connect(self._save_edit)
        self.btn_discard = QPushButton("変更内容を破棄")
        self.btn_discard.setToolTip("書き換えた内容を捨てて、元の内容に戻します")
        self.btn_discard.clicked.connect(self._end_edit)
        for b in (self.btn_edit, self.btn_url, self.btn_save, self.btn_discard):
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
            self.btn_url.show()
            # 検索欄で Enter を押しても、削除や「閉じる」が動かないようにする
            for b in (self.btn_delete, self.btn_edit, self.btn_url, self.btn_discard, self.bb.button(QDialogButtonBox.Cancel)):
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
            head.setBackground(0, brush("cat"))
            head.setForeground(0, brush("cat_text"))
            rows: list[QTreeWidgetItem] = []
            self._groups[label] = (head, rows)
            for e in group:
                it = QTreeWidgetItem([e.value, e.display_size, "", supplier_name(e.order.supplier),
                                      e.order.part_no, _price(e), e.order.note, _date(e)])
                it.setData(0, Qt.UserRole, e.id)
                it.setToolTip(0, e.footprint)
                for c in range(len(self.COLS)):
                    it.setForeground(c, brush("text"))
                    if label == SAME_HEAD:
                        it.setBackground(c, brush("row_same"))
                _show_product(it, self.COLS.index("商品名"), e)
                it.setToolTip(self.COLS.index("メモ"), e.order.note)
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
        self.btn_url.setEnabled(self._web_url().isValid())
        if e is not None and not self._names_touched:
            # 同じ種類なら名前・サイズもそのまま使える。違う種類の名前は入れないのが安全
            self.cb_names.setChecked(e.key == self.key)

    def _web_url(self) -> QUrl:
        """選んだ登録のURL。ホームページのURLでなければ空(共有のデータなので、ファイルなどは開かない)。"""
        e = self.selected_entry()
        url = QUrl.fromUserInput(e.order.url.strip()) if e is not None and e.order.url.strip() else QUrl()
        return url if url.scheme() in ("http", "https") else QUrl()

    def _open_url(self):
        url = self._web_url()
        if url.isValid():
            QDesktopServices.openUrl(url)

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
        self.btn_url.setVisible(not on)
        self.btn_save.setVisible(on)
        self.btn_discard.setVisible(on)
        self.btn_save.setDefault(on)
        for w in (self.list, self.ed_search, self.cb_kind, *self.place_buttons):  # 直している間は、ほかの登録に移らない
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
            self, "ライブラリから削除",
            f"次の登録を、部品ライブラリから削除しますか?\n\n"
            f"  値: {e.value}   サイズ: {e.display_size or '-'}\n"
            f"  名前: {e.display_name}\n"
            f"  発注先: {sup}   販売コード: {e.order.part_no or '-'}\n"
            f"  登録日: {_date(e)}\n\n"
            "削除すると元に戻せません。\n"
            "(部品の一覧にすでに入れた内容は消えません)",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes and self.delete(e):
            self.refresh()
