"""「設定 → DigiKey API の設定」: Client ID・Client Secret などを入れる画面。

入れた値は %APPDATA%\\KiItems\\settings.json に保存する(このパソコンのこのユーザーだけ)。
「接続を確かめる」で、アクセストークンをもらえるかを試す。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QVBoxLayout,
)

from ..core.digikey import DigiKeyClient, DigiKeyError

GUIDE = (
    "DigiKey の商品ページのURLを表の「URL」に入れると、DigiKey の API で商品名・DigiKey 品番・単価を"
    "読み込みます。使うには、DigiKey の開発者サイトで自分のアプリを登録して、"
    "Client ID と Client Secret をもらってください。<br>"
    '<a href="https://developer.digikey.com/">https://developer.digikey.com/</a>'
    "(My DigiKey のアカウントでログイン → Organization を作る → Production App を作る。"
    "API は Product Information V4 を選ぶ)<br>"
    "Client Secret はパスワードと同じです。ほかの人に見せたり、配ったりしないでください。"
)


class DigiKeyDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("DigiKey API の設定")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(560, 0)

        lay = QVBoxLayout(self)
        guide = QLabel(GUIDE)
        guide.setWordWrap(True)
        guide.setOpenExternalLinks(True)
        guide.setTextFormat(Qt.RichText)
        lay.addWidget(guide)

        form = QFormLayout()
        self.ed_id = QLineEdit(settings.digikey_client_id)
        self.ed_secret = QLineEdit(settings.digikey_client_secret)
        self.ed_secret.setEchoMode(QLineEdit.Password)  # 画面に出さない
        self.ed_account = QLineEdit(settings.digikey_account_id)
        self.ed_account.setPlaceholderText("ふつうは空のまま(エラーで求められたときだけ)")
        self.cb_sandbox = QCheckBox("試し用(Sandbox)の API を使う")
        self.cb_sandbox.setChecked(bool(settings.digikey_sandbox))
        self.cb_sandbox.setToolTip("開発者サイトで Sandbox App を作ったときだけ。値段などが本物と違うことがあります")
        form.addRow("Client ID:", self.ed_id)
        form.addRow("Client Secret:", self.ed_secret)
        form.addRow("Account ID:", self.ed_account)
        form.addRow("", self.cb_sandbox)
        lay.addLayout(form)

        self.btn_test = QPushButton("接続を確かめる")
        self.btn_test.clicked.connect(self._test)
        lay.addWidget(self.btn_test, 0, Qt.AlignLeft)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def client(self) -> DigiKeyClient:
        return DigiKeyClient(self.ed_id.text(), self.ed_secret.text(), self.ed_account.text(),
                             self.cb_sandbox.isChecked())

    def _test(self):
        """アクセストークンをもらえるかを試す(商品の問い合わせはしない)。"""
        self.btn_test.setEnabled(False)
        self.setCursor(Qt.WaitCursor)
        try:
            self.client().token()
        except DigiKeyError as ex:
            QMessageBox.warning(self, "DigiKey API", f"接続できませんでした。\n{ex}")
        else:
            QMessageBox.information(self, "DigiKey API", "接続できました。この設定で使えます。")
        finally:
            self.unsetCursor()
            self.btn_test.setEnabled(True)

    def _save(self):
        s = self.settings
        s.digikey_client_id = self.ed_id.text().strip()
        s.digikey_client_secret = self.ed_secret.text().strip()
        s.digikey_account_id = self.ed_account.text().strip()
        s.digikey_sandbox = self.cb_sandbox.isChecked()
        s.save()
        self.accept()
