"""「ヘルプ → このソフトについて」: バージョンと利用上の注意(ユーザーが書いた案をもとにした文)。

文を直すときは NOTICE_HTML を書き換える。公開用の README の「利用上の注意」も同じ内容にしておく。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QTextBrowser, QVBoxLayout

from .. import APP_NAME, APP_VERSION

AUTHOR_TEXT = "このソフトは Lightus の Glass50436 によって作成されました。"
CONTACT_EMAIL = "glass50436@gmail.com"

NOTICE_HTML = f"""
<style>
  h3 {{ margin: 14px 0 4px 0; }}
  p, li {{ line-height: 150%; }}
</style>

<h3>1. {APP_NAME}とは</h3>
<p>KiCad の回路図から出力された PDF をもとに、部品リストを作成するためのソフトです。
このソフトは個人で作成されたものであり、KiCad とは一切の関係がありません。</p>

<h3>2. 利用・配布について</h3>
<p>このソフトは、個人や学生団体などの非営利の利用を目的としています。
企業での業務への利用など、営利を目的とした使用は固く禁じます。</p>
<p>営利を目的としない範囲なら、使うこと・自分や所属団体の中で使うために改造することは自由です。</p>
<p>作成者の許諾なく、このソフトを第三者に配布すること(二次配布)と、改造版を公開・配布することは禁止します。
ただし、所属団体の中で渡すことと、GitHub の規約で認められている GitHub 上での閲覧・フォークは除きます。
ほかの人に紹介するときは、公式の配布ページを案内してください。</p>
<p>正式な条件は、KiItems のフォルダにある LICENSE.md(利用許諾条件)です。<br>
Copyright (c) 2026 Glass50436 (Lightus)</p>

<h3>3. 無保証・免責</h3>
<p>このソフトの表示や計算(回路図PDFからの部品の読み取り・単価・小計・在庫など)が正しいことは保証しません。
発注の前に、必ず通販サイトで型番・価格・在庫を確かめてください。
このソフトを使ったことで生じた損害(発注の誤りなど)について、作成者は責任を負いません。</p>

<h3>4. 外部のサービスについて</h3>
<ul>
  <li>秋月電子通商・DigiKey から商品の情報を読み込む機能は、それぞれのサイトの利用規約に従って使ってください。
      秋月電子通商のページは、URL を入れたときに、そのページを1回だけ読み込みます。</li>
  <li>DigiKey API のキー(Client ID・Client Secret)は、各自が DigiKey の開発者サイトで取得してください。
      DigiKey から取得した情報には、DigiKey の利用規約が適用されます。</li>
</ul>

<h3>5. データと個人情報</h3>
<ul>
  <li>設定(DigiKey API の Client Secret を含む)は、このパソコンの <code>%APPDATA%\\KiItems</code> に保存されます。
      設定ファイルを、ほかの人に渡さないでください。</li>
  <li>共有モード(Google ドライブの部品リストを何人かで編集する機能)では、入力した名前が編集の記録として、
      共有フォルダに残ります。</li>
</ul>

<h3>6. 商標</h3>
<p>KiCad は KiCad プロジェクトの商標です。秋月電子通商・千石電商・DigiKey・Amazon・AliExpress・マルツなどの名前は、
各社の商標または登録商標です。</p>

<h3>7. 使用しているソフトウェアのライセンス</h3>
<p>このソフトは、次のソフトウェアを使用しています。これらのソフトウェアは、それぞれのライセンスに従います。</p>
<ul>
  <li>PySide6 / Qt(LGPL v3)</li>
  <li>pypdf(BSD License)</li>
  <li>openpyxl(MIT License)</li>
</ul>

<h3>8. 問い合わせ</h3>
<p>{AUTHOR_TEXT}<br>
問い合わせ先: <a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a><br>
バージョン: {APP_VERSION}</p>
"""


class AboutDialog(QDialog):
    def __init__(self, db_path: str = "", settings_path: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} について")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(640, 620)
        lay = QVBoxLayout(self)
        head = QLabel(f"<span style='font-size:16pt; font-weight:bold'>{APP_NAME}</span>"
                      f"&nbsp;&nbsp;バージョン {APP_VERSION}<br>"
                      "KiCad の回路図PDFから部品リストを作り、発注先を管理するソフトです。")
        head.setTextFormat(Qt.RichText)
        lay.addWidget(head)
        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(True)  # 問い合わせ先のメールアドレスを押すと、メールのアプリが開く
        places = ""
        if db_path or settings_path:
            places = ("<h3>データの場所</h3><p>"
                      + (f"部品データベース: {db_path}<br>" if db_path else "")
                      + (f"設定ファイル: {settings_path}" if settings_path else "") + "</p>")
        self.text.setHtml("<h2>利用上の注意</h2>" + NOTICE_HTML + places)
        lay.addWidget(self.text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("閉じる")
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
