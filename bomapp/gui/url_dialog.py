"""「商品のURLを入力する」(右の詳細パネルのボタンと、行の右クリック)で開く画面。

入力したURLは、選んでいる部品の「URL」の欄に入れる。入れたあとの処理(発注先を決める・
秋月電子や DigiKey から読む)は、表の「URL」に入力したときと同じ(MainWindow.input_url)。
"""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout
from .theme import set_style

# 説明の文はユーザーの指定
GUIDE = ("選択中の部品のURLを入力してください。\n"
         "複数のWebサイトでは、表のいくつかの項目が自動で入力されます。"
         "(Webサイトによって入力される項目は異なります)\n"
         "例：秋月電子のWebサイト→発注先・販売コード・単価が自動で入力される")


class UrlInputDialog(QDialog):
    def __init__(self, part: str, url: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("商品のURLを入力")
        self.setMinimumWidth(700)
        lay = QVBoxLayout(self)
        guide = QLabel(GUIDE)
        guide.setWordWrap(True)
        lay.addWidget(guide)
        target = QLabel(f"選択中の部品: {part}")
        target.setWordWrap(True)
        set_style(target, "color: @hint;")
        lay.addWidget(target)
        self.ed_url = QLineEdit(url)
        self.ed_url.setPlaceholderText("https://")
        self.ed_url.selectAll()  # もう入っていれば、貼り付けるだけで置き換わるように
        lay.addWidget(self.ed_url)

        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText("入力する")
        self.bb.button(QDialogButtonBox.Cancel).setText("キャンセル")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self.ed_url.textChanged.connect(self._update_ok)
        self._update_ok()
        self.ed_url.setFocus()

    def _update_ok(self):
        self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(self.url()))

    def url(self) -> str:
        return self.ed_url.text().strip()
