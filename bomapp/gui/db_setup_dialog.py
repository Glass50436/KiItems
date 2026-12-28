"""部品ライブラリの場所を決める画面(部品ライブラリの画面の「場所を設定」と、初めて起動したとき)。

アプリを入れたばかりの人は、部品ライブラリの場所が決まっていない(ユーザーの要望)。
ここで、Google ドライブにあるチームの部品ライブラリに参加するか、このパソコンだけで使うかを選ぶ。
選んだ結果は choice()(JOIN / NEW / LOCAL / FILE / LATER)。実際の設定はメインウィンドウが行う。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout
from .theme import set_style

JOIN, NEW, LOCAL, FILE, LATER = "join", "new", "local", "file", "later"

GUIDE = (
    "<b>部品ライブラリ</b>は、よく使う部品の発注先・販売コード・単価などを登録しておく場所です"
    "(「この部品をライブラリに登録する」「ライブラリから部品情報を入力」で使います)。<br><br>"
    "チームで使うときは、<b>Google ドライブの共有フォルダにある部品ライブラリに参加</b>すると、"
    "メンバーが登録した部品を使えます(Google ドライブ(パソコン版)が必要です)。"
)


class DbSetupDialog(QDialog):
    def __init__(self, current: str = "", first_run: bool = False, parent=None):
        super().__init__(parent)
        self._choice = LATER
        self.setWindowTitle("部品ライブラリの場所")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(560, 0)
        lay = QVBoxLayout(self)
        if first_run:
            lay.addWidget(QLabel("<span style='font-size:13pt; font-weight:bold'>KiItems へようこそ</span>"))
        guide = QLabel(GUIDE)
        guide.setWordWrap(True)
        guide.setTextFormat(Qt.RichText)
        lay.addWidget(guide)
        now = QLabel(f"いまの場所: {current}" if current else "いまの場所: まだ決まっていません")
        now.setWordWrap(True)
        set_style(now, "color: @hint;")
        lay.addWidget(now)

        def button(text: str, tip: str, choice: str, primary: bool = False):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setMinimumHeight(34)
            if primary:
                b.setDefault(True)
                f = b.font()
                f.setBold(True)
                b.setFont(f)
            b.clicked.connect(lambda: self._done(choice))
            lay.addWidget(b)

        button("Google ドライブの部品ライブラリに参加する…",
               "チームの共有フォルダにある、部品ライブラリのファイル(.json)を選びます。\n"
               "発注先の一覧もチームで共有します", JOIN, primary=True)
        button("Google ドライブに部品ライブラリを新しく作る…",
               "チームの共有フォルダ(例: G:\\共有ドライブ\\チーム名\\KiItems)を選び、そこに作ります。\n"
               "メンバーは「参加する」で、そのファイルを選ぶと使えます", NEW)
        button("このパソコンだけで使う",
               "部品ライブラリを、このパソコンの %APPDATA%\\KiItems に作ります(ほかの人とは共有しません)",
               LOCAL)
        button("部品ライブラリのファイルを直接選ぶ…",
               "部品ライブラリのファイル(parts_db.json)を選びます。\n"
               "フォルダにまだなければ、そこに作ります(いまの登録も写します)", FILE)
        later = QPushButton("あとで決める")
        later.clicked.connect(lambda: self._done(LATER))
        lay.addWidget(later, 0, Qt.AlignRight)

    def _done(self, choice: str):
        self._choice = choice
        self.accept() if choice != LATER else self.reject()

    def choice(self) -> str:
        return self._choice
