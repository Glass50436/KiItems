"""「基板を編集」(ツールバーと「ツール」メニュー): 部品リストに入れた回路図PDF(基板)を
別ウィンドウで一覧にし、追加・名前(基板名)の変更・更新・プレビュー・PDFの保存先を参照・削除 を行う。
行の右クリックのメニューにも同じ項目がある。

開いたまま作業できる(モードレス)。部品リストが変わったら(戻る・進む・別の部品リストを開く)
メインウィンドウの _update_actions から refresh() で出し直す。
実際の処理はメインウィンドウの関数で行う(「戻る」の記録もそちら)。この画面は一覧を出し直すだけ。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt

from ..core.pdf_extract import is_bom_target
from ..core.pdf_paths import is_located
from .pdf_preview import show_in_folder
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QMenu, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)


class SourcesDialog(QDialog):
    def __init__(self, win, parent=None):
        super().__init__(parent or win)
        self.win = win
        self.setWindowTitle("基板の一覧")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setAttribute(Qt.WA_DeleteOnClose)  # 閉じたら消す(次に開くときは作り直す)
        self.setModal(False)
        self.resize(760, 360)

        lay = QVBoxLayout(self)
        self.lbl_info = QLabel()
        lay.addWidget(self.lbl_info)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["名前(基板名)", "部品数", "回路図のPDF(ファイル名)"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.header().setSectionResizeMode(2, QHeaderView.Stretch)
        self.list.setColumnWidth(0, 160)
        self.list.setColumnWidth(1, 70)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.itemDoubleClicked.connect(lambda *_: self._rename())
        # 行の右クリック: 下のボタンと同じ項目のメニュー
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        lay.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.btn_add = QPushButton("回路図を追加…")
        self.btn_add.clicked.connect(self._add)
        self.btn_rename = QPushButton("名前を変更…")
        self.btn_rename.setToolTip("基板名を変えます。2枚以上のときは、リファレンスの前の"
                                   "「基板名:」も変わります")
        self.btn_rename.clicked.connect(self._rename)
        self.btn_update = QPushButton("更新…")
        self.btn_update.setToolTip("出し直した回路図PDFを選んで、増えた部品・消えた部品・"
                                   "変わった部品を取り込みます")
        self.btn_update.clicked.connect(self._update_pdf)
        self.btn_preview = QPushButton("プレビュー")
        self.btn_preview.clicked.connect(self._preview)
        # プレビューのウィンドウにあるものと同じ(エクスプローラーでPDFを選んだ状態でフォルダを開く)
        self.btn_folder = QPushButton("PDFの保存先を参照")
        self.btn_folder.setToolTip("このPDFが保存されているフォルダを開き、ファイルを選んだ状態にします")
        self.btn_folder.clicked.connect(self._show_in_folder)
        self.btn_remove = QPushButton("削除…")
        self.btn_remove.setToolTip("この基板を部品リストから削除します"
                                   "(PDFのファイルそのものは消えません。Ctrl+Z で戻せます)")
        self.btn_remove.clicked.connect(self._remove)
        for b in (self.btn_add, self.btn_rename, self.btn_update, self.btn_preview, self.btn_folder,
                  self.btn_remove):
            row.addWidget(b)
        row.addStretch(1)
        close = QPushButton("閉じる")
        close.clicked.connect(self.close)
        row.addWidget(close)
        lay.addLayout(row)
        self.refresh()

    # ---- 一覧 ----
    def refresh(self, select: int | None = None):
        current = self._index() if select is None else select
        self.list.clear()
        doc = self.win.doc
        holes = self.win.settings.exclude_mounting_holes
        sources = doc.sources if doc is not None else []
        for i, s in enumerate(sources):
            # 部品数は一覧に出る部品(電源記号などを除く。取り付け穴は設定どおり)
            n = sum(1 for p in s.parts if is_bom_target(p, holes))
            item = QTreeWidgetItem([s.name, str(n),
                                    Path(s.pdf).name if s.pdf else "(場所が分かりません)"])
            item.setData(0, Qt.UserRole, i)
            item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            item.setToolTip(2, s.pdf)  # 場所はマウスを合わせると出る
            self.list.addTopLevelItem(item)
        if sources:
            self.lbl_info.setText(
                "この部品リストに入れた回路図(基板)です。\n"
                "2枚以上あるときは、部品のリファレンスの前に基板名が付きます(例: main基板:R1)。")
        else:
            self.lbl_info.setText("この部品リストには、まだ回路図が入っていません。\n"
                                  "「回路図を追加…」で追加できます。")
        n = self.list.topLevelItemCount()
        if n:
            self.list.setCurrentItem(self.list.topLevelItem(min(max(current or 0, 0), n - 1)))
        self._update_buttons()

    def _index(self) -> int | None:
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole) if item is not None else None

    def _update_buttons(self):
        has = self._index() is not None
        self.btn_add.setEnabled(self.win.doc is not None)
        for b in (self.btn_rename, self.btn_update, self.btn_preview, self.btn_folder,
                  self.btn_remove):
            b.setEnabled(has)
        if has:
            pdf = self.win.doc.sources[self._index()].pdf
            exists = is_located(pdf) and Path(pdf).exists()
            self.btn_preview.setEnabled(exists)
            self.btn_folder.setEnabled(exists)
            self.btn_folder.setToolTip("このPDFが保存されているフォルダを開き、ファイルを選んだ状態にします"
                                       + (f"\n{pdf}" if pdf else ""))

    def _context_menu(self, pos):
        """行の右クリック: その行を選んで、下のボタンと同じ項目を出す。"""
        item = self.list.itemAt(pos)
        menu = QMenu(self)
        if item is not None:
            self.list.setCurrentItem(item)
            for b in (self.btn_rename, self.btn_update, self.btn_preview, self.btn_folder):
                a = menu.addAction(b.text(), b.click)
                a.setEnabled(b.isEnabled())
            menu.addSeparator()
            a = menu.addAction(self.btn_remove.text(), self.btn_remove.click)
            a.setEnabled(self.btn_remove.isEnabled())
            menu.addSeparator()
        a = menu.addAction(self.btn_add.text(), self.btn_add.click)
        a.setEnabled(self.btn_add.isEnabled())
        menu.exec(self.list.viewport().mapToGlobal(pos))

    # ---- ボタン ----
    # 処理のあとはメインウィンドウの _update_actions からも refresh() されるが、
    # 選んでいる行を保つため、ここでも選ぶ行を指定して出し直す
    def _add(self):
        if self.win.doc is None:
            return
        before = len(self.win.doc.sources)
        self.win.add_pdf_dialog(self)
        self.refresh(select=len(self.win.doc.sources) - 1 if len(self.win.doc.sources) > before
                     else None)

    def _rename(self):
        i = self._index()
        if i is not None:
            self.win.rename_source(i, self)
            self.refresh(select=i)

    def _update_pdf(self):
        i = self._index()
        if i is not None:
            self.win.update_from_pdf_dialog(i, self)
            self.refresh(select=i)

    def _preview(self):
        i = self._index()
        if i is not None:
            self.win.preview_pdf(i)

    def _show_in_folder(self):
        i = self._index()
        if i is not None and is_located(self.win.doc.sources[i].pdf):
            show_in_folder(Path(self.win.doc.sources[i].pdf), self)

    def _remove(self):
        i = self._index()
        if i is not None:
            self.win.remove_source(i, self)
            self.refresh(select=i)
