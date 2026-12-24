"""「設定 → 共有の設定」: 共有モードで使う名前と、チームの共有フォルダ。

- 名前: Google ドライブの部品リストを何人かで編集するとき、ほかの人に見える名前
- チームの共有フォルダ: 部品データベースと発注先の一覧を、ここに置いてメンバーで共有する
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)

GUIDE = (
    "<b>部品リストの共有</b>: 部品リスト(.kiitems)を Google ドライブ(パソコン版)のフォルダに保存すると、"
    "自動で<b>共有モード</b>になり、何人かで同時に編集できます。編集は自動で保存され、"
    "ほかの人の編集や選んでいる場所も、数秒〜1分ほどで画面に出ます。<br><br>"
    "<b>チームの共有フォルダ</b>: ここに部品データベース(parts_db.json)と発注先の一覧を置き、"
    "メンバーで共有します。Google ドライブで共有しているフォルダを選んでください。"
    "空にすると、共有せずに自分のパソコンの設定を使います。"
)


class ShareDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("共有の設定")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(600, 0)
        lay = QVBoxLayout(self)
        guide = QLabel(GUIDE)
        guide.setWordWrap(True)
        guide.setTextFormat(Qt.RichText)
        lay.addWidget(guide)

        form = QFormLayout()
        self.ed_name = QLineEdit(settings.user_name)
        self.ed_name.setPlaceholderText("例: 山田")
        form.addRow("あなたの名前:", self.ed_name)
        self.ed_team = QLineEdit(settings.team_dir)
        self.ed_team.setPlaceholderText("例: G:\\マイドライブ\\Lightus\\KiItems")
        browse = QPushButton("参照…")
        browse.clicked.connect(self._browse)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.ed_team, 1)
        h.addWidget(browse)
        form.addRow("チームの共有フォルダ:", row)
        lay.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "チームの共有フォルダを選ぶ", self.ed_team.text())
        if d:
            self.ed_team.setText(d)

    def user_name(self) -> str:
        return self.ed_name.text().strip()

    def team_dir(self) -> str:
        return self.ed_team.text().strip()
