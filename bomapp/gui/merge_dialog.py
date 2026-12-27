"""「ツール → 複数の部品リストを統合…」の画面。

統合する部品リスト(.kiitems)を選び、同じ基板が2つ以上のリストに入っていれば、どちらの内容を
使うか(または別の基板として両方入れるか)を選ぶ。もとのファイルは変えない。
統合した部品リストは merged() で取り出す(開くのはメインウィンドウ)。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QScrollArea, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.merge import (
    BoardRef, board_name, board_updated, find_same_boards, load_for_merge, merge_documents,
)
from ..core.project import EXTENSION, BomDocument

COL_MANUAL = 2


def _path_key(path) -> str:
    try:
        return str(Path(path).resolve()).lower()
    except OSError:
        return str(path).lower()


class MergeDialog(QDialog):
    def __init__(self, exclude_holes: bool, folder: str = "", parent=None):
        super().__init__(parent)
        self.exclude_holes = exclude_holes
        self.folder = folder  # 部品リストを選ぶ画面を開くフォルダ
        self.docs: list[BomDocument] = []
        self._groups: list[list[BoardRef]] = []
        self._combos: list[QComboBox] = []
        self._choices: dict[tuple, str | None] = {}  # 同じ基板の組 → 使う部品リスト(None は両方)
        self._no_manual: set[str] = set()  # 手で追加した部品を入れない部品リスト
        self.setWindowTitle("複数の部品リストを統合")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(780, 480)

        lay = QVBoxLayout(self)
        guide = QLabel("選んだ部品リストを全部合わせて、新しい部品リストを作ります。"
                       "もとの部品リストのファイルは変わりません。")
        guide.setWordWrap(True)
        lay.addWidget(guide)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["部品リスト", "基板", "手で追加した部品"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.list.setColumnWidth(0, 270)
        self.list.setColumnWidth(COL_MANUAL, 150)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.btn_add = QPushButton("部品リストを追加…")
        self.btn_add.clicked.connect(self._add_dialog)
        self.btn_remove = QPushButton("一覧から外す")
        self.btn_remove.clicked.connect(self._remove)
        row.addWidget(self.btn_add)
        row.addWidget(self.btn_remove)
        row.addStretch(1)
        lay.addLayout(row)

        self.box = QGroupBox("同じ基板が、2つ以上の部品リストに入っています")
        box_lay = QVBoxLayout(self.box)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        box_lay.addWidget(self.scroll)
        lay.addWidget(self.box, 1)

        self.lbl_result = QLabel()
        self.lbl_result.setWordWrap(True)
        lay.addWidget(self.lbl_result)
        bb = QDialogButtonBox()
        self.btn_ok = bb.addButton("統合する", QDialogButtonBox.AcceptRole)
        bb.addButton("キャンセル", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._refresh()

    # ---- 部品リストの追加・外す ----
    def _add_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "統合する部品リストを選ぶ(いくつでも)", self.folder,
            f"部品リスト (*{EXTENSION})")
        if paths:
            self.add_paths(paths)

    def add_paths(self, paths):
        failed = []
        for path in paths:
            if any(_path_key(path) == _path_key(d.path) for d in self.docs):
                continue  # もう一覧にある
            try:
                self.docs.append(load_for_merge(path))
            except Exception as ex:
                failed.append(f"{Path(path).name}: {ex}")
            else:
                self.folder = str(Path(path).parent)
        self._refresh()
        if failed:
            QMessageBox.warning(self, "開けない部品リストがあります", "\n\n".join(failed))

    def _remove(self):
        rows = {self.list.indexOfTopLevelItem(i) for i in self.list.selectedItems()}
        self.docs = [d for k, d in enumerate(self.docs) if k not in rows]
        self._refresh()

    # ---- 表示 ----
    def _refresh(self):
        self.list.blockSignals(True)
        self.list.clear()
        for doc in self.docs:
            names = "、".join(board_name(doc, i) for i in range(len(doc.sources))) or "(なし)"
            item = QTreeWidgetItem([Path(doc.path).name, names,
                                    f"{sum(m.count for m in doc.manual)} 個を入れる" if doc.manual else "なし"])
            item.setToolTip(0, doc.path)
            item.setToolTip(1, names)
            if doc.manual:
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(COL_MANUAL, Qt.Unchecked if doc.path in self._no_manual
                                   else Qt.Checked)
                item.setToolTip(COL_MANUAL, "\n".join(m.name + (f"({m.count}個)" if m.count > 1 else "") for m in doc.manual))
            self.list.addTopLevelItem(item)
        self.list.blockSignals(False)
        self._refresh_groups()
        self._update_buttons()
        self._update_result()

    def _group_key(self, group: list[BoardRef]) -> tuple:
        return tuple((self.docs[b.doc].path, b.source) for b in group)

    def _refresh_groups(self):
        """同じ基板の組ごとに、使う内容を選ぶ欄を出す。最初は、発注情報の更新が新しいほう。"""
        self._groups = find_same_boards(self.docs)
        self._combos = []
        body = QWidget()
        grid = QGridLayout(body)
        grid.setColumnStretch(1, 1)
        for r, group in enumerate(self._groups):
            combo = QComboBox()
            updated = [board_updated(self.docs[b.doc], b.source) for b in group]
            for b, u in zip(group, updated):
                doc = self.docs[b.doc]
                when = f"発注情報の更新 {u[:16].replace('T', ' ')}" if u else "発注情報の更新なし"
                combo.addItem(f"1つにまとめる: 「{Path(doc.path).name}」の内容を使う({when})", doc.path)
            combo.addItem("別の基板として、全部入れる(部品数もその分増えます)", None)
            key = self._group_key(group)
            if key in self._choices:  # 前に選んだもの
                paths = [combo.itemData(k) for k in range(combo.count())]
                combo.setCurrentIndex(paths.index(self._choices[key]))
            else:
                combo.setCurrentIndex(updated.index(max(updated)))
            combo.currentIndexChanged.connect(
                lambda _i, c=combo, k=key: self._on_choice(k, c.currentData()))
            first = group[0]
            grid.addWidget(QLabel(board_name(self.docs[first.doc], first.source)), r, 0)
            grid.addWidget(combo, r, 1)
            self._combos.append(combo)
        grid.setRowStretch(len(self._groups), 1)
        self.scroll.setWidget(body)
        self.box.setVisible(bool(self._groups))

    def _on_choice(self, key: tuple, path: str | None):
        self._choices[key] = path
        self._update_result()

    def _on_item_changed(self, item, column: int):
        if column != COL_MANUAL:
            return
        path = self.docs[self.list.indexOfTopLevelItem(item)].path
        if item.checkState(COL_MANUAL) == Qt.Checked:
            self._no_manual.discard(path)
        else:
            self._no_manual.add(path)
        self._update_result()

    def _update_buttons(self):
        self.btn_remove.setEnabled(bool(self.list.selectedItems()))
        self.btn_ok.setEnabled(len(self.docs) >= 2)

    def _update_result(self):
        if len(self.docs) < 2:
            self.lbl_result.setText("「部品リストを追加…」で、統合する部品リストを2つ以上選んでください。")
            return
        doc = self.merged()
        n = len(doc.target_parts(self.exclude_holes)) + sum(m.count for m in doc.manual)
        names = "、".join(s.name for s in doc.sources) or "なし"
        self.lbl_result.setText(f"統合後: 基板 {len(doc.sources)} 枚({names})、部品 {n} 個"
                                + (f"(うち非表示 {len(doc.hidden)} 個)" if doc.hidden else ""))

    # ---- 結果 ----
    def merged(self) -> BomDocument:
        skip: set[BoardRef] = set()
        for group, combo in zip(self._groups, self._combos):
            use = combo.currentData()
            if use is not None:
                skip.update(b for b in group if self.docs[b.doc].path != use)
        no_manual = {k for k, d in enumerate(self.docs) if d.path in self._no_manual}
        return merge_documents(self.docs, skip, no_manual)
