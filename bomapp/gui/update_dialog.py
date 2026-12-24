"""アップデートの画面(「設定 → ソフトの更新の確認」と、起動したときのお知らせ)。"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from .. import APP_NAME, APP_VERSION
from ..core import updater


class UpdateRelay(QObject):
    """別のスレッドの結果を、画面のスレッドに戻す。"""
    checked = Signal(object, object, bool)  # Release | None, エラーの文 | None, 手で確かめたか
    progress = Signal(int, int)
    downloaded = Signal(object, object)     # ファイル | None, エラーの文 | None


class UpdateDialog(QDialog):
    """新しい版のお知らせ。「更新する」でダウンロードし、終わったら ready を出す。"""
    ready = Signal(object)   # ダウンロードしたインストーラー
    skipped = Signal(str)    # 「この版は知らせない」
    autoCheckChanged = Signal(bool)

    def __init__(self, rel: updater.Release, auto_check: bool, can_install: bool, parent=None):
        super().__init__(parent)
        self.rel = rel
        self._cancel = threading.Event()
        self._busy = False
        self.setWindowTitle(f"{APP_NAME} の更新")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(520, 380)
        lay = QVBoxLayout(self)
        head = QLabel(f"新しい {APP_NAME} {rel.version} があります(いまは {APP_VERSION})。")
        head.setTextFormat(Qt.PlainText)
        lay.addWidget(head)
        notes = QPlainTextEdit(rel.notes.strip() or "(変更の説明はありません)")
        notes.setReadOnly(True)
        lay.addWidget(notes, 1)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        lay.addWidget(self.info)
        self.bar = QProgressBar()
        self.bar.hide()
        lay.addWidget(self.bar)
        auto = QCheckBox("起動したときに、新しい版があるか確かめる")
        auto.setChecked(auto_check)
        auto.toggled.connect(self.autoCheckChanged)
        lay.addWidget(auto)
        row = QHBoxLayout()
        self.btn_skip = QPushButton("この版は知らせない")
        self.btn_skip.clicked.connect(self._skip)
        self.btn_later = QPushButton("あとで")
        self.btn_later.clicked.connect(self.reject)
        self.can_install = can_install and rel.installable
        self.btn_go = QPushButton("更新する" if self.can_install else "ダウンロードのページを開く")
        self.btn_go.setDefault(True)
        self.btn_go.clicked.connect(self._go)
        row.addWidget(self.btn_skip)
        row.addStretch(1)
        row.addWidget(self.btn_later)
        row.addWidget(self.btn_go)
        lay.addLayout(row)
        if self.can_install:
            self.info.setText("「更新する」を押すと、ダウンロードしたあとで KiItems を閉じて入れ替え、もう一度起動します。"
                              "部品リスト・設定・部品データベースはそのまま残ります。")
        self.relay = UpdateRelay(self)
        self.relay.progress.connect(self._on_progress)
        self.relay.downloaded.connect(self._on_downloaded)

    def _skip(self):
        self.skipped.emit(self.rel.version)
        self.reject()

    def _go(self):
        if not self.can_install:
            QDesktopServices.openUrl(QUrl(self.rel.page))
            self.accept()
            return
        self._busy = True
        self._cancel.clear()
        self.btn_go.setEnabled(False)
        self.btn_skip.setEnabled(False)
        self.btn_later.setText("やめる")
        self.info.setText("ダウンロードしています…")
        self.bar.setRange(0, 0)
        self.bar.show()
        relay, rel, cancel = self.relay, self.rel, self._cancel

        def send(signal, *args):
            try:
                signal.emit(*args)
            except RuntimeError:
                pass  # 画面がもう閉じられている

        def run():
            try:
                folder = Path(tempfile.mkdtemp(prefix=updater.TEMP_PREFIX))
                path = updater.download(rel, folder, lambda d, t: send(relay.progress, d, t), cancel.is_set)
                send(relay.downloaded, path, None)
            except Exception as ex:
                send(relay.downloaded, None, str(ex))

        threading.Thread(target=run, daemon=True).start()

    def _on_progress(self, done: int, total: int):
        if total > 0:
            self.bar.setRange(0, 1000)
            self.bar.setValue(min(1000, done * 1000 // total))

    def _on_downloaded(self, path, error):
        self._busy = False
        if self._cancel.is_set():
            return
        self.bar.hide()
        self.btn_go.setEnabled(True)
        self.btn_skip.setEnabled(True)
        self.btn_later.setText("あとで")
        if error:
            self.info.setText("更新できませんでした。")
            QMessageBox.warning(self, "更新できません", error)
            return
        self.info.setText("ダウンロードしました。")
        self.ready.emit(path)

    def done(self, result):
        self._cancel.set()
        super().done(result)
